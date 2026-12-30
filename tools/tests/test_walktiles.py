"""Kafel MNWT z małego grafu zbudowanego ręcznie – plik wzorcowy fixtures/N4900E01950.mnwt (+ kafel sąsiedni z węzłem
brzegowym) i katalog walk-tiles.json. Czytnik w teście odtwarza format z FORMATS.md niezależnie od kodera."""
import gzip
import json
import os
import struct
import tempfile

import golden
from golden import golden as check

import walktiles
from common import ONEWAY_FWD, PRIVATE

# Węzły (mikrostopnie): 0–4 w kaflu N4900E01950 (49,0–49,5 × 19,5–20,0), 5–6 w N4950E01950.
LAT = [49_200_000, 49_210_000, 49_220_000, 49_230_000, 49_220_000, 49_520_000, 49_530_000]
LON = [19_900_000, 19_910_000, 19_920_000, 19_930_000, 19_950_000, 19_920_000, 19_930_000]
ELE = [900, 950, None, 1010, 980, 1200, 1250]
PATH_T2 = 0 | (2 << 4) | (1 << 7)        # ścieżka, T2, szlak czerwony
TRACK = 2
STEPS_ONEWAY = 1 | ONEWAY_FWD
STREET_PRIVATE = 3 | PRIVATE
EDGES = [(0, 1, PATH_T2), (1, 2, PATH_T2),      # łańcuch 0–1–2: węzeł 1 znika (punkt pośredni)
         (2, 3, TRACK), (2, 4, STEPS_ONEWAY),   # skrzyżowanie w 2
         (2, 5, STREET_PRIVATE),                # do węzła w sąsiednim kaflu (brzegowy)
         (5, 6, TRACK)]                         # odcinek w kaflu sąsiednim – węzeł 5 jest w obu


def build(tmp):
    return dict(walktiles.build_tiles(LAT, LON, ELE, EDGES, tmp))


def read_varint(b, p):
    r, sh = 0, 0
    while True:
        x = b[p]; p += 1
        r |= (x & 0x7F) << sh; sh += 7
        if x < 0x80:
            return r, p


def read_zz(b, p):
    v, p = read_varint(b, p)
    return ((v >> 1) ^ -(v & 1)), p


def decode(raw):
    """Czytnik MNWT v1 jak w WalkTile.read (FORMATS.md)."""
    assert raw[:4] == b'MNWT'
    ver, _, lat_idx, lon_idx = struct.unpack_from('<HHii', raw, 4)
    assert ver == 1
    p = 16
    n, p = read_varint(raw, p); m, p = read_varint(raw, p); nb, p = read_varint(raw, p)
    pl, po = round((lat_idx * 0.5 - 90) * 1e6), round((lon_idx * 0.5 - 180) * 1e6)
    nodes = []
    for _ in range(n):
        d, p = read_zz(raw, p); pl += d
        d, p = read_zz(raw, p); po += d
        e, p = read_varint(raw, p)
        nodes.append((pl, po, None if e == 0 else e - 1000))
    edges = []
    for _ in range(m):
        a, p = read_varint(raw, p); d, p = read_zz(raw, p); b = a + d
        fl, p = read_varint(raw, p); cnt, p = read_varint(raw, p)
        la, lo, el = nodes[a][0], nodes[a][1], nodes[a][2] or 0
        mids = []
        for _ in range(cnt):
            d, p = read_zz(raw, p); la += d
            d, p = read_zz(raw, p); lo += d
            d, p = read_zz(raw, p); el += d
            mids.append((la, lo, el))
        edges.append((a, b, fl, mids))
    boundary = {}
    for _ in range(nb):
        node, p = read_varint(raw, p); cnt, p = read_varint(raw, p)
        others = []
        for _ in range(cnt):
            dl, p = read_zz(raw, p); dn, p = read_zz(raw, p)
            others.append((lat_idx + dl, lon_idx + dn))
        boundary[node] = others
    assert p == len(raw), 'śmieci na końcu kafla'
    return (lat_idx, lon_idx), nodes, edges, boundary


