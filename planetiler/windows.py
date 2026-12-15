"""Copies the tiles of small windows out of a big MBTiles file, for side-by-side images of a trial build.

  python3 -I windows.py <in.mbtiles> <out dir> name=W,S,E,N [name=W,S,E,N ...]
  → <out dir>/<name>.mbtiles (all levels of the input inside the box) and a line of statistics per tile level.
"""
import math
import os
import sqlite3
import sys


def tile_range(w, s, e, n, z):
    def x(lon): return int((lon + 180) / 360 * (1 << z))
    def y(lat):
        r = math.radians(lat)
        return int((1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * (1 << z))
    return x(w), x(e), y(n), y(s)


def main():
    src, out, boxes = sys.argv[1], sys.argv[2], sys.argv[3:]
    os.makedirs(out, exist_ok=True)
    db = sqlite3.connect(src)
    zooms = [r[0] for r in db.execute('select distinct zoom_level from tiles order by 1')]
    for z in zooms:
        n, size = db.execute('select count(*), sum(length(tile_data)) from tiles where zoom_level=?', (z,)).fetchone()
        print(f'z{z}: {n} tiles, {size / 1e6:.1f} MB, {size / max(n, 1) / 1024:.1f} KB per tile')
    for spec in boxes:
        name, box = spec.split('=')
        w, s, e, n = map(float, box.split(','))
        path = os.path.join(out, f'{name}.mbtiles')
        if os.path.exists(path): os.remove(path)
        o = sqlite3.connect(path)
        o.execute('create table metadata (name text, value text)')
        o.execute('create table tiles (zoom_level integer, tile_column integer, tile_row integer, tile_data blob)')
        o.execute('create unique index tile_index on tiles (zoom_level, tile_column, tile_row)')
        o.executemany('insert into metadata values (?, ?)', db.execute('select name, value from metadata'))
        count = 0
        for z in zooms:
            x0, x1, y0, y1 = tile_range(w, s, e, n, z)
            rows = db.execute('select zoom_level, tile_column, tile_row, tile_data from tiles where zoom_level=? '
                              'and tile_column between ? and ? and tile_row between ? and ?',
                              (z, x0, x1, (1 << z) - 1 - y1, (1 << z) - 1 - y0)).fetchall()
            o.executemany('insert into tiles values (?, ?, ?, ?)', rows)
            count += len(rows)
        o.commit(); o.close()
        print(f'{name}: {count} tiles, {os.path.getsize(path) / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
