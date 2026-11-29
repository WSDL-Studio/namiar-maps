"""Graf dróg pieszych MudNav w kaflach 0,5° × 0,5° (format MNWT) – cała Polska, Czechy i Słowacja, miasta, lasy i góry.

Silnik tras w telefonie dociąga kafle w trakcie liczenia trasy, więc trasa może iść przez dowolną liczbę kafli
(Kraków → Zakopane tak samo jak spacer po parku). Graf jest „ściągnięty”: zostają tylko skrzyżowania (i węzły na
brzegu kafla), a kształt drogi między nimi zapisany jest jako lista punktów pośrednich w różnicach współrzędnych.

Każdy odcinek OSM (dwa kolejne węzły drogi) należy do kafla swojego pierwszego węzła. Węzeł, który występuje
w kilku kaflach, jest w każdym z nich węzłem brzegowym z listą pozostałych kafli – silnik łączy kafle po
identycznych współrzędnych (ten sam węzeł OSM).

Format pliku <nazwa>.mnwt (cały w gzip), liczby jako varint (bez znaku), wartości ze znakiem jako zigzag:
  'MNWT' u16 wersja=1 u16 0 | i32 latIdx i32 lonIdx (kafel: lat = idx·0,5 − 90, lon = idx·0,5 − 180)
  varint liczbaWęzłów, liczbaOdcinków, liczbaBrzegowych
  węzły:     zz Δlat, zz Δlon [mikrostopnie, względem poprzedniego węzła; pierwszy względem rogu kafla],
             varint wysokość+1000 (0 = brak)
  odcinki:   varint a, zz (b − a), varint flagi (jak w walkgraph.py; bity kierunku 13–14 względem a → b odcinka
             w kaflu, nie drogi OSM), varint liczbaPunktówPośrednich,
             punkty: zz Δlat, zz Δlon (względem poprzedniego punktu, zaczynając od węzła a), zz Δwysokości
             (pierwszy względem wysokości węzła a; brak wysokości = 0)
  brzegowe:  varint węzeł, varint liczbaKafli, dla każdego zz ΔlatIdx, zz ΔlonIdx

Katalog walk-tiles.json (tryb `catalog`): {"generated": "RRRR-MM-DD", "tileSize": 0.5, "tiles": [{"name", "sizeBytes",
"sha256", "url"}]} – `url` to niezmienny adres kafla w wydaniu walk-tiles-<przebieg> (aplikacja woli go od adresu
w wydaniu „walk-tiles”, gdzie leży tylko katalog) – patrz FORMATS.md.

Użycie:
  python3 walktiles.py osm wejście.osm.pbf S W N E katalog   – kafle w prostokącie S W N E (wyrównanym do 0,5°)
  python3 walktiles.py catalog katalog_kafli walk-tiles.json ADRES_WYDANIA [data]
"""
import datetime
import gzip
import hashlib
import json
import math
import os
import struct
import sys
from collections import defaultdict

from common import ONEWAY, ONEWAY_BWD, ONEWAY_FWD  # bity kierunku – lustro w WalkGraph.kt (FORMATS.md)

TILE = 0.5
NO_ELE = None


def oriented(edges, e, frm):
    """Flagi odcinka OSM [e] przy przejściu od węzła [frm]: kierunek (bity 13–14) odwrócony, gdy idziemy b → a."""
    a, _, fl = edges[e]
    if a == frm or not fl & ONEWAY:
        return fl
    return fl & ~ONEWAY | (ONEWAY_BWD if fl & ONEWAY_FWD else ONEWAY_FWD)


def tile_of(lat, lon):
    return (math.floor((lat + 90) / TILE), math.floor((lon + 180) / TILE))


def tile_name(t):
    lat = t[0] * TILE - 90
    lon = t[1] * TILE - 180
    return f"{'N' if lat >= 0 else 'S'}{round(abs(lat) * 100):04d}{'E' if lon >= 0 else 'W'}{round(abs(lon) * 100):05d}"


def varint(buf, v):
    if v < 0:
        raise ValueError(v)
    while v >= 0x80:
        buf.append((v & 0x7F) | 0x80)
        v >>= 7
    buf.append(v)


