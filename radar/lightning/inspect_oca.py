"""Read one fixed daylight OCA scan for a DEV feasibility measurement. No writes."""
import io
import logging
import re
import time
import zlib

import h5py
import numpy as np

import inspect_clm as clm
from publish_li import download

PRODUCT = ("W_XX-EUMETSAT-Darmstadt,IMG+SAT,MTI1+FCI-2-OCA--FD--x-x---x_C_EUMT_"
           "20261231132900_L2PF_OPE_20261231131000_20261231132000_N__O_0080_0000")
CHECKSUM = "8c374ca48b16abb4178490d4cfda0944"
LIMIT = 384 * 1024**2
PATTERN = re.compile(clm.ID.pattern.replace("CLM", "OCA"))


def inspect(f):
    row, col = clm.grid(f)
    top, left = row.min(), col.min()
    window = np.s_[top:row.max()+1, left:col.max()+1]
    thickness, uncertainty = "retrieved_cloud_optical_thickness", "retrieval_error_cloud_optical_thickness"

    def read(name):
        d = f[name]
        clm.require(d.shape == clm.SHAPE + (2,), "OCA dimensions")
        attrs = d.attrs
        for key in ("long_name", "units", "unit", "valid_range", "valid_min", "valid_max",
                    "scale_factor", "add_offset", "_FillValue", "comment"):
            if key in attrs:
                print("OCA metadata", name, key, str(attrs[key])[:200])
        values = d[window][row-top, col-left]
        valid = np.isfinite(values) & (values != attrs.get("_FillValue", np.nan))
        low, high = attrs.get("valid_range", (attrs.get("valid_min", -np.inf), attrs.get("valid_max", np.inf)))
        valid &= (low <= values) & (values <= high)
        scale, offset = (np.asarray(attrs.get(k, v)).item() for k, v in (("scale_factor", 1), ("add_offset", 0)))
        decoded = values.astype(float)*scale+offset
        return np.where(valid, decoded, np.nan)

    cot, err = read(thickness), read(uncertainty)
    for layer in (0, 1):
        a, b = cot[:, :, layer], err[:, :, layer]
        ok = np.isfinite(a)
        paired = ok & np.isfinite(b)
        print("OCA layer", layer, "nonfill", int(ok.sum()), "paired error", int(paired.sum()),
              "of", a.size, "unique", len(np.unique(a[ok])))
        for field, values in (("thickness", a[ok]), ("uncertainty", b[paired])):
            print("OCA regional", field, "min/p10/p50/p90/max",
                  np.round(np.percentile(values, [0, 10, 50, 90, 100]), 5).tolist() if len(values) else [])
        # Lossless storage cost of the projected numeric field, independent of the display palette.
        print("OCA compressed regional bytes", len(zlib.compress(a.astype("<f4").tobytes())))
    print("OCA one or more retrieved layers", int(np.isfinite(cot).any(axis=2).sum()))
    print("OCA both retrieved layers", int(np.isfinite(cot).all(axis=2).sum()))
    quality = f.get("quality_jmeas")
    if quality is not None and quality.shape == clm.SHAPE:
        values, counts = np.unique(quality[window][row-top, col-left], return_counts=True)
        print("OCA quality", str(quality.attrs.get("long_name", ""))[:100], len(values),
              list(zip(values.tolist(), counts.tolist()))[:10])


def main():
    start = time.monotonic()
    raw = download(PRODUCT, collection="EO:EUM:DAT:0684", limit=LIMIT)
    data = clm.unpack(raw, PRODUCT, CHECKSUM, PATTERN, "OCA", LIMIT)
    print("Verified OCA 2026-12-31 13:10-13:20 UTC ZIP/netCDF bytes", len(raw), len(data))
    with h5py.File(io.BytesIO(data), "r") as f:
        inspect(f)
    print("OCA total seconds", round(time.monotonic()-start, 1))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        main()
    except Exception as exc:
        raise SystemExit("OCA inspection failed: " + type(exc).__name__) from None
