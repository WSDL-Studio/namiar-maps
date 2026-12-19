"""The strip of neighbouring countries along the border of the extracts: GeoJSON for `osmium extract -p`.

Usage: strip.py <km> <out.geojson> <a.poly> [<b.poly> ...]

A map built from country extracts ends at the border: the town across the river is a blank sheet. The neighbours'
extracts are cut to this polygon – the outlines of the built countries widened by <km> – and merged with them, so the
map carries on for a walk's distance past the border. The built countries themselves are inside the polygon too: an
object a neighbour's extract shares with them is the same OSM object and merges into one.
"""
import json
import math
import os
import sys

from shapely import affinity
from shapely.geometry import mapping
from shapely.ops import unary_union

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # the workflow runs Python isolated (-I)
from contours_cells import read_poly  # noqa: E402

EARTH_M = 6_371_008.8
SIMPLIFY_M = 200  # the cut need not follow every bend of a border: fewer corners, a faster extract


def widened(area, km):
    """[area] (lon/lat) widened by [km], measured on the ground at the area's middle latitude."""
    lat0 = math.radians((area.bounds[1] + area.bounds[3]) / 2)
    kx, ky = math.radians(1) * EARTH_M * math.cos(lat0), math.radians(1) * EARTH_M
    flat = affinity.scale(area, xfact=kx, yfact=ky, origin=(0, 0))
    out = flat.buffer(km * 1000).simplify(SIMPLIFY_M)
    return affinity.scale(out, xfact=1 / kx, yfact=1 / ky, origin=(0, 0))


def main(argv):
    if len(argv) < 4:
        raise SystemExit(__doc__)
    km = float(argv[1])
    if not 0 < km <= 100:
        raise SystemExit('strip.py: the strip must be wider than 0 and at most 100 km')
    area = widened(unary_union([read_poly(p) for p in argv[3:]]), km)
    feature = {'type': 'Feature', 'properties': {'name': f'strip {km:g} km'}, 'geometry': mapping(area)}
    with open(argv[2], 'w', encoding='utf-8') as f:
        json.dump({'type': 'FeatureCollection', 'features': [feature]}, f)
    w, s, e, n = area.bounds
    print(f'strip {km:g} km: {w:.3f},{s:.3f},{e:.3f},{n:.3f}')


if __name__ == '__main__':
    main(sys.argv)
