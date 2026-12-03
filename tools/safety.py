"""Codzienny checker bezpieczeństwa dla MudNav (uruchamiany w GitHub Actions).

Od 2.12 tylko komunikaty parków narodowych (zamknięcia, oblodzenie, wiatrołomy) → safety.json.
Zamknięcia szlaków: akcja poi-data (wyciąg OSM) → wydanie poi-data; lawiny: tools/conditions.py → conditions.json.
Funkcje closures()/slovakia()/page_level() zostają do porównań ręcznych (nie są wołane).
3. Komunikaty parków (od 3.12: 24 parki i CHKO w PL, CZ i SK; strony z wykazu zweryfikowanego 2–3.12.2026): karty
„komunikat turystyczny”, listy artykułów, tabele stanu, nagłówki sekcji i RSS. Do aplikacji idzie tylko tytuł, źródło
i link (bez treści). Odpadają: obiekty (wystawy, muzea, centra informacji), otwarcia, wpisy starsze niż 45 dni
i okresy, które już minęły. Każde źródło jest niezależne – błąd jednego nie blokuje reszty.
"""
import datetime, html, json, re, sys, time, urllib.parse

from common import LEVELS, http_get, log  # noqa: F401 – LEVELS używa slovakia()

UA = "MudNav-safety-checker/1.0 (+https://github.com/blue-samirai-141/mudnav-maps)"
SCALE = 100000

def get(url, data=None, timeout=90):
    return http_get(url, timeout=timeout, ua=UA, data=data).decode("utf-8", "replace")

# ---------------------------------------------------------------- 1. zamknięcia z OSM

def encode_rule(tags):
    keys = ["highway", "access", "foot", "access:conditional", "foot:conditional"]
    return "|".join(f"{k}={tags[k].replace('|', '/').replace(chr(9), ' ')}" for k in keys if k in tags)

def encode_coords(geom):
    out, plat, plon = [], 0, 0
    for p in geom:
        lat, lon = round(p["lat"] * SCALE), round(p["lon"] * SCALE)
        out += [str(lat - plat), str(lon - plon)]
        plat, plon = lat, lon
    return ",".join(out)

CLOSED = ("no", "private")

def relevant(t):
    """Tylko faktyczne zakazy (no/private) i ograniczenia czasowe – resztę i tak odrzuca aplikacja."""
    if any(k.endswith(":conditional") for k in t if k.startswith(("access", "foot"))):
        return True
    return t.get("access") in CLOSED or t.get("foot") in CLOSED

def overpass(src, q, rid):
    for attempt in range(3):
        for ep in src["overpass"]:
            try:
                return json.loads(get(ep, urllib.parse.urlencode({"data": q}).encode(), timeout=240))
            except Exception as ex:
                log("overpass", ep, rid, "próba", attempt + 1, "błąd:", ex)
                time.sleep(20)
        time.sleep(60 * (attempt + 1))
    raise RuntimeError(f"Overpass niedostępny dla {rid}")

def previous_closures():
    """Wczorajszy closures.tsv z wydania – zapas dla pasm, których Overpass dziś nie oddał."""
    try:
        return get("https://github.com/blue-samirai-141/mudnav-maps/releases/download/latest/closures.tsv", timeout=60).splitlines()
    except Exception as ex:
        log("brak wczorajszych zamknięć:", ex)
        return []

def first_point(line):
    try:
        nums = line.split("\t")[2].split(",")
        return int(nums[0]) / SCALE, int(nums[1]) / SCALE
    except Exception:
        return None

def in_bbox(pt, bbox):
    s, w, n, e = bbox
    return pt is not None and s <= pt[0] <= n and w <= pt[1] <= e