def test_tile_names_and_sizes():
    with tempfile.TemporaryDirectory() as tmp:
        written = build(tmp)
    assert set(written) == {'N4900E01950', 'N4950E01950'}, written
    assert walktiles.tile_name(walktiles.tile_of(49.2, 19.9)) == 'N4900E01950'


def test_tile_contents():
    with tempfile.TemporaryDirectory() as tmp:
        build(tmp)
        raw = gzip.open(os.path.join(tmp, 'N4900E01950.mnwt')).read()
    (li, lo), nodes, edges, boundary = decode(raw)
    assert (li, lo) == (278, 399) and round(li * 0.5 - 90, 1) == 49.0 and round(lo * 0.5 - 180, 1) == 19.5
    # Węzeł 1 (łańcuch) zniknął: zostają 0, 2, 3, 4 i brzegowy 5.
    assert sorted(n[:2] for n in nodes) == sorted((LAT[i], LON[i]) for i in (0, 2, 3, 4, 5))
    by_coord = {n[:2]: i for i, n in enumerate(nodes)}
    assert nodes[by_coord[(LAT[2], LON[2])]][2] is None and nodes[by_coord[(LAT[0], LON[0])]][2] == 900
    assert len(edges) == 4
    chain = next(e for e in edges if len(e[3]) == 1)
    assert chain[3] == [(LAT[1], LON[1], 950)] and chain[2] == PATH_T2
    flags = sorted(e[2] for e in edges)
    assert flags == sorted([PATH_T2, TRACK, STEPS_ONEWAY, STREET_PRIVATE])
    one = next(e for e in edges if e[2] & ONEWAY_FWD)
    # Kierunek względem a → b odcinka w kaflu: schody 2 → 4; gdy koder zapisał 4 → 2, bit musiałby być BWD.
    assert nodes[one[0]][:2] == (LAT[2], LON[2]) and nodes[one[1]][:2] == (LAT[4], LON[4])
    assert boundary == {by_coord[(LAT[5], LON[5])]: [(279, 399)]}


def test_golden_tiles():
    with tempfile.TemporaryDirectory() as tmp:
        build(tmp)
        for name in ('N4900E01950', 'N4950E01950'):
            check(name + '.mnwt', open(os.path.join(tmp, name + '.mnwt'), 'rb').read())


def test_golden_catalog():
    with tempfile.TemporaryDirectory() as tmp:
        build(tmp)
        cat = walktiles.catalog(tmp, 'https://github.com/WSDL-Studio/namiar-maps/releases/download/walk-tiles-1', '2026-11-30')
    assert [t['name'] for t in cat['tiles']] == ['N4900E01950', 'N4950E01950']
    assert cat['tiles'][0]['url'].endswith('/walk-tiles-1/N4900E01950.mnwt') and cat['tileSize'] == 0.5
    check('walk-tiles.json', json.dumps(cat, indent=1) + '\n')


def test_complete_way_bands_and_fallback():
    import contextlib
    import subprocess
    from pathlib import Path
    from unittest.mock import patch

    configs = []
    def extract(args, check):
        assert check and args[3] == "complete_ways"
        if "-c" in args:
            configs.append(json.loads(Path(args[5]).read_text(encoding="utf-8"))["extracts"])
            if len(configs) == 1:
                raise subprocess.CalledProcessError(1, args)

    with tempfile.TemporaryDirectory() as folder, contextlib.chdir(folder):
        with patch("subprocess.run", side_effect=extract) as run:
            walktiles.split_bands("poland", ["47.5,49.5", "49.5,51.0", "51.0,52.5", "52.5,55.0"])
            assert run.call_count == 4
            assert run.call_args_list[1].args[0][5] == "12.0,47.45,24.5,49.55"
        assert [x["bbox"] for pair in configs for x in pair] == [
            [12, 47.45, 24.5, 49.55], [12, 49.45, 24.5, 51.05],
            [12, 50.95, 24.5, 52.55], [12, 52.45, 24.5, 55.05]]


if __name__ == '__main__':
    import sys
    golden.run_module(sys.modules[__name__])
