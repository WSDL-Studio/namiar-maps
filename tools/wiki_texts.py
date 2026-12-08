"""Opisy z Wikipedii w językach aplikacji Namiar (pl, sk, cs, en) – plik `wiki.tsv.gz` w wydaniu „wiki-texts”.

Dla każdego artykułu wskazanego tagiem `wikipedia` w bazie obiektów (`pois.tsv.gz` z wydania poi-data, kolumna 7,
np. „pl:Giewont”):
1. wstęp artykułu i jego odpowiedniki w pozostałych językach (langlinks) – opis „natywny” (`n`);
2. języki bez odpowiednika – tłumaczenie maszynowe (`m`) otwartym tłumaczem Argos Translate, działającym bez sieci
   (darmowy, nic nie wysyłamy do zewnętrznych firm). Tłumaczymy z angielskiego artykułu, gdy jest (jeden krok), inaczej
   z oryginału przez angielski.

Tłumaczenia są kosztowne (CPU), więc zapamiętujemy je w poprzednim pliku: wiersz `m` zostaje, dopóki tekst źródłowy się
nie zmienił (kolumna `hash`). Limit czasu (`--budget-min`) – czego nie zdążymy, dotłumaczy następny przebieg; aplikacja
pokazuje wtedy oryginał.

Format (UTF-8, gzip, wiersze rozdzielone \\n, pola tabulatorem; FORMATS.md):
    # namiar-wiki 1
    klucz  język  rodzaj  tytuł  tekst  hash
`klucz` – wartość tagu `wikipedia` z bazy obiektów; `rodzaj` – `n` (artykuł w tym języku, `tytuł` = jego tytuł) albo
`m` (tłumaczenie, `tytuł` = artykuł źródłowy w języku `źródło` z hasha `źródło:sha1`). Tekst Wikipedii: CC BY-SA 4.0 –
aplikacja podpisuje opis i linkuje artykuł źródłowy.
"""
import argparse
import gzip
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse

from common import http_get, log

LANGS = ("pl", "sk", "cs", "en")
HEADER = "# namiar-wiki 1"
MAX_CHARS = 700
BATCH = 20  # limit TextExtracts przy wielu tytułach (exlimit)
UA = "Namiar-wiki-texts/1.0 (+https://github.com/blue-samirai-141/mudnav-maps; opisy szczytów do aplikacji offline)"
_LANG_RE = re.compile(r"^[a-z]{2,3}(-[a-z]+)?$")


def clean(text):
    """Jedna linia bez tabulatorów, przycięta do MAX_CHARS na granicy zdania."""
    t = re.sub(r"\(\s*[,;]?\s*\)", "", text or "")
    t = re.sub(r"\s+", " ", t).replace(" ,", ",").strip()
    if len(t) <= MAX_CHARS:
        return t
    cut = t[:MAX_CHARS]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: end + 1] if end > MAX_CHARS // 3 else cut.rsplit(" ", 1)[0] + "…"


def keys_from_pois(path):
    """Wartości tagu `wikipedia` (kolumna 7) z bazy obiektów; tylko rozpoznawalny kod języka."""
    out = set()
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                continue
            c = line.rstrip("\n").split("\t")
            if len(c) > 6 and ":" in c[6]:
                lang, title = c[6].split(":", 1)
                if _LANG_RE.match(lang) and title.strip():
                    out.add(f"{lang}:{title.strip()}")
    return sorted(out)


def text_hash(src_lang, text):
    return src_lang + ":" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def read_previous(path):
    """Poprzedni plik: {(klucz, język): (rodzaj, tytuł, tekst, hash)}."""
    prev = {}
    if not path or not os.path.exists(path):
        return prev
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                continue
            c = line.rstrip("\n").split("\t")
            if len(c) >= 6:
                prev[(c[0], c[1])] = (c[2], c[3], c[4], c[5])
    return prev


