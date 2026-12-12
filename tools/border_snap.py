"""Granice regionów lawinowych dociągnięte do granicy państwa z OpenStreetMap.

Regiony EAWS (regions.avalanches.org) mają granicę państwa narysowaną zgrubnie: na grani Tatr odcinek PL/SK odbiegał od
grani o 100–250 m (Kasprowy: ok. 250 m na południe), więc pas stoku po jednej stronie dostawał stopień sąsiada (zgłoszenie
12.12.2026). Tu każdy punkt pierścienia leżący do NEAR_M od granicy państwa (OSM: boundary=administrative, admin_level=2)
przesuwamy na tę granicę, a między kolejnymi przesuniętymi punktami wstawiamy jej przebieg. Regiony po obu stronach
dostają tę samą linię, więc nie powstają szpary ani nakładki.

Zabezpieczenia: pierścień, którego pole zmieniłoby się o więcej niż MAX_AREA_CHANGE, zostaje bez zmian; gdy Overpass nie
odpowiada, zostaje poprzedni (już dociągnięty) plik. Przy niezmienionych danych EAWS (skrót `eaws`) nic nie pobieramy.

Współrzędne: [lat, lon]. Samo dociąganie nie korzysta z sieci – testy w tests/test_border_snap.py.
"""
import datetime as dt
import hashlib
import json
import math
import urllib.parse

from common import http_get, log, simplify

NEAR_M = 600.0          # punkt regionu bliżej granicy państwa niż tyle – należy do odcinka granicznego
STEP_M = 100.0          # zagęszczenie pierścienia EAWS przed dociąganiem (jego odcinki mają po kilkaset metrów)
MAX_AREA_CHANGE = 0.08  # większa zmiana pola pierścienia = coś poszło źle, zostaje oryginał
TOL_DEG = 0.0002        # upraszczanie wyniku (ok. 15–20 m)
CELL = 0.01
SOURCE = "OpenStreetMap (ODbL): boundary=administrative, admin_level=2"
M_LAT = 110_540.0


def _mx(lat):
    return 111_320.0 * math.cos(math.radians(lat))


def dist_m(a, b):
    return math.hypot((a[1] - b[1]) * _mx((a[0] + b[0]) / 2), (a[0] - b[0]) * M_LAT)


def chains(ways):
    """Odcinki granicy (listy [lat, lon]) sklejone końcami w dłuższe linie."""
    left = [list(map(tuple, w)) for w in ways if len(w) >= 2]
    out = []
    while left:
        cur = left.pop()
        grown = True
        while grown:
            grown = False
            for i, w in enumerate(left):
                if w[0] == cur[-1]: cur = cur + w[1:]
                elif w[-1] == cur[-1]: cur = cur + w[-2::-1]
                elif w[-1] == cur[0]: cur = w[:-1] + cur
                elif w[0] == cur[0]: cur = w[:0:-1] + cur
                else: continue
                left.pop(i); grown = True
                break
        out.append(cur)
    return out


