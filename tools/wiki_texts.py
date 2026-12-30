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
import sqlite3
import sys
from contextlib import closing, nullcontext
import time
import urllib.parse

from common import http_get, log

LANGS = ("pl", "sk", "cs", "en")
HEADER = "# namiar-wiki 1"
MAX_CHARS = 700
BATCH = 20  # limit TextExtracts przy wielu tytułach (exlimit)
UA = "Namiar-wiki-texts/1.0 (+https://github.com/WSDL-Studio/namiar-maps; opisy szczytów do aplikacji offline)"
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

class CollectionDeadline(TimeoutError):
    """Stop before a new request and let the next worker resume the same snapshot."""


def open_checkpoint(path):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE IF NOT EXISTS batches (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    return db


def query_all(lang, titles, fetch, with_links, checkpoint=None, deadline=None):
    """Checkpoint only complete batches, including redirects and all continuation pages."""
    result = {}
    for i in range(0, len(titles), BATCH):
        part = titles[i : i + BATCH]
        key = json.dumps([lang, with_links, part], ensure_ascii=False)
        if checkpoint is not None:
            saved = checkpoint.execute("SELECT payload FROM batches WHERE key=?", (key,)).fetchone()
            if saved is not None:
                result.update({title: tuple(value) for title, value in json.loads(saved[0]).items()})
                continue
        batch = {}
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
            if deadline is not None and time.monotonic() >= deadline:
                raise CollectionDeadline("Article collection budget exhausted")
            data = fetch(url)
            if "error" in data or "query" not in data:
                raise ValueError("Invalid Wikipedia response")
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
                batch[t] = (final, clean(p["extract"]), p["links"])
        if checkpoint is not None:
            with checkpoint:
                checkpoint.execute("INSERT INTO batches VALUES (?, ?)", (key, json.dumps(batch, ensure_ascii=False)))
        result.update(batch)
        if (i // BATCH + 1) % 250 == 0:
            log(f"{lang}: processed {i + len(part)} of {len(titles)} titles")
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


def collect(keys, fetch=wiki_fetch, checkpoint=None, deadline=None):
    """{klucz: {język: (tytuł, tekst)}} – teksty natywne z Wikipedii."""
    by_lang = {}  # język → {tytuł do zapytania: [klucze]}
    for k in keys:
        lang, title = k.split(":", 1)
        # „Seznam pramenů#Elektra” – sekcja innego artykułu; jego wstęp opisywałby co innego niż obiekt, więc pomijamy.
        if title and "#" not in title and "|" not in title:
            by_lang.setdefault(lang, {}).setdefault(title, []).append(k)
    native = {}
    wanted = {l: {} for l in LANGS}  # język → {tytuł: [klucze]}
    for lang, titles in sorted(by_lang.items()):
        log(f"{lang}: {len(titles)} artykułów")
        try:
            found = query_all(lang, sorted(titles), fetch, True, checkpoint, deadline)
        except (CollectionDeadline, sqlite3.Error):
            raise
        except Exception as ex:  # noqa: BLE001
            if lang in LANGS:
                raise  # bez własnej Wikipedii wynik byłby niepełny – lepiej zostawić poprzednie wydanie
            log(f"{lang}: pomijam ({ex})")  # rzadki język albo błędny kod w danych OSM
            continue
        for t, (final, extract, links) in found.items():
            for key in titles[t]:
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
        for t, (final, extract, _) in query_all(l, titles, fetch, False, checkpoint, deadline).items():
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


# Skróty, po których kropka nie kończy zdania (pl, sk, cs, en) – teksty to krótkie wstępy artykułów o miejscach.
_ABBR = {"np", "ok", "św", "ul", "gen", "prof", "dr", "tzw", "in", "woj", "pow", "gm", "pn", "pd", "wsch", "zach", "m.in",
         "n.p.m", "n. m", "m. n. m", "tj", "tzn", "r", "w", "pol", "słow", "czes", "niem", "węg", "ang", "łac", "ukr",
         "sv", "obr", "napr", "resp", "tzv", "č", "St", "Mt", "Mr", "e.g", "i.e", "vs", "ca", "approx"}
_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-ZĄĆĘŁŃÓŚŹŻÁČĎÉĚÍĽĹŇÔŔŘŠŤÚŮÝŽ0-9„\"(])")


def split_sentences(text):
    """Proste dzielenie na zdania (bez modeli z sieci): koniec zdania = . ! ? i wielka litera albo cyfra po spacji."""
    out, cur = [], ""
    for part in _SPLIT.split(text.strip()):
        cur = f"{cur} {part}".strip() if cur else part
        last = cur.rstrip(".!?").rsplit(" ", 1)[-1]
        if cur.endswith(".") and (last in _ABBR or last.lower() in _ABBR or len(last) == 1):
            continue  # „1901 r. Szczyt…”, „ok. 300 m”, inicjał – zdanie trwa dalej
        out.append(cur)
        cur = ""
    if cur:
        out.append(cur)
    return out


class _Sentencizer:
    def split_sentences(self, text):
        return split_sentences(text)


MODEL_PAIRS = {("pl", "en"), ("en", "pl"), ("sk", "en"), ("en", "sk"), ("cs", "en"), ("en", "cs")}


def _without_stanza():
    """Akcja instaluje argostranslate bez zależności (bez torch i bibliotek CUDA – kilka GB). Moduł `sbd` importuje Stanzę
    od razu, choć jej nie używamy (własny podział na zdania) – wystarczy pusty moduł."""
    try:
        import stanza  # noqa: F401, PLC0415
    except ImportError:
        import types  # noqa: PLC0415
        sys.modules["stanza"] = types.ModuleType("stanza")


def install_models():
    """Modele pl/sk/cs ↔ en z indeksu Argos (argos-net.com); już zainstalowane (pamięć akcji) pomijamy."""
    _without_stanza()
    import argostranslate.package as p  # noqa: PLC0415
    have = {(x.from_code, x.to_code) for x in p.get_installed_packages()}
    if not MODEL_PAIRS <= have:
        p.update_package_index()
        for pk in p.get_available_packages():
            if (pk.from_code, pk.to_code) in MODEL_PAIRS - have:
                log(f"model {pk.from_code} → {pk.to_code} {pk.package_version}")
                p.install_from_path(pk.download())
    missing = MODEL_PAIRS - {(x.from_code, x.to_code) for x in p.get_installed_packages()}
    if missing:
        sys.exit(f"brak modeli: {sorted(missing)}")


class Argos:
    """Argos Translate (offline); para bez modelu idzie przez angielski.

    Dzielenie na zdania – własne ([split_sentences]): domyślny Stanza w argostranslate 1.11 przy pierwszym użyciu pobiera
    model z huggingface.co (sprawdzone 8.12), a my chcemy przebiegu bez dodatkowych pobrań w trakcie tłumaczenia.
    Tłumaczenie na angielski zapamiętujemy w przebiegu – pl→sk i pl→cs idą przez ten sam pl→en.
    """

    def __init__(self):
        _without_stanza()
        import argostranslate.translate as tr  # noqa: PLC0415 – tylko w akcji, testy działają bez niego
        self.tr = tr
        self.pairs = {}
        self.memo = {}

    def _pair(self, src, dst):
        t = self.pairs.get((src, dst))
        if t is None:
            t = self.tr.get_translation_from_codes(src, dst)
            t = getattr(t, "underlying", t)  # CachedTranslation → PackageTranslation (ma sentencizer)
            if t is None or not hasattr(t, "sentencizer"):
                raise RuntimeError(f"brak modelu {src} → {dst}")
            t.sentencizer = _Sentencizer()
            self.pairs[(src, dst)] = t
        return t

    def _one(self, text, src, dst):
        key = (text, src, dst)
        if key not in self.memo:
            self.memo[key] = self._pair(src, dst).translate(text)
            if len(self.memo) > 20000:
                self.memo.clear()
        return self.memo[key]

    def __call__(self, text, src, dst):
        if src == dst:
            return text
        # Model en→sk gubi resztę zdania po półpauzie „–” (sprawdzone 8.12: „Veľký Giewont ” zamiast całego zdania);
        # zwykły łącznik tłumaczy się dobrze.
        text = re.sub(r"\s*[–—]\s*", " - ", text)
        if src != "en" and dst != "en":
            return self._one(self._one(text, src, "en"), "en", dst)
        return self._one(text, src, dst)


_GLUED = re.compile(r"\b([a-ząćęłńóśźżáčďéěíňóřšťúůýžľĺôŕ]{2,})(\d)")


def fix_spacing(text):
    """Model czeski skleja słowo z liczbą („na1895”, „v roce1901”) – rozdzielamy (K2, A4 zostają)."""
    return _GLUED.sub(r"\1 \2", text)


def run_translations(rows, todo, translate, deadline):
    done = 0
    # Najpierw angielski (najwięcej odbiorców spoza PL/CZ/SK), potem pozostałe – przy limicie czasu ważniejsze idą pierwsze.
    order = {"en": 0, "sk": 1, "cs": 2, "pl": 3}
    for key, l, s_lang, s_title, s_text, h in sorted(todo, key=lambda t: (order.get(t[1], 9), t[0])):
        if time.time() > deadline:
            log(f"limit czasu: przetłumaczono {done}, zostało {len(todo) - done} na następny przebieg")
            break
        try:
            out = fix_spacing(clean(translate(s_text, s_lang, l)))
        except Exception as ex:  # noqa: BLE001 – jeden tekst nie zatrzymuje reszty
            log(f"{key} → {l}: błąd tłumaczenia {ex}")
            continue
        if len(out) < 0.5 * len(s_text):
            # Model zgubił część tekstu – lepiej oryginał niż urwane zdanie (aplikacja pokaże wtedy artykuł źródłowy).
            log(f"{key} → {l}: tłumaczenie podejrzanie krótkie ({len(out)} z {len(s_text)} znaków) – pomijam")
            done += 1
            continue
        if out:
            rows.append((key, l, "m", s_title, out, h))
        done += 1
    return done


def main(argv=None):
    ap = argparse.ArgumentParser()
    if argv is None:
        argv = sys.argv[1:]
    if argv == ["--install-models"]:
        install_models()
        return
    ap.add_argument("--pois", required=True)
    ap.add_argument("--previous")
    ap.add_argument("--out")
    ap.add_argument("--checkpoint")
    ap.add_argument("--collect-only", action="store_true")
    ap.add_argument("--collect-min", type=float)
    ap.add_argument("--budget-min", type=float, default=240)
    ap.add_argument("--no-translate", action="store_true")
    a = ap.parse_args(argv)
    if a.collect_only and not a.checkpoint:
        ap.error("--collect-only requires --checkpoint")
    if not a.collect_only and not a.out:
        ap.error("--out is required for publication")
    deadline = None if a.collect_min is None else time.monotonic() + 60 * a.collect_min
    keys = keys_from_pois(a.pois)
    log(f"artykułów w bazie: {len(keys)}")
    with closing(open_checkpoint(a.checkpoint)) if a.checkpoint else nullcontext() as db:
        try:
            native = collect(keys, checkpoint=db, deadline=deadline)
        except (CollectionDeadline, OSError, RuntimeError) as error:
            if not a.collect_only:
                raise
            log("Saved completed batches for the next job", type(error).__name__)
            return
    if a.collect_only:
        return
    start = time.time()
    if deadline is not None:
        a.budget_min = min(a.budget_min, max(0, deadline - time.monotonic()) / 60)
    rows, todo = plan(keys, native, read_previous(a.previous))
    log(f"natywnych i z pamięci: {len(rows)}, do tłumaczenia: {len(todo)}")
    if todo and not a.no_translate:
        run_translations(rows, todo, Argos(), start + a.budget_min * 60)
    if not rows:
        sys.exit("Empty article set")
    write(a.out, rows)
    stats = {l: {"n": 0, "m": 0} for l in LANGS}
    for r in rows:
        stats[r[1]][r[2]] += 1
    log("wynik:", json.dumps(stats), f"{os.path.getsize(a.out)} B")


if __name__ == "__main__":
    main()
