"""Watcher zamknięć szlaków (co 3 h w GitHub Actions, repozytorium publiczne – minuty bez limitu).

Pyta Overpass tylko o tagi dróg szlaków z zakazem wejścia (access/foot, także :conditional) w pasmach z regions.json –
bez geometrii, kilka KB na pasmo. Odcisk (id drogi + tagi zakazu) porównuje z poprzednim przebiegiem
(closures-watch.json w wydaniu „latest”). Gdy coś się zmieniło, uruchamia akcję poi-data w MudNavProd (sekret
PROD_DISPATCH_TOKEN), która buduje closures.tsv z wyciągu OSM – jedno źródło zamknięć dla aplikacji, zawsze te same reguły.

Ochrona minut prywatnego MudNavProd: najwyżej jedno uruchomienie na COOLDOWN_H i MAX_PER_WEEK w tygodniu; zmiana
w czasie przerwy czeka („pending”) i idzie przy pierwszej okazji. Tygodniowa budowa poi-data nowsza niż zmiana kasuje
oczekiwanie. Pasmo, którego Overpass nie oddał, zachowuje poprzedni odcisk – awaria Overpass nie jest „zmianą”.

Wyjście: closures-watch.json (nowy stan) i w $GITHUB_OUTPUT dispatch=true|false, reason=…
"""
import datetime, json, os, sys, time, urllib.parse

from common import http_get, log

UA = "Namiar-closures-watch/1.0 (+https://github.com/blue-samirai-141/mudnav-maps)"
KEYS = ("access", "foot", "access:conditional", "foot:conditional")
CLOSED = ("no", "private")
COOLDOWN_H = 20
MAX_PER_WEEK = 4
STATE = "closures-watch.json"
POI_MANIFEST = "https://github.com/blue-samirai-141/mudnav-maps/releases/download/poi-data/poi-data.json"


def relevant(t):
    """Te same zakazy co tools/safety.py i ClosureRules w aplikacji (no/private albo warunek czasowy)."""
    if any(k.endswith(":conditional") for k in t if k.startswith(("access", "foot"))):
        return True
    return t.get("access") in CLOSED or t.get("foot") in CLOSED


def entries(elements):
    """Odcisk pasma: posortowane „w<id> klucz=wartość|…” dla dróg z zakazem. Geometria i nazwa nie mają znaczenia."""
    out = set()
    for el in elements:
        if el.get("type") != "way":
            continue
        t = el.get("tags", {})
        if not relevant(t):
            continue
        out.add(f"w{el['id']} " + "|".join(f"{k}={t[k]}" for k in KEYS if k in t))
    return sorted(out)


def diff(prev, cur):
    """(dodane, usunięte) wpisy – zmiana tagów drogi to jedno i drugie."""
    p, c = set(prev), set(cur)
    return sorted(c - p), sorted(p - c)


def parse_time(s):
    try:
        return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%MZ").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def fmt(t):
    return t.strftime("%Y-%m-%dT%H:%MZ")


