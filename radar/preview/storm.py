"""Observed OPERA echoes corroborated by published, quality-checked LI flashes."""
import io
import json
import math
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image
from pyproj import Transformer
from scipy import ndimage
from scipy.spatial import cKDTree

from publication import Store, current, digest, encode, frame, header, iso, now, publish, require, timestamp

PROJ = Transformer.from_crs("EPSG:4326", "+proj=aeqd +lat_0=51.3 +lon_0=18 +R=6370997 +units=m", always_xy=True)
BBOX = [11, 47, 25, 56]
SOURCES = [{"name": "EUMETNET OPERA CIRRUS", "url": "https://eumetnet.github.io/openradardata-documentation/1-ORD-API-overview/"},
           {"name": "EUMETSAT LI", "url": "https://data.eumetsat.int/product/EO:EUM:DAT:0691"}]
GRID = dict(projection="aeqd", lat0=51.3, lon0=18, radius=6370997, dx=1000, dy=1000,
            width=1024, height=1024, x0=-512000, y0=512000, encoding="linear-dbz-v1")


class Scan:
    def __init__(self, a):
        labels, n = ndimage.label(a >= 156, np.ones((3, 3)))
        sizes = np.bincount(labels.ravel(), minlength=n+1)
        valid = np.flatnonzero(sizes[1:] >= 9)+1
        self.area = sizes[valid]
        lut = np.full(n+1, -1, int)
        lut[valid] = np.arange(len(valid))
        ys, xs = np.where(lut[labels] >= 0)
        self.idx = lut[labels[ys, xs]]
        self.pixels = cKDTree(np.stack([xs, ys], 1))
        self.centers = np.stack([np.bincount(self.idx, weights=b)/self.area for b in [xs, ys]], 1)
        self.tree = cKDTree(self.centers)
        self.edge = np.zeros(len(valid), bool)
        if len(valid):
            missing = ndimage.maximum_filter((a == 0).astype("u1"), size=3, mode="constant", cval=1)
            self.edge[self.idx[missing[ys, xs] > 0]] = True
        self.peak = np.zeros(len(valid))
        np.maximum.at(self.peak, self.idx, a[ys, xs])

    def nearest(self, point):
        ids = self.pixels.query_ball_point(point, 5)
        if not ids:
            return None
        dist = ((self.pixels.data[ids]-point)**2).sum(axis=1)
        hits = np.unique(self.idx[np.array(ids)[np.isclose(dist, dist.min(), rtol=0, atol=1e-8)]])
        return int(hits[0]) if len(hits) == 1 else None


def match(a, b):
    return {i: ids[0] for i, ids in enumerate(a.tree.query_ball_tree(b.tree, 10))
            if len(ids) == 1 and len(a.tree.query_ball_point(b.centers[ids[0]], 10)) == 1}


def motion(scans, links, i):
    path = [i]
    for link in reversed(links[-2:]):
        back = {v: k for k, v in link.items()}
        if path[0] not in back:
            return None
        path.insert(0, back[path[0]])
    if any(s.edge[k] for s, k in zip(scans[-3:], path)):
        return None
    dx, dy = scans[-1].centers[i] - scans[-3].centers[path[0]]
    distance = math.hypot(dx, dy)
    if distance < 2:
        return None
    return dict(bearingDeg=round(math.degrees(math.atan2(dx, -dy)), 1) % 360,
                speedKmh=round(6*distance, 1), spanSeconds=600)


def cells(arrays, flashes, t, end):
    require(len(arrays) == 4 and -2 <= (t-end).total_seconds() <= 300, "unpaired LI")
    if not flashes:
        return []
    scans = [Scan(a) for a in arrays]
    links = [match(a, b) for a, b in zip(scans, scans[1:])]
    ids = Counter(f["id"] for f in flashes)
    counts = Counter()
    for f in flashes:
        at = timestamp(f["observedAt"])
        if (f["filterScore"] != 0 or ids[f["id"]] != 1 or at >= min(t, end)
                or (end-at).total_seconds() > 600):
            continue
        age = (t-at).total_seconds()/300
        if age % 1 == .5:
            continue
        j = 3-round(age)
        x, y = PROJ.transform(f["lon"], f["lat"])
        i = scans[j].nearest([511.5+x/1000, 511.5-y/1000])
        for link in links[j:]:
            i = link.get(i)
        if i is not None:
            counts[i] += 1
    out = []
    last = scans[-1]
    for i, count in sorted(counts.items()):
        x, y = last.centers[i]
        lon, lat = PROJ.transform((x-511.5)*1000, (511.5-y)*1000, direction="INVERSE")
        if 11 <= lon <= 25 and 47 <= lat <= 56:
            out.append(dict(lon=round(lon, 6), lat=round(lat, 6), areaKm2=int(last.area[i]),
                            peakDbz=float(last.peak[i]-66)/2, flashCount=count, motion=motion(scans, links, i)))
    return out


