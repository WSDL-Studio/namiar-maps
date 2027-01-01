"""An optional atomic regional overlay. One bounded R2 object, with a range-readable index."""
from datetime import timedelta
import io
import json
import os
from pathlib import Path
import time
import re

import numpy as np
from PIL import Image

import motion
import publication
from publication import Store, digest, encode, iso, now, require, timestamp

KEY = "icon-eu/motion.bin"
HEADER = 65536
LIMIT = 16 * 1024 * 1024
HOUR = timedelta(hours=1)


def sources(sky, at):
    doc = sky["timeline"]
    base = doc["runTime"]
    require(sky["timelineRevision"] == doc["revision"] and sky["runTime"] == base
            and 0 <= (at-timestamp(base)).total_seconds() <= 23400, "stale paired timeline")
    hourly = {}
    for g in doc["runs"]:
        if g["runTime"] == base and g["segment"] == "hourly":
            for layer in g["layers"]:
                if layer["id"] in ("total", "snow", "rain"):
                    for f in layer["frames"]:
                        hourly.setdefault(f["validTime"], {})[layer["id"]] = f
    for row in sky["terms"]:
        t = row["validTime"]
        if row["runTime"] == base and t in hourly:
            hourly[t].update({k: row[k] for k in ("cloudCover", "cloudDepth") if k in row})
    return [(timestamp(t), refs) for t, refs in sorted(hourly.items())
            if at.replace(minute=0, second=0, microsecond=0) <= timestamp(t) <= at + 25*HOUR
            and {"total", "rain", "snow", "cloudCover"} <= refs.keys()]


def read_frame(store, name, ref):
    sha = ref["sha256"]
    require(re.fullmatch("[0-9a-f]{64}", sha) and ref["path"] == f"frames/{sha}.png" and 0 < ref["size"] <= 524288, "bad reference")
    cache = Path(os.environ["RUNNER_TEMP"]) / "icon-regional" / sha
    key = ("icon-eu/sky/" if name.startswith("cloud") else "icon-eu/") + ref["path"]
    raw = cache.read_bytes() if cache.is_file() else store.get(key)[0]
    require(raw and len(raw) == ref["size"] and digest(raw) == sha, "corrupt source")
    with Image.open(io.BytesIO(raw)) as im:
        require(im.mode == "L" and im.size == (464, 480), "wrong regional grid")
        return np.array(im)


def pack(sky, pairs, at, read):
    payload = bytearray()
    entries, offsets = [], {}
    left = None
    for (a, before), (b, after) in zip(pairs, pairs[1:]):
        if b-a != HOUR or b <= at or b > at+25*HOUR:
            left = None
            continue
        if left is None:
            left = {k: read(k, f) for k, f in before.items()}
        right = {k: read(k, f) for k, f in after.items()}
        for minute, images in motion.moved(left, right, 4 if a < at+12*HOUR else 2):
            t = a + HOUR*minute/60
            if t <= at or t > at+24*HOUR or (t > at+12*HOUR and minute != 30):
                continue
            fields = {}
            for name, raw in images.items():
                sha = digest(raw)
                if sha not in offsets:
                    offsets[sha] = [HEADER+len(payload), len(raw), sha]
                    payload.extend(raw)
                fields[name] = offsets[sha]
            entries.append([iso(t), fields])
        left = right
    require(0 < len(entries) <= 48 and HEADER+len(payload) <= LIMIT, "empty or oversized motion pack")
    index = encode(dict(version=1, runTime=sky["runTime"], timelineRevision=sky["timelineRevision"],
                        skyRevision=sky["revision"], terms=entries))
    require(len(index) <= HEADER, "oversized motion index")
    return index.ljust(HEADER) + payload


def main():
    require(os.getenv("ICON_MOTION_R2_DEV") == "true", "motion disabled")
    publication.ROOT = "dev/weather/regional/"
    store = Store("icon-eu")
    raw, tag = store.get("icon-eu/sky/manifest.json")
    sky = json.loads(raw)
    at = now()
    started = time.monotonic()
    key = publication.ROOT + KEY
    options = dict(IfNoneMatch="*")
    try:
        prior = store.s3.head_object(Bucket=publication.BUCKET, Key=key)
        if prior["Metadata"].get("sky") == sky["revision"]:
            print("Motion already published")
            return
        options = dict(IfMatch=prior["ETag"])
    except store.s3.exceptions.ClientError as error:
        if error.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
    data = pack(sky, sources(sky, at), at, lambda name, ref: read_frame(store, name, ref))
    require(store.get("icon-eu/sky/manifest.json")[1] == tag and
            (now()-timestamp(sky["runTime"])).total_seconds() <= 23400, "superseded motion")
    store.s3.put_object(Bucket=publication.BUCKET, Key=key, ContentType="application/octet-stream",
                        Metadata={"sky": sky["revision"]}, Body=data, **options)
    with store.s3.get_object(Bucket=publication.BUCKET, Key=key)["Body"] as stream:
        require(stream.read(LIMIT+1) == data, "motion verification failed")
    print("Verified regional motion", len(json.loads(data[:HEADER])["terms"]), "terms", len(data),
          "bytes in", round(time.monotonic()-started, 1), "seconds")


if __name__ == "__main__":
    main()
