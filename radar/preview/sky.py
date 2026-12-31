"""Optional DEV forecasts on the exact ICON-EU timeline. No cell extrapolation."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
import time

import numpy as np
from PIL import Image

import icon
import timeline
from publication import Store, current, digest, encode, frame, iso, now, require, timestamp

FIELDS = {"cloudCover": "CLCT", "weatherCode": "WW", "cloudDepth": "CLDEPTH"}


def terms(doc, at):
    base = timestamp(doc["runTime"])
    require(doc["schemaVersion"] == 3 and 0 <= (at-base).total_seconds() <= timeline.MAX_AGE, "expired timeline")
    wanted = set()
    for g in doc["runs"]:
        run = timestamp(g["runTime"])
        tail = g["segment"] == "extended"
        if run != (base - (base.hour % 6)*icon.HOUR if tail else base):
            continue
        if tail and (at-run).total_seconds() > timeline.TAIL_AGE:
            continue
        for f in g["layers"][0]["frames"]:
            valid = timestamp(f["validTime"])
            if valid <= at or (tail and valid <= base + 48*icon.HOUR):
                continue
            lead, rem = divmod(valid-run, icon.HOUR)
            require(not rem and (51 <= lead <= 72 and lead % 3 == 0 if tail else 1 <= lead <= 48), "wrong term")
            wanted.add((run, lead))
    require(0 < len(wanted) <= 56, "missing or excessive terms")
    return sorted(wanted, key=lambda pair: pair[0]+pair[1]*icon.HOUR)


def raster(name, values):
    require(values.shape == (icon.GRID["height"], icon.GRID["width"]) and np.isfinite(values).all(), "bad grid")
    if name == "cloudDepth":
        values = values * 100
    require(values.min() >= 0 and values.max() <= (99 if name == "weatherCode" else 100), "bad range")
    if name == "weatherCode":
        require(np.equal(values, np.rint(values)).all(), "noninteger weather code")
    out = io.BytesIO()
    Image.fromarray((np.rint(values)+1).astype(np.uint8)).save(out, format="PNG", optimize=True)
    return out.getvalue()


def build(doc, at, read, prior=None):
    wanted = terms(doc, at)
    # Reuse the long-cycle tail only for exactly matching run and valid times.
    prior_rows = {(r["runTime"], r["validTime"]): r for r in (prior or {}).get("terms", [])}
    idx = None
    files, rows = {}, []

    def data(run, field, lead):
        return icon.decode(read(run, field, lead), field, lead, run)

    def convert(item):
        run, lead, name, row = item
        try:
            return raster(name, data(run, FIELDS[name], lead)[idx])
        except Exception:
            if name != "cloudDepth":
                raise
            return None

    tasks = []
    for run, lead in wanted:
        key = iso(run), iso(run + lead*icon.HOUR)
        row = dict(prior_rows.get(key, dict(runTime=key[0], validTime=key[1])))
        tasks.extend((run, lead, k, row) for k in FIELDS if k not in row)
        rows.append(row)
    if tasks:
        idx = icon.target(*(data(tasks[0][0], k, 0) for k in ("CLAT", "CLON")))
        # Bound concurrency across terms, not per field. Never block core sky data on bad depth.
        with ThreadPoolExecutor(4) as pool:
            for (_, _, name, row), raw in zip(tasks, pool.map(convert, tasks)):
                if raw is not None:
                    row[name] = frame(raw, "png", files)
    return rows, files


def main():
    require(os.getenv("ICON_SKY_R2_DEV") == "true", "disabled")
    started = time.monotonic()
    base = Store("icon-eu")
    raw, _ = base.get(base.prefix + timeline.KEY)
    doc = json.loads(raw)
    sky = Store("icon-eu")
    sky.prefix += "sky/"
    previous, tag = current(sky)
    if previous:
        require(previous["schemaVersion"] == 1 and previous["model"] == "ICON-EU" and
                timestamp(previous["runTime"]) <= timestamp(doc["runTime"]), "invalid previous model")
        if previous["timelineRevision"] == doc["revision"] and "timeline" in previous:
            print("Sky already verified")
            return

    rows, files = build(doc, now(), lambda r, k, h: icon.get(icon.url(r, k) + f"PT{h:03d}H00M.grib2"), previous)
    refs = {r[k]["path"]: r[k] for r in rows for k in FIELDS if k in r}
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda f: sky.verify(f, files), refs.values()))
    at = now()
    rows = [r for r in rows if timestamp(r["validTime"]) > at]
    require(rows and current(base)[0]["revision"] == doc["baseRevision"] and
            base.get(base.prefix + timeline.KEY)[0] == raw, "timeline changed or expired")
    terms(doc, at)
    index = dict(schemaVersion=1, model="ICON-EU", previewOnly=True, synthetic=False, label="TEST",
                 runTime=doc["runTime"], timelineRevision=doc["revision"], generatedAt=iso(at), terms=rows)
    # The single conditional write switches the v4 timeline and its aligned sky together.
    # No raster copies or extended TTL. Keep the public v3 timeline independent.
    index["timeline"] = doc
    if len(encode(index)) > 262000:
        del index["timeline"]
        print("::warning::Oversize paired timeline, using direct revision matching")
    index["revision"] = digest(encode(index))
    body = encode(index)
    require(len(body) <= 262144, "oversize sky index")
    sky.put("manifest.json", body, tag)
    require(current(sky)[0] == index, "sky verification failed")
    print("Depth terms", sum("cloudDepth" in r for r in rows), "index bytes", len(body))
    print("Verified forecast sky", len(rows), "terms", len(files), "new rasters", sum(map(len, files.values())),
          "bytes in", round(time.monotonic()-started, 1), "seconds")


if __name__ == "__main__":
    import regional
    regional.dual(main, icon)
