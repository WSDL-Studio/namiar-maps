#!/usr/bin/env python3
"""Pliki warunków dla aplikacji MudNav: komunikaty lawinowe w postaci, którą aplikacja maluje na mapie.

- conditions.json (kilka KB, co godzinę w sezonie): komunikaty – stopnie w strefach wysokości, problemy z wystawami,
  ważność, wydawca i regiony EAWS, których dotyczą. Aplikacja pobiera go przy każdym uruchomieniu.
- avalanche-regions.json (raz na jakiś czas): granice regionów EAWS (licencja CC0, regions.avalanches.org),
  uproszczone do ~50 m – aplikacja koloruje stoki tylko w regionie wydawcy (TOPR nie opisuje słowackiej strony).

Źródła (rozeznanie 27.11.2026, docs/KOMUNIKATY_LAWINOWE.md w namiar):
  TOPR  – lawiny.topr.pl/wp-content/uploads/caaml/caaml_pl_DATA.json (zapas: archiwum EAWS, PL-12)
  HZS   – static.laviny.sk/bulletins/latest/SK_sk_CAAMLv6_2022.json (każdy biuletyn dla swoich mikroregionów SK-xx)
  GOPR  – lawiny.gopr.pl/api/bulletins (Karkonosze PL-01, Babia Góra PL-02, Bieszczady PL-03; Pilsko, Pieniny,
          Śnieżnik – komunikaty opisowe bez stopnia: tylko informacja i link, bez kopiowania treści)
  HS ČR – czechia(): archiwum EAWS static.avalanche.report/eaws_bulletins/DATA/DATA-CZ.json (Krkonoše CZ-04, Jeseníky
          CZ-06; sprawdzone 3.12.2026). Gotowe, ale NIE włączone w conditions.yml: warunki HS – użytek niekomercyjny;
          flaga --czechia dopiero po zgodzie HS (mail: namiar docs/MAILE_SLUZBY_LAWINOWE.md §5).
Pokazujemy tylko fakty (stopień, wysokości, wystawy, typ problemu, ważność) i zawsze źródło z linkiem – bez opisów.

Użycie: python3 tools/conditions.py [--topr] [--slovakia] [--gopr] [--czechia] [--regions avalanche-regions.json]
                                    [--keep-regions POPRZEDNI-avalanche-regions.json]
                                    [--manual JSON [--region PL-12]] [--keep URL] conditions.json
Kod wyjścia 1, gdy żadne z włączonych źródeł nie odpowiedziało (plik i tak powstaje – z komunikatem ręcznym i tym, co
zostało z poprzedniego pliku); pole "sources" w conditions.json mówi, które źródło zawiodło.
Format --manual (przykład): {"validUntil":"2026-11-27T20:00:00+01:00","levels":[{"level":2,"minM":1600},{"level":1,"maxM":1600}],
  "problems":[{"type":"wind_slab","minM":"treeline","aspects":"all"}]}
"""
import argparse, datetime as dt, json, sys

import border_snap
from common import LEVELS, http_get, log, simplify  # noqa: F401 – LEVELS używa bulletin()