def source(store, prefix, ref, ext):
    path = ref["path"]
    require(path.startswith("frames/") and path.endswith(ext) and len(path) == 71+len(ext), "invalid path")
    data = store.get(prefix+path)[0]
    require(data and len(data) == ref["size"] and path == "frames/"+digest(data)+ext, "source integrity")
    return data


def radar(data):
    with Image.open(io.BytesIO(data), formats=["PNG"]) as im:
        require(im.mode == "L" and im.size == (1024, 1024), "invalid radar")
        return np.array(im)


def fresh(t, end):
    clock = now()
    require(0 <= (clock-t).total_seconds() <= 600 and 0 <= (clock-end).total_seconds() <= 900,
            "expired observations")


def build(store, old):
    opera = json.loads(store.get("opera/manifest.json")[0])
    li = json.loads(store.get("lightning/li/manifest.json")[0])
    layer = next(x for x in opera["layers"] if x["id"] == "opera-dbzh")
    require(layer["grid"] == GRID and layer["quantity"] == "DBZH" and layer["product"] == "CIRRUS"
            and li["source"] == "EO:EUM:DAT:0691" and li["bbox"] == BBOX, "unsupported source")
    refs = layer["frames"][-4:]
    times = [timestamp(x["observedAt"]) for x in refs]
    require(len(times) == 4 and all((b-a).total_seconds() == 300 for a, b in zip(times, times[1:])), "scan gap")
    t = times[-1]
    previous = old["layers"][0]["frames"] if old else []
    if previous and timestamp(previous[-1]["observedAt"]) >= t:
        return None, {}
    candidates = [(timestamp(f["windowEnd"]), f) for f in li["frames"]]
    end, ref = max((x for x in candidates if (t-x[0]).total_seconds() >= -2), key=lambda x: x[0])
    fresh(t, end)
    window = json.loads(source(store, "lightning/li/", ref, ".json"))
    require(timestamp(window["windowEnd"]) == end and (end-timestamp(window["windowStart"])).total_seconds() == 600
            and not window["warnings"] and window["source"] == li["source"] and window["bbox"] == BBOX
            and window["state"] == ("detections" if window["flashes"] else "no_detections")
            and len(window["flashes"]) == ref["count"], "bad LI quality")
    with ThreadPoolExecutor(4) as pool:
        arrays = list(pool.map(lambda f: radar(source(store, "opera/", f, ".png")), refs))
    result = cells(arrays, window["flashes"], t, end)
    stamp = dict(observedAt=iso(t), liWindowEnd=iso(end))
    raw = encode(dict(**stamp, previewOnly=True, synthetic=False, label="TEST", coverageVerified=False, cells=result))
    files = {}
    frames = [f for f in previous if (t-timestamp(f["observedAt"])).total_seconds() < 3600]
    frames.append(frame(raw, "json", files, **stamp))
    years = sorted({str(timestamp(f["liWindowEnd"]).year) for f in frames} | {str(timestamp(window["windowStart"]).year)})
    doc = header("storm-cells", SOURCES, "/".join(years))
    doc["layers"] = [dict(id="storm-cells", cadenceSeconds=300, maxLagSeconds=600, liMaxLagSeconds=900,
                          bbox=BBOX, frames=frames)]
    print(iso(t), iso(end), len(result), "observed cells")
    return doc, files


def check(doc):
    ref = doc["layers"][0]["frames"][-1]
    fresh(timestamp(ref["observedAt"]), timestamp(ref["liWindowEnd"]))


if __name__ == "__main__":
    store = Store("storm-cells")
    old, tag = current(store)
    doc, files = build(store, old)
    if doc:
        publish(store, doc, files, tag, check)
    else:
        check(old)
        print("No newer radar scan")