def closures(cfg, src):
    """Zwraca (liczba odcinków, obszary kompletne dziś). Nieudane pasmo: wczorajsze dane, bez pokrycia."""
    seen, lines, covered, failed = set(), [], [], []
    for r in cfg["ranges"]:
        s, w, n, e = r["bbox"]
        q = f"""[out:json][timeout:300];
rel[route~"^(hiking|foot)$"]({s},{w},{n},{e})->.r;
way(r.r)[~"^(access|foot)(:conditional)?$"~"."]({s},{w},{n},{e});
out tags geom;"""
        try:
            data = overpass(src, q, r["id"])
        except Exception as ex:
            log("zamknięcia", r["id"], "– pomijam dziś:", ex)
            failed.append(r)
            continue
        for el in data.get("elements", []):
            if el.get("type") != "way" or el["id"] in seen or len(el.get("geometry", [])) < 2:
                continue
            seen.add(el["id"])
            t = el.get("tags", {})
            if not relevant(t):
                continue
            lines.append(f"{encode_rule(t)}\t{(t.get('name:pl') or t.get('name') or '').replace(chr(9), ' ')}\t{encode_coords(el['geometry'])}")
        covered.append(r["bbox"])
        log("zamknięcia", r["id"], "odcinki z tagami:", len(seen), "po filtrze (razem):", len(lines))
        time.sleep(15)
    if failed:
        prev = previous_closures()
        kept = [l for l in prev if any(in_bbox(first_point(l), r["bbox"]) for r in failed)
                and not any(in_bbox(first_point(l), b) for b in covered)]
        log("z wczoraj dla", [r["id"] for r in failed], ":", len(kept))
        lines += kept
    if not covered and not lines:
        raise RuntimeError("Overpass niedostępny dla wszystkich pasm")
    with open("closures.tsv", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + ("\n" if lines else ""))
    return len(lines), covered

# ---------------------------------------------------------------- 2. lawiny

WORDS = [("bardzo wysokie", 5), ("wysokie", 4), ("znaczne", 3), ("umiarkowane", 2), ("niskie", 1)]
SK_RANGES = {
    "VYSOKE_TATRY": ["Vysoké Tatry", "Belianske Tatry", "High Tatras"],
    "ZAPADNE_TATRY": ["Západné Tatry", "Western Tatras"],
    "NIZKE_TATRY": ["Nízke Tatry", "Low Tatras"],
    "MALA_FATRA": ["Malá Fatra", "Little Fatra"],
    "VELKA_FATRA": ["Veľká Fatra", "Great Fatra"],
    "CHOCSKE": ["Chočské vrchy"],
}

def slovakia(src):
    out = []
    today = datetime.date.today()
    for d in (today, today - datetime.timedelta(days=1)):
        base = f"{src['slovakia']['base']}{d.isoformat()}/"
        try:
            index = get(base)
        except Exception as ex:
            log("laviny.sk", d, ex)
            continue
        files = re.findall(r'href="([^"]*CAAMLv6[^"]*\.json)"', index)
        log("laviny.sk pliki", d, files)
        f = next((x for x in files if "_sk" in x), files[0] if files else None)
        if not f:
            continue
        body = json.loads(get(base + f.split("/")[-1]))
        bulletins = body.get("bulletins", body if isinstance(body, list) else [])
        for rng, names in SK_RANGES.items():
            best = None
            for b in bulletins:
                rnames = [x.get("name", "") for x in b.get("regions", [])]
                if not any(k.lower() in n.lower() for n in rnames for k in names):
                    continue
                lvl = max((LEVELS.get(r.get("mainValue"), 0) for r in b.get("dangerRatings", [])), default=0)
                if lvl and (best is None or lvl > best):
                    best = lvl
            if best:
                out.append({"range": rng, "level": best, "source": "HZS Słowacja", "url": src["slovakia"]["url"], "date": d.isoformat()})
        if out:
            break
    return out

def page_level(entry):
    """Stopień zagrożenia ze strony (TOPR/GOPR nie mają otwartego API) – tylko gdy odczyt jest jednoznaczny."""
    try:
        text = get(entry["widget"])
    except Exception as ex:
        log(entry["source"], "błąd:", ex)
        return None
    plain = re.sub(r"<[^>]+>", " ", html.unescape(text))
    plain = re.sub(r"\s+", " ", plain)
    log(entry["source"], "fragment:", plain[:600])
    m = re.findall(r"(?:stopie[ńn]|stopnia)\D{0,40}?([1-5])\b", plain, re.I) or re.findall(r"\blaw0?([1-5])\b", text, re.I)
    levels = set(int(x) for x in m)
    w = re.search(r"określono jako:?\s*(bardzo wysokie|wysokie|znaczne|umiarkowane|niskie)", plain, re.I)
    if w:
        levels.add(dict(WORDS)[w.group(1).lower()])
    levels = sorted(levels)
    if len(levels) == 1:
        return {"range": entry["range"], "level": levels[0], "source": entry["source"], "url": entry["url"], "date": datetime.date.today().isoformat()}
    log(entry["source"], "niejednoznaczne:", levels)
    return None