def zz(buf, v):
    varint(buf, (v << 1) if v >= 0 else ((-v << 1) - 1))


def build_tiles(lat, lon, ele, edges, out_dir, only=None):
    """lat/lon: listy mikrostopni, ele: wysokości (int albo None), edges: (a, b, flagi).
    only: zbiór kafli do zapisania (None – wszystkie). Zwraca listę (nazwa, rozmiar)."""
    node_tile = [tile_of(la / 1e6, lo / 1e6) for la, lo in zip(lat, lon)]
    by_tile = defaultdict(list)          # kafel → numery odcinków
    appears = defaultdict(set)           # węzeł → kafle, w których występuje
    for i, (a, b, _) in enumerate(edges):
        t = node_tile[a]
        by_tile[t].append(i)
        appears[a].add(t)
        appears[b].add(t)
    os.makedirs(out_dir, exist_ok=True)
    written = []
    for t, eids in sorted(by_tile.items()):
        if only is not None and t not in only:
            continue
        data = encode_tile(t, eids, lat, lon, ele, edges, appears)
        path = os.path.join(out_dir, tile_name(t) + '.mnwt')
        # mtime=0: te same dane → ten sam plik i ta sama suma SHA-256 (nagłówek gzip bez czasu zapisu) – pliki wzorcowe
        # w tools/tests/fixtures i porównanie katalogów między przebiegami.
        with gzip.GzipFile(path, 'wb', compresslevel=9, mtime=0) as f:
            f.write(data)
        written.append((tile_name(t), os.path.getsize(path)))
    return written


def encode_tile(t, eids, lat, lon, ele, edges, appears):
    # Sąsiedztwo w obrębie kafla.
    adj = defaultdict(list)  # węzeł → [(odcinek, sąsiad)]
    for i in eids:
        a, b, _ = edges[i]
        if a == b:
            continue
        adj[a].append((i, b))
        adj[b].append((i, a))

    def junction(n):
        nb = adj[n]
        if len(nb) != 2 or len(appears[n]) > 1:
            return True
        # Ciągłość także kierunku: idąc n1 → n → n2 oba odcinki muszą mieć te same flagi w tym kierunku
        # (drogi OSM w jednym łańcuchu mogą mieć przeciwną kolejność węzłów).
        (e1, n1), (e2, _) = nb
        return oriented(edges, e1, n1) != oriented(edges, e2, n)

    junctions = {n for n in adj if junction(n)}
    used = set()
    chains = []  # (a, b, flagi, [węzły pośrednie])

    def walk(start, first_edge, nxt):
        path = []
        e, cur, prev = first_edge, nxt, start
        used.add(e)
        while cur not in junctions:
            path.append(cur)
            (e1, n1), (e2, n2) = adj[cur]
            e, nn = (e2, n2) if e1 == e else (e1, n1)
            if e in used:
                break
            used.add(e)
            prev, cur = cur, nn
        return cur, path

    for j in sorted(junctions):
        for e, n in adj[j]:
            if e in used:
                continue
            end, mids = walk(j, e, n)
            chains.append((j, end, oriented(edges, e, j), mids))
    # Pętle bez skrzyżowania (np. droga dookoła stawu bez odgałęzień) – jeden węzeł staje się skrzyżowaniem.
    for n in sorted(adj):
        for e, nb in adj[n]:
            if e in used:
                continue
            junctions.add(n)
            end, mids = walk(n, e, nb)
            chains.append((n, end, oriented(edges, e, n), mids))

    # Węzły posortowane przestrzennie (komórki ~1 km, wężykiem) – małe różnice współrzędnych.
    def key(n):
        cy, cx = lat[n] // 10000, lon[n] // 10000
        return (cy, cx if cy % 2 == 0 else -cx, lat[n], lon[n])

    order = sorted(junctions, key=key)
    idx = {n: i for i, n in enumerate(order)}
    corner_lat = round((t[0] * TILE - 90) * 1e6)
    corner_lon = round((t[1] * TILE - 180) * 1e6)
    buf = bytearray(b'MNWT')
    buf += struct.pack('<HHii', 1, 0, t[0], t[1])
    boundary = [n for n in order if len(appears[n]) > 1]
    varint(buf, len(order)); varint(buf, len(chains)); varint(buf, len(boundary))
    pl, po = corner_lat, corner_lon
    for n in order:
        zz(buf, lat[n] - pl); zz(buf, lon[n] - po)
        pl, po = lat[n], lon[n]
        varint(buf, 0 if ele[n] is None else max(0, ele[n] + 1000))
    for a, b, fl, mids in sorted(chains, key=lambda c: (idx[c[0]], idx[c[1]])):
        ia, ib = idx[a], idx[b]
        varint(buf, ia); zz(buf, ib - ia); varint(buf, fl); varint(buf, len(mids))
        pl, po = lat[a], lon[a]
        pe = ele[a] if ele[a] is not None else 0
        for m in mids:
            zz(buf, lat[m] - pl); zz(buf, lon[m] - po)
            me = ele[m] if ele[m] is not None else pe
            zz(buf, me - pe)
            pl, po, pe = lat[m], lon[m], me
    for n in boundary:
        varint(buf, idx[n])
        others = sorted(appears[n] - {t})
        varint(buf, len(others))
        for o in others:
            zz(buf, o[0] - t[0]); zz(buf, o[1] - t[1])
    return bytes(buf)


