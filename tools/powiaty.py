"""Granice powiatów (Polska) do dopasowania ostrzeżeń meteorologicznych IMGW-PIB do trasy – plik `powiaty.json`.

Ostrzeżenia IMGW (`/api/data/warningsmeteo`) podają obszar jako listę kodów TERYT powiatów (4 cyfry, np. „1217” – powiat
tatrzański). Aplikacja sprawdza, czy trasa przecina któryś z tych powiatów, więc potrzebuje ich granic. Bierzemy je
z OpenStreetMap (ODbL): relacje boundary=administrative, admin_level=6 z tagiem `teryt:terc` (4 cyfry).

Sam plik nie zawiera danych IMGW – tylko granice z OSM. Format jak `avalanche-regions.json` (czytnik `RegionShapes`
w aplikacji):
    {"version": 1, "generated": "…", "source": "OpenStreetMap (ODbL)",
     "regions": {"1217": {"name": "powiat tatrzański", "rings": [[[lat, lon], …], …], "bbox": [S, W, N, E]}, …}}
`rings` – pierścienie zewnętrzne i otwory (parzystość, jak w regionach lawinowych), uproszczone Douglasem–Peuckerem.

Użycie: python3 powiaty.py granice.osm.pbf powiaty.json [--previous poprzedni.json] [--tol 0.002]
(granice.osm.pbf = osmium tags-filter poland-latest.osm.pbf r/boundary=administrative)
"""
import argparse
import datetime
import json
import re
import sys

from common import log, simplify

TERC = re.compile(r"^\d{4}$")
# Polska ma 380 powiatów (314 ziemskich + 66 miast na prawach powiatu). Mniej niż tyle w wyniku = niepełne dane OSM
# albo błąd wyciągu – wtedy brakujące bierzemy z poprzedniego pliku, a gdy i tak brakuje wielu, publikacja odpada.
EXPECTED = 380
MIN_OK = 370


def ring_points(ring):
    return [(round(n.lat, 5), round(n.lon, 5)) for n in ring]


def simplify_ring(pts, tol):
    """[(lat, lon)] → uproszczony pierścień [[lat, lon]] (common.simplify liczy na (x=lon, y=lat))."""
    keep = simplify([(p[1], p[0]) for p in pts], tol)
    return [[round(pts[i][0], 4), round(pts[i][1], 4)] for i in keep]


def collect(path, tol):
    import osmium  # noqa: PLC0415 – testy logiki bez pyosmium

    out = {}

    class H(osmium.SimpleHandler):
        def area(self, a):
            if a.from_way():
                return
            t = a.tags
            if t.get("boundary") != "administrative" or t.get("admin_level") != "6":
                return
            terc = t.get("teryt:terc", "")
            if not TERC.match(terc):
                return
            rings = []
            try:
                for outer in a.outer_rings():
                    rings.append(ring_points(outer))
                    for inner in a.inner_rings(outer):
                        rings.append(ring_points(inner))
            except Exception as ex:  # noqa: BLE001 – uszkodzona geometria jednego powiatu nie zatrzymuje reszty
                log(f"{terc}: geometria nieczytelna ({ex})")
                return
            entry = shape(t.get("name", ""), rings, tol)
            if entry:
                prev = out.get(terc)
                # Dwa obiekty z tym samym kodem (np. relacja i jej stara kopia) – zostaje większy.
                if prev is None or len(entry["rings"]) > len(prev["rings"]):
                    out[terc] = entry

    H().apply_file(path, locations=True, idx="flex_mem")
    return out


def shape(name, rings, tol):
    rs = [simplify_ring(r, tol) for r in rings if len(r) >= 4]
    rs = [r for r in rs if len(r) >= 4]
    if not rs:
        return None
    lats = [p[0] for r in rs for p in r]
    lons = [p[1] for r in rs for p in r]
    return {"name": name, "rings": rs, "bbox": [min(lats), min(lons), max(lats), max(lons)]}


def merge_previous(found, previous):
    """Powiaty, których teraz nie ma (relacja chwilowo zepsuta w OSM), bierzemy z poprzedniego pliku."""
    out = dict(found)
    missing = [k for k in previous if k not in out]
    for k in missing:
        out[k] = previous[k]
    if missing:
        log(f"z poprzedniego pliku: {len(missing)} ({', '.join(sorted(missing)[:20])})")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("pbf")
    ap.add_argument("out")
    ap.add_argument("--previous")
    ap.add_argument("--tol", type=float, default=0.002, help="tolerancja uproszczenia w stopniach (0,002 ≈ 150–220 m)")
    a = ap.parse_args(argv)
    found = collect(a.pbf, a.tol)
    log(f"powiatów z OSM: {len(found)}")
    previous = {}
    if a.previous:
        try:
            with open(a.previous, encoding="utf-8") as f:
                previous = json.load(f).get("regions", {})
        except (OSError, ValueError) as ex:
            log(f"poprzedni plik nieczytelny ({ex}) – bez zapasu")
    regions = merge_previous(found, previous)
    if len(regions) < MIN_OK:
        sys.exit(f"tylko {len(regions)} powiatów (oczekiwane {EXPECTED}) – nie publikujemy")
    doc = {
        "version": 1,
        "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "source": "OpenStreetMap (ODbL)",
        "regions": dict(sorted(regions.items())),
    }
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
    pts = sum(len(r) for v in regions.values() for r in v["rings"])
    log(f"zapisano {len(regions)} powiatów, {pts} punktów")


if __name__ == "__main__":
    main()