# ---------------------------------------------------------------- 3. komunikaty parków
# Źródła i rodzaje stron: sources.json → "announcements" (wykaz zweryfikowany 2–3.12.2026, docs w MudNavProd).
# Rodzaje stron ("kind"): links – lista artykułów (tytuł w linku), cards – karta „komunikat turystyczny” parków PL (ten sam
# CMS na *.gov.pl: div.information__item, h4 + treść), headings – sekcje z nagłówkami h3 (AOPK ČR), rows – tabela stanu
# (KRNAP, wąwozy Slovenskiego raju), rss – kanał RSS (z datą publikacji).

# Słowo zamknięcia / utrudnienia w tytule (PL, CZ, SK) – samo „szlak” czy „chodník” to za mało.
STRONG = (
    "zamkn", "zamyka", "zakaz wstępu", "utrudni", "oblodz", "wiatroł", "nieprzejezd", "nieprzejść", "ślisk", "nieczynn",
    "uzavř", "uzavír", "zákaz vstupu", "neprůchoz", "omezen", "není povolen", "vyloučení vstupu",
    "uzavr", "uzáver", "uzávier", "uzatvár", "nepriechod", "obmedzen", "lavínové nebezpečenstvo",
)
# Karta „Informacja o warunkach – 25.11.2026”: tytuł bez słowa zamknięcia, liczy się treść.
CONDITIONS = ("warunk", "podmínk", "podmienk")
# Nie szlak: obiekty, wystawy, sprawy organizacyjne (Poloniny „uzavretie Informačného strediska”, ŚwPN galeria, PiePN
# szlak wodny – zamknięcie spływów to nie zamknięcie pieszych szlaków).
SKIP = (
    "wystaw", "galeri", "muzeum", "ekspozycj", "konferencj", "parking", "terminal", "ośrod", "sezon turystyczny", "godzin",
    "pyrotechn", "fajerwerk", "spływ", "szlak wodny", "dyrekcj", "biuro", "splouv", "plavebn", "informačn", "stredisk", "rozhledn", "výstav", "múze", "hrad ",
    "kurz", "seminár", "otváracích",
)
# Ponowne otwarcie / koniec utrudnienia – to nie ostrzeżenie (RPN „Zakończono prace…”, Malá Fatra „opäť otvorené”).
REOPEN = re.compile(r"ponownie dost|przywrócon|zakończono|otwarcie szlak|opäť otvor|znovu otev|(?<!ne)opět průchoz", re.I)
MAX_AGE_DAYS = 45
PER_SOURCE = 6

MONTHS = {}
for i, names in enumerate((
    "stycznia ledna januára", "lutego února februára", "marca března marca", "kwietnia dubna apríla", "maja května mája",
    "czerwca června júna", "lipca července júla", "sierpnia srpna augusta", "września září septembra",
    "października října októbra", "listopada listopadu novembra", "grudnia prosince decembra"), start=1):
    for n in names.split():
        MONTHS[n] = i
DATE_NUM = re.compile(r"\b(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})")
DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
DATE_WORD = re.compile(r"\b(\d{1,2})\.?\s+(" + "|".join(MONTHS) + r")\s+(\d{4})", re.I)
# „16. 9. – 30. 10. 2026”, „1.11.2026 - 14.6.2027”: liczy się koniec okresu.
RANGE = re.compile(r"\b\d{1,2}\.(?:\s?\d{1,2}\.)?\s?(?:\d{4})?\s*[–-]\s*(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})")


def _date(y, m, d):
    try:
        return datetime.date(int(y), int(m), int(d))
    except ValueError:
        return None


def dates(text):
    """(daty w tekście, końce okresów) – dzień.miesiąc.rok, ISO i z nazwą miesiąca (PL, CZ, SK)."""
    found = [_date(y, m, d) for d, m, y in DATE_NUM.findall(text)]
    found += [_date(y, m, d) for y, m, d in DATE_ISO.findall(text)]
    found += [_date(y, MONTHS[m.lower()], d) for d, m, y in DATE_WORD.findall(text)]
    ends = [_date(y, m, d) for d, m, y in RANGE.findall(text)]
    return [x for x in found if x], [x for x in ends if x]


def current(item, today, dated=False):
    """Okres już minął albo wpis starszy niż MAX_AGE_DAYS → False. Bez daty: aktualny (karta komunikatu, tabela stanu),
    chyba że strona jest archiwum ([dated]: Malá Fatra – stała strona wiosennej uzávery, nagłówek tabeli KRNAP)."""
    if item.get("date"):
        return (today - item["date"]).days <= MAX_AGE_DAYS
    found, ends = dates(item.get("ctx", ""))
    if dated and not found and not ends:
        return False
    if ends:
        return max(ends) >= today
    if found:
        return (today - max(found)).days <= MAX_AGE_DAYS
    return True


