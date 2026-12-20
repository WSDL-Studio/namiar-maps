"""Point forecast for the mountain ranges from the IMGW-PIB COSMO 2.8 km model (high-value dataset COSMO_HVD).

Usage:
    python3 tools/cosmo.py --maps maps.json --out OUT_DIR [--previous OLD.bin.gz] [--steps 0-30,33-48/3]

IMGW publishes the model four times a day (runs 00/06/12/18 UTC, 60 h ahead, one GRIB1 file per hour, ~160 MB each,
every field of the 3D atmosphere). The phone cannot read that, so this tool keeps only the grid points inside the
mountain ranges of maps.json (`kind: range`) and a handful of surface fields, and writes one small gzip file,
`cosmo-forecast.bin.gz`, read by the app (`CosmoForecast` in the app repository's `core`).

File layout (little endian, gzip-compressed):
    "NMC1"                       magic
    int64  run                   model start, unix seconds UTC
    int32  points                number of grid points
    int16  steps                 number of forecast steps
    int16  hours[steps]          hours after the run
    points x (int32 latE5, int32 lonE5, int16 model surface height m)
    steps x fields, each an array over the points:
        int16  t2     2 m temperature, 0.1 degC
        uint8  gust   max 10 m gust in the hour before the step, 0.5 m/s
        uint8  wind   10 m mean wind, 0.5 m/s
        uint8  rain   total precipitation since the previous step, 0.2 mm (capped at 51 mm)
        uint8  cloud  total cloud cover, %
        uint8  low    low cloud cover, %

The model terrain is smoothed (2.8 km cells), so the app corrects temperature for the real height of the route
(standard lapse rate) using the model height stored per point.

Data licence: IMGW-PIB public data (high-value dataset), free reuse with attribution; the app shows the attribution
with the forecast.
"""
import argparse
import datetime as dt
import gzip
import json
import math
import os
import struct
import sys

from common import log
import imgw_http

PRODUCT = "https://danepubliczne.imgw.pl/api/data/product/id/COSMO_HVD_{run:02d}_00"
UA = "Namiar-maps/1.0 (+https://github.com/WSDL-Studio/namiar-maps)"
MAGIC = b"NMC1"
OUT_NAME = "cosmo-forecast.bin.gz"
RUNS = (0, 6, 12, 18)
# GRIB short names (eccodes) of the fields kept, in file order.
FIELDS = ("2t", "VMAX_10M", "10u", "10v", "tp", "tcc", "CLCL")
# Margin around a range's bbox, degrees: a route may start in a valley just outside it.
MARGIN = 0.05


def parse_steps(spec):
    """'0-30,33-48/3' -> [0, 1, ..., 30, 33, 36, ..., 48]."""
    out = []
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/")
            step = int(s)
        a, _, b = part.partition("-")
        out.extend(range(int(a), int(b or a) + 1, step))
    return sorted(set(out))


def step_file(run_stamp, hour):
    """GRIB file name of one forecast hour: <run>_<valid>_lfff<DD><HH>0000."""
    run = dt.datetime.strptime(run_stamp, "%Y%m%d%H%M")
    valid = run + dt.timedelta(hours=hour)
    return f"{run_stamp}_{valid:%Y%m%d%H%M}_lfff{hour // 24:02d}{hour % 24:02d}0000"


def newest_complete_run(listings, steps):
    """(run_stamp, {file: url}) of the newest run whose listing has every wanted step, else None.

    `listings` maps the run hour (0/6/12/18) to the IMGW product listing [{file, url}].
    """
    best = None
    for listing in listings.values():
        files = {e.get("file"): e.get("url") for e in listing if isinstance(e, dict)}
        stamps = {f[:12] for f in files if f and len(f) > 12 and f[:12].isdigit()}
        for stamp in stamps:
            if not files.get(f"{stamp}_{stamp}_lfff00000000c"):
                continue
            if all(files.get(step_file(stamp, h)) for h in steps) and (best is None or stamp > best[0]):
                best = (stamp, files)
    return best


