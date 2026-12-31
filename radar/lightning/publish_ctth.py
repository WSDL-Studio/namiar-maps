"""Regional FCI CTTH preview, isolated from the lightning and cloud mask indices."""
from io import BytesIO
import json
import logging
import os
import re
import time

import h5py
import inspect_clm as clm
import publish_clm as mask
from decode import require
from publish_li import Weather, download

COLLECTION = "EO:EUM:DAT:0681"
CATALOG = clm.CATALOG.replace(clm.COLLECTION, COLLECTION)
PATTERN = re.compile(clm.ID.pattern.replace("CLM", "CTTH"))
LIMIT = 128 * 1024**2
PREFIX = "dev/weather/cloud-tops/"


def scan(candidate, fetch=download):
    _, _, product, digest = candidate
    raw = fetch(product, collection=COLLECTION, limit=LIMIT)
    data = clm.unpack(raw, product, digest, PATTERN, "CTTH", LIMIT)
    print("CTTH verified bytes", len(raw), len(data))
    return data


def enabled():
    return mask.enabled(os.environ) and os.getenv("FCI_CTTH_R2_DEV") == "true"


def probe():
    require(enabled(), "disabled")
    store = Weather()
    marker = PREFIX + "sample-check-v1.json"
    if store.get(marker)[0]:
        return
    start = time.monotonic()
    candidate = clm.latest(clm.catalog(CATALOG), time.time(), PATTERN, COLLECTION)
    data = scan(candidate)
    # Only public field names, numeric encoding details and geometry. No payloads or credentials.
    with h5py.File(BytesIO(data), "r") as f:
        print("Contains modified EUMETSAT Meteosat data", candidate[2].split("EUMT_")[1][:4],
              "https://data.eumetsat.int/product/EO:EUM:DAT:0681 https://creativecommons.org/licenses/by/4.0/")
        print("CTTH product", str(f.attrs.get("product_id"))[:32], list(f.keys())[:60])
        for k, d in f.items():
            if not isinstance(d, h5py.Dataset) or not re.search("height|quality|cth|altitude", k):
                continue
            print("CTTH field", k, d.shape, d.dtype, str(h5py.check_dtype(enum=d.dtype))[:320],
                  {n: str(v)[:90] for n, v in d.attrs.items() if n in
                   ("unit", "units", "scale_factor", "add_offset", "_FillValue", "valid_range", "grid_mapping")})
        clm.grid(f)
    print("CTTH geometry verified in seconds", round(time.monotonic() - start, 2))
    store.put(marker, b'{"verified":true}')


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        probe()
    except Exception as exc:
        raise SystemExit("CTTH inspection failed: " + type(exc).__name__) from None