UA = "MudNav-maps/1.0 (warunki dla aplikacji MudNav)"
ASPECTS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
TREELINE = {"PL-12": 1500, "PL-01": 1250, "PL-02": 1150, "PL-03": 1150, "CZ-04": 1250, "CZ-06": 1250}  # domyślnie 1500 (Tatry, Fatra)
PROBLEMS = {  # typy EAWS → nazwy jak w komunikatach TOPR
    "new_snow": "Świeży śnieg", "wind_slab": "Deski śnieżne utworzone przez wiatr",
    "persistent_weak_layers": "Słabe warstwy w starej pokrywie", "wet_snow": "Mokry śnieg", "gliding_snow": "Śnieg ślizgający się",
    "cornices": "Nawisy",
}
GEOJSON = "https://regions.avalanches.org/micro-regions/latest/{}_micro-regions.geojson.json"
TOPR_BASE = "https://lawiny.topr.pl/wp-content/uploads/caaml/"
EAWS_ARCHIVE = "https://static.avalanche.report/eaws_bulletins/{d}/{d}-{r}.json"
SK_LATEST = "https://static.laviny.sk/bulletins/latest/SK_sk_CAAMLv6_2022.json"
GOPR_API = "https://lawiny.gopr.pl/api/bulletins"
# GOPR: kod rejonu → region EAWS (z granicami) albo przybliżony prostokąt S, W, N, E (rejony bez poligonu EAWS).
GOPR_REGIONS = {
    "RKRK": ("PL-01", "Karkonosze", None), "RBBG": ("PL-02", "Babia Góra", None), "RBSZ": ("PL-03", "Bieszczady", None),
    "RPLS": (None, "Pilsko", [49.51, 19.27, 49.56, 19.36]),
    "RPPN": (None, "Pieniny", [49.38, 20.33, 49.44, 20.48]),
    "RSSN": (None, "Śnieżnik Kłodzki", [50.17, 16.80, 50.23, 16.90]),
}
NAMES = {"PL-12": "Tatry Wysokie i Tatry Zachodnie", "CZ-04": "Krkonoše", "CZ-06": "Jeseníky"}
# HS ČR: strona prognozy dla regionu (do przycisku „komunikat”). Warunki HS: użytek niekomercyjny – czechia() nie jest
# wołane w conditions.yml, dopóki HS nie zgodzi się na użycie (STAN namiar, decyzje p. 13).
HSCR_PAGES = {"CZ-04": "https://www.horskasluzba.cz/cz/pocasi-na-horach/lavinova-predpoved/krkonose",
              "CZ-06": "https://www.horskasluzba.cz/cz/pocasi-na-horach/lavinova-predpoved/jeseniky"}

def http(url):
    return http_get(url, timeout=60, ua=UA)

# ------------------------------------------------------------------ granice regionów (EAWS, CC0)

def simplify_ring(pts, tol):
    """Douglas–Peucker na [lat, lon] (tolerancja w stopniach) – common.simplify na (lon, lat)."""
    return [pts[i] for i in simplify([(p[1], p[0]) for p in pts], tol)]

def region_ids_of(country, ids):
    """Które id regionów należą do pliku kraju: także podregiony, np. PL-12-01 i PL-12-02."""
    return [i for i in ids if i == country or i.startswith(country + "-")]

def regions(countries=("PL-12", "PL", "SK", "CZ"), tol=0.0005, previous=None, status=None, raw_out=None):
    """id → {"rings": [[[lat, lon], …], …], "bbox": [S, W, N, E]} z GeoJSON EAWS (tylko pierścienie zewnętrzne i otwory).

    previous – regiony z poprzedniego avalanche-regions.json: kraj, którego nie udało się pobrać, bierze stamtąd swoje
    regiony, a gdy mimo to wyszło mniej regionów niż było, zostaje cały poprzedni zestaw. Bez tego awaria źródła dawała
    pusty plik, a aplikacja odrzucała komunikaty (brak ramki regionu) przez 7 dni (audyt A1).
    status – słownik do wpisania „regions:KRAJ” → „ok” / „error: …”.
    raw_out – słownik, do którego trafiają pierścienie bez upraszczania (id → lista pierścieni) – wejście dla
    border_snap (dociąganie do granicy państwa).
    """
    previous = previous or {}
    out = {}
    for c in countries:
        try:
            fc = json.loads(http(GEOJSON.format(c)))
        except Exception as ex:  # noqa: BLE001
            log("regiony", c, ex)
            if status is not None: status[f"regions:{c}"] = f"error: {ex!r}"[:200]
            kept = region_ids_of(c, previous)
            for rid in kept: out.setdefault(rid, previous[rid])
            if kept: log("regiony", c, "– z poprzedniego pliku:", len(kept))
            continue
        if status is not None: status[f"regions:{c}"] = "ok"
        for f in fc.get("features", []):
            rid = f.get("properties", {}).get("id")
            g = f.get("geometry") or {}
            polys = g.get("coordinates", []) if g.get("type") == "MultiPolygon" else [g.get("coordinates", [])]
            rings = []; raw = []
            for poly in polys:
                for ring in poly:
                    pts = [[round(lat, 5), round(lon, 5)] for lon, lat in ring]
                    s = simplify_ring(pts, tol)
                    if len(s) >= 4: rings.append(s); raw.append(pts)
            if rid and raw and raw_out is not None: raw_out[rid] = raw
            if rid and rings:
                lats = [p[0] for r in rings for p in r]; lons = [p[1] for r in rings for p in r]
                out[rid] = {"rings": rings, "bbox": [min(lats), min(lons), max(lats), max(lons)]}
    if previous and len(out) < len(previous):
        log(f"::warning::regiony: {len(out)} zamiast {len(previous)} z poprzedniego pliku – zostaje poprzedni zestaw")
        return dict(previous)
    return out

