"""Precipitation radar frames for the Namiar map (IMGW-PIB POLCOMP composite, surface rain intensity).

Usage:
    python3 tools/radar.py --out OUT_DIR --base-url URL [--keep-manifest OLD.json] [--hours 3]

Reads the IMGW public product list (COMPO_SRI.comp.sri, a new frame every 5 minutes), downloads the ODIM HDF5 files
of the last `--hours` that are not yet published, and writes for each one a small greyscale PNG with encoded values
plus `weather-radar.json` (the WeatherLayerManifest the app reads, `docs/POGODA_NA_MAPIE.md` in the app repository).

The phone colours the frames itself (one palette for every theme, red-only in "moro noc"), so values are published,
not colours. Pixel encoding "log-rate-v1" (mirrored in the app, `RadarGrid`):
    0      outside radar coverage (nodata) – never "no rain"
    1      covered, no echo (undetect)
    2..255 rain rate in mm/h: rate = 0.01 * 10 ** ((v - 2) / 63.25), i.e. 0.01 .. 100 mm/h

Data licence: IMGW-PIB public data (danepubliczne.imgw.pl), free reuse with attribution; the attribution text is in
the manifest and the app shows it with the layer.
"""
import argparse
import datetime as dt
import json
import math
import os
import struct
import sys
import zlib

from common import http_get, log

PRODUCT_LIST = "https://danepubliczne.imgw.pl/api/data/product/id/COMPO_SRI.comp.sri"
UA = "Namiar-maps/1.0 (+https://github.com/WSDL-Studio/namiar-maps)"
ATTRIBUTION = ("Źródłem pochodzenia danych jest Instytut Meteorologii i Gospodarki Wodnej – Państwowy Instytut Badawczy. "
               "Dane Instytutu Meteorologii i Gospodarki Wodnej – Państwowego Instytutu Badawczego zostały przetworzone.")
LAYER_ID = "radar"
ENCODING = "log-rate-v1"
STEPS_PER_DECADE = 63.25
MIN_RATE = 0.01
FRAME_SECONDS = 300
# Sphere used by the composite ("+ellps=sphere" in proj means this radius).
SPHERE_RADIUS_M = 6370997.0


def encode_rate(rate, nodata=-2.0, undetect=-1.0):
    """One composite value (mm/h, or the nodata/undetect markers) as one byte of the published frame."""
    if rate == nodata or rate is None or (isinstance(rate, float) and math.isnan(rate)):
        return 0
    if rate == undetect or rate < MIN_RATE:
        return 1
    v = 2 + round(math.log10(rate / MIN_RATE) * STEPS_PER_DECADE)
    return max(2, min(255, v))


def decode_rate(v):
    """Inverse of encode_rate for v >= 2 (used by tests; the app has its own copy)."""
    return MIN_RATE * 10 ** ((v - 2) / STEPS_PER_DECADE)


def aeqd_forward(lat, lon, lat0, lon0, radius=SPHERE_RADIUS_M):
    """Spherical azimuthal equidistant projection (metres), the composite's grid."""
    p, l = math.radians(lat), math.radians(lon)
    p0, l0 = math.radians(lat0), math.radians(lon0)
    cos_c = math.sin(p0) * math.sin(p) + math.cos(p0) * math.cos(p) * math.cos(l - l0)
    c = math.acos(max(-1.0, min(1.0, cos_c)))
    k = c / math.sin(c) if c else 1.0
    x = radius * k * math.cos(p) * math.sin(l - l0)
    y = radius * k * (math.cos(p0) * math.sin(p) - math.sin(p0) * math.cos(p) * math.cos(l - l0))
    return x, y


def grid_from_where(where):
    """Grid description for the manifest from the ODIM `where` attributes (corners are the outer pixel edges)."""
    proj = dict(kv.split("=", 1) for kv in where["projdef"].replace("+", "").split() if "=" in kv)
    lat0, lon0 = float(proj["lat_0"]), float(proj["lon_0"])
    x0, y0 = aeqd_forward(where["UL_lat"], where["UL_lon"], lat0, lon0)
    x1, y1 = aeqd_forward(where["LR_lat"], where["LR_lon"], lat0, lon0)
    w, h = int(where["xsize"]), int(where["ysize"])
    return {
        "projection": "aeqd", "lat0": lat0, "lon0": lon0, "radius": SPHERE_RADIUS_M,
        "x0": round(x0, 1), "y0": round(y0, 1),
        "dx": round((x1 - x0) / w, 4), "dy": round((y0 - y1) / h, 4),
        "width": w, "height": h, "encoding": ENCODING,
    }


def png_grey(width, height, pixels):
    """Minimal greyscale 8-bit PNG (no Pillow needed). `pixels` is a bytes-like of width*height values, row-major."""
    raw = b"".join(b"\x00" + bytes(pixels[r * width:(r + 1) * width]) for r in range(height))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def frame_stamp(file_name):
    """'2026121305250000dBR.sri.h5' -> '202612130525' (UTC)."""
    return file_name[:12]


