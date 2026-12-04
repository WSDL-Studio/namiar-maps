"""Szlaki turystyczne do map offline.

Z relacji route=hiking bierze kolor szlaku (osmc:symbol, np. „red:white:red_bar”, albo colour) i dla każdej
drogi, po której biegnie szlak, dopisuje osobną linię z tagami trail_red / trail_blue / … = yes. Linia ma te same
punkty co droga i id przesunięte o OFFSET (rosnąco, więc plik da się scalić `osmium merge`). Mapsforge nie zna
relacji – bez tego mapa offline nie wie, którędy idzie szlak.

Użycie: python3 trails.py hiking.osm.pbf trails.osm.pbf
(hiking.osm.pbf = osmium tags-filter dane.osm.pbf r/route=hiking – relacje z drogami)
"""
import math
import re
import sys

import osmium

from common import simplify as dp

# Uproszczenie linii szlaku (Douglas–Peucker) – ok. 4 m. Szlaki w skałach mają w OSM dziesiątki drobnych zygzaków;
# linia przesunięta w bok (kilka szlaków obok siebie) robiła na nich kolce zlewające się w czarne plamy.
TOLERANCE_M = 4.0


def simplify(pts, tol=TOLERANCE_M):
    """pts: [(id, lat, lon)] – zwraca id punktów zostających w linii (pierwszy i ostatni zawsze); common.simplify w metrach."""
    if len(pts) < 3:
        return [p[0] for p in pts]
    lat0 = math.radians(pts[0][1])
    xy = [(p[2] * 111_320 * math.cos(lat0), p[1] * 110_540) for p in pts]
    return [pts[i][0] for i in dp(xy, tol)]

COLORS = ('red', 'blue', 'green', 'yellow', 'black')

# Pas szlaku w półpasach od osi drogi: m4…m1 w lewo, 0 – na osi, p1…p4 w prawo. Szlak idący drogą sam leży
# dokładnie na niej (wcześniej każdy kolor miał stały pas, jakby obok zawsze szło pięć szlaków – żółty biegł
# kilka metrów obok ścieżki i obok wyznaczonej trasy, a na zygzakach przesunięta linia robiła pętle).
LANES = ('m4', 'm3', 'm2', 'm1', '0', 'p1', 'p2', 'p3', 'p4')


def open_lines(nodes, limit=1900):
    """Linia szlaku w kawałkach do `limit` odcinków, z których żaden nie jest zamknięty.

    Szlak-pętla (po połączeniu odcinków wraca do punktu wyjścia, np. szlak wokół Brzeska) jako zamknięta droga byłby
    dla zapisu mapy obszarem: przycina go do kafli, a boki kafli styl rysuje jak szlak – czerwona kratka na mapie
    (zrzuty właściciela 4.12; ten sam błąd co wcześniej przy poziomicach i granicach parków). Pętlę dzielimy na pół.
    """
    out = []
    for i in range(0, len(nodes) - 1, limit):
        chunk = nodes[i:i + limit + 1]
        if len(chunk) < 2:
            continue
        if chunk[0] == chunk[-1] and len(chunk) > 3:
            mid = len(chunk) // 2
            out += [chunk[:mid + 1], chunk[mid:]]
        else:
            out.append(chunk)
    return out


def trail_tags(cols):
    """{trail_kolor: pas} – kolory w stałej kolejności, rozłożone symetrycznie wokół osi drogi."""
    ordered = [c for c in COLORS if c in cols]
    n = len(ordered)
    return {f'trail_{c}': LANES[4 + 2 * i - (n - 1)] for i, c in enumerate(ordered)}
OFFSET = 10 ** 12


# Ścieżki dydaktyczne, edukacyjne, przyrodnicze i spacerowe – w OSM też bywają „czerwone”, ale to nie szlaki PTTK
# (Mapa Turystyczna i papierowe mapy ich nie rysują). Bez nich na mapie nie ma fałszywych „szlaków czerwonych”.
THEMATIC = ('ścieżka', 'sciezka', 'dydakty', 'edukacyj', 'przyrodnicz', 'spacerow', 'historyczn', 'náučn', 'naučn',
            'chodník', 'educational', 'lehrpfad')


UMBRELLA_MIN_WAYS = 20
UMBRELLA_SHARE = 0.7
UMBRELLA_MIN_OTHERS = 3
KCT = re.compile(r'^\[(Č|M|Z|Ž|C|K|BK|R)\]')
SUPER = re.compile(r'(?i)european long distance|fernwanderweg|eisenach|budape|\bE ?\d{1,2}\b')