def union_bbox(boxes):
    boxes = [b for b in boxes if b]
    if not boxes: return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]

# ------------------------------------------------------------------ komunikaty

def elev(v, treeline):
    if v is None or v == "": return None
    if isinstance(v, str) and "tree" in v.lower(): return treeline
    return int(float(v))

def norm_aspects(a):
    if a in (None, "all", "*"): return ASPECTS
    return [x for x in ASPECTS if x in a]

def iso(t):
    """Czas → ISO 8601 z przesunięciem. TOPR pisze np. „2026-11-27T20:00:00000” (bez strefy, czas polski)."""
    if not t: return None
    t = str(t).strip().replace(" ", "T")
    try:
        v = dt.datetime.fromisoformat(t.replace("Z", "+00:00"))
        if v.tzinfo is None: raise ValueError
        return v.isoformat()
    except ValueError:
        pass
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.fromisoformat(t[:19]).replace(tzinfo=ZoneInfo("Europe/Warsaw")).isoformat()
    except ValueError:
        return None

def tendency(t):
    if isinstance(t, list): t = t[0] if t else None
    if isinstance(t, dict): return t.get("tendencyType")
    return t if isinstance(t, str) else None

def bulletin(b, treeline):
    """Jeden biuletyn CAAML (v6 i odmiany TOPR/GOPR) → stopnie, problemy, czasy."""
    def bound(e, key):
        v = (e or {}).get(key)
        try:
            return elev(v, treeline)
        except (ValueError, TypeError):
            return None
    levels = []
    for r in b.get("dangerRatings", []) or []:
        lvl = LEVELS.get(str(r.get("mainValue", "")).lower())
        if lvl: levels.append({"level": lvl, "minM": bound(r.get("elevation"), "lowerBound"), "maxM": bound(r.get("elevation"), "upperBound")})
    problems = [{"type": p.get("problemType"), "name": PROBLEMS.get(p.get("problemType"), p.get("problemType")),
                 "minM": bound(p.get("elevation"), "lowerBound"), "maxM": bound(p.get("elevation"), "upperBound"),
                 "aspects": norm_aspects(p.get("aspects"))} for p in (b.get("avalancheProblems") or []) if p.get("problemType")]
    vt = b.get("validTime") or {}
    return {"publishedAt": iso(b.get("publicationTime") or b.get("publication_time")), "validFrom": iso(vt.get("startTime")),
            "validUntil": iso(vt.get("endTime")), "tendency": tendency(b.get("tendency")), "levels": levels, "problems": problems}

def bulletins_of(doc):
    if isinstance(doc, list): return doc
    if isinstance(doc, dict): return doc.get("bulletins") or [doc]
    return []

