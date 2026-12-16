"""Contour lines for a whole country (or several) as one OSM file that Planetiler can read next to the map data.

Reuses tools/contours.py (SRTM 1" heights, 1-2-1 smoothing, a line every 10 m, tags mn_contour/name) one 1° cell at a
time, in parallel, so the work and the memory stay small whatever the size of the area. Two things differ from a run of
contours.py over one big box:

- Node and way ids. contours.py numbers from 9e12. Planetiler keeps node locations in an array indexed by id (256 ids a
  slot, a slot index of 32 bits): with such ids it either runs out of memory or the index overflows and the lines are
  dropped without a word. Here every cell gets its own id block right above the largest id of the OSM data
  (--above-id: take it from the extract itself, before the generated points of tools/ at 1e12 and more are added).
- The cell edges. contours.py smooths with the edge sample repeated, which is right at the edge of a map but would put a
  small kink in every line crossing a 1° meridian or parallel. Here the smoothing sees the real neighbouring samples, so
  two cells give the same heights on their shared edge and the lines meet.

  python3 -I contours_cells.py --tools ../tools (--poly a.poly ... | --bbox W,S,E,N) --above-id N
          [--jobs 4] [--work contours-work] --out contours.osm.pbf

Heights are cached in ./dem-cache (as contours.py does). Cells without a height tile (sea) are skipped.
"""
import argparse
import concurrent.futures
import json
import math
import multiprocessing
import os
import subprocess
import sys
import time

import numpy as np
import osmium
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

ID_BLOCK = 10 ** 7  # ids per cell; a cell in the Tatras needs about 2.5 million nodes and 18 thousand ways
ID_STEP = 10 ** 9   # the first block starts at the next multiple of this above the data's largest id
ID_LIMIT = 256 << 31  # largest node id Planetiler's sparse node store indexes correctly


def read_poly(path):
    """Osmosis polygon file (as Geofabrik publishes for each extract): rings, holes marked with '!'."""
    outer, holes, ring, name = [], [], None, None
    with open(path) as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    for ln in lines[1:]:
        if ring is None:
            if ln == 'END':
                break
            ring, name = [], ln
        elif ln == 'END':
            (holes if name.startswith('!') else outer).append(Polygon(ring))
            ring = None
        else:
            lon, lat = map(float, ln.split()[:2])
            ring.append((lon, lat))
    area = unary_union(outer)
    return area.difference(unary_union(holes)) if holes else area


def cells_of(area):
    w, s, e, n = area.bounds
    return [(la, lo) for la in range(math.floor(s), math.ceil(n)) for lo in range(math.floor(w), math.ceil(e))
            if area.intersects(box(lo, la, lo + 1, la + 1))]


def max_osm_id(path):
    """Largest id in the file, 0 for a file without objects (a cell of sea: osmium fileinfo -e fails on it)."""
    if not any(True for _ in osmium.FileProcessor(path)):
        return 0
    info = json.loads(subprocess.run(['osmium', 'fileinfo', '-e', '-j', path], check=True, capture_output=True,
                                     text=True).stdout)
    ids = info['data']['maxid']
    return max(ids.get('nodes', 0), ids.get('ways', 0), ids.get('relations', 0))


def neighbour_smoothing(contours, plain, have, lat, lon):
    """contours.smooth for one cell, with the cell grown by one real sample on every side before smoothing."""
    n1 = contours.N1

    def load(la, lo):
        return contours.tile(la, lo)[0] if have.get((la, lo)) else None

    def smooth(_cell):
        centre = load(lat, lon)
        a = np.empty((n1 + 2, n1 + 2), np.float32)
        a[1:-1, 1:-1] = centre
        # Neighbouring SRTM tiles share their edge rows and columns, so the next sample is one in from their edge.
        north, south, west, east = load(lat + 1, lon), load(lat - 1, lon), load(lat, lon - 1), load(lat, lon + 1)
        a[0, 1:-1] = north[n1 - 2] if north is not None else centre[0]
        a[-1, 1:-1] = south[1] if south is not None else centre[-1]
        a[1:-1, 0] = west[:, n1 - 2] if west is not None else centre[:, 0]
        a[1:-1, -1] = east[:, 1] if east is not None else centre[:, -1]
        for r, c, la, lo, tr, tc in ((0, 0, lat + 1, lon - 1, n1 - 2, n1 - 2), (0, -1, lat + 1, lon + 1, n1 - 2, 1),
                                     (-1, 0, lat - 1, lon - 1, 1, n1 - 2), (-1, -1, lat - 1, lon + 1, 1, 1)):
            t = load(la, lo)
            a[r, c] = t[tr, tc] if t is not None else a[r, 1 if c == 0 else -2]
        return plain(a)[1:-1, 1:-1]

    return smooth


