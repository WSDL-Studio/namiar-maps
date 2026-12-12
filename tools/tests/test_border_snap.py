"""Dociąganie granic regionów lawinowych do granicy państwa (tools/border_snap.py) – bez sieci, na sztucznej grani."""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

import border_snap as b  # noqa: E402

LAT0 = 49.23
# „Prawdziwa” granica: falująca linia W–E (±200 m), w trzech kawałkach jak drogi OSM.
TRUE = [[LAT0 + 0.0018 * math.sin((lon - 19.80) * 300), round(lon, 5)] for lon in [19.78 + k * 0.0005 for k in range(481)]]
WAYS = [TRUE[:150], TRUE[149:320][::-1], TRUE[319:]]
# Regiony jak w EAWS: wspólna krawędź wyprostowana i przesunięta o ok. 250 m na południe.
EDGE = LAT0 - 0.00225
NORTH = [[EDGE, 19.80], [EDGE, 20.00], [49.30, 20.00], [49.30, 19.80], [EDGE, 19.80]]
SOUTH = [[49.15, 19.80], [49.15, 20.00], [EDGE, 20.00], [EDGE, 19.80], [49.15, 19.80]]


def inside(ring, lat, lon):
    c = False
    j = len(ring) - 1
    for i in range(len(ring)):
        (yi, xi), (yj, xj) = ring[i], ring[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi: c = not c
        j = i
    return c


def true_lat(lon):
    return LAT0 + 0.0018 * math.sin((lon - 19.80) * 300)


def test_chains_join_ways_in_any_direction():
    lines = b.chains(WAYS)
    assert len(lines) == 1 and len(lines[0]) == len(TRUE)


def test_shared_edge_follows_the_border_on_both_sides():
    border = b.Border(WAYS)
    out, moved, rejected = b.snap_regions({'N': [NORTH], 'S': [SOUTH]}, border)
    assert moved > 100 and rejected == []
    n, s = out['N']['rings'][0], out['S']['rings'][0]
    wrong = both = none = 0
    # Bez 300 m przy narożnikach: tam bok regionu odchodzi od granicy i dane źródłowe nie mówią, w którym miejscu –
    # zostaje klin o szerokości pierwotnego błędu.
    for k in range(4, 196):
        lon = 19.80 + k * 0.001
        for off in (-0.0006, 0.0006):  # ok. 65 m po każdej stronie prawdziwej granicy
            lat = true_lat(lon) + off
            i_n, i_s = inside(n, lat, lon), inside(s, lat, lon)
            both += i_n and i_s; none += not (i_n or i_s)
            wrong += (i_n if off < 0 else i_s)
    assert wrong == 0 and both == 0 and none == 0, (wrong, both, none)
    # Przed poprawką pas między wyprostowaną krawędzią a granią należał do złego regionu:
    assert inside(NORTH, true_lat(19.805) - 0.0006, 19.805)


def test_far_edges_stay_and_ring_is_closed():
    out, _, _ = b.snap_regions({'N': [NORTH]}, b.Border(WAYS))
    ring = out['N']['rings'][0]
    assert ring[0] == ring[-1] and [49.3, 20.0] in ring and [49.3, 19.8] in ring
    assert out['N']['bbox'][2] == 49.3


def test_ring_far_from_any_border_is_untouched():
    far = [[48.0, 19.0], [48.0, 19.1], [48.1, 19.1], [48.1, 19.0], [48.0, 19.0]]
    ring, moved = b.snap_ring(far, b.Border(WAYS))
    assert ring == far and moved == 0


def test_tiny_ring_that_would_collapse_is_rejected():
    sliver = [[EDGE, 19.90], [EDGE, 19.91], [EDGE + 0.0005, 19.91], [EDGE + 0.0005, 19.90], [EDGE, 19.90]]
    ring, moved = b.snap_ring(sliver, b.Border(WAYS))
    assert ring == sliver and moved == -1


def test_apply_reuses_previous_file_and_survives_overpass_failure():
    raw = {'N': [NORTH], 'S': [SOUTH]}
    reg = {k: {'rings': v, 'bbox': [0, 0, 0, 0]} for k, v in raw.items()}
    calls = []

    def fetch(_raw, _ep, _ua):
        calls.append(1)
        return WAYS

    status = {}
    out, meta = b.apply(reg, raw, {}, {}, [], 'ua', status, fetch=fetch)
    assert meta['eaws'] == b.raw_hash(raw) and meta['moved'] > 100 and status['border'] == 'ok' and len(out['N']['rings'][0]) > 20
    # Te same dane EAWS: bez pytania Overpass, wynik z poprzedniego pliku.
    again, meta2 = b.apply(reg, raw, out, meta, [], 'ua', {}, fetch=fetch)
    assert again == out and meta2 == meta and len(calls) == 1

    def down(*_):
        raise OSError('brak sieci')

    changed = {'N': [NORTH], 'S': [SOUTH[:1] + [[49.14, 19.9]] + SOUTH[1:]]}
    kept, meta3 = b.apply(reg, changed, out, meta, [], 'ua', status, fetch=down)
    assert kept == out and meta3 == meta and status['border'].startswith('error')
    plain, meta4 = b.apply(reg, changed, {}, {}, [], 'ua', {}, fetch=down)
    assert plain == reg and meta4 == {}


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