class Border:
    """Linie granicy z siatką do szybkiego szukania najbliższego odcinka."""

    def __init__(self, lines):
        self.lines = [l for l in chains(lines) if len(l) >= 2]
        self.grid = {}
        for c, line in enumerate(self.lines):
            for i in range(len(line) - 1):
                (la1, lo1), (la2, lo2) = line[i], line[i + 1]
                for gy in range(int(math.floor(min(la1, la2) / CELL)), int(math.floor(max(la1, la2) / CELL)) + 1):
                    for gx in range(int(math.floor(min(lo1, lo2) / CELL)), int(math.floor(max(lo1, lo2) / CELL)) + 1):
                        self.grid.setdefault((gy, gx), []).append((c, i))

    def project(self, p, near=NEAR_M):
        """Najbliższy punkt granicy: (odległość m, linia, odcinek, t, [lat, lon]) albo None, gdy dalej niż `near`."""
        gy, gx = int(math.floor(p[0] / CELL)), int(math.floor(p[1] / CELL))
        mx = _mx(p[0])
        best = None
        seen = set()
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for key in self.grid.get((gy + dy, gx + dx), ()):
                    if key in seen: continue
                    seen.add(key)
                    c, i = key
                    a, b = self.lines[c][i], self.lines[c][i + 1]
                    ax, ay = (a[1] - p[1]) * mx, (a[0] - p[0]) * M_LAT
                    bx, by = (b[1] - p[1]) * mx, (b[0] - p[0]) * M_LAT
                    ex, ey = bx - ax, by - ay
                    n2 = ex * ex + ey * ey
                    t = 0.0 if n2 == 0 else max(0.0, min(1.0, -(ax * ex + ay * ey) / n2))
                    d = math.hypot(ax + t * ex, ay + t * ey)
                    if d <= near and (best is None or d < best[0]):
                        best = (d, c, i, t, [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])])
        return best

    def between(self, a, b):
        """Punkty granicy między dwoma rzutami na tej samej linii (bez końców) i długość tej drogi w metrach."""
        line = self.lines[a[1]]
        pa, pb = (a[2], a[3]), (b[2], b[3])
        mid = [list(q) for q in line[pa[0] + 1:pb[0] + 1]] if pa <= pb else [list(q) for q in line[pb[0] + 1:pa[0] + 1]][::-1]
        path = [a[4]] + mid + [b[4]]
        return mid, sum(dist_m(path[k], path[k + 1]) for k in range(len(path) - 1))


def densify(ring, step=STEP_M):
    out = []
    for k in range(len(ring) - 1):
        a, b = ring[k], ring[k + 1]
        n = max(1, int(math.ceil(dist_m(a, b) / step)))
        for j in range(n):
            out.append([a[0] + (b[0] - a[0]) * j / n, a[1] + (b[1] - a[1]) * j / n])
    return out  # bez powtórzonego punktu zamykającego


def area(ring):
    """Pole pierścienia (m², znak pomijamy) – do sprawdzenia, czy dociągnięcie go nie zepsuło."""
    if len(ring) < 4: return 0.0
    mx = _mx(ring[0][0])
    s = 0.0
    for k in range(len(ring) - 1):
        s += (ring[k][1] * mx) * (ring[k + 1][0] * M_LAT) - (ring[k + 1][1] * mx) * (ring[k][0] * M_LAT)
    return abs(s) / 2


def snap_ring(ring, border):
    """Pierścień [[lat, lon], …] (zamknięty) → (pierścień po dociągnięciu, liczba przesuniętych punktów)."""
    pts = densify(ring)
    proj = [border.project(p) for p in pts]
    moved = sum(1 for q in proj if q)
    if not moved:
        return ring, 0
    n = len(pts)
    out = []
    for i in range(n):
        a, b = proj[i], proj[(i + 1) % n]
        out.append(a[4] if a else pts[i])
        if a and b and a[1] == b[1]:
            mid, length = border.between(a, b)
            # Droga granicą dużo dłuższa niż skok między rzutami = rzuty po dwóch stronach zakola albo na innych
            # ramionach linii – wtedy łączymy prosto, jak w danych źródłowych.
            if mid and length <= 3 * dist_m(a[4], b[4]) + 2 * STEP_M:
                out.extend(mid)
    clean = []
    for p in out:
        q = [round(p[0], 5), round(p[1], 5)]
        if not clean or clean[-1] != q: clean.append(q)
    if clean[0] != clean[-1]: clean.append(clean[0])
    a0, a1 = area(ring), area(clean)
    if len(clean) < 4 or a0 == 0 or abs(a1 - a0) / a0 > MAX_AREA_CHANGE:
        return ring, -1
    return clean, moved


def simplify_ring(pts, tol):
    return [pts[i] for i in simplify([(p[1], p[0]) for p in pts], tol)]