PLAIN_SMOOTH = []  # contours.smooth as shipped; a worker runs several cells and patches it for each


def run_cell(job):
    tools, index, lat, lon, base, have, path = job
    sys.path.insert(0, tools)
    import contours
    if not PLAIN_SMOOTH:
        PLAIN_SMOOTH.append(contours.smooth)
    contours.NODE0 = contours.WAY0 = base + index * ID_BLOCK
    contours.smooth = neighbour_smoothing(contours, PLAIN_SMOOTH[0], have, lat, lon)
    started = time.time()
    contours.main(lat, lon, lat + 1, lon + 1, path)
    top = max_osm_id(path)
    if top >= base + (index + 1) * ID_BLOCK:
        raise SystemExit(f'cell {lat}/{lon}: ids up to {top} overflow the block of {ID_BLOCK}')
    return lat, lon, time.time() - started, os.path.getsize(path) if top else 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--tools', required=True, help='namiar-maps tools/ directory (contours.py, common.py)')
    p.add_argument('--poly', nargs='*', default=[], help='area as Osmosis polygon files')
    p.add_argument('--bbox', help='area as W,S,E,N')
    p.add_argument('--above-id', type=int, required=True, help='largest node or way id of the OSM data')
    p.add_argument('--jobs', type=int, default=os.cpu_count())
    p.add_argument('--work', default='contours-work')
    p.add_argument('--out', required=True)
    a = p.parse_args()

    tools = os.path.abspath(a.tools)
    sys.path.insert(0, tools)
    import contours

    area = unary_union([read_poly(f) for f in a.poly] + ([box(*map(float, a.bbox.split(',')))] if a.bbox else []))
    cells = cells_of(area)
    base = (a.above_id // ID_STEP + 1) * ID_STEP
    if base + len(cells) * ID_BLOCK > ID_LIMIT:
        raise SystemExit(f'ids from {base} for {len(cells)} cells exceed {ID_LIMIT}: is --above-id the real OSM data?')
    print(f'{len(cells)} cells, ids from {base} (largest id of the OSM data: {a.above_id})', flush=True)

    # Every height tile a cell or its smoothing reads, downloaded once before the cells run in parallel.
    need = sorted({(la + dy, lo + dx) for la, lo in cells for dy in (-1, 0, 1) for dx in (-1, 0, 1)})
    started = time.time()
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        have = dict(zip(need, pool.map(lambda t: contours.tile(*t)[0] is not None, need)))
    print(f'heights: {sum(have.values())} of {len(need)} tiles, {time.time() - started:.0f} s', flush=True)

    os.makedirs(a.work, exist_ok=True)
    jobs = [(tools, i, la, lo, base, have, os.path.join(a.work, f'c{la:+03d}{lo:+04d}.osm.pbf'))
            for i, (la, lo) in enumerate(cells) if have[(la, lo)]]
    started = time.time()
    empty = set()
    with multiprocessing.get_context('fork').Pool(a.jobs) as pool:
        for la, lo, secs, size in pool.imap_unordered(run_cell, jobs):
            if not size:
                empty.add((la, lo))
            print(f'cell {la}/{lo}: {secs:.0f} s, ' + (f'{size / 1048576:.1f} MB' if size else 'no lines'), flush=True)
    files = [j[-1] for j in jobs if (j[2], j[3]) not in empty]
    if files:
        subprocess.run(['osmium', 'merge', *files, '-o', a.out, '--overwrite'], check=True)
    else:  # only sea in the area
        osmium.SimpleWriter(a.out, overwrite=True).close()
    print(f'contours: {len(files)} cells, {time.time() - started:.0f} s, '
          f'{os.path.getsize(a.out) / 1048576:.0f} MB', flush=True)


if __name__ == '__main__':
    main()