def heading(raw):
    """Pierwszy fragment tekstu w linku (nagłówek karty, bez zajawki) – None, gdy za krótki."""
    for part in re.split(r"<[^>]+>", raw):
        p = re.sub(r"\s+", " ", html.unescape(part)).strip()
        if len(p) >= 12:
            return p
    return None

def short_title(t, limit=140):
    """Tytuł do aplikacji: do [limit] znaków na granicy słowa."""
    if len(t) <= limit:
        return t
    cut = t[:limit].rsplit(" ", 1)[0].rstrip(" ,;:–-")
    return cut + "…"


def clean(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(s))).strip()


def text_link(url, text):
    """Adres z fragmentem tekstu (#:~:text=…): przeglądarka przewija do wiersza, a każdy wiersz tabeli ma własny adres
    (prowadzenie czyta komunikat raz na adres – dwa wiersze KRNAP z jednej strony to dwa komunikaty)."""
    words = " ".join(text.split()[:6])
    return f"{url}#:~:text={urllib.parse.quote(words)}"


def strip_noise(page):
    return re.sub(r"<(script|style|svg|noscript)\b.*?</\1>", " ", page, flags=re.S | re.I)


def page_items(page, url, kind, opts=None):
    """Kandydaci ze strony: {"title", "url", "match" (tu szukamy słów zamknięcia), "body"? (treść karty), "ctx" (do dat),
    "date"? (RSS)}."""
    opts = opts or {}
    page = strip_noise(page)
    out = []
    if kind == "cards":
        for m in re.finditer(r'class="information__item"\s+id="([^"]*)"(.*?)<h4[^>]*>(.*?)</h4>(.*?)class="information__content[^"]*">(.*?)</div>',
                             page, re.S):
            title, body = clean(m.group(3)), clean(m.group(5))
            out.append({"title": title, "url": f"{url}#{m.group(1)}", "match": title, "body": body, "ctx": title})
    elif kind == "headings":
        parts = re.split(r"(<h3\b[^>]*>.*?</h3>)", page, flags=re.S | re.I)
        for i in range(1, len(parts), 2):
            title = clean(parts[i])
            body = clean(parts[i + 1])[:600] if i + 1 < len(parts) else ""
            anchor = re.search(r'id="([^"]+)"', parts[i])
            out.append({"title": title, "url": f"{url}#{anchor.group(1)}" if anchor else text_link(url, title), "match": title, "body": body, "ctx": f"{title} {body[:300]}"})
    elif kind == "rows":
        tables = re.findall(r"<table\b.*?</table>", page, re.S | re.I)
        if tables:
            table = tables[opts.get("table", 0)] if len(tables) > opts.get("table", 0) else ""
            rows = [[clean(c) for c in re.findall(r"<td\b[^>]*>(.*?)</td>", r, re.S | re.I)]
                    for r in re.findall(r"<tr\b.*?</tr>", table, re.S | re.I)]
        else:  # tabela z div (wąwozy Slovenskiego raju: div.flex-table-tr / div.flex-table-td)
            rows = [[clean(c) for c in re.split(r'<div class="[^"]*-td\b[^"]*">', r)[1:]]
                    for r in re.split(r'<div class="[^"]*-tr\b[^"]*">', page)[1:]]
        for cells in rows:
            cells = [c for c in cells if c and c.lower() not in ("mapa", "map", "zobrazit na mapě")]
            if len(cells) < 2:
                continue
            title = " – ".join(cells)
            out.append({"title": title, "url": text_link(url, cells[0]), "match": title, "ctx": title})
    elif kind == "rss":
        from email.utils import parsedate_to_datetime
        for it in re.findall(r"<item\b.*?</item>", page, re.S | re.I):
            t = re.search(r"<title>(.*?)</title>", it, re.S)
            l = re.search(r"<link>(.*?)</link>", it, re.S)
            d = re.search(r"<pubDate>(.*?)</pubDate>", it, re.S)
            if not t or not l:
                continue
            title = clean(re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", t.group(1), flags=re.S))
            try:
                date = parsedate_to_datetime(d.group(1).strip()).date() if d else None
            except (TypeError, ValueError):
                date = None
            out.append({"title": title, "url": clean(l.group(1)), "match": title, "ctx": title, "date": date})
    else:  # links
        href_ok = re.compile(opts["href"]) if opts.get("href") else None
        prev_end = 0
        for m in re.finditer(r'<a[^>]+href="([^"#]+)"[^>]*>(.*?)</a>', page, re.I | re.S):
            href, raw = m.group(1), m.group(2)
            before, prev_end = page[max(prev_end, m.start() - 400):m.start()], m.end()
            full = clean(raw)
            if len(full) < 12 or (href_ok and not href_ok.search(href)):
                continue
            # Karta aktualności = tytuł + zajawka w jednym linku (TPN, 2.12: 300 znaków przepadało). Słowa i do aplikacji –
            # nagłówek (zajawka BdPN „DRODZY TURYŚCI!” mówiła o muzeum). Data wpisu stoi zwykle tuż przed linkiem albo w nim.
            title = heading(raw) or full
            ctx = full + " " + clean(before)[-160:]  # tylko tekst od poprzedniego linku – data sąsiada się nie przenosi
            out.append({"title": title, "url": urllib.parse.urljoin(url, href), "match": title, "ctx": ctx})
    return out


def wanted(item, any_word=False):
    t = item["title"].lower()
    if len(t) < 8 or t.rstrip().endswith("?"):  # „Uzavřený Travný?” – objaśnienie, nie komunikat
        return False
    if any(s in t for s in SKIP) or REOPEN.search(t):
        return False
    if any_word or any(k in item.get("match", t).lower() for k in STRONG):
        return True
    body = item.get("body", "").lower()
    return any(c in t for c in CONDITIONS) and any(k in body for k in STRONG)


def pages_of(a):
    return a.get("pages") or [{"url": a["url"], "kind": "links"}]


def announcements(src, today=None, previous=None):
    """previous – komunikaty z poprzedniego safety.json: źródło, którego żadna strona nie odpowiedziała (3.12: Šumava
    – przekroczony czas z runnera GitHuba), zachowuje swoje wpisy zamiast znikać z aplikacji na 2 h."""
    today = today or datetime.date.today()
    out = []
    for a in src["announcements"]:
        found, seen, answered = 0, set(), False
        own = {p["url"].rstrip("/") for p in pages_of(a)}
        for p in pages_of(a):
            try:
                page = get(p["url"])
            except Exception as ex:
                log(a["source"], p["url"], "błąd:", ex)
                continue
            answered = True
            for it in page_items(page, p["url"], p.get("kind", "links"), p):
                url = it["url"]
                kind = p.get("kind", "links")
                if not url.startswith("http") or (kind == "links" and url.rstrip("/") in own):
                    continue  # nawigacja („Výstrahy a uzavírky”, „Omezení na cestách”) wskazuje stronę źródła
                if not wanted(it, p.get("any", False)) or not current(it, today, p.get("dated", False)):
                    continue
                # Ten sam komunikat z dwóch stron (karta i aktualności) albo kolejne „Informacja o warunkach – data”:
                # zostaje pierwszy (najnowszy).
                key = re.sub(r"[\d\s.,–-]+", " ", it["title"].lower()).strip()
                if key in seen or url in seen:
                    continue
                seen.update((key, url))
                out.append({"source": a["source"], "title": short_title(it["title"]), "url": url, "bbox": a["bbox"]})
                found += 1
                if found >= PER_SOURCE:
                    break
            if found >= PER_SOURCE:
                break
        if not answered and previous:
            kept = [x for x in previous if x.get("source") == a["source"]]
            out += kept
            log(a["source"], "bez odpowiedzi – zostają poprzednie:", len(kept))
            continue
        log(a["source"], "komunikaty:", found)
    return out

def main():
    cfg = json.load(open("regions.json", encoding="utf-8"))
    src = json.load(open("sources.json", encoding="utf-8"))
    # Jedna droga dla każdych danych (2.12, audyt MudNavProd §4): zamknięcia szlaków buduje tylko akcja poi-data
    # (wyciąg OSM, MudNavProd → wydanie poi-data tutaj), komunikaty lawinowe tylko tools/conditions.py (conditions.json).
    # safety.json niesie już tylko komunikaty parków; puste pola zostają dla starszych wersji aplikacji.
    result = {"generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "avalanche": [], "announcements": [], "closures": None, "coverage": []}
    previous = []
    try:
        previous = json.loads(get("https://github.com/blue-samirai-141/mudnav-maps/releases/download/latest/safety.json", timeout=60)).get("announcements") or []
    except Exception as ex:
        log("brak poprzedniego safety.json:", ex)
    try:
        result["announcements"] = announcements(src, previous=previous)
    except Exception as ex:
        log("komunikaty – pomijam:", ex)
    json.dump(result, open("safety.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    log(json.dumps(result, ensure_ascii=False)[:3000])
    return 0

if __name__ == "__main__":
    sys.exit(main())
