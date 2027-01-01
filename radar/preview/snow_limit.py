"""Optional regional DEV snow limit from the same DWD runs as precipitation."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
import time

import numpy as np
from PIL import Image

import icon
import publication
from publication import Store, digest, encode, iso, now, require, timestamp
from timeline import MAX_AGE, TAIL_AGE

KEY = "icon-eu/snow-limit.bin"
HEADER = 16384
LIMIT = 8000000
HOUR = icon.HOUR


def terms(doc, at):
    base = timestamp(doc["runTime"])
    require(doc["schemaVersion"] == 3 and 0 <= (at-base).total_seconds() <= MAX_AGE,
            "stale or invalid timeline")
    first = at.replace(minute=0, second=0, microsecond=0)-3*HOUR
    selected = {}
    for group in doc["runs"]:
        run = timestamp(group["runTime"])
        tail = group["segment"] == "extended"
        for frame in group["layers"][0]["frames"]:
            valid = timestamp(frame["validTime"])
            lead = (valid-run)//HOUR
            require(valid == run + lead*HOUR and group["runTime"] == frame["runTime"] and
                    run <= base and 1 <= lead <= 72, "invalid term")
            if valid < first:
                continue
            if tail:
                if lead <= 48 or lead % 3 or (at-run).total_seconds() > TAIL_AGE:
                    continue
            elif lead > 48:
                continue
            if valid not in selected or run > selected[valid]:
                selected[valid] = run
    require(0 < len(selected) <= 64, "invalid snow term count")
    return [(selected[t], t) for t in sorted(selected)]


def png(values):
    # Keep zero metres distinct from an absent DWD value.
    valid = np.isfinite(values) & (values >= -500) & (values <= 5850)
    out = np.zeros(values.shape, np.uint8)
    out[valid] = 1 + np.rint((values[valid]+500)/25).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(out).save(buf, format="PNG")
    return buf.getvalue()


def read(run, name, lead):
    raw = icon.get(icon.url(run, name) + f"PT{lead:03d}H00M.grib2")
    return icon.decode(raw, name, lead, run)


def previous(raw, base):
    cache = {}
    if raw:
        index = json.loads(raw[:HEADER])
        require(index["version"] == 1 and timestamp(index["runTime"]) <= base, "newer snow pack")
        for r, t, offset, size, sha in index["terms"]:
            image = raw[offset:offset+size]
            require(len(image) == size and digest(image) == sha, "invalid cached snow frame")
            cache[timestamp(r), timestamp(t)] = image
    return cache


def pack(doc, frames):
    payload = bytearray()
    entries = []
    for (run, valid), image in sorted(frames.items(), key=lambda item: item[0][1]):
        require(0 < len(image) <= 262144, "invalid snow frame")
        entries.append([iso(run), iso(valid), HEADER+len(payload), len(image), digest(image)])
        payload.extend(image)
    header = encode(dict(version=1, runTime=doc["runTime"], timelineRevision=doc["revision"], terms=entries))
    require(0 < len(entries) <= 64 and len(header) <= HEADER and HEADER+len(payload) <= LIMIT,
            "invalid snow pack")
    return header.ljust(HEADER) + payload


def main():
    require(os.getenv("ICON_SNOW_LIMIT_R2_DEV") == "true", "snow limit disabled")
    publication.ROOT = "dev/weather/regional/"
    store = Store("icon-eu")
    started = time.monotonic()
    raw, tag = store.get("icon-eu/timeline.json")
    doc = json.loads(raw)
    base = timestamp(doc["runTime"])
    wanted = terms(doc, now())
    old, etag = store.get(KEY)
    cache = previous(old, base)
    if all(k in cache for k in wanted):
        print("Snow limit already published")
        return
    icon.GRID = dict(icon.GRID, x0=-609521.356, width=464, height=480)
    idx = icon.target(*(read(base, k, 0) for k in ("CLAT", "CLON")))

    def fetch(term):
        if term in cache:
            return cache[term]
        run, valid = term
        try:
            return png(read(run, "SNOWLMT", (valid-run)//HOUR)[idx])
        except OSError:
            print("::warning::Snow level unavailable", iso(run), iso(valid))
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        frames = {k: v for k, v in zip(wanted, pool.map(fetch, wanted)) if v}
    require(any(r == base and t >= now() for r, t in frames) and len(frames)*10 >= 9*len(wanted),
            "insufficient snow coverage")
    data = pack(doc, frames)
    require(store.get("icon-eu/timeline.json")[1] == tag and
            (now()-base).total_seconds() <= MAX_AGE, "superseded snow pack")
    options = dict(IfMatch=etag) if etag else dict(IfNoneMatch="*")
    store.s3.put_object(Bucket=publication.BUCKET, Key=publication.ROOT+KEY,
                        ContentType="application/octet-stream", Body=data, **options)
    require(store.get(KEY)[0] == data, "snow readback failed")
    print("Verified regional snow limit", len(frames), "terms", len(data),
          "bytes in", round(time.monotonic()-started, 1), "seconds")


if __name__ == "__main__":
    main()
