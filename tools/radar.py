"""Precipitation radar frames for the Namiar map (IMGW-PIB POLCOMP composite, surface rain intensity).

Usage:
    python3 tools/radar.py --out OUT_DIR --base-url URL [--keep-manifest OLD.json] [--hours 3]

Reads the IMGW public product list (COMPO_SRI.comp.sri, a new frame every 5 minutes), downloads the ODIM HDF5 files
of the last `--hours` that are not yet published, stages the reused PNGs, and writes for each new frame a small greyscale PNG with encoded values
plus `weather-radar.json` (the WeatherLayerManifest the app reads, `docs/POGODA_NA_MAPIE.md` in the app repository).

The phone colours the frames itself (one palette for every theme, red-only in "moro noc"), so values are published,
not colours. Pixel encoding "log-rate-v1" (mirrored in the app, `RadarGrid`):
    0      outside radar coverage (nodata) – never "no rain"
    1      covered, no echo (undetect)
    2..255 rain rate in mm/h: rate = 0.01 * 10 ** ((v - 2) / 63.25), i.e. 0.01 .. 100 mm/h

Besides the frames, one "sum" frame: precipitation accumulated over the frames of the window (mm, same encoding with
mm instead of mm/h), so the app can say how much has fallen along a route. A pixel outside coverage in any frame is
0 there: an unknown sum is never shown as a dry one. The layer says how many frames went into it.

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

from urllib.error import HTTPError, URLError

from common import http_get, log
import imgw_http

PRODUCT_LIST = "https://danepubliczne.imgw.pl/api/data/product/id/COMPO_SRI.comp.sri"
UA = "Namiar-maps/1.0 (+https://github.com/WSDL-Studio/namiar-maps)"
ATTRIBUTION = ("Źródłem pochodzenia danych jest Instytut Meteorologii i Gospodarki Wodnej – Państwowy Instytut Badawczy. "
               "Dane Instytutu Meteorologii i Gospodarki Wodnej – Państwowego Instytutu Badawczego zostały przetworzone.")
LAYER_ID = "radar"
SUM_LAYER_ID = "radar-sum"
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


def png_grey_read(data):
    """Pixels of a PNG written by png_grey (8-bit grey, filter 0 on every row): (width, height, bytes)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    pos, width, height, idat = 8, 0, 0, b""
    while pos < len(data):
        n = struct.unpack(">I", data[pos:pos + 4])[0]
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", body[:10])
            if depth != 8 or colour != 0:
                raise ValueError("not an 8-bit grey PNG")
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    raw = zlib.decompress(idat)
    rows = []
    for r in range(height):
        row = raw[r * (width + 1):(r + 1) * (width + 1)]
        if row[0] != 0:
            raise ValueError("unsupported PNG filter")
        rows.append(row[1:])
    return width, height, b"".join(rows)


def accumulate(frames):
    """Sum frame (encoded bytes) of equally long frames: rain rate x frame length, 0 where any frame lacks coverage."""
    hours = FRAME_SECONDS / 3600.0
    n = len(frames[0])
    out = bytearray(n)
    table = [0.0, 0.0] + [decode_rate(v) * hours for v in range(2, 256)]
    for i in range(n):
        total, covered = 0.0, True
        for f in frames:
            v = f[i]
            if v == 0:
                covered = False
                break
            total += table[v]
        out[i] = encode_rate(total) if covered else 0
    return bytes(out)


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


COMPOSITE_ROOT = ("https://danepubliczne.imgw.pl/pl/datastore/getfiledown/Oper/Polrad/"
                  "Produkty/POLCOMP/COMPO_SRI.comp.sri/")


def composite_url(stamp):
    return f"{COMPOSITE_ROOT}{stamp}0000dBR.sri.h5"


def validate_scan(header, dataset, stamp):
    """Use the measurement time inside the composite, never the download time."""
    if header.get("object") != "COMP" or dataset.get("quantity") != "RATE":
        raise ValueError("Expected a composite rain rate")
    if (header.get("date"), header.get("time")) != (stamp[:8], stamp[8:] + "00"):
        raise ValueError("Unexpected composite time")
    if (dataset.get("enddate"), dataset.get("endtime")) != (stamp[:8], stamp[8:] + "00"):
        raise ValueError("Unexpected measurement time")