def color(tags):
    """Kolor szlaku znakowanego (PTTK / KČT / KST): znak „pasek” w osmc:symbol (np. red:white:red_bar).
    Inne znaki (kropka, ukośnik, róg…) to szlaki tematyczne i ścieżki – pomijamy."""
    name = tags.get('name', '').lower()
    if any(w in name for w in THEMATIC) or tags.get('educational') == 'yes':
        return None
    sym = tags.get('osmc:symbol', '')
    if sym:
        parts = sym.split(':')
        c = parts[0].strip().lower()
        fg = parts[2].strip().lower() if len(parts) > 2 else ''
        if fg and not (fg.endswith('_bar') or fg.endswith('_stripe')):
            return None
        if c in COLORS:
            return c
    c = tags.get('colour', '').strip().lower()
    return c if c in COLORS else None


def main(src, out):
    # Relacje szlaków bywają zagnieżdżone: długi szlak (np. Główny Szlak Beskidzki) dzieli się na etapy, a kolor
    # (osmc:symbol) ma tylko relacja nadrzędna. Etap bez koloru dziedziczy go od rodzica – inaczej odpadał z mapy
    # i szlak był urywany.
    rels = {}
    names = {}
    kct = set()
    super_routes = set()  # trasy międzynarodowe (E3, E8, Eisenach–Budapeszt…) – nigdy nie „zasłaniają” zwykłego szlaku
    thematic = set()  # ścieżki tematyczne – nie dziedziczą koloru od szlaku nadrzędnego
    for rel in osmium.FileProcessor(src, osmium.osm.RELATION):
        if rel.tags.get('route') not in ('hiking', 'foot'):
            continue
        rels[rel.id] = (color(rel.tags), [m.ref for m in rel.members if m.type == 'w'],
                        [m.ref for m in rel.members if m.type == 'r'])
        names[rel.id] = rel.tags.get('name', '')
        # Czeskie szlaki KČT mają w nazwie znak koloru: „[Č] Strakonice - Mařský vrch” – to zawsze szlak ze znakami.
        if KCT.match(rel.tags.get('name', '')):
            kct.add(rel.id)
        if rel.tags.get('network') == 'iwn' or SUPER.search(rel.tags.get('name', '')):
            super_routes.add(rel.id)
        if any(w in rel.tags.get('name', '').lower() for w in THEMATIC):
            thematic.add(rel.id)
    resolved = {rid: c for rid, (c, _, _) in rels.items() if c}
    for _ in range(4):  # do czterech poziomów zagnieżdżenia
        changed = False
        for rid, (c, _, children) in rels.items():
            pc = resolved.get(rid)
            if not pc:
                continue
            for ch in children:
                if ch in rels and ch not in resolved and ch not in thematic:
                    resolved[ch] = pc
                    changed = True
        if not changed:
            break
    # Trasy „parasolowe” (np. Główny Szlak Beskidu Wyspowego „Beskidzkie Wyspy”, 320 km) nie mają własnych znaków –
    # prowadzą istniejącymi szlakami niebieskimi, żółtymi, zielonymi. W OSM mają jednak kolor (czerwony) i malowały
    # cudze szlaki na czerwono. Poznajemy je po tym, że prawie cały przebieg biegnie po szlakach innego koloru.
    # Usuwamy po jednej: zawsze tę, która biegnie po największej liczbie innych szlaków (trasa parasolowa prowadzi
    # po kilkunastu), i liczymy od nowa – zwykły szlak przestaje wtedy wyglądać na „schowany” pod parasolową.
    # Trasy międzynarodowe (E3, E8, Eisenach–Budapeszt) w PL/CZ/SK nie mają własnych znaków – idą szlakami krajowymi.
    umbrella = {rid for rid in super_routes if rid in resolved}
    while True:
        on_ways = {}
        for rid, (_, members, _) in rels.items():
            c = resolved.get(rid)
            if c and rid not in umbrella:
                for ref in members:
                    on_ways.setdefault(ref, []).append((rid, c))
        best = None
        for rid, (_, members, _) in rels.items():
            c = resolved.get(rid)
            if not c or rid in umbrella or rid in kct or len(members) < UMBRELLA_MIN_WAYS:
                continue
            others = set()
            shared = 0
            # Liczą się tylko krótsze szlaki innego koloru (trasa parasolowa biegnie po wielu krótszych; zwykły szlak,
            # po którym idzie dłuższa trasa międzynarodowa, nie jest przez nią „zasłonięty”) i nie trasy międzynarodowe.
            size = len(members)
            for ref in members:
                o = {r for r, oc in on_ways.get(ref, []) if oc != c and r not in super_routes and len(rels[r][1]) < size}
                if o:
                    shared += 1
                    others |= o
            if shared >= UMBRELLA_SHARE * len(members) and len(others) >= UMBRELLA_MIN_OTHERS:
                if best is None or len(others) > best[1]:
                    best = (rid, len(others))
        if best is None:
            break
        umbrella.add(best[0])
    # Etapy trasy parasolowej (kolor odziedziczony po niej) też odpadają.
    for rid in list(umbrella):
        for ch in rels[rid][2]:
            if ch in resolved and not rels.get(ch, (None,))[0]:
                umbrella.add(ch)
    for rid in umbrella:
        resolved.pop(rid, None)
    if umbrella:
        # Lista w logu budowy – do przejrzenia, czy reguła nie zabrała prawdziwego szlaku.
        print('trasy bez własnych znaków (pominięte):', len(umbrella))
        for rid in sorted(umbrella, key=lambda r: -len(rels[r][1])):
            print(f'  r{rid} {len(rels[rid][1])} dróg  {names.get(rid, "")}')
    ways = {}
    for rid, (_, members, _) in rels.items():
        c = resolved.get(rid)
        if not c:
            continue
        for ref in members:
            ways.setdefault(ref, set()).add(c)
    # Odcinki szlaku: każda droga osobno (w mieście ulica bywa pocięta na dziesiątki krótkich kawałków).
    parts = []
    for way in osmium.FileProcessor(src).with_locations().with_filter(osmium.filter.EntityFilter(osmium.osm.WAY)):
        cols = ways.get(way.id)
        if not cols or len(way.nodes) < 2:
            continue
        # Trasy narciarskie wpisane do relacji szlaku (bez drogi/ścieżki) nie są szlakiem pieszym.
        if 'piste:type' in way.tags and 'highway' not in way.tags:
            continue
        if not all(nd.location.valid() for nd in way.nodes):
            continue
        # Uproszczenie każdej drogi osobno (krótkie listy – szybko); końce zostają, więc łączenie dalej działa.
        pts = [(nd.ref, nd.location.lat, nd.location.lon) for nd in way.nodes]
        keep = set(simplify(pts))
        parts.append((way.id, tuple(sorted(cols)), [p for p in pts if p[0] in keep], max(way.version, 1), way.timestamp))
    # Łączenie kolejnych odcinków o tych samych kolorach w długie linie – kreskowanie szlaku idzie wtedy równo,
    # a nie zaczyna się od nowa na każdym kawałku ulicy (szlaki w miastach wyglądały na poszarpane).
    merged = []
    by_cols = {}
    for p in parts:
        by_cols.setdefault(p[1], []).append(p)
    for cols, group in by_cols.items():
        ends = {}
        for idx, p in enumerate(group):
            ends.setdefault(p[2][0][0], []).append(idx)
            ends.setdefault(p[2][-1][0], []).append(idx)
        used = [False] * len(group)
        for idx, p in enumerate(group):
            if used[idx]:
                continue
            used[idx] = True
            line = list(p[2])
            for forward in (True, False):
                while True:
                    tip = line[-1][0] if forward else line[0][0]
                    nxt = next((k for k in ends.get(tip, []) if not used[k]), None)
                    if nxt is None:
                        break
                    used[nxt] = True
                    seg = group[nxt][2]
                    if forward:  # dokładamy na końcu: odcinek ma zaczynać się w tip
                        if seg[0][0] != tip:
                            seg = seg[::-1]
                        line = line + seg[1:]
                    else:  # dokładamy na początku: odcinek ma kończyć się w tip
                        if seg[-1][0] != tip:
                            seg = seg[::-1]
                        line = seg[:-1] + line
            merged.append((p[0], cols, line, p[3], p[4]))
    n = 0
    with osmium.SimpleWriter(out, overwrite=True) as w:
        for wid, cols, line, ver, ts in sorted(merged, key=lambda m: m[0]):
            nodes = [p[0] for p in line]  # już uproszczone (dla całego połączonego szlaku byłoby za wolno)
            for k, chunk in enumerate(open_lines(nodes)):
                w.add_way(osmium.osm.mutable.Way(
                    id=OFFSET + wid * 4 + k % 4, version=ver, timestamp=ts, nodes=chunk,
                    # layer=5 (najwyższa warstwa Mapsforge): szlak zawsze nad drogami, także nad mostami i wiaduktami
                    # (droga z layer=1 przykrywała czerwony szlak – wyglądało, jakby znikał i wracał).
                    tags={**trail_tags(cols), 'layer': '5'},
                ))
                n += 1
    print(f'szlaki: {len(ways)} dróg w relacjach, {len(parts)} odcinków połączonych w {n} linii')


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
