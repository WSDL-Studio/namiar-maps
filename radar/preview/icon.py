"""One complete ICON-EU run, lead hours 1..24. Fail closed on DWD layout changes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import io
import json
import struct
import time
import urllib.error
import urllib.request

import imagecodecs
import numpy as np
from PIL import Image
from pyproj import Transformer
from scipy.spatial import cKDTree

from publication import Store, current, encode, frame, header, iso, now, publish, require, timestamp

URL = "https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p/"
GRID = dict(projection="aeqd", lat0=52.3469, lon0=19.0926, radius=6370997, x0=-461757.9, y0=463927.4,
            dx=2308.804, dy=2319.6104, width=400, height=400)
FIELDS = {"total": ("mm", "sqrt-mm-v1"), "rain": ("%", "share-v1"), "snow": ("%", "share-v1"),
          "speed": ("m/s", "speed-v1"), "gust": ("m/s", "speed-v1"), "from": ("deg", "from-v1")}
ACC = ["TOT_PREC", "RAIN_GSP", "RAIN_CON", "SNOW_GSP", "SNOW_CON"]
WIND = ["U_10M", "V_10M", "VMAX_10M"]
PARAM = dict(zip(ACC + WIND + ["CLAT", "CLON"], [(1, 52), (1, 77), (1, 76), (1, 56), (1, 55),
                                                (2, 2), (2, 3), (2, 22), (191, 1), (191, 2)]))
PARAM.update(CLCT=(6, 1), CLDEPTH=(6, 198), WW=(19, 25), SNOWLMT=(1, 204))
HOUR = timedelta(hours=1)


def get(url):
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Namiar-DEV/1.0"}),
                                        timeout=20) as r:
                body = r.read(4000001)
                require(len(body) <= 4000000, "oversize DWD response")
                return body
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def url(run, var):
    return URL + var + "/r/" + run.strftime("%Y-%m-%dT%H") + "%3A00/s/"


def clock(t):
    return struct.pack(">H5B", t.year, t.month, t.day, t.hour, t.minute, 0)


def decode(b, var, h, run):
    require(b[:4] == b"GRIB" and b[6:8] == b"\x00\x02" and int.from_bytes(b[8:16]) == len(b)
            and b[-4:] == b"7777", "invalid GRIB2")
    d = {}
    i = 16
    while i < len(b) - 4:
        size = int.from_bytes(b[i:i+4])
        require(5 <= size <= len(b)-4-i and b[i+4] not in d, "bad GRIB section")
        d[b[i+4]] = b[i:i+size]
        i += size
    require(d[1][5:7] == b"\x00N" and d[1][12:19] == clock(run), "wrong DWD run")
    require(d[3].hex() == "000000230300000bba60000000650600003e01832c1507fbc73eb384139890094d2c60",
            "unexpected ICON-EU grid")
    p = d[4]
    step = h - 1 if var == "VMAX_10M" else 0 if var in ACC else h
    require(p[9:11] == bytes(PARAM[var]) and p[17] == 0 and int.from_bytes(p[18:22]) == step*60,
            "wrong parameter or offset")
    if var in WIND:
        require(p[22:28] == bytes([103, 0, 0, 0, 0, 10]), "wrong wind height")
    if var in ACC or var == "VMAX_10M":
        require(int.from_bytes(p[7:9]) == 8 and p[34:41] == clock(run + h*HOUR) and
                p[41:46] == bytes([1,0,0,0,0]) and p[46:49] == bytes([1 if var in ACC else 2, 2, 0])
                and int.from_bytes(p[49:53]) == 60*(h-step), "wrong interval")
    else:
        require(int.from_bytes(p[7:9]) == 0, "unexpected interval")
    n, template, ref, e, f, bits, _, flags, block, rsi = struct.unpack(">IHfHHBBBBH", d[5][5:])
    require(template == 42 and f == 0 and bits in (0, 16)
            and (flags, block, rsi) == (14, 32, 128), "unsupported packing")
    if var == "SNOWLMT":
        require(p[22] == 4 and p[28] == 101, "wrong snow level surfaces")
    mask = None
    if var == "SNOWLMT" and d[6][5] == 0:
        require(len(d[6]) == 6 + 768608//8, "wrong bitmap size")
        mask = np.unpackbits(np.frombuffer(d[6], np.uint8, offset=6)).astype(bool)
        require(mask.sum() == n, "wrong bitmap count")
    else:
        require(n == 768608 and d[6][5] == 255, "unsupported bitmap")
    if bits and n:
        raw = imagecodecs.aec_decode(d[7][5:], bitspersample=bits, flags=flags, blocksize=block,
                                     rsi=rsi, out=n*2+4096)
        values = ref + np.frombuffer(raw, ">u2", n).astype(np.float32) * 2.**(32768-e if e >= 32768 else e)
    else:
        values = np.full(n, ref, np.float32)
    if mask is None:
        return values
    grid = np.full(mask.size, np.nan, np.float32)
    grid[mask] = values
    return grid


def xyz(lat, lon):
    a, b = np.radians(lat.astype(float)), np.radians(lon.astype(float))
    return np.stack((np.cos(a)*np.cos(b), np.cos(a)*np.sin(b), np.sin(a)), axis=-1)*GRID["radius"]


def target(lat, lon):
    tree = cKDTree(xyz(lat, lon))
    p = Transformer.from_crs("+proj=aeqd +lat_0=52.3469 +lon_0=19.0926 +R=6370997 +units=m",
                             "EPSG:4326", always_xy=True)
    y, x = np.indices((GRID["height"], GRID["width"]))
    lo, la = p.transform(GRID["x0"]+(x+.5)*GRID["dx"], GRID["y0"]-(y+.5)*GRID["dy"])
    d, idx = tree.query(xyz(la, lo))
    require(d.max() < 7500, "incomplete EU coverage")
    return idx


def codes(prev, cur, u, v, gust):
    a, rg, rc, sg, sc = [c-b for c, b in zip(cur, prev)]
    r, s = rg+rc, sg+sc
    bad = (a < -.02) | (r < -.02) | (s < -.02) | (r+s > a+.02)
    a = np.where(bad, np.nan, np.maximum(a, 0))
    speed = np.hypot(u, v)
    values = {"total": np.sqrt(a)*20, "speed": speed*4, "gust": gust*4,
              "from": np.where(speed >= .5, np.degrees(np.arctan2(-u, -v)) % 360 / 1.5, np.nan)}
    for k, x in [("rain", r), ("snow", s)]:
        values[k] = np.where(a >= .1, 100*x/np.maximum(a, .1), np.nan)
    for k, z in values.items():
        code = np.clip(np.floor(z+.5), 0, 100 if k in ("rain", "snow") else 254)
        if k == "from":
            code %= 240
        yield k, np.nan_to_num(code+1, nan=0).astype(np.uint8)


def build(run, read, start=0, stop=24):
    """Produce adjacent intervals from a single cycle. Keep the v2 range unchanged."""
    require((start, stop) in ((0, 24), (24, 48), (48, 72)), "invalid range")
    doc = header("icon-eu", [{"name": "Deutscher Wetterdienst", "url": URL}])
    layers = {k: dict(id=k, unit=u, grid=dict(GRID, encoding=e), frames=[]) for k, (u, e) in FIELDS.items()}
    files = {}
    doc.update(runTime=iso(run), model="ICON-EU", maxRunAgeSeconds=23400, layers=list(layers.values()))
    idx = target(*(decode(read(k, 0), k, 0, run) for k in ("CLAT", "CLON")))
    step = 3 if start == 48 else 1

    def sample(pair):
        var, lead = pair
        data = decode(read(var, lead), var, lead, run)[idx]
        require(np.isfinite(data).all(), "invalid model values")
        return data

    with ThreadPoolExecutor(3) as pool:
        prev = list(pool.map(sample, [(k, start) for k in ACC]))
        for h in range(start + step, stop + 1, step):
            inputs = [(k, h) for k in ACC + WIND[:2]]
            inputs.extend(("VMAX_10M", i) for i in range(h-step+1, h+1))
            fields = list(pool.map(sample, inputs))
            gust = np.maximum.reduce(fields[7:])
            for k, pixels in codes(prev, fields[:5], fields[5], fields[6], gust):
                buf = io.BytesIO()
                Image.fromarray(pixels).save(buf, format="PNG")
                left = None if k in ("speed", "from") else iso(run + (h-step)*HOUR)
                layers[k]["frames"].append(frame(buf.getvalue(), "png", files, runTime=iso(run),
                                                validTime=iso(run + h*HOUR), intervalStart=left))
            prev = fields[:5]
    return doc, files


def check(doc):
    require(0 <= (now()-timestamp(doc["runTime"])).total_seconds() <= 23400, "expired model run")


def main():
    store = Store("icon-eu")
    old, tag = current(store)
    t = now()
    run = t.replace(hour=t.hour//3*3, minute=0, second=0, microsecond=0)
    # Publication starts more than two hours after initialization.
    if t-run < 2*HOUR:
        run -= 3*HOUR
    if old and timestamp(old["runTime"]) >= run:
        check(old)
        print("Already published", old["runTime"])
        return
    for var in ACC + WIND:
        try:
            directory = get(url(run, var))
        except urllib.error.HTTPError as error:
            # DWD sometimes creates the new cycle directory after the first poll.
            # Only a missing listing during handover may reuse a still-valid run.
            if error.code != 404 or not old or now() - run >= 3 * HOUR:
                raise
            check(old)
            print(f"::warning::Waiting for DWD {iso(run)} {var} directory. Keeping {old['runTime']}.")
            return
        if b'PT024H00M.grib2' not in directory:
            require(old, "initial cycle incomplete")
            check(old)
            print("Waiting for +24", var)
            return
    key = "target.json"
    data, target_tag = store.get(store.prefix + key)
    if data:
        require(timestamp(json.loads(data)["runTime"]) <= run, "older target")
    # Signal a bounded handover, not an instruction to hide the last complete forecast.
    store.put(key, encode({"runTime": iso(run), "startedAt": iso(t)}), target_tag)
    doc, files = build(run, lambda k, h: get(url(run, k) + f"PT{h:03}H00M.grib2"))
    publish(store, doc, files, tag, check)


if __name__ == "__main__":
    import sys
    import regional
    regional.dual(main, sys.modules[__name__])
