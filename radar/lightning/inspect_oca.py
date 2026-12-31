"""Read one fixed daylight OCA scan for a DEV feasibility measurement. No writes."""
import io
import logging
import re
import time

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
    names = []
    f.visititems(lambda name, obj: names.append(name) if isinstance(obj, h5py.Dataset) else None)
    print("OCA fields", ", ".join(n for n in names if re.fullmatch(r"[a-zA-Z0-9_/]+", n))[:1600])
    row, col = clm.grid(f)
    top, left = row.min(), col.min()
    window = np.s_[top:row.max()+1, left:col.max()+1]
    for name in names:
        if not re.search("optical|cot|quality_overall|cloud_phase|cost_function", name, re.I):
            continue
        d = f[name]
        if d.shape != clm.SHAPE:
            print("Other dimensions", name, d.shape)
            continue
        values = d[window][row-top, col-left]
        attrs = d.attrs
        valid = np.isfinite(values) & (values != attrs.get("_FillValue", np.nan))
        if "valid_range" in attrs:
            low, high = attrs["valid_range"]
            valid &= (low <= values) & (values <= high)
        scale, offset = (np.asarray(attrs.get(k, v)).item() for k, v in (("scale_factor", 1), ("add_offset", 0)))
        v = values[valid].astype(float)*scale+offset
        print("DEV region", name, "nonfill", len(v), "of", values.size, "scale", scale, offset,
              "p10/50/90", np.round(np.percentile(v, [10, 50, 90]), 4).tolist() if len(v) else [],
              "unit", str(attrs.get("units", attrs.get("unit", "")))[:40],
              "description", str(attrs.get("long_name", ""))[:100])
        if "optical" in name.lower() or "cot" in name.lower():
            # A coarse display-only sample, not a physical retrieval or a quality mask.
            print("OCA finite cells", int(valid.sum()), "unique values", len(np.unique(v)))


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
