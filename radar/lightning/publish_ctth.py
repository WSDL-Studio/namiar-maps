"""Regional FCI CTTH preview, isolated from the lightning and cloud mask indices."""
from hashlib import sha256
from io import BytesIO
import json
import logging
import os
import re
import time

import zlib

import h5py
import numpy as np
import inspect_clm as clm
import publish_clm as mask
from decode import field, iso, require
from publish_li import Weather, download, encode, stamp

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


def heights(f, product, classes):
    platform, start, _ = PATTERN.fullmatch(product).groups()
    require(f.attrs["platform"] == platform.encode() and f.attrs["product_id"] == b"FCI2CTTH"
            and f.attrs["time_coverage_start"] == start.encode(), "unexpected CTTH scan")
    row, col = clm.grid(f)
    top, left = row.min(), col.min()
    window = np.s_[top:row.max()+1, left:col.max()+1]

    def read(name, label=None, value=None):
        d = field(f, name, clm.SHAPE)
        require(d.attrs["grid_mapping"] == b"mtg_geos_projection"
                and [dim[0].name for dim in d.dims] == ["/number_of_rows", "/number_of_columns"],
                "unexpected CTTH layout")
        if label:
            enum = h5py.check_dtype(enum=d.dtype)
            require(enum and enum.get(label) == value, "unsupported CTTH quality")
        else:
            require(d.dtype.kind == "u" and d.dtype.itemsize == 2 and d.attrs["unit"] == b"metres"
                    and d.attrs["_FillValue"].item() == 65535 and d.attrs["scale_factor"].item() == 1
                    and np.asarray(d.attrs.get("add_offset", 0)).item() == 0
                    and np.array_equal(d.attrs["valid_range"], [0, 20000]), "unsupported CTTH height")
        return d[window][row - top, col - left]

    metres = read("cloud_top_height")
    status = read("quality_status", "Cloudy and successful", 3)
    quality = read("quality_overall_processing", "Good quality (high confidence)", 2)
    good = (classes == 2) & (status == 3) & (quality == 2) & (metres <= 20000)
    codes = np.zeros_like(classes, dtype=np.uint8)
    codes[(classes == 1) & (status == 1)] = 1
    codes[good] = 2 + (metres[good] + 50) // 100
    require(codes.any(), "no usable observations")
    return codes


def cloud_mask(data, ref):
    require(data and len(data) == ref["size"] and sha256(data).hexdigest() == ref["sha256"],
            "invalid paired mask")
    # Only the single-IDAT, filter-zero representation produced by inspect_clm.png.
    require(data[37:41] == b"IDAT" and len(data) == int.from_bytes(data[33:37]) + 57, "mask layout")
    decoder = zlib.decompressobj()
    h, w = clm.SIZE
    require(int.from_bytes(data[16:20]) == w and int.from_bytes(data[20:24]) == h, "mask geometry")
    raw = decoder.decompress(data[41:-16], h*(w+1)+1)
    require(decoder.eof and len(raw) == h*(w+1), "mask size")
    rows = np.frombuffer(raw, np.uint8).reshape((h, w+1))
    require(not rows[:, 0].any() and rows.max() <= 2, "mask classes")
    return rows[:, 1:]


def manifest(frames, end, updated, now):
    doc = json.loads(mask.manifest(frames, end, updated, now))
    years = ", ".join(sorted({f["observedAt"][:4] for f in frames}))
    en = dict(attribution=f"Contains modified EUMETSAT Meteosat data {years}",
              changes="Regional crop, reprojection, cloud masking and cloud top height quantization")
    pl = dict(attribution=f"Zawiera zmodyfikowane dane EUMETSAT Meteosat z lat {years}",
              changes="Wycinek regionalny, zmiana odwzorowania, maska i kwantyzacja wysokości wierzchołków chmur")
    doc.update(source=COLLECTION, sourceUrl="https://data.eumetsat.int/product/" + COLLECTION,
               maskSource=clm.COLLECTION, label="TEST", synthetic=False, **en, translations=dict(en=en, pl=pl))
    doc["layers"][0].update(id="fci-ctth", kind="cloud_tops", product="FCI-2-CTTH", quantity="cloud_top_height",
                            unit="m", scale=100, offset=-200, grid=dict(mask.GRID, encoding="cth-u8-v1"))
    return encode(doc)


def publish(store, get=None, clock=time.time, fetch=download):
    start = time.monotonic()
    prefix = PREFIX if clm.SIZE == (400, 400) else "dev/weather/regional/cloud-tops/"
    key = prefix + "manifest.json"
    old, tag = store.get(key)
    previous = json.loads(old) if old else None
    history = previous["layers"][0]["frames"] if old else []
    if old:
        require(previous["source"] == COLLECTION and previous["previewOnly"] is True
                and 0 < len(history) <= 18, "invalid previous clouds")
    masks, _ = mask.previous_index(store.get(mask.INDEX)[0])
    pairs = {(stamp(m["windowEnd"]), m.get("platform")): m for m in masks}
    candidates = []
    for item in (get or (lambda: clm.catalog(CATALOG)))():
        match = PATTERN.fullmatch(item["id"])
        if match and (stamp(item["properties"]["date"].split("/")[1]), match[1]) in pairs:
            candidates.append(item)
    if not candidates or not any(0 <= clock()-stamp(i["properties"]["date"].split("/")[1]) <= mask.DELAYED
                                 for i in candidates):
        print("No matching recent CTTH and CLM scan")
        return
    candidate = clm.latest(candidates, clock(), PATTERN, COLLECTION)
    end, updated, product, _ = candidate
    platform = PATTERN.fullmatch(product)[1]
    ref = pairs[end, platform]
    if history:
        prior = stamp(history[-1]["windowEnd"])
        if prior > end or (prior == end and stamp(previous["catalogUpdatedAt"]) >= updated
                           and history[-1]["maskSha256"] == ref["sha256"]):
            print("CTTH unchanged")
            return
    classes = cloud_mask(store.get(mask.PREFIX + ref["path"])[0], ref)
    data = scan(candidate, fetch)
    with h5py.File(BytesIO(data), "r") as f:
        codes = heights(f, product, classes)
    image = clm.png(codes)
    digest = sha256(image).hexdigest()
    path = f"frames/{digest}.png"
    if store.get(prefix+path)[0] is None:
        store.put(prefix+path, image, content_type="image/png")
    require(store.get(prefix+path)[0] == image, "cloud top readback")
    known = {(m["windowEnd"], m["sha256"]) for m in masks}
    frames = [f for f in history if (f["windowEnd"], f["maskSha256"]) in known
              and end-mask.WINDOW < stamp(f["windowEnd"]) < end]
    frames.append(dict(path=path, size=len(image), sha256=digest, platform=platform, maskSha256=ref["sha256"],
                       windowStart=iso(end-600), windowEnd=iso(end), observedAt=iso(end)))
    body = manifest(frames, end, updated, clock())
    require(len(body) <= 65536 and time.monotonic()-start < 110, "budget exceeded")
    store.put(key, body, tag)
    require(store.get(key)[0] == body, "index readback")
    print("CTTH published", iso(end), len(frames), len(image), int((codes >= 2).sum()),
          "heights in", round(time.monotonic()-start, 2), "seconds")


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        require(enabled(), "disabled")
        mask.dual(Weather(), publish, lambda: clm.catalog(CATALOG))
    except Exception as exc:
        line = exc.__traceback__
        while line.tb_next:
            line = line.tb_next
        raise SystemExit(f"CTTH publication failed: {type(exc).__name__} in "
                         f"{line.tb_frame.f_code.co_name}:{line.tb_lineno}") from None
