"""Opisy z Wikipedii (tools/wiki_texts.py): odpowiedniki, tłumaczenia, pamięć tłumaczeń i format pliku."""
import gzip
import os
import tempfile
import time
import urllib.parse

import golden  # noqa: F401 – ścieżka do tools
import wiki_texts as w

PAGES = {
    "pl": {"Giewont": ("Giewont", "Giewont – masyw w Tatrach Zachodnich.", {"en": "Giewont", "sk": "Giewont"}),
           "Skrzyczne": ("Skrzyczne", "Skrzyczne – najwyższy szczyt Beskidu Śląskiego.", {})},
    "sk": {"Pilsko": ("Pilsko", "Pilsko je vrch v Oravských Beskydách.", {"pl": "Pilsko"}),
           "Kriváň": ("Kriváň", "Kriváň je štít vo Vysokých Tatrách.", {"en": "Kriváň", "pl": "Krywań"})},
    "en": {"Giewont": ("Giewont", "Giewont is a mountain massif in the Tatras.", {}),
           "Kriváň": ("Kriváň", "Kriváň is a mountain in the High Tatras.", {})},
}
SECOND = {"sk": {"Giewont": "Giewont je masív v Západných Tatrách."}, "pl": {"Pilsko": "Pilsko – szczyt w Beskidzie Żywieckim.",
          "Krywań": "Krywań – szczyt w Tatrach Wysokich."}}
calls = []


def fake_fetch(url):
    calls.append(url)
    u = urllib.parse.urlparse(url)
    lang = u.netloc.split(".")[0]
    q = urllib.parse.parse_qs(u.query)
    pages = []
    for t in q["titles"][0].split("|"):
        if t in PAGES.get(lang, {}):
            final, text, links = PAGES[lang][t]
        elif t in SECOND.get(lang, {}):
            final, text, links = t, SECOND[lang][t], {}
        else:
            pages.append({"title": t, "missing": True}); continue
        p = {"title": final, "extract": text}
        if "langlinks" in q["prop"][0]:
            p["langlinks"] = [{"lang": l, "title": v} for l, v in links.items()]
        pages.append(p)
    return {"query": {"pages": pages}}


def fake_translate(text, src, dst):
    return f"[{src}>{dst}] {text}"


def build(prev=None):
    keys = ["pl:Giewont", "pl:Skrzyczne", "sk:Pilsko", "sk:Kriváň", "de:Zugspitze"]
    native = w.collect(keys, fetch=fake_fetch)
    rows, todo = w.plan(keys, native, w.read_previous(prev))
    return rows, todo


def test_natywne_i_zadania():
    rows, todo = build()
    got = {(r[0], r[1]): r[2] for r in rows}
    assert got[("pl:Giewont", "en")] == "n" and got[("pl:Giewont", "sk")] == "n" and got[("sk:Kriváň", "pl")] == "n"
    jobs = {(t[0], t[1]): t[2] for t in todo}
    # Giewont po czesku – z angielskiego artykułu (jeden krok); Skrzyczne – z polskiego oryginału.
    assert jobs[("pl:Giewont", "cs")] == "en"
    assert jobs[("pl:Skrzyczne", "en")] == "pl" and jobs[("pl:Skrzyczne", "cs")] == "pl"
    assert ("sk:Pilsko", "pl") not in jobs and ("sk:Pilsko", "en") in jobs
    assert not any(k == "de:Zugspitze" for k, _ in jobs), "język spoza aplikacji bez odpowiedników – nic do tłumaczenia"


def test_pamiec_tlumaczen_i_format():
    rows, todo = build()
    assert w.run_translations(rows, todo, fake_translate, time.time() + 60) == len(todo)
    d = tempfile.mkdtemp()
    out = os.path.join(d, "wiki.tsv.gz")
    w.write(out, rows)
    lines = gzip.open(out, "rt", encoding="utf-8").read().split("\n")
    assert lines[0] == w.HEADER
    row = next(l for l in lines if l.startswith("pl:Giewont\tcs\t"))
    k, lang, kind, title, text, h = row.split("\t")
    assert kind == "m" and title == "Giewont" and text.startswith("[en>cs] Giewont is") and h.startswith("en:")
    # Drugi przebieg: ten sam tekst źródłowy – tłumaczenie z pamięci, nic do roboty.
    rows2, todo2 = build(prev=out)
    assert todo2 == [] and sorted(rows2) == sorted(rows)
    # Zmieniony tekst źródłowy – tłumaczymy od nowa.
    PAGES["pl"]["Skrzyczne"] = ("Skrzyczne", "Skrzyczne – szczyt (1257 m) w Beskidzie Śląskim.", {})
    _, todo3 = build(prev=out)
    assert {(t[0], t[1]) for t in todo3} == {("pl:Skrzyczne", l) for l in ("en", "sk", "cs")}
    a, b = open(out, "rb").read(), (w.write(out + "2", rows), open(out + "2", "rb").read())[1]
    assert a == b, "zapis deterministyczny"


def test_limit_czasu():
    rows, todo = build()
    assert w.run_translations(rows, todo, fake_translate, time.time() - 1) == 0


def test_clean():
    long = "Zdanie pierwsze ma sens. " * 60
    c = w.clean(long)
    assert len(c) <= w.MAX_CHARS and c.endswith(".")
    assert w.clean("a\tb\nc  ( ) d") == "a b c d"


def test_resume_completed_batches_and_replay_continuations():
    from contextlib import closing
    from unittest.mock import patch

    keys = ["pl:Giewont", "sk:Pilsko"]
    expected = w.collect(keys, fetch=fake_fetch)
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "articles.db")
        with closing(w.open_checkpoint(path)) as db:
            with patch.object(w.time, "monotonic", side_effect=[1, 3]):
                try:
                    w.collect(keys, fake_fetch, db, deadline=2)
                except w.CollectionDeadline:
                    pass
                else:
                    raise AssertionError("Expected the first pass to stop")
            assert db.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 1
        with closing(w.open_checkpoint(path)) as db:
            calls.clear()
            assert w.collect(keys, fake_fetch, db) == expected
            assert not any("pl.wikipedia" in u and "Giewont" in u for u in calls)
            calls.clear()
            assert w.collect(keys, fake_fetch, db) == expected and not calls
            # A continuation interrupted in the middle must not be stored.
            count = db.execute("SELECT COUNT(*) FROM batches").fetchone()[0]
            def continued(url):
                return {"query": {"pages": []}, "continue": {"offset": 1}}
            with patch.object(w.time, "monotonic", side_effect=[1, 3]):
                try:
                    w.query_all("pl", ["New"], continued, True, db, deadline=2)
                except w.CollectionDeadline:
                    pass
                else:
                    raise AssertionError("Missing deadline on continuation")
            assert db.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == count
            w.query_all("pl", ["New"], fake_fetch, True, db)
            assert len(calls) == 1


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
