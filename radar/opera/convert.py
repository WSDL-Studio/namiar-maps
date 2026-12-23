"""Build a local, immutable OPERA sample bundle from trusted ORD HDF5 downloads."""
import argparse
import datetime as dt
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

import h5py
import numpy as np
from pyproj import Proj

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from radar import ENCODING, SPHERE_RADIUS_M, png_grey, png_grey_read

NATIVE = "+proj=laea +lat_0=55 +lon_0=10 +x_0=1950000 +y_0=-2100000 +units=m +ellps=WGS84"
TARGET = f"+proj=aeqd +lat_0=51.3 +lon_0=18 +R={SPHERE_RADIUS_M} +units=m"
FILENAME = re.compile(r"OPERA@(\d{8}T\d{4})@0@(DBZH|RATE)\.h5")
SOURCE = "https://eumetnet.github.io/openradardata-documentation/1-ORD-API-overview/"
PRODUCTS = {
    "DBZH": ("CIRRUS", "dBZ", "linear-dbz-v1", 1000, 300, "MAX"),
    "RATE": ("NIMBUS", "mm/h", ENCODING, 2000, 900, "PPI"),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def text(value):
    return value.decode("ascii") if isinstance(value, bytes) else str(value)


def grid(kind):
    _, _, encoding, step, _, _ = PRODUCTS[kind]
    size = 1024000 // step
    return dict(projection="aeqd", lat0=51.3, lon0=18., radius=SPHERE_RADIUS_M,
                x0=-512000, y0=512000, dx=step, dy=step, width=size, height=size, encoding=encoding)


@lru_cache(maxsize=2)
def lookup(kind):
    """Project output pixel centres and keep the containing ODIM cell, never smear nodata."""
    g = grid(kind)
    step = g["dx"]
    aeqd, laea = Proj(TARGET), Proj(NATIVE)
    x = g["x0"] + (np.arange(g["width"]) + 0.5) * step
    rows = np.empty((g["height"], g["width"]), dtype=np.int32)
    cols = np.empty_like(rows)
    for start in range(0, g["height"], 64):
        y = g["y0"] - (np.arange(start, start + 64) + 0.5) * step
        lon, lat = aeqd(*np.meshgrid(x, y), inverse=True)
        u, v = laea(lon, lat)
        rows[start:start + 64] = np.floor(-v / step)
        cols[start:start + 64] = np.floor(u / step)
    y0, x0 = int(rows.min()), int(cols.min())
    y1, x1 = int(rows.max()) + 1, int(cols.max()) + 1
    require(0 <= y0 < y1 <= 4400000 // step and 0 <= x0 < x1 <= 3800000 // step, "outside OPERA")
    return (slice(y0, y1), slice(x0, x1)), rows - y0, cols - x0


def encode(raw, md, kind):
    gain, offset, nodata, dry = (float(md[k]) for k in ("gain", "offset", "nodata", "undetect"))
    require(np.isfinite([gain, offset, nodata, dry]).all() and gain > 0 and nodata != dry,
            "invalid ODIM scale or markers")
    result = np.zeros(raw.shape, dtype=np.uint8)
    result[raw == dry] = 1
    valid = np.isfinite(raw) & (raw != nodata) & (raw != dry)
    values = raw[valid].astype(np.float64) * gain + offset
    require(np.isfinite(values).all(), "invalid physical value")
    if kind == "DBZH":
        codes = 2 + np.rint((values + 32.) * 2.)
    elif kind == "RATE":
        require((values >= 0).all(), "negative rain rate")
        codes = 2 + np.rint(63.25 * np.log10(np.maximum(values, 0.01) / 0.01))
        codes[values < 0.01] = 1
        result[valid] = np.clip(codes, 1, 255).astype(np.uint8)
        return result
    else:
        raise ValueError("unsupported quantity")
    result[valid] = np.clip(codes, 2, 255).astype(np.uint8)
    return result


class NoCoverage(ValueError):
    """The validated product contains no covered pixels in our crop."""


def convert(path, kind, when):
    g = grid(kind)
    step = g["dx"]
    require(0 < path.stat().st_size <= 16 * 1024 * 1024, "unexpected file size")
    with h5py.File(path, "r") as f:
        what, where = f["what"].attrs, f["where"].attrs
        meta = f["dataset1/data1/what"].attrs
        info = f["dataset1/what"].attrs
        data = f["dataset1/data1/data"]
        require(text(what["object"]) == "COMP" and text(what["source"]) == "ORG:247", "not OPERA")
        require(text(what["date"]) + text(what["time"]) == when.strftime("%Y%m%d%H%M%S"),
                "observation time mismatch")
        require(text(meta["quantity"]) == kind and text(info["product"]) == PRODUCTS[kind][5],
                "product mismatch")
        shape = (4400000 // step, 3800000 // step)
        require(data.shape == shape == (where["ysize"], where["xsize"]) and
                data.dtype.kind in "fiu" and data.dtype.itemsize <= 8 and
                where["xscale"] == where["yscale"] == step, "unexpected dimensions")
        require(Proj(text(where["projdef"])).crs.equals(Proj(NATIVE).crs), "unexpected projection")
        origin = Proj(NATIVE)(where["UL_lon"], where["UL_lat"])
        require(np.allclose(origin, (0, 0), atol=1), "unexpected grid origin")
        window, rows, cols = lookup(kind)
        output = encode(data[window][rows, cols], meta, kind)
    if not output.any():
        raise NoCoverage("no coverage in the output region")
    pixels = output.tobytes()
    png = png_grey(g["width"], g["height"], pixels)
    require(png_grey_read(png) == (g["width"], g["height"], pixels), "invalid PNG round trip")
    return png


def export(inputs, out, now=None):
    """Each run creates a new local directory. Leave existing bundles untouched on errors."""
    now = now or dt.datetime.now(dt.UTC)
    require(not out.exists(), "choose a new output directory")
    sources = {}
    for path in inputs:
        m = FILENAME.fullmatch(path.name)
        require(m, "expected OPERA@YYYYMMDDTHHMM@0@DBZH.h5 or RATE.h5")
        kind = m[2]
        when = dt.datetime.strptime(m[1], "%Y%m%dT%H%M").replace(tzinfo=dt.UTC)
        require(when <= now and int(when.timestamp()) % PRODUCTS[kind][4] == 0,
                "future or off-cadence observation")
        series = sources.setdefault(kind, {})
        require(when not in series, "duplicate observation")
        series[when] = path
    require(sources, "no inputs")
    out.parent.mkdir(parents=True, exist_ok=True)
    layers = []
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage = Path(temp) / "bundle"
        (stage / "frames").mkdir(parents=True)
        for kind, series in sorted(sources.items()):
            product, unit, _, _, interval, _ = PRODUCTS[kind]
            require(max(series) - min(series) < dt.timedelta(hours=3), "maximum window is three hours per product")
            frames = []
            for when, path in sorted(series.items()):
                png = convert(path, kind, when)
                sha = hashlib.sha256(png).hexdigest()
                name = f"frames/{sha}.png"
                (stage / name).write_bytes(png)
                frames.append(dict(observedAt=when.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                   path=name, sha256=sha, size=len(png)))
            layers.append(dict(id="opera-" + kind.lower(), product=product, quantity=kind, unit=unit,
                               cadenceSeconds=interval, maxLagSeconds=600, grid=grid(kind), frames=frames))
        manifest = dict(schemaVersion=2, previewOnly=True, source="EUMETNET OPERA", sourceUrl=SOURCE,
                        license="https://creativecommons.org/licenses/by/4.0/",
                        changes="Namiar: regional crop, nearest-cell reprojection and 8-bit encoding.",
                        layers=layers)
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n",
                                              encoding="utf-8")
        stage.rename(out)
    return manifest


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input", type=Path, help="directory with up to 3 hours of trusted OPERA H5 files")
    cli.add_argument("output", type=Path, help="new directory for the sample bundle")
    args = cli.parse_args()
    result = export(args.input.glob("*.h5"), args.output)
    for layer in result["layers"]:
        print(layer["id"], len(layer["frames"]), "frames", sum(f["size"] for f in layer["frames"]), "bytes")