def entry(region, publisher, source, url, name, rids, reg, b, bbox=None, summary=None):
    # "country": kod kraju z identyfikatora regionu EAWS (PL-12 → PL) – aplikacja ogranicza nim cieniowanie stoków,
    # gdy brak granic mikroregionów; wcześniej pole nie było zapisywane (audyt 30.11).
    return {"region": region, "publisher": publisher, "source": source, "url": url, "name": name, "regions": rids,
            "country": (rids[0][:2] if rids else region[:2]).upper(),
            "bbox": bbox or union_bbox([reg.get(r, {}).get("bbox") for r in rids]), "treelineM": TREELINE.get(rids[0] if rids else "", 1500),
            **b, **({"summary": summary} if summary else {})}

TATRY = {"CAAML_PLTAT01": "PL-12-01", "CAAML_PLTAT02": "PL-12-02"}


def tatry_shapes(reg, ids):
    # TOPR CAAML and EAWS use different IDs. Do not expand a single area to both Tatras.
    areas = {TATRY.get(i, i) for i in ids}
    both = set(TATRY.values())
    if areas == {"PL-12"}:
        areas = both
    if not areas or not areas <= both:
        return []
    if areas <= reg.keys():
        return sorted(areas)
    return ["PL-12"] if areas == both and "PL-12" in reg else []


def topr(reg):
    """TOPR: plik z katalogu, z którego strona robi PDF (dziś albo wczoraj); zapas – archiwum EAWS (PL-12).
    Gdy żaden z adresów nie odpowiedział, rzuca wyjątek (źródło liczy się jako nieudane w „sources")."""
    from zoneinfo import ZoneInfo
    today = dt.datetime.now(ZoneInfo("Europe/Warsaw")).date()
    errors = []
    for d in (today, today - dt.timedelta(days=1)):
        for url in (f"{TOPR_BASE}caaml_pl_{d.isoformat()}.json", EAWS_ARCHIVE.format(d=d.isoformat(), r="PL-12")):
            try:
                docs = bulletins_of(json.loads(http(url)))
            except Exception as ex:  # noqa: BLE001
                log("TOPR", url, ex); errors.append(ex); continue
            if not docs: continue
            rows = []
            for doc in docs:
                b = bulletin(doc, TREELINE["PL-12"])
                ids = [r.get("regionId") or r.get("regionID") for r in doc.get("regions", [])]
                areas = tatry_shapes(reg, ids)
                if not areas or not b["levels"]:
                    log("TOPR: pomijam nieznany obszar lub brak stopnia", ids)
                    continue
                rid = "PL-12" if len(areas) == 2 else areas[0]
                name = NAMES.get(rid) or {"PL-12-01": "Tatry Wysokie", "PL-12-02": "Tatry Zachodnie"}[rid]
                rows.append(entry(rid, "TOPR", "TOPR", "https://lawiny.topr.pl/", name, areas, reg, b))
            if rows:
                log("TOPR z", url)
                return rows
    if len(errors) == 4:
        raise RuntimeError(f"żaden adres TOPR nie odpowiedział: {errors[-1]!r}")
    return []

def slovak_entries(reg, doc, source):
    """HZS: każdy biuletyn dla swoich mikroregionów (SK-01 … SK-08)."""
    out = []
    for b in bulletins_of(doc):
        rids = sorted({r.get("regionID") or r.get("regionId") for r in b.get("regions", []) if str(r.get("regionID") or r.get("regionId") or "").startswith("SK-")})
        if not rids: continue
        names = [r.get("name") for r in b.get("regions", []) if r.get("name")]
        data = bulletin(b, 1500)
        if data["levels"]:
            out.append(entry("+".join(rids), "HZS", source, "https://www.laviny.sk/", ", ".join(names) or "Słowacja", rids, reg, data))
    return out

