"""Prints W,S,E,N of Osmosis .poly files: the box that holds every outline given on the command line."""
import sys


def box(paths):
    lons, lats = [], []
    for path in paths:
        with open(path, encoding='utf-8') as f:
            for line in f:
                parts = line.split()
                if len(parts) != 2:
                    continue
                try:
                    lon, lat = float(parts[0]), float(parts[1])
                except ValueError:
                    continue
                lons.append(lon)
                lats.append(lat)
    if not lons:
        raise SystemExit('poly_box.py: no coordinates in ' + ' '.join(paths))
    return min(lons), min(lats), max(lons), max(lats)


if __name__ == '__main__':
    print(','.join(f'{v:.4f}' for v in box(sys.argv[1:])))