def catalog(tiles_dir, url_base, generated=None):
    """walk-tiles.json z gotowych kafli: nazwa, rozmiar, SHA-256 i niezmienny adres w wydaniu wersji (url_base/<nazwa>.mnwt)."""
    tiles = []
    for f in sorted(os.listdir(tiles_dir)):
        if not f.endswith('.mnwt'):
            continue
        path = os.path.join(tiles_dir, f)
        tiles.append({'name': f[:-5], 'sizeBytes': os.path.getsize(path),
                      'sha256': hashlib.sha256(open(path, 'rb').read()).hexdigest(),
                      'url': url_base.rstrip('/') + '/' + f})
    return {'generated': generated or datetime.date.today().isoformat(), 'tileSize': TILE, 'tiles': tiles}


def from_osm(src, s, w, n, e):
    """Wszystkie drogi piesze z pliku (całe drogi, także wystające poza prostokąt – potrzebne do brzegów kafli)."""
    from walkgraph import Relations, Ways, Dem  # import tutaj: osmium i numpy tylko, gdy czytamy OSM (testy kodera ich nie potrzebują)
    rel = Relations()
    rel.apply_file(src)
    ways = Ways(rel.way_colors(), (-90, -180, 90, 180))
    ways.apply_file(src, locations=True)
    dem = Dem()
    lat = [round(la * 1e6) for la, _ in ways.nodes]
    lon = [round(lo * 1e6) for _, lo in ways.nodes]
    ele = []
    for la, lo in ways.nodes:
        v = dem.at(la, lo) if s - 0.1 <= la <= n + 0.1 and w - 0.1 <= lo <= e + 0.1 else None
        ele.append(None if v is None else round(v))
    return lat, lon, ele, ways.edges


def main(argv):
    if argv[1] == 'catalog':
        c = catalog(argv[2], argv[4], argv[5] if len(argv) > 5 else None)
        json.dump(c, open(argv[3], 'w', encoding='utf-8'), indent=1)
        print(len(c['tiles']), 'kafli,', sum(t['sizeBytes'] for t in c['tiles']) / 1e6, 'MB')
        return
    s, w, n, e = (float(x) for x in argv[3:7])
    lat, lon, ele, edges = from_osm(argv[2], s, w, n, e)
    out = argv[7]
    t0, t1 = tile_of(s + 1e-9, w + 1e-9), tile_of(n - 1e-9, e - 1e-9)
    only = {(a, b) for a in range(t0[0], t1[0] + 1) for b in range(t0[1], t1[1] + 1)}
    written = build_tiles(lat, lon, ele, edges, out, only)
    total = sum(sz for _, sz in written)
    print(f'kafle: {len(written)}, razem {total / 1e6:.1f} MB (węzłów OSM {len(lat)}, odcinków {len(edges)})')
    for name, sz in written:
        print(f'  {name} {sz / 1e3:.0f} kB')


if __name__ == '__main__':
    main(sys.argv)
