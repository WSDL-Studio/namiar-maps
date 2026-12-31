"""Publish the optional EUMETSAT cloud mask to its own DEV prefix after LI succeeds."""
from hashlib import sha256
import json
import logging
import os
import re
import time

from decode import iso, require
import inspect_clm as clm
from publish_li import Weather, download, encode, stamp, MAX_INDEX

PREFIX = "dev/weather/clouds/fci/"
INDEX = PREFIX + "manifest.json"
GRID = dict(projection="aeqd", lat0=52.3469, lon0=19.0926, radius=6370997,
            x0=-461757.9, y0=463927.4, dx=2308.804, dy=2319.6104,
            width=400, height=400, encoding="cloud-mask-v1")
MAX_PNG = 524288
FRESH = 1320
DELAYED = 1920
WINDOW = 10800


def previous_index(data):
    if data is None:
        return [], (0, 0)
    require(0 < len(data) <= MAX_INDEX, "invalid cloud index size")
    doc = json.loads(data)
    layer, = doc["layers"]
    require(doc["schemaVersion"] == 2 and doc["source"] == clm.COLLECTION and doc["previewOnly"] is True
            and layer["grid"] == GRID and layer["id"] == "fci-clm", "wrong cloud history")
    frames = layer["frames"]
    require(1 <= len(frames) <= 18, "invalid history length")
    end = 0
    for frame in frames:
        t = stamp(frame["windowEnd"])
        digest = frame["sha256"]
        require(t > end and t % 600 == 0 and frame["observedAt"] == iso(t) == frame["windowEnd"]
                and frame["windowStart"] == iso(t - 600) and 0 < frame["size"] <= MAX_PNG
                and re.fullmatch("[0-9a-f]{64}", digest) and frame["path"] == f"frames/{digest}.png",
                "invalid cloud history")
        end = t
    updated = stamp(doc["catalogUpdatedAt"])
    require(end <= updated <= stamp(doc["publishedAt"]) and end - stamp(frames[0]["windowEnd"]) < WINDOW,
            "invalid cloud chronology")
    return frames, (end, updated)


def manifest(frames, end, updated, now):
    require(0 <= now - end <= DELAYED, "expired cloud scan")
    year = iso(end)[:4]
    en = dict(attribution=f"Contains modified EUMETSAT Meteosat data {year}",
              changes="Regional crop, reprojection and cloud mask recoding")
    pl = dict(attribution=f"Zawiera zmodyfikowane dane EUMETSAT Meteosat z {year} r.",
              changes="Wycinek regionalny, zmiana odwzorowania i kodowania maski chmur")
    fresh = now - end <= FRESH
    layer = dict(id="fci-clm", kind="cloud_mask", product="FCI-2-CLM", quantity="CLM", unit="class",
                 cadenceSeconds=600, windowSeconds=WINDOW, expectedFrames=18,
                 maxLagSeconds=FRESH, maxDelayedSeconds=DELAYED, status="ok" if fresh else "stale",
                 fresh=fresh, grid=GRID, frames=frames)
    return encode(dict(schemaVersion=2, previewOnly=True, source=clm.COLLECTION,
                       sourceUrl="https://data.eumetsat.int/product/" + clm.COLLECTION,
                       license="https://creativecommons.org/licenses/by/4.0/", **en,
                       translations=dict(en=en, pl=pl), publishedAt=iso(now),
                       catalogUpdatedAt=iso(updated), layers=[layer]))


def publish(store, get=clm.catalog, fetch=download, clock=time.time):
    started = time.monotonic()
    previous, etag = store.get(INDEX)
    frames, prior = previous_index(previous)
    times = [time.perf_counter()]
    candidate = clm.latest(get(), clock())
    times.append(time.perf_counter())
    end, updated = candidate[:2]
    require(end % 600 == 0, "unexpected cadence")
    if (end, updated) <= prior:
        return "CLM unchanged " + iso(prior[0])
    detail = []
    image, report = clm.convert(candidate, fetch, times, clock, detail=detail)
    require(0 < len(image) <= MAX_PNG and sum(report["unknownClearCloud"]) == GRID["width"] * GRID["height"], "bad PNG")
    digest = sha256(image).hexdigest()
    path = f"frames/{digest}.png"
    name = PREFIX + path
    if store.get(name)[0] is None:
        store.put(name, image, content_type="image/png")
    require(store.get(name)[0] == image, "cloud frame readback failed")
    history = [f for f in frames if end - WINDOW < stamp(f["windowEnd"]) < end]
    history.append(dict(path=path, size=len(image), sha256=digest, platform=clm.ID.fullmatch(candidate[2])[1],
                        windowStart=iso(end - 600),
                        windowEnd=iso(end), observedAt=iso(end)))
    # Optional sibling image, atomically paired by the parent frame. Keep the legacy mask intact.
    if detail and time.monotonic() - started < 35:
        try:
            raw = detail[0]
            key = sha256(raw).hexdigest()
            relative = f"frames/{key}.png"
            if store.get(PREFIX + relative)[0] is None:
                store.put(PREFIX + relative, raw, content_type="image/png")
            require(store.get(PREFIX + relative)[0] == raw, "detail verification failed")
            history[-1]["detail"] = dict(path=relative, sha256=key, size=len(raw))
            report["detailBytes"] = len(raw)
        except Exception:
            print("::warning::CLM detail unavailable, retaining standard mask")
    body = manifest(history, end, updated, clock())
    previous_index(body)
    require(time.monotonic() - started < 50, "insufficient time for manifest")
    store.put(INDEX, body, etag)
    require(store.get(INDEX)[0] == body, "cloud index readback failed")
    report.update(frames=len(history), publicationAgeSeconds=round(clock() - end),
                  publishMs=round((time.monotonic() - started) * 1000))
    return "CLM verified " + json.dumps(report, sort_keys=True)


def dual(store, publisher, catalog):
    """Reuse the exact catalog and ZIP on both grids. Do not mix the histories."""
    from functools import lru_cache

    global GRID, INDEX, PREFIX
    original = GRID, INDEX, PREFIX, clm.SIZE
    fetch = lru_cache(maxsize=1)(download)
    get = lru_cache(maxsize=1)(catalog)
    try:
        for regional in (False, True):
            if regional:
                GRID = dict(GRID, width=464, height=480, x0=-609521.356)
                clm.SIZE = (GRID["height"], GRID["width"])
                PREFIX = "dev/weather/regional/clouds/fci/"
                INDEX = PREFIX + "manifest.json"
            result = publisher(store, get=get, fetch=fetch)
            if result:
                print(result)
    finally:
        GRID, INDEX, PREFIX, clm.SIZE = original
        fetch.cache_clear()


def enabled(env):
    return (env.get("GITHUB_REPOSITORY") == "WSDL-Studio/namiar-maps"
            and env.get("GITHUB_REF") == "refs/heads/main" and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
            and env.get("FCI_CLM_DEV") == env.get("LI_DEV") == "true" and not env.get("LI_INSPECT_PRODUCT"))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        require(enabled(os.environ), "disabled")
        require(os.getenv("EUMDAC_USER") and os.getenv("EUMDAC_PW"), "missing credentials")
        dual(Weather(), publish, clm.catalog)
    except Exception as exc:
        # Keep upstream responses, URLs and credentials out of public logs.
        raise SystemExit("Cloud publication failed: " + type(exc).__name__) from None