def write(path, rows):
    """Zapis deterministyczny (mtime=0, wiersze posortowane) – ten sam wynik = te same bajty."""
    body = HEADER + "\n" + "".join("\t".join(r) + "\n" for r in sorted(rows))
    with open(path, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as gz:
        gz.write(body.encode("utf-8"))


# --- Wikipedia (MediaWiki API: extracts + langlinks, po 20 tytułów) ---------------------------------------------------

def query_all(lang, titles, fetch, with_links):
    """{tytuł z zapytania: (tytuł artykułu, wstęp, {język: tytuł})} – przekierowania i normalizacja rozwiązane."""
    result = {}
    for i in range(0, len(titles), BATCH):
        part = titles[i : i + BATCH]
        params = {
            "action": "query", "format": "json", "formatversion": "2", "redirects": "1", "maxlag": "5",
            "prop": "extracts|langlinks" if with_links else "extracts",
            "exintro": "1", "explaintext": "1", "exlimit": str(BATCH), "titles": "|".join(part),
        }
        if with_links:
            params["lllimit"] = "max"
        pages, alias, cont = {}, {}, {}
        while True:
            url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({**params, **cont})
            data = fetch(url)
            q = data.get("query", {})
            for kind in ("normalized", "redirects"):
                for n in q.get(kind, []):
                    alias[n["from"]] = n["to"]
            for p in q.get("pages", []):
                if p.get("missing") or "title" not in p:
                    continue
                cur = pages.setdefault(p["title"], {"extract": "", "links": {}})
                if p.get("extract"):
                    cur["extract"] = p["extract"]
                for ll in p.get("langlinks", []):
                    if ll.get("lang") in LANGS:
                        cur["links"][ll["lang"]] = ll.get("title") or ll.get("*", "")
            if "continue" not in data:
                break
            cont = data["continue"]
        for t in part:
            final = t
            for _ in range(3):  # normalizacja → przekierowanie
                final = alias.get(final, final)
            if final in pages:
                p = pages[final]
                result[t] = (final, clean(p["extract"]), p["links"])
    return result


def wiki_fetch(url):
    for attempt in range(4):
        body = http_get(url, timeout=60, retries=3, ua=UA, delay=10)
        data = json.loads(body)
        if data.get("error", {}).get("code") == "maxlag":
            time.sleep(10 * (attempt + 1))
            continue
        time.sleep(0.2)
        return data
    raise RuntimeError("Wikipedia przeciążona (maxlag)")


def collect(keys, fetch=wiki_fetch):
    """{klucz: {język: (tytuł, tekst)}} – teksty natywne z Wikipedii."""
    by_lang = {}
    for k in keys:
        lang, title = k.split(":", 1)
        by_lang.setdefault(lang, []).append(title)
    native = {}
    wanted = {l: {} for l in LANGS}  # język → {tytuł: [klucze]}
    for lang, titles in sorted(by_lang.items()):
        log(f"{lang}: {len(titles)} artykułów")
        for t, (final, extract, links) in query_all(lang, titles, fetch, with_links=True).items():
            key = f"{lang}:{t}"
            if lang in LANGS and extract:
                native.setdefault(key, {})[lang] = (final, extract)
            for l, lt in links.items():
                if l != lang and lt:
                    wanted[l].setdefault(lt, []).append(key)
    for l in LANGS:
        titles = sorted(wanted[l])
        if not titles:
            continue
        log(f"{l}: {len(titles)} odpowiedników")
        for t, (final, extract, _) in query_all(l, titles, fetch, with_links=False).items():
            if extract:
                for key in wanted[l][t]:
                    native.setdefault(key, {})[l] = (final, extract)
    return native


# --- tłumaczenie ------------------------------------------------------------------------------------------------------

def plan(keys, native, prev):
    """Wiersze gotowe (natywne + tłumaczenia z pamięci) i lista zadań tłumaczenia [(klucz, język, źródło, tekst, hash)]."""
    rows, todo = [], []
    for key in keys:
        have = native.get(key, {})
        src_lang = key.split(":", 1)[0]
        for l, (title, text) in have.items():
            rows.append((key, l, "n", title, text, ""))
        # Źródło tłumaczenia: angielski artykuł (jeden krok), inaczej oryginał; bez tekstu źródłowego – nic.
        for l in LANGS:
            if l in have:
                continue
            if "en" in have and l != "en":
                s_lang, (s_title, s_text) = "en", have["en"]
            elif src_lang in have:
                s_lang, (s_title, s_text) = src_lang, have[src_lang]
            else:
                continue
            h = text_hash(s_lang, s_text)
            old = prev.get((key, l))
            if old and old[0] == "m" and old[3] == h:
                rows.append((key, l, "m", old[1], old[2], h))
            else:
                todo.append((key, l, s_lang, s_title, s_text, h))
    return rows, todo


class Argos:
    """Argos Translate (offline); para bez modelu idzie przez angielski."""

    def __init__(self):
        import argostranslate.translate as tr  # noqa: PLC0415 – tylko w akcji, testy działają bez niego
        self.tr = tr

    def __call__(self, text, src, dst):
        if src == dst:
            return text
        if src != "en" and dst != "en":
            return self.tr.translate(self.tr.translate(text, src, "en"), "en", dst)
        return self.tr.translate(text, src, dst)


def run_translations(rows, todo, translate, deadline):
    done = 0
    # Najpierw angielski (najwięcej odbiorców spoza PL/CZ/SK), potem pozostałe – przy limicie czasu ważniejsze idą pierwsze.
    order = {"en": 0, "sk": 1, "cs": 2, "pl": 3}
    for key, l, s_lang, s_title, s_text, h in sorted(todo, key=lambda t: (order.get(t[1], 9), t[0])):
        if time.time() > deadline:
            log(f"limit czasu: przetłumaczono {done}, zostało {len(todo) - done} na następny przebieg")
            break
        try:
            out = clean(translate(s_text, s_lang, l))
        except Exception as ex:  # noqa: BLE001 – jeden tekst nie zatrzymuje reszty
            log(f"{key} → {l}: błąd tłumaczenia {ex}")
            continue
        if out:
            rows.append((key, l, "m", s_title, out, h))
        done += 1
    return done


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--pois", required=True)
    ap.add_argument("--previous")
    ap.add_argument("--out", required=True)
    ap.add_argument("--budget-min", type=float, default=240)
    ap.add_argument("--no-translate", action="store_true")
    a = ap.parse_args(argv)
    start = time.time()
    keys = keys_from_pois(a.pois)
    log(f"artykułów w bazie: {len(keys)}")
    native = collect(keys)
    rows, todo = plan(keys, native, read_previous(a.previous))
    log(f"natywnych i z pamięci: {len(rows)}, do tłumaczenia: {len(todo)}")
    if todo and not a.no_translate:
        run_translations(rows, todo, Argos(), start + a.budget_min * 60)
    write(a.out, rows)
    stats = {l: {"n": 0, "m": 0} for l in LANGS}
    for r in rows:
        stats[r[1]][r[2]] += 1
    log("wynik:", json.dumps(stats), f"{os.path.getsize(a.out)} B")
    if not rows:
        sys.exit("pusty wynik – nie publikujemy")


if __name__ == "__main__":
    main()