def range_boxes(maps):
    """Bounding boxes [s, w, n, e] of the mountain ranges in maps.json, with a margin."""
    regions = maps.get("regions", []) if isinstance(maps, dict) else []
    out = []
    for r in regions:
        b = r.get("bbox") if isinstance(r, dict) else None
        if r.get("kind") == "range" and isinstance(b, list) and len(b) == 4:
            out.append([b[0] - MARGIN, b[1] - MARGIN, b[2] + MARGIN, b[3] + MARGIN])
    return out


def select_points(lats, lons, boxes):
    """Indices of the grid points inside any box."""
    return [i for i, (la, lo) in enumerate(zip(lats, lons)) if any(b[0] <= la <= b[2] and b[1] <= lo <= b[3] for b in boxes)]


def clamp_byte(v):
    return 0 if v != v else max(0, min(255, int(round(v))))


def pack(run_epoch, hours, points, heights, steps_fields):
    """The file body (before gzip).

    points: [(lat, lon)], heights: [m], steps_fields: per step a dict with lists over the points:
    t2 (degC), gust, wind (m/s), rain (mm in the step), cloud, low (%).
    """
    n = len(points)
    out = bytearray(MAGIC)
    out += struct.pack("<qih", int(run_epoch), n, len(hours))
    out += struct.pack(f"<{len(hours)}h", *hours)
    for (la, lo), h in zip(points, heights):
        out += struct.pack("<iih", round(la * 1e5), round(lo * 1e5), max(-500, min(9000, round(h))))
    for f in steps_fields:
        out += struct.pack(f"<{n}h", *(max(-32000, min(32000, round(t * 10))) for t in f["t2"]))
        out += bytes(clamp_byte(v * 2) for v in f["gust"])
        out += bytes(clamp_byte(v * 2) for v in f["wind"])
        out += bytes(clamp_byte(v * 5) for v in f["rain"])
        out += bytes(clamp_byte(v) for v in f["cloud"])
        out += bytes(clamp_byte(v) for v in f["low"])
    return bytes(out)


def unpack(data):
    """Inverse of pack (used by tests; the app has its own reader)."""
    assert data[:4] == MAGIC
    run, n, ns = struct.unpack_from("<qih", data, 4)
    o = 4 + 14
    hours = list(struct.unpack_from(f"<{ns}h", data, o))
    o += 2 * ns
    points, heights = [], []
    for _ in range(n):
        la, lo, h = struct.unpack_from("<iih", data, o)
        o += 10
        points.append((la / 1e5, lo / 1e5))
        heights.append(h)
    steps = []
    for _ in range(ns):
        t2 = [v / 10 for v in struct.unpack_from(f"<{n}h", data, o)]
        o += 2 * n
        cols = []
        for _ in range(5):
            cols.append(list(data[o:o + n]))
            o += n
        steps.append({"t2": t2, "gust": [v / 2 for v in cols[0]], "wind": [v / 2 for v in cols[1]],
                      "rain": [v / 5 for v in cols[2]], "cloud": cols[3], "low": cols[4]})
    return run, hours, points, heights, steps


def read_grib(path, idx):
    """{short name: [values at idx]} of the kept surface fields of one GRIB file, plus lats/lons of idx."""
    import eccodes  # only the workflow needs it; tests use pack/unpack
    out = {}
    with open(path, "rb") as f:
        while True:
            g = eccodes.codes_grib_new_from_file(f)
            if g is None:
                break
            try:
                name = eccodes.codes_get(g, "shortName")
                if name in FIELDS and eccodes.codes_get(g, "typeOfLevel") != "hybrid" and name not in out:
                    v = eccodes.codes_get_values(g)
                    out[name] = [float(v[i]) for i in idx]
            finally:
                eccodes.codes_release(g)
    return out


