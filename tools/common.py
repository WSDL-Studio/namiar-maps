"""Wspólne drobiazgi narzędzi mudnav-maps: pobieranie HTTP, upraszczanie linii, stałe formatów.

Import: `from common import http_get, log` – narzędzia uruchamiamy jako `python3 tools/x.py` (z katalogu repozytorium,
tak robią akcje), a Python kładzie katalog skryptu na początku sys.path, więc katalog tools/ jest widoczny bez sztuczek
z sys.path. Testy w tools/tests dodają tools/ do sys.path same.

Stałe formatów (LEVELS, SAC, bity flag odcinka) mają swoje lustro po stronie aplikacji – patrz FORMATS.md.
"""
import math
import sys
import time
import urllib.request

UA = "MudNav-maps/1.0 (+https://github.com/blue-samirai-141/mudnav-maps)"


def log(*a):
    """Komunikat do logu akcji (stderr, od razu wypisany)."""
    print(*a, file=sys.stderr, flush=True)


def http_get(url, timeout=60, retries=1, ua=UA, data=None, delay=5):
    """Pobiera adres (GET; POST, gdy podano `data`) i zwraca bajty.

    `retries` – łączna liczba prób; między nieudanymi próbami pauza `delay` s. Po ostatniej nieudanej próbie rzuca
    wyjątek z tej próby. Każde narzędzie podaje własny `ua` (nagłówek User-Agent), gdy chce się przedstawiać inaczej.
    """
    last = None
    for attempt in range(max(1, int(retries))):
        try:
            req = urllib.request.Request(url, data=data, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as ex:  # noqa: BLE001 – wołający decyduje, co z błędem zrobić
            last = ex
            if attempt + 1 < retries and delay:
                time.sleep(delay)
    raise last


def simplify(points, tol):
    """Douglas–Peucker bez rekurencji (pierścienie regionów mają tysiące punktów – rekurencja padała na limicie).

    `points` – lista (x, y) w dowolnych jednostkach, `tol` – tolerancja w tych samych jednostkach.
    Zwraca rosnącą listę indeksów punktów, które zostają; pierwszy i ostatni zawsze. Gdy końce odcinka się pokrywają
    (zamknięty pierścień), odległość liczona jest do punktu końcowego – inaczej cały pierścień zapadałby się do dwóch
    punktów.
    """
    n = len(points)
    if n < 3:
        return list(range(n))
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = points[a], points[b]
        dx, dy = bx - ax, by - ay
        norm = math.hypot(dx, dy)
        best, idx = 0.0, -1
        for i in range(a + 1, b):
            px, py = points[i]
            d = math.hypot(px - ax, py - ay) if norm == 0 else abs(dy * (px - ax) - dx * (py - ay)) / norm
            if d > best:
                best, idx = d, i
        if best > tol and idx > 0:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [i for i, k in enumerate(keep) if k]


# ------------------------------------------------------------------ stałe formatów (lustro w aplikacji)

# Stopnie EAWS w CAAML → liczba 1–5 (conditions.json „level”, safety.json „level”).
LEVELS = {"low": 1, "moderate": 2, "considerable": 3, "high": 4, "very_high": 5}

# sac_scale z OSM → T1–T6 (bity 4–6 flag odcinka; core/walk/WalkGraph.kt: sac()).
SAC = {'hiking': 1, 'mountain_hiking': 2, 'demanding_mountain_hiking': 3, 'alpine_hiking': 4,
       'demanding_alpine_hiking': 5, 'difficult_alpine_hiking': 6}

# Flagi odcinka grafu (walkgraph.py, walktiles.py ↔ WalkGraph.kt: ONEWAY_FWD, ONEWAY_BWD, PRIVATE).
ONEWAY_FWD = 1 << 13   # tylko w kierunku a → b
ONEWAY_BWD = 1 << 14   # tylko w kierunku b → a
ONEWAY = ONEWAY_FWD | ONEWAY_BWD
PRIVATE = 1 << 15      # droga prywatna – tylko na początku lub końcu trasy