def decide(state, ranges_now, now, poi_version, poi_has_closures):
    """
    Czysta decyzja (testowana): state – poprzedni stan albo None; ranges_now – {pasmo: wpisy albo None (Overpass nie
    oddał)}; poi_version – wersja ostatniej budowy poi-data (czas UTC); poi_has_closures – czy wydanie ma closures.tsv.
    Zwraca (dispatch, powód, nowy stan).
    """
    first = state is None
    state = dict(state or {})
    prev_ranges = state.get("ranges", {})
    ranges = {}
    changes = []
    for rid, cur in ranges_now.items():
        if cur is None:  # awaria Overpass – zostaje poprzedni odcisk
            if rid in prev_ranges:
                ranges[rid] = prev_ranges[rid]
            continue
        ranges[rid] = cur
        if rid in prev_ranges:
            added, removed = diff(prev_ranges[rid], cur)
            if added or removed:
                changes.append(f"{rid}: +{len(added)} −{len(removed)}")
    state["ranges"] = ranges
    state["checked"] = fmt(now)

    pending = parse_time(state.get("pending_since"))
    built = parse_time(poi_version)
    if pending and built and built >= pending:
        pending = None  # zwykła budowa po zmianie już ją objęła
    reason = ""
    if changes and not first:
        pending = pending or now
        reason = "zmiana zamknięć: " + ", ".join(changes)
    elif not poi_has_closures:
        pending = pending or now
        reason = "w wydaniu poi-data brak closures.tsv"
    elif pending:
        reason = "zaległa zmiana z " + fmt(pending)

    dispatched = [t for t in (parse_time(x) for x in state.get("dispatched", [])) if t and now - t < datetime.timedelta(days=7)]
    go = False
    if pending:
        if dispatched and now - max(dispatched) < datetime.timedelta(hours=COOLDOWN_H):
            reason += f" – czeka (przerwa {COOLDOWN_H} h)"
        elif len(dispatched) >= MAX_PER_WEEK:
            reason += f" – czeka (limit {MAX_PER_WEEK} na tydzień)"
        else:
            go = True
            dispatched.append(now)
            pending = None
    state["dispatched"] = [fmt(t) for t in sorted(dispatched)]
    if pending:
        state["pending_since"] = fmt(pending)
    else:
        state.pop("pending_since", None)
    return go, reason, state


def overpass(endpoints, bbox):
    s, w, n, e = bbox
    q = f"""[out:json][timeout:120];
rel[route~"^(hiking|foot)$"]({s},{w},{n},{e})->.r;
way(r.r)[~"^(access|foot)(:conditional)?$"~"."]({s},{w},{n},{e});
out tags;"""
    for attempt in range(2):
        for ep in endpoints:
            try:
                return json.loads(http_get(ep, timeout=180, ua=UA, data=urllib.parse.urlencode({"data": q}).encode()).decode("utf-8"))
            except Exception as ex:
                log("overpass", ep, "próba", attempt + 1, "błąd:", ex)
                time.sleep(10)
        time.sleep(30)
    return None


def poi_manifest():
    try:
        m = json.loads(http_get(POI_MANIFEST, timeout=60, ua=UA).decode("utf-8"))
        return m.get("version"), "closures.tsv" in m.get("files", {})
    except Exception as ex:
        log("brak opisu poi-data:", ex)
        return None, True  # bez opisu nie zgadujemy – brak pliku nie jest powodem do budowy


def main():
    cfg = json.load(open("regions.json", encoding="utf-8"))
    src = json.load(open("sources.json", encoding="utf-8"))
    state = None
    if os.path.exists(STATE) and os.path.getsize(STATE) > 0:
        try:
            state = json.load(open(STATE, encoding="utf-8"))
        except ValueError as ex:
            log("stan nieczytelny – zaczynam od nowa:", ex)
    now = datetime.datetime.now(datetime.timezone.utc).replace(second=0, microsecond=0)
    ranges_now = {}
    for r in cfg["ranges"]:
        data = overpass(src["overpass"], r["bbox"])
        ranges_now[r["id"]] = None if data is None else entries(data.get("elements", []))
        log(r["id"], "zakazy:", "brak odpowiedzi" if data is None else len(ranges_now[r["id"]]))
        time.sleep(5)
    if all(v is None for v in ranges_now.values()) and state is None:
        log("Overpass niedostępny i brak stanu – nic nie robię")
        return 1
    version, has_closures = poi_manifest()
    go, reason, new_state = decide(state, ranges_now, now, version, has_closures)
    json.dump(new_state, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    log("decyzja:", "URUCHOM poi-data" if go else "bez budowy", "–", reason or "bez zmian")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"dispatch={'true' if go else 'false'}\nreason={reason.replace(chr(10), ' ')}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