def stamp_iso(stamp):
    return dt.datetime.strptime(stamp, "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def wanted_stamps(product_list, hours, now=None):
    """HDF5 frames of the last `hours` before the newest one (or before `now`, if given), oldest first."""
    h5 = {frame_stamp(x["file"]): x["url"] for x in product_list if x.get("file", "").endswith(".sri.h5")}
    if not h5:
        return []
    newest = max(h5) if now is None else now.strftime("%Y%m%d%H%M")
    cutoff = (dt.datetime.strptime(newest, "%Y%m%d%H%M") - dt.timedelta(hours=hours)).strftime("%Y%m%d%H%M")
    return [(s, h5[s]) for s in sorted(h5) if cutoff < s <= newest]


def read_odim(path):
    """Values (row-major floats), what and where attributes of one ODIM_H5 composite. Needs h5py (workflow only)."""
    import h5py  # noqa: PLC0415 – binary dependency only where frames are built
    with h5py.File(path, "r") as f:
        what = {k: (v.decode() if isinstance(v, bytes) else v) for k, v in f["dataset1/what"].attrs.items()}
        where = {k: (v.decode() if isinstance(v, bytes) else v) for k, v in f["where"].attrs.items()}
        data = f["dataset1/data1/data"][()]
    gain, offset = float(what.get("gain", 1.0)), float(what.get("offset", 0.0))
    nodata, undetect = float(what["nodata"]), float(what["undetect"])
    values = []
    for row in data:
        for raw in row:
            raw = float(raw)
            values.append(raw if raw in (nodata, undetect) else raw * gain + offset)
    return values, what, where


def encode_frame(values, what):
    nodata, undetect = float(what["nodata"]), float(what["undetect"])
    return bytes(encode_rate(v, nodata, undetect) for v in values)


def manifest(frames, grid, base_url, generated_at, status="ok", reason=None):
    """WeatherLayerManifest with one precipitation layer; `frames` = [(stamp, file name)], oldest first."""
    layer = {
        "id": LAYER_ID, "kind": "radar_precipitation", "source": "imgw.polcomp.sri",
        "attribution": ATTRIBUTION, "status": status, "maxLagSeconds": 2 * FRAME_SECONDS,
        "grid": grid,
        "frames": [{"url": base_url.rstrip("/") + "/" + name, "observedAt": stamp_iso(s)} for s, name in frames],
    }
    if reason:
        layer["reason"] = reason
    return {"schemaVersion": 1, "region": "pl", "revision": frames[-1][0] if frames else "empty",
            "generatedAt": generated_at, "layers": [layer]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--base-url", required=True, help="Where the frame PNGs will be published")
    ap.add_argument("--keep-manifest", help="Previously published manifest; its frames are not downloaded again")
    ap.add_argument("--hours", type=float, default=3)
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    old = {}
    old_grid = None
    if a.keep_manifest and os.path.exists(a.keep_manifest):
        try:
            prev = json.load(open(a.keep_manifest, encoding="utf-8"))
            layer = prev["layers"][0]
            old_grid = layer.get("grid")
            old = {f["url"].rsplit("/", 1)[1]: f for f in layer.get("frames", [])}
        except (ValueError, KeyError, IndexError) as ex:
            log("previous manifest unreadable, starting fresh:", ex)
    try:
        listing = json.loads(http_get(PRODUCT_LIST, timeout=60, retries=3, ua=UA))
    except Exception as ex:  # noqa: BLE001 – a dead source keeps the previous manifest, marked as failing
        log("IMGW product list failed:", ex)
        listing = []
    wanted = wanted_stamps(listing if isinstance(listing, list) else [], a.hours)
    frames, grid = [], old_grid
    for stamp, url in wanted:
        name = f"radar-{stamp}.png"
        if name in old and grid:
            frames.append((stamp, name))
            continue
        try:
            h5 = os.path.join(a.out, f"{stamp}.h5")
            with open(h5, "wb") as fh:
                fh.write(http_get(url, timeout=60, retries=2, ua=UA))
            values, what, where = read_odim(h5)
            os.remove(h5)
            grid = grid_from_where(where)
            with open(os.path.join(a.out, name), "wb") as fh:
                fh.write(png_grey(grid["width"], grid["height"], encode_frame(values, what)))
            frames.append((stamp, name))
        except Exception as ex:  # noqa: BLE001 – one broken frame becomes a gap, not a failed run
            log("frame", stamp, "skipped:", ex)
    status, reason = "ok", None
    if not frames:
        status, reason = "unavailable", "IMGW radar composite not available"
    doc = manifest(frames, grid or {}, a.base_url, now_iso, status, reason)
    with open(os.path.join(a.out, "weather-radar.json"), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(a.out, "keep.txt"), "w") as fh:
        fh.write("\n".join(n for _, n in frames))
    log(f"frames: {len(frames)} (new: {sum(1 for _, n in frames if n not in old)}), newest: {frames[-1][0] if frames else '-'}")
    return 0 if frames else 1


if __name__ == "__main__":
    sys.exit(main())