def snap_regions(raw, border, tol=TOL_DEG):
    """id → {"rings", "bbox"} z pierścieni źródłowych `raw` (id → lista pierścieni). Zwraca też liczby do logu."""
    out, moved, rejected = {}, 0, []
    for rid, rings in raw.items():
        res = []
        for ring in rings:
            snapped, m = snap_ring(ring, border)
            if m < 0: rejected.append(rid)
            else: moved += m
            s = simplify_ring(snapped, tol)
            if len(s) >= 4: res.append(s)
        if res:
            lats = [p[0] for r in res for p in r]; lons = [p[1] for r in res for p in r]
            out[rid] = {"rings": res, "bbox": [min(lats), min(lons), max(lats), max(lons)]}
    return out, moved, sorted(set(rejected))


def raw_hash(raw):
    return hashlib.sha1(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


def fetch_border(raw, endpoints, ua):
    """Linie granic państw w prostokątach regionów (Overpass). Rzuca wyjątek, gdy żaden serwer nie odpowiedział."""
    boxes = []
    for rings in raw.values():
        lats = [p[0] for r in rings for p in r]; lons = [p[1] for r in rings for p in r]
        boxes.append((min(lats) - 0.02, min(lons) - 0.02, max(lats) + 0.02, max(lons) + 0.02))
    q = "[out:json][timeout:120];(" + "".join(
        f'way["boundary"="administrative"]["admin_level"="2"]({s:.4f},{w:.4f},{n:.4f},{e:.4f});' for s, w, n, e in boxes) + ");out geom;"
    last = None
    for ep in endpoints:
        try:
            data = json.loads(http_get(ep, timeout=180, ua=ua, data=urllib.parse.urlencode({"data": q}).encode()))
            lines = [[[g["lat"], g["lon"]] for g in el["geometry"]] for el in data.get("elements", [])
                     if el.get("type") == "way" and len(el.get("geometry", [])) >= 2]
            if lines: return lines
            last = RuntimeError("Overpass: brak granic w odpowiedzi")
        except Exception as ex:  # noqa: BLE001
            last = ex
            log("granica państwa:", ep, ex)
    raise last or RuntimeError("brak serwerów Overpass")


def apply(reg, raw, previous, prev_meta, endpoints, ua, status=None, fetch=fetch_border):
    """Regiony do zapisania i opis dociągnięcia (pole "border" pliku).

    reg – regiony z EAWS po zwykłym uproszczeniu (zapas); raw – ich pierścienie źródłowe (tylko kraje pobrane teraz);
    previous / prev_meta – regiony i pole "border" z poprzedniego pliku.
    """
    prev_meta = prev_meta or {}
    if not raw:
        return reg, prev_meta
    h = raw_hash(raw)
    if prev_meta.get("eaws") == h and all(r in (previous or {}) for r in reg):
        return {r: previous[r] for r in reg}, prev_meta
    try:
        border = Border(fetch(raw, endpoints, ua))
    except Exception as ex:  # noqa: BLE001
        if status is not None: status["border"] = f"error: {ex!r}"[:200]
        if prev_meta.get("eaws") and all(r in (previous or {}) for r in reg):
            log("::warning::granica państwa niedostępna – zostają poprzednie (dociągnięte) regiony")
            return {r: previous[r] for r in reg}, prev_meta
        log("::warning::granica państwa niedostępna – regiony bez dociągnięcia")
        return reg, {}
    snapped, moved, rejected = snap_regions(raw, border)
    out = dict(reg)
    out.update(snapped)
    if status is not None: status["border"] = "ok"
    log(f"granica państwa: przesunięto {moved} punktów, odrzucone pierścienie: {rejected or 'brak'}")
    return out, {"eaws": h, "source": SOURCE, "date": dt.date.today().isoformat(), "moved": moved, "rejected": rejected}
