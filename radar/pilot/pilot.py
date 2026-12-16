"""Read-only, bounded radar availability pilot. UTC, Python 3.12+."""
import argparse
import datetime as dt
import hashlib
import io
import json
import math
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

import h5py
import numpy as np
from pyproj import Proj

S3 = "https://s3.r1.cloud.eumetsat.int/openradar-24h/"
IMGW = "https://danepubliczne.imgw.pl/"
SRI_PATH = "pl/datastore/getfiledown/Oper/Polrad/Produkty/POLCOMP/COMPO_SRI.comp.sri/"
STATUS = "https://namiar-dev.ws-digitallab-studio.workers.dev/v1/weather/pl/radar/status.json"
POINTS = {
    "kasprowy": (19.9817, 49.232), "sniezka": (15.739, 50.736), "tarnica": (22.726, 49.074),
    "babia": (19.529, 49.573), "rysy": (20.088, 49.179), "gdansk": (18.64, 54.35),
    "warszawa": (21.006, 52.23), "krakow": (19.944, 50.06), "praha": (14.43, 50.08),
    "poprad": (20.3, 49.06), "bratislava": (17.1, 48.15),
}
PRODUCTS = ("DBZH", "RATE", "SRI")
FRESH = 600
LIMIT = 16 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp(s):
    return int(dt.datetime.strptime(s, "%Y%m%d%H%M").replace(tzinfo=dt.UTC).timestamp())


def get(url, status=False):
    req = Request(url, headers={"User-Agent": "Namiar-radar-pilot/1.0 (+https://github.com/WSDL-Studio/namiar-maps)"})
    try:
        response = urlopen(req, timeout=12)
    except HTTPError as exc:
        if not (status and exc.code == 503):
            raise
        response = exc
    with response:
        raw = response.read(LIMIT + 1)
        require(0 < len(raw) <= LIMIT, "invalid response size")
        return raw


def opera(now):
    today = dt.datetime.fromtimestamp(now, dt.UTC)
    days = [today]
    if today.hour == 0:
        days.append(today - dt.timedelta(days=1))
    found = {}
    for day in days:
        prefix = day.strftime("%Y/%m/%d/OPERA/COMP/")
        root = ET.fromstring(get(S3 + "?list-type=2&prefix=" + prefix))
        require(root.findtext("{*}IsTruncated") == "false", "incomplete S3 index")
        for item in root.findall("{*}Contents"):
            key = item.findtext("{*}Key", "")
            match = re.fullmatch(prefix + r"OPERA@(\d{8})T(\d{4})@0@(DBZH|RATE)\.h5", key)
            if not match or match[1] != day.strftime("%Y%m%d"):
                continue
            t, kind = stamp(match[1] + match[2]), match[3]
            if t <= now and t > found.get(kind, (0,))[0]:
                found[kind] = (t, S3 + key, item.findtext("{*}ETag"))
    return found


def imgw(now):
    entries = json.loads(get(IMGW + "api/data/product/id/COMPO_SRI.comp.sri"))
    rows = []
    for item in entries:
        name = item.get("file", "")
        if re.fullmatch(r"\d{16}dBR\.sri\.h5", name) and stamp(name[:12]) <= now:
            rows.append((stamp(name[:12]), IMGW + SRI_PATH + name, None))
    require(rows, "missing IMGW SRI")
    return max(rows)


def decode(raw, kind, expected):
    with h5py.File(io.BytesIO(raw)) as f:
        what = f["what"].attrs
        require(what["object"] == b"COMP", "not a composite")
        require((what["date"] + what["time"]).decode() == dt.datetime.fromtimestamp(
            expected, dt.UTC).strftime("%Y%m%d%H%M%S"), "ODIM timestamp mismatch")
        md = f["dataset1/what" if kind == "SRI" else "dataset1/data1/what"].attrs
        require(md["quantity"] == (b"DBZH" if kind == "DBZH" else b"RATE"), "wrong quantity")
        w = f["where"].attrs
        grid = f["dataset1/data1/data"]
        dims = {"SRI": (800, 800), "DBZH": (4400, 3800), "RATE": (2200, 1900)}
        require(grid.shape == dims[kind] == (w["ysize"], w["xsize"]), "unexpected grid")
        require(grid.dtype.kind in "fiu" and grid.dtype.itemsize <= 8, "bad dtype")
        projection = w["projdef"].decode()
        require(projection.startswith("+proj=aeqd " if kind == "SRI" else "+proj=laea "),
                "wrong projection")
        project = Proj(projection)
        west, north = project(w["UL_lon"], w["UL_lat"])
        dx, dy = float(w["xscale"]), float(w["yscale"])
        require(0 < dx <= 5000 and 0 < dy <= 5000, "invalid scale")
        gain, offset = float(md["gain"]), float(md["offset"])
        require(math.isfinite(gain) and gain > 0 and math.isfinite(offset), "bad scale")
        require(md["nodata"] != md["undetect"], "ambiguous markers")
        points = {}
        for name, pos in POINTS.items():
            x, y = project(*pos)
            i, j = math.floor((x - west) / dx), math.floor((north - y) / dy)
            if not (0 <= i < grid.shape[1] and 0 <= j < grid.shape[0]):
                continue
            value = grid[j, i]
            if np.isfinite(value) and value != md["nodata"]:
                points[name] = "undetect" if value == md["undetect"] else float(value) * gain + offset
        return points


