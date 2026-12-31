"""Bounded DEV timeline of already published forecasts and optional longer horizons."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import time

import icon
from icon import HOUR
from publication import Store, current, digest, encode, iso, now, require, timestamp

KEY = "timeline.json"
MAX_AGE = 23400
TAIL_AGE = 34200


def group(doc, segment, published):
    return dict(segment=segment, runTime=doc["runTime"], publishedAt=published, layers=doc["layers"])


def select(groups, at):
    """Retain the newest eligible complete set per hour, plus one independent long-cycle tail."""
    winners = {}
    for i, g in enumerate(groups):
        r, published = timestamp(g["runTime"]), timestamp(g["publishedAt"])
        require(r <= published <= at, "invalid publication time")
        layers = g["layers"]
        require([l["id"] for l in layers] == list(icon.FIELDS), "incomplete fields")
        tail = g["segment"] == "extended"
        for j, f in enumerate(layers[0]["frames"]):
            t = timestamp(f["validTime"])
            require(all(l["frames"][j]["validTime"] == f["validTime"] and
                        l["frames"][j]["runTime"] == g["runTime"] for l in layers), "mixed terms")
            if published > t or t < at.replace(minute=0, second=0, microsecond=0)-24*HOUR:
                continue
            if tail and (t <= at or (at-r).total_seconds() > TAIL_AGE):
                continue
            key = tail, t
            if key not in winners or r > winners[key][0]:
                winners[key] = r, i, j
    result = []
    for i, g in enumerate(groups):
        keep = sorted(j for _, index, j in winners.values() if index == i)
        if keep:
            result.append({**g, "layers": [{**l, "frames": [l["frames"][j] for j in keep]} for l in g["layers"]]})
    return result


def commit(store, base, old, tag, additions):
    at = now()
    icon.check(base)
    runs = select((old or {}).get("runs", []) + additions, at)
    if old and old["runs"] == runs and old["baseRevision"] == base["revision"]:
        return old, tag
    doc = {k: v for k, v in base.items() if k not in ("revision", "layers")}
    doc.update(schemaVersion=3, runs=runs, historyHours=24, frameBase="timeline/", generatedAt=iso(at),
               maxExtendedRunAgeSeconds=TAIL_AGE, baseRevision=base["revision"])
    doc["revision"] = digest(encode(doc))
    raw = encode(doc)
    require(len(raw) <= 262144 and len(runs) <= 32, "oversize timeline")
    require(current(store)[0]["revision"] == base["revision"], "superseded base")
    store.put(KEY, raw, tag)
    check, tag = store.get(store.prefix + KEY)
    require(check == raw, "timeline readback failed")
    print("Verified timeline", len(raw), "bytes", len(runs), "groups")
    return doc, tag


def missing(runs, run, end):
    return not any(g["runTime"] == iso(run) and
                   any(timestamp(f["validTime"]) == run + end*HOUR for f in g["layers"][0]["frames"])
                   for g in runs)


def main():
    require(os.getenv("ICON_HISTORY_R2_DEV") == "true", "disabled")
    store = Store("icon-eu")
    base, _ = current(store)
    require(base, "missing base")
    icon.check(base)
    raw, tag = store.get(store.prefix + KEY)
    old = json.loads(raw) if raw else None
    if old:
        require(old["schemaVersion"] == 3 and timestamp(old["runTime"]) <= timestamp(base["runTime"]),
                "invalid prior timeline")
    doc, tag = commit(store, base, old, tag, [group(base, "hourly", base["generatedAt"])])
    if os.getenv("ICON_EXTENDED_R2_DEV") != "true":
        return
    run = timestamp(base["runTime"])
    long_run = run - (run.hour % 6)*HOUR
    for start, r, segment, limit in [(24, run, "hourly", MAX_AGE), (48, long_run, "extended", TAIL_AGE)]:
        end = start + 24
        if not missing(doc["runs"], r, end) or (now()-r).total_seconds() > limit:
            continue
        if start == 48 and missing(doc["runs"], run, 48):
            break
        if any(f"PT{end:03d}H00M.grib2".encode() not in icon.get(icon.url(r, k)) for k in icon.ACC + icon.WIND):
            print("Waiting for complete horizon", iso(r), end)
            break
        started = time.monotonic()
        part, files = icon.build(r, lambda k, h: icon.get(icon.url(r, k) + f"PT{h:03d}H00M.grib2"), start, end)
        refs = {f["path"]: f for layer in part["layers"] for f in layer["frames"]}
        with ThreadPoolExecutor(5) as pool:
            list(pool.map(lambda f: store.verify(f, files), refs.values()))
        require((now()-r).total_seconds() <= limit, "expired range")
        doc, tag = commit(store, base, doc, tag, [group(part, segment, iso(now()))])
        print("Verified extension", iso(r), end, len(files), sum(map(len, files.values())),
              "bytes in", round(time.monotonic()-started, 1), "seconds")


if __name__ == "__main__":
    import regional
    regional.dual(main, icon)