def slovakia(reg, now=None):
    """HZS may replace today's bulletin before midnight. Recover today's coverage via EAWS."""
    from zoneinfo import ZoneInfo
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        rows = slovak_entries(reg, json.loads(http(SK_LATEST)), "HZS (laviny.sk)")
    except Exception as ex:
        log("HZS latest:", ex)
        rows = []
    active, future, _ = select_bulletins(rows, [], now, reg)
    covered = {area for row in active for area in row["regions"]}
    if not covered or any(area not in covered for row in future for area in row["regions"]):
        day = now.astimezone(ZoneInfo("Europe/Bratislava")).date()
        url = EAWS_ARCHIVE.format(d=day.isoformat(), r="SK")
        try:
            extra = slovak_entries(reg, json.loads(http(url)), "HZS (EAWS)")
            current, _, _ = select_bulletins(extra, [], now, reg)
            rows.extend(current)
        except Exception as ex:
            if not rows:
                raise RuntimeError(f"HZS i EAWS niedostępne: {ex!r}") from ex
            log("HZS EAWS:", ex)
    return rows

def czechia(reg, today=None):
    """HS ČR (Krkonoše CZ-04, Jeseníky CZ-06) z archiwum EAWS (CAAML; dziś, a gdy jeszcze nie ma – wczoraj).
    „nehodnoceno” (wydawca: warning_level=6, w EAWS brak mainValue) = brak stopnia → brak wpisu, nie stopień 1.
    Gdy żaden plik nie odpowiedział, rzuca wyjątek (źródło liczy się jako nieudane w „sources”)."""
    today = today or dt.date.today()
    errors = []
    for d in (today, today - dt.timedelta(days=1)):
        url = EAWS_ARCHIVE.format(d=d.isoformat(), r="CZ")
        try:
            docs = bulletins_of(json.loads(http(url)))
        except Exception as ex:  # noqa: BLE001 – 404, gdy wydanie z dziś jeszcze nie trafiło do archiwum
            log("HS ČR", url, ex); errors.append(ex); continue
        out = []
        for b in docs:
            rids = sorted({r.get("regionID") or r.get("regionId") for r in b.get("regions", [])
                           if str(r.get("regionID") or r.get("regionId") or "") in HSCR_PAGES})
            if not rids: continue
            data = bulletin(b, TREELINE.get(rids[0], 1200))
            if data["levels"]:
                out.append(entry(rids[0], "HSCR", "Horská služba ČR", HSCR_PAGES[rids[0]], NAMES[rids[0]], rids, reg, data))
        log("HS ČR z", url, "stopnie:", len(out))
        return out
    raise RuntimeError(f"archiwum EAWS dla CZ nie odpowiedziało: {errors[-1]!r}")

def gopr(reg):
    """GOPR: pełne komunikaty (PL-01…03) ze stopniem; rejony opisowe – tylko informacja o komunikacie, bez treści."""
    out = []
    for b in bulletins_of(json.loads(http(GOPR_API))):
        if str(b.get("lang", "")).lower() != "pl": continue
        for r in b.get("regions", []):
            code = r.get("regionId") or r.get("regionID")
            if code not in GOPR_REGIONS: continue
            eaws, name, box = GOPR_REGIONS[code]
            data = bulletin(b, TREELINE.get(eaws or "", 1200))
            url = f"https://lawiny.gopr.pl/site/{code}"
            # GOPR nie podaje końca ważności – do następnego wydania, najdłużej 30 h od publikacji.
            if not data["validUntil"] and data["publishedAt"]:
                data["validUntil"] = (dt.datetime.fromisoformat(data["publishedAt"]) + dt.timedelta(hours=30)).isoformat()
            if data["levels"] and eaws:
                out.append(entry(eaws, "GOPR", "GOPR", url, name, [eaws], reg, data))
            else:
                data["levels"] = []; data["problems"] = []
                out.append(entry(code, "GOPR", "GOPR", url, name, [eaws] if eaws else [], reg, data, bbox=box or None,
                                 summary="Komunikat opisowy GOPR (bez stopnia zagrożenia) – przeczytaj na stronie GOPR."))
    return out