def pick(frames, point, now):
    def eligible(key):
        frame = frames.get(key)
        return bool(frame and 0 <= now - frame["time"] <= FRESH and point in frame["points"])
    rate = next((k for k in ("SRI", "RATE") if eligible(k)), None)
    return {"echo": "DBZH" if eligible("DBZH") else None, "rate": rate}


def update(frames, kind, candidate):
    t, url, tag = candidate
    old = frames.get(kind)
    if old and (old["time"] > t or (old["time"] == t and old["etag"] == tag)):
        return
    raw = get(url)
    points = decode(raw, kind, t)
    frames[kind] = dict(time=t, observedAt=iso(t), receivedAt=iso(time.time()), etag=tag,
                        sha256=hashlib.sha256(raw).hexdigest(), points=points)


def sample(state, now):
    frames, next_check = state["frames"], state["next"]
    errors = {}

    def guarded(key, interval, fn):
        if now < next_check.get(key, 0):
            return
        next_check[key] = now + interval
        try:
            fn()
        except Exception as exc:
            errors[key] = type(exc).__name__ + ": " + str(exc)[:160]
            if isinstance(exc, HTTPError) and exc.code == 429:
                wait = exc.headers.get("Retry-After", "")
                next_check[key] = now + max(300, int(wait) if wait.isdigit() else 900)

    def check_opera():
        found = opera(now)
        for k in ("DBZH", "RATE"):
            guarded(k, 0, lambda: update(frames, k, found[k]))

    def check_dev():
        payload = json.loads(get(STATUS, status=True))
        state["dev"] = {k: payload[k] for k in ("observedAt", "checkedAt", "fresh", "status")}
        state["dev"]["readAt"] = iso(now)

    guarded("opera", 0, check_opera)
    guarded("SRI", 300, lambda: update(frames, "SRI", imgw(now)))
    guarded("DEV", 300, check_dev)
    end = int(time.time())
    return dict(sampleAt=iso(end), frames=frames, dev=state.get("dev"), errors=errors,
                selection={p: pick(frames, p, end) for p in POINTS})


def collect(path, minutes):
    path.mkdir(parents=True, exist_ok=True)
    metadata = path / "run.json"
    if not metadata.exists():
        start = int(time.time())
        with metadata.open("x", encoding="utf-8") as f:
            json.dump(dict(start=start, minutes=minutes, end=iso(start + 60 * minutes)), f)
    plan = json.loads(metadata.read_text(encoding="utf-8"))
    state = {"frames": {}, "next": {}}
    last = -1
    log = path / "samples.jsonl"
    if log.exists():
        rows = read_rows(path)
        if rows:
            last = max(rows)
            state["frames"] = rows[last]["frames"]
    while not (path / "STOP").exists():
        current = int(time.time())
        slot = (current - plan["start"]) // 60
        if slot >= plan["minutes"] or slot < 0:
            break
        if slot > last:
            row = sample(state, current)
            row["slot"] = slot
            with log.open("a", encoding="utf-8") as output:
                output.write(json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n")
            last = slot
        time.sleep(max(1, min(60, plan["start"] + (slot + 1) * 60 - time.time())))


def read_rows(path):
    rows = {}
    with (path / "samples.jsonl").open(encoding="utf-8") as f:
        for line in f:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            rows[row["slot"]] = row
    return rows


def report(path):
    plan = json.loads((path / "run.json").read_text(encoding="utf-8"))
    rows = read_rows(path)
    elapsed = max(0, min(plan["minutes"], (int(time.time()) - plan["start"]) // 60 + 1))
    print("UTC", iso(plan["start"]), "->", plan["end"], "minutes", len(rows), "/", elapsed,
          "planned", plan["minutes"], "missing", elapsed - len(rows))
    print("Last sample", rows[max(rows)]["sampleAt"] if rows else "-")
    for k in ("opera", "DBZH", "RATE", "SRI", "DEV"):
        print(k, "errors", sum(k in r["errors"] for r in rows.values()),
              "unique scans", len({r["frames"][k]["time"] for r in rows.values()
                                    if k in r["frames"]}) if k in PRODUCTS else "-")
    print("Fresh covered samples / elapsed minutes (missing slots counted as unavailable)")
    for p in POINTS:
        percentages = [round(100 * sum(bool(r["selection"][p][q]) for r in rows.values())
                             / max(1, elapsed), 2) for q in ("echo", "rate")]
        print(p, "dBZ", percentages[0], "%", "mm/h", percentages[1], "%")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["collect", "report"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--minutes", type=int, default=2880, choices=range(1, 2881), metavar="N")
    args = parser.parse_args()
    if args.command == "collect":
        collect(args.path, args.minutes)
    else:
        report(args.path)
