"""Check trail access restrictions in Overpass every three hours.

For each mountain range in regions.json and each area in EXTRA_AREAS, compare
way IDs and access tags with the snapshot in the latest release. Keep the
previous snapshot for any range that Overpass fails to return.

The private consumer reads request timestamps from dispatched in
closures-watch.json. Only a newer poi-data release confirms a rebuild.
COOLDOWN_H and MAX_PER_WEEK limit requests. Changes that arrive during the
cooldown remain pending until the next eligible run or a newer build.

Write the updated snapshot and report dispatch and reason via GITHUB_OUTPUT.
"""
import datetime, json, os, sys, time, urllib.parse

from common import http_get, log

UA = "Namiar-closures-watch/1.0 (+https://github.com/WSDL-Studio/namiar-maps)"
KEYS = ("access", "foot", "access:conditional", "foot:conditional")
CLOSED = ("no", "private")
COOLDOWN_H = 20
MAX_PER_WEEK = 4
STATE = "closures-watch.json"
# Watched for closures only. An entry in regions.json would also add an offline map package and start a map build.
# Boxes are [south, west, north, east], as in regions.json.
EXTRA_AREAS = [
    {"id": "slovensky-raj", "bbox": [48.82, 20.2, 49.0, 20.6]},
]
POI_MANIFEST = "https://github.com/WSDL-Studio/namiar-maps/releases/download/poi-data/poi-data.json"


def areas(cfg):
    """Return every area to watch: the mountain ranges with maps and EXTRA_AREAS."""
    return cfg["ranges"] + EXTRA_AREAS


def relevant(t):
    """Match access restrictions handled by tools/safety.py and ClosureRules."""
    if any(k.endswith(":conditional") for k in t if k.startswith(("access", "foot"))):
        return True
    return t.get("access") in CLOSED or t.get("foot") in CLOSED


def entries(elements):
    """Return sorted way IDs and restriction tags, ignoring names and geometry."""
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
    """Return added and removed entries. A tag change appears in both lists."""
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
    """Return the rebuild decision, reason and updated state without side effects.

    An unavailable range has a value of None in ranges_now. poi_version is
    the UTC build time and poi_has_closures indicates whether closures.tsv exists.
    """
    first = state is None
    state = dict(state or {})
    prev_ranges = state.get("ranges", {})
    ranges = {}
    changes = []
    for rid, cur in ranges_now.items():
        if cur is None:  # Keep the last snapshot if Overpass fails.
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
        pending = None  # A newer build already covers the change.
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
                log("overpass", ep, "attempt", attempt + 1, "error:", ex)
                time.sleep(10)
        time.sleep(30)
    return None


def poi_manifest():
    try:
        m = json.loads(http_get(POI_MANIFEST, timeout=60, ua=UA).decode("utf-8"))
        return m.get("version"), "closures.tsv" in m.get("files", {})
    except Exception as ex:
        log("Could not load the poi-data manifest:", ex)
        return None, True  # A failed lookup does not prove that the file is missing.


def main():
    cfg = json.load(open("regions.json", encoding="utf-8"))
    src = json.load(open("sources.json", encoding="utf-8"))
    state = None
    if os.path.exists(STATE) and os.path.getsize(STATE) > 0:
        try:
            state = json.load(open(STATE, encoding="utf-8"))
        except ValueError as ex:
            log("Unreadable snapshot, starting over:", ex)
    now = datetime.datetime.now(datetime.timezone.utc).replace(second=0, microsecond=0)
    ranges_now = {}
    for r in areas(cfg):
        data = overpass(src["overpass"], r["bbox"])
        ranges_now[r["id"]] = None if data is None else entries(data.get("elements", []))
        log(r["id"], "restrictions:", "no response" if data is None else len(ranges_now[r["id"]]))
        time.sleep(5)
    if all(v is None for v in ranges_now.values()) and state is None:
        log("Overpass is unavailable and there is no previous snapshot. Stopping.")
        return 1
    version, has_closures = poi_manifest()
    go, reason, new_state = decide(state, ranges_now, now, version, has_closures)
    json.dump(new_state, open(STATE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    log("Decision:", "request a poi-data rebuild" if go else "skip rebuild", "–", reason or "no changes")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"dispatch={'true' if go else 'false'}\nreason={reason.replace(chr(10), ' ')}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