def current_window(listing, hours, now, previous, fetch):
    """Find a recent verified scan even when the public catalogue updates in batches."""
    listed = wanted_stamps(listing, hours, now=now)
    # Confirm the public naming convention against the catalogue before deriving any URLs.
    known = wanted_stamps(listing, hours)
    if not known or known[-1][1] != composite_url(known[-1][0]):
        return listed, None
    start = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    # The scheduled run starts near the five-minute boundary. Allow the scan to finish.
    if (now - start).total_seconds() < 90:
        start -= dt.timedelta(seconds=FRAME_SECONDS)
    latest = max(previous, listed[-1][0] if listed else "")
    step = dt.timedelta(seconds=FRAME_SECONDS)
    for lag in range(3):
        end = start - lag * step
        stamp = end.strftime("%Y%m%d%H%M")
        if stamp <= latest:
            break
        try:
            scan = fetch(stamp, composite_url(stamp))
        except HTTPError as exc:
            if exc.code != 404:
                raise
            continue
        except (TimeoutError, ConnectionError, URLError):
            raise
        except (ValueError, OSError, KeyError) as exc:
            log("Ignoring invalid radar candidate", stamp, type(exc).__name__)
            continue
        count = int(hours * 3600 // FRAME_SECONDS)
        stamps = [(end - step * i).strftime("%Y%m%d%H%M") for i in reversed(range(count))]
        log("Verified radar scan", stamp, "catalogue end", known[-1][0])
        return [(s, composite_url(s)) for s in stamps], scan
    # Keep a newer published window intact during a delayed or missing scan.
    if previous and (not listed or listed[-1][0] <= previous):
        return [], None
    return listed, None


def read_odim(path, stamp):
    """Values (row-major floats), what and where attributes of one ODIM_H5 composite. Needs h5py (workflow only)."""
    import h5py  # noqa: PLC0415 – binary dependency only where frames are built
    with h5py.File(path, "r") as f:
        what = {k: (v.decode() if isinstance(v, bytes) else v) for k, v in f["dataset1/what"].attrs.items()}
        header = {k: (v.decode() if isinstance(v, bytes) else v) for k, v in f["what"].attrs.items()}
        validate_scan(header, what, stamp)
        where = {k: (v.decode() if isinstance(v, bytes) else v) for k, v in f["where"].attrs.items()}
        dataset = f["dataset1/data1/data"]
        if dataset.shape != (int(where["ysize"]), int(where["xsize"])) or max(dataset.shape) > 2048:
            raise ValueError("Invalid radar dimensions")
        data = dataset[()]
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


# A rain pixel needs at least this many raining neighbours (of 8), else it is radar clutter (mountain tops, masts).
MIN_RAIN_NEIGHBOURS = 2
# A pixel more than this many encoded steps (63.25 per tenfold rate) above its strongest neighbour is a spike.
SPIKE_STEPS = 32


def despeckle(encoded, width, height):
    """Removes radar clutter: isolated echoes become dry, single-pixel spikes are cut to their strongest neighbour.

    Real showers cover several cells, while ground clutter from peaks shows as lone very strong pixels (seen over
    the Tatras on 13.12 as purple 1 km squares). Values 0 (nodata) and 1 (dry) are kept as they are.
    """
    src = encoded
    out = bytearray(src)
    for y in range(height):
        row = y * width
        for x in range(width):
            v = src[row + x]
            if v < 2:
                continue
            count, peak = 0, 0
            for dy in (-1, 0, 1):
                yy = y + dy
                if yy < 0 or yy >= height:
                    continue
                base = yy * width
                for dx in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    xx = x + dx
                    if 0 <= xx < width:
                        n = src[base + xx]
                        if n >= 2:
                            count += 1
                            if n > peak:
                                peak = n
            if count < MIN_RAIN_NEIGHBOURS:
                out[row + x] = 1
            elif v > peak + SPIKE_STEPS:
                out[row + x] = peak
    return bytes(out)


def manifest(frames, grid, base_url, generated_at, status="ok", reason=None, summed=None, hours=3):
    """WeatherLayerManifest with the precipitation layer; `frames` = [(stamp, file name)], oldest first.
    `summed` = (file name, frame count) of the sum frame, which ends at the newest frame."""
    layer = {
        "id": LAYER_ID, "kind": "radar_precipitation", "source": "imgw.polcomp.sri",
        "attribution": ATTRIBUTION, "status": status, "maxLagSeconds": 2 * FRAME_SECONDS,
        "grid": grid,
        "frames": [{"url": base_url.rstrip("/") + "/" + name, "observedAt": stamp_iso(s)} for s, name in frames],
    }
    if reason:
        layer["reason"] = reason
    layers = [layer]
    if summed and frames:
        name, count = summed
        layers.append({
            "id": SUM_LAYER_ID, "kind": "radar_precipitation_sum", "source": "imgw.polcomp.sri",
            "attribution": ATTRIBUTION, "status": "ok", "maxLagSeconds": 2 * FRAME_SECONDS,
            "windowSeconds": int(hours * 3600), "frameCount": count, "expectedFrames": int(hours * 3600 // FRAME_SECONDS),
            "grid": grid,
            "frames": [{"url": base_url.rstrip("/") + "/" + name, "observedAt": stamp_iso(frames[-1][0])}],
        })
    return {"schemaVersion": 1, "region": "pl", "revision": frames[-1][0] if frames else "empty",
            "generatedAt": generated_at, "layers": layers}


class GridMismatch(ValueError):
    """A window cannot mix two different projections."""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--base-url", required=True, help="Where the frame PNGs will be published")
    ap.add_argument("--keep-manifest", help="Previously published manifest; its frames are not downloaded again")
    ap.add_argument("--hours", type=float, default=3)
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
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
        listing = imgw_http.listing(PRODUCT_LIST, UA)
    except Exception as ex:  # noqa: BLE001 – keep the previous publication and fail the run
        log("IMGW product list failed, retaining the previous observation:", ex)
        return 1
    def fetch(stamp, url):
        path = os.path.join(a.out, f"{stamp}.h5")
        imgw_http.download(url, path, UA)
        try:
            return read_odim(path, stamp)
        finally:
            os.remove(path)

    if any(len(name) != 22 or not name.startswith("radar-") or not name.endswith(".png")
           or not name[6:18].isdigit() for name in old):
        raise ValueError("Invalid previous scan name")
    previous = max((name[6:18] for name in old), default="")
    wanted, newest_scan = current_window(listing, a.hours, now, previous, fetch)
    if not wanted and previous and old_grid:
        log("No newer verified scan. Rechecking the previous publication", previous)
        wanted = [(name[6:18], frame["url"]) for name, frame in sorted(old.items())]
    failures = 0
    frames, grid = [], None
    pixels = {}
    for stamp, url in wanted:
        name = f"radar-{stamp}.png"
        if name in old and old_grid:
            try:
                # Pixels of a frame published before: needed for the sum, fetched back from the release.
                expected = a.base_url.rstrip("/") + "/" + name
                if old[name]["url"] != expected:
                    raise ValueError("unexpected previous frame URL")
                blob = http_get(expected, timeout=60, retries=2, ua=UA)
                width, height, values = png_grey_read(blob)
                if (width, height) != (old_grid["width"], old_grid["height"]):
                    raise ValueError("previous frame size changed")
            except Exception as ex:
                # Do not publish a reference to a file we could not verify.
                raise RuntimeError(f"unreadable published frame {name}") from ex
            if grid is not None and grid != old_grid:
                raise ValueError("mixed radar grids")
            grid = old_grid
            pixels[stamp] = values
            with open(os.path.join(a.out, name), "wb") as fh:
                fh.write(blob)
            frames.append((stamp, name))
            continue
        try:
            if newest_scan is not None and stamp == wanted[-1][0]:
                values, what, where = newest_scan
            else:
                values, what, where = fetch(stamp, url)
            candidate = grid_from_where(where)
            if grid is not None and candidate != grid:
                raise GridMismatch("mixed radar grids")
            grid = candidate
            encoded = despeckle(encode_frame(values, what), grid["width"], grid["height"])
            with open(os.path.join(a.out, name), "wb") as fh:
                fh.write(png_grey(grid["width"], grid["height"], encoded))
            pixels[stamp] = encoded
            frames.append((stamp, name))
        except (GridMismatch, imgw_http.SourcePaused):
            raise
        except Exception as ex:  # noqa: BLE001 – one broken frame becomes a gap, not a failed run
            log("frame", stamp, "skipped:", ex)
            failures += 1
            if failures >= 3:
                log("Too many missing radar files, retaining the previous window")
                return 1
    if not frames:
        log("No usable IMGW radar frames, retaining the previous observation")
        return 1
    summed = None
    usable = [pixels[s] for s, _ in frames if s in pixels and grid and len(pixels[s]) == grid["width"] * grid["height"]]
    if usable:
        sum_name = f"radar-sum-{frames[-1][0]}.png"
        with open(os.path.join(a.out, sum_name), "wb") as fh:
            fh.write(png_grey(grid["width"], grid["height"], accumulate(usable)))
        summed = (sum_name, len(usable))
    doc = manifest(frames, grid, a.base_url, now_iso, "ok", None, summed, a.hours)
    with open(os.path.join(a.out, "weather-radar.json"), "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(a.out, "keep.txt"), "w") as fh:
        fh.write("\n".join([n for _, n in frames] + ([summed[0]] if summed else [])))
    log(f"frames: {len(frames)} (including verified reused frames), newest: {frames[-1][0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