def from_manual(m, rid, reg):
    t = TREELINE.get(rid, 1500)
    b = {"publishedAt": m.get("publishedAt"), "validFrom": m.get("validFrom") or m.get("publishedAt"), "validUntil": m["validUntil"],
         "tendency": m.get("tendency"),
         "levels": [{k: elev(v, t) if k in ("minM", "maxM") else v for k, v in l.items()} for l in m["levels"]],
         "problems": [{"type": p["type"], "name": PROBLEMS.get(p["type"], p["type"]), "minM": elev(p.get("minM"), t),
                       "maxM": elev(p.get("maxM"), t), "aspects": norm_aspects(p.get("aspects"))} for p in m.get("problems", [])]}
    pub = "TOPR" if rid == "PL-12" else "GOPR" if rid.startswith("PL-") else "HZS" if rid.startswith("SK-") else "HSCR"
    areas = (tatry_shapes(reg, [rid]) or [rid]) if rid == "PL-12" else [rid]
    return [entry(rid, pub, pub, m.get("url", "https://lawiny.topr.pl/"), NAMES.get(rid, rid), areas, reg, b)]

def select_bulletins(found, previous, now, reg=None):
    """Keep [start, end) in avalanche. Old app versions check only validUntil."""
    def stamp(value):
        if not isinstance(value, str): raise ValueError
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None: raise ValueError
        return parsed

    active, upcoming = {}, {}
    rejected = 0
    for row in [*found, *previous]:
        if (not isinstance(row, dict) or not isinstance(row.get("region"), str) or not row["region"]
                or not isinstance(row.get("publisher"), str) or not isinstance(row.get("regions"), list)
                or not all(isinstance(x, str) and x for x in row["regions"])):
            rejected += 1
            continue
        try:
            end = stamp(row.get("validUntil"))
            start = stamp(row.get("validFrom") or row.get("publishedAt"))
            issued = stamp(row["publishedAt"]) if row.get("publishedAt") else start
            if end <= now or start >= end:
                rejected += 1
                continue
        except ValueError:
            rejected += 1
            continue
        if row["publisher"] == "TOPR" and reg:
            areas = tatry_shapes(reg, row["regions"])
            if not areas:
                rejected += 1
                continue
            row = dict(row, regions=areas, bbox=union_bbox([reg[i]["bbox"] for i in areas]))
        # The same HZS area may have different groups of micro-regions on successive days.
        slots = active if start <= now else upcoming
        for area in row["regions"] or [row["region"]]:
            key = (row.get("publisher"), area)
            existing = slots.get(key)
            if (not existing or (slots is upcoming and start < existing[0]) or
                    ((slots is active or start == existing[0]) and issued > existing[1])):
                slots[key] = (start, issued, row)

    def group(slots):
        groups = {}
        for (_, area), (_, _, row) in slots.items():
            groups.setdefault(id(row), (row, []))[1].append(area)
        result = []
        for row, areas in groups.values():
            if row["regions"] and set(areas) != set(row["regions"]):
                # Never retain coverage of an area already replaced by a newer bulletin.
                boxes = [(reg or {}).get(area, {}).get("bbox") for area in areas]
                if not all(boxes):
                    log("Brak granic dla części komunikatu:", areas)
                    continue
                row = dict(row, regions=sorted(areas), region="+".join(sorted(areas)),
                           name=", ".join(sorted(areas)), bbox=union_bbox(boxes))
            result.append(row)
        return result

    return group(active), group(upcoming), rejected


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--topr", action="store_true"); ap.add_argument("--slovakia", action="store_true"); ap.add_argument("--gopr", action="store_true")
    ap.add_argument("--czechia", action="store_true")
    ap.add_argument("--manual"); ap.add_argument("--region", default="PL-12")
    ap.add_argument("--regions", help="zapisz granice regionów (avalanche-regions.json)")
    ap.add_argument("--keep", help="poprzedni conditions.json: zachowaj ważne komunikaty i zapowiedzi")
    ap.add_argument("--keep-regions", help="poprzedni avalanche-regions.json: zapas dla krajów, których granic nie udało się pobrać")
    a = ap.parse_args()
    status = {}
    prev_regions = {}; prev_border = {}
    if a.keep_regions:
        try:
            prev_file = json.load(open(a.keep_regions, encoding="utf-8"))
            prev_regions = prev_file.get("regions") or {}; prev_border = prev_file.get("border") or {}
            log("poprzednie regiony:", len(prev_regions))
        except Exception as ex:  # noqa: BLE001
            log("poprzedni avalanche-regions.json:", ex)
    raw = {}
    reg = regions(previous=prev_regions, status=status, raw_out=raw)
    border = {}
    if reg and len(reg) >= len(prev_regions):  # przy brakach regions() oddało już poprzedni zestaw w całości
        try:
            endpoints = json.load(open("sources.json", encoding="utf-8")).get("overpass") or []
        except Exception as ex:  # noqa: BLE001
            log("sources.json:", ex); endpoints = []
        reg, border = border_snap.apply(reg, raw, prev_regions, prev_border, endpoints, UA, status)
    else:
        border = prev_border
    if a.regions:
        if not reg:
            log("::warning::regiony: nic nie pobrano i brak poprzedniego pliku – plik regionów będzie pusty")
        json.dump({"version": 1, "license": "CC0-1.0 (EAWS micro-regions, regions.avalanches.org)" +
                   ("; granica państwa: © OpenStreetMap (ODbL)" if border.get("eaws") else ""),
                   "border": border, "regions": reg}, open(a.regions, "w"), separators=(",", ":"))
        log("regiony:", len(reg), ", ".join(sorted(reg)))
    found = []
    if a.manual:
        found += from_manual(json.loads(a.manual), a.region, reg)
    attempted = failed = 0
    for flag, fn in ((a.topr, topr), (a.slovakia, slovakia), (a.gopr, gopr), (a.czechia, czechia)):
        if not flag: continue
        if fn is topr and any(e["publisher"] == "TOPR" for e in found): continue
        attempted += 1
        try:
            found += fn(reg)
            status[fn.__name__] = "ok"
        except Exception as ex:  # noqa: BLE001 – brak jednego źródła nie może zatrzymać pliku
            import traceback; traceback.print_exc()
            log(fn.__name__, "błąd:", repr(ex))
            status[fn.__name__] = f"error: {ex!r}"[:200]
            failed += 1
    previous = []
    if a.keep:
        try:
            if a.keep.startswith("http"):
                old = json.loads(http(a.keep))
            else:
                with open(a.keep, "rb") as f:
                    old = json.load(f)
            previous = old.get("avalanche", []) + old.get("upcomingAvalanche", [])
        except Exception as ex:  # noqa: BLE001
            log("poprzedni plik:", ex)
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    current, future, rejected = select_bulletins(found, previous, now, reg)
    log("ważne:", len(current), "zapowiedzi:", len(future), "odrzucone lub wygasłe:", rejected)
    out = {"version": 1, "generatedAt": now.isoformat(), "avalanche": current,
           "upcomingAvalanche": future, "sources": status}
    json.dump(out, open(a.out, "w"), ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1)[:6000])
    if attempted and failed == attempted and not a.manual:
        # Plik jest zapisany (komunikaty z --keep), ale przebieg ma być czerwony – do tej pory wszystkie źródła mogły
        # milczeć tygodniami, a akcja była zielona.
        log(f"::error::żadne źródło nie odpowiedziało ({failed}/{attempted})")
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