def grid_of(path):
    """Latitudes, longitudes and the surface height (HH at the surface) of the constant-field file."""
    import eccodes
    lats = lons = hh = None
    with open(path, "rb") as f:
        while True:
            g = eccodes.codes_grib_new_from_file(f)
            if g is None:
                break
            try:
                name = eccodes.codes_get(g, "shortName")
                level = eccodes.codes_get(g, "typeOfLevel")
                if lats is None:
                    lats = list(eccodes.codes_get_array(g, "latitudes"))
                    lons = list(eccodes.codes_get_array(g, "longitudes"))
                if name in ("HH", "h", "HSURF") and level == "surface":
                    hh = list(eccodes.codes_get_values(g))
                elif name in ("FIS", "z") and level == "surface" and hh is None:
                    hh = [v / 9.80665 for v in eccodes.codes_get_values(g)]
            finally:
                eccodes.codes_release(g)
    if hh is None:
        raise RuntimeError("no surface height in the constant file")
    return lats, lons, hh


def fields_for_step(cur, prev_tp):
    """Packed-field dict of one step from the GRIB values; rain is the difference of the accumulated total."""
    tp = cur["tp"]
    return {
        "t2": [v - 273.15 for v in cur["2t"]],
        "gust": cur["VMAX_10M"],
        "wind": [math.hypot(u, v) for u, v in zip(cur["10u"], cur["10v"])],
        "rain": [max(0.0, a - b) for a, b in zip(tp, prev_tp)] if prev_tp else [0.0] * len(tp),
        "cloud": cur["tcc"],
        "low": cur["CLCL"],
    }


def previous_run(path):
    """Run stamp (YYYYmmddHHMM) of a previously published file, or None."""
    try:
        with gzip.open(path, "rb") as f:
            head = f.read(12)
        if head[:4] != MAGIC:
            return None
        run = struct.unpack_from("<q", head, 4)[0]
        return dt.datetime.fromtimestamp(run, dt.timezone.utc).strftime("%Y%m%d%H%M")
    except (OSError, EOFError, struct.error):
        return None


def download(url, path):
    imgw_http.download(url, path, UA, large=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--maps", required=True, help="maps.json with the ranges (kind: range, bbox)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--previous", help="Previously published file; the same run is not built again")
    ap.add_argument("--steps", default="0-30,33-48/3")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    steps = parse_steps(a.steps)
    with open(a.maps, encoding="utf-8") as file:
        boxes = range_boxes(json.load(file))
    if not boxes:
        log("no ranges in maps.json")
        return 1
    listings = {}
    for run in RUNS:
        try:
            listings[run] = imgw_http.listing(PRODUCT.format(run=run), UA)
        except imgw_http.SourcePaused:
            raise
        except Exception as ex:  # noqa: BLE001 – the other runs may still be complete
            log("listing", run, "failed:", ex)
    best = newest_complete_run(listings, steps)
    if best is None:
        log("no complete COSMO run")
        return 1
    stamp, files = best
    previous = previous_run(a.previous) if a.previous else None
    if previous and stamp < previous:
        log(f"Refusing older COSMO cycle {stamp} before downloading GRIB files (published {previous})")
        return 1
    if previous == stamp:
        log("run", stamp, "already published")
        return 0
    log("run", stamp)
    tmp = os.path.join(a.out, "step.grb")
    const = f"{stamp}_{stamp}_lfff00000000c"
    download(files[const], tmp)
    lats, lons, hh = grid_of(tmp)
    idx = select_points(lats, lons, boxes)
    log("points:", len(idx))
    steps_fields, prev_tp = [], None
    for h in steps:
        download(files[step_file(stamp, h)], tmp)
        cur = read_grib(tmp, idx)
        missing = [f for f in FIELDS if f not in cur]
        if missing:
            raise RuntimeError(f"step {h}: missing {missing}")
        steps_fields.append(fields_for_step(cur, prev_tp))
        prev_tp = cur["tp"]
        log("step", h)
    os.remove(tmp)
    run_epoch = dt.datetime.strptime(stamp, "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc).timestamp()
    body = pack(run_epoch, steps, [(lats[i], lons[i]) for i in idx], [hh[i] for i in idx], steps_fields)
    with gzip.open(os.path.join(a.out, OUT_NAME), "wb", compresslevel=9) as fh:
        fh.write(body)
    log(f"written {OUT_NAME}: {len(body)} bytes before gzip, {os.path.getsize(os.path.join(a.out, OUT_NAME))} after")
    return 0


if __name__ == "__main__":
    sys.exit(main())
