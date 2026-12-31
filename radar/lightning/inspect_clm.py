"""Decode one authenticated FCI cloud mask and measure the regional conversion."""
from datetime import datetime, timezone
from hashlib import md5
from io import BytesIO
import json
import re
import struct
import time
from urllib.request import Request, urlopen
from xml.etree import ElementTree
from zipfile import ZipFile
import zlib

import h5py
import numpy as np

from decode import field, iso, require

COLLECTION = "EO:EUM:DAT:0678"
CATALOG = "https://api.eumetsat.int/data/search-products/2.0.0/os?pi=" + COLLECTION + "&format=json&c=6"
ID = re.compile(r"W_XX-EUMETSAT-Darmstadt,IMG\+SAT,(MTI\d)\+FCI-2-CLM--FD--x-x---x_C_EUMT_"
                r"\d{14}_L2PF_OPE_(\d{14})_(\d{14})_N__O_\d{4}_\d{4}")
MAX_BYTES = 32 * 1024**2
SIDE = 5568
SHAPE = (SIDE, SIDE)
CLOUD = ("Not processed", "Cloud free", "Cloud contaminated", "Cloud filled",
         "Dust contaminated", "Dust filled", "Ash contaminated", "Ash filled",
         "Snow or ice contaminated", "Undefined")
QUALITY = ("Not processed", "Good quality", "Poor quality", "Poor quality")


def catalog(url=CATALOG):
    request = Request(url, headers={"User-Agent": "Namiar-CLM/1.0", "Cache-Control": "no-cache"})
    with urlopen(request, timeout=12) as response:
        return json.loads(response.read(256 * 1024))["features"]


def latest(items, now, pattern=ID, collection=COLLECTION):
    candidates = []
    for item in items:
        props = item["properties"]
        match = pattern.fullmatch(item["id"])
        require(match and props["parentIdentifier"] == collection, "unexpected collection")
        start, end = [datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                      for s in props["date"].split("/")]
        require((start.strftime("%Y%m%d%H%M%S"), end.strftime("%Y%m%d%H%M%S")) == match.groups()[1:]
                and (end - start).total_seconds() == 600, "unexpected window")
        updated = datetime.fromisoformat(props["updated"])
        require(updated.tzinfo is not None, "missing publication timezone")
        digest = props["extraInformation"]["md5"]
        require(re.fullmatch("[a-f0-9]{32}", digest), "missing archive checksum")
        if 0 <= now - end.timestamp() <= 1920 and end <= updated and updated.timestamp() <= now:
            candidates.append((end.timestamp(), updated.timestamp(), item["id"], digest))
    require(candidates, "no recent complete scan")
    return max(candidates)


def unpack(raw, product, digest, pattern=ID, product_type="CLM", limit=MAX_BYTES):
    require(0 < len(raw) <= limit and md5(raw, usedforsecurity=False).hexdigest() == digest,
            "invalid archive size or checksum")
    platform, start, end = pattern.fullmatch(product).groups()
    with ZipFile(BytesIO(raw)) as archive:
        names = archive.namelist()
        require(len(names) <= 32 and len(names) == len(set(names)), "unexpected archive layout")

        def xml(name):
            require(archive.getinfo(name).file_size <= 256 * 1024, "oversize metadata")
            return ElementTree.fromstring(archive.read(name))

        metadata = xml("EOPMetadata.xml")
        require(metadata.findtext(".//{*}identifier") == product, "unexpected product")
        for field_name, expected in (("beginPosition", start), ("endPosition", end)):
            value = metadata.findtext("./{*}phenomenonTime/{*}TimePeriod/{*}" + field_name)
            dt = datetime.fromisoformat(value)
            nominal = datetime.strptime(expected, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
            require(dt.tzinfo is not None and dt == nominal, "metadata window mismatch")
        entries = [e for e in xml("manifest.xml").findall("./{*}dataSection/{*}dataObject")
                   if e.findtext("{*}format") == "NetCDF"]
        require(len(entries) == 1, "expected one NetCDF")
        entry = entries[0]
        name = entry.findtext("{*}path")
        require(name == entry.get("ID") and name.endswith(".nc") and f"{platform}+FCI-2-{product_type}--FD" in name
                and f"_OPE_{start}_{end}_" in name, "wrong member")
        require(0 < archive.getinfo(name).file_size == int(entry.findtext("{*}size")) <= limit,
                "unexpected NetCDF size")
        data = archive.read(name)
        checksum = entry.find("{*}checksum")
        require(checksum is not None and checksum.get("algorithm") == "md5"
                and md5(data, usedforsecurity=False).hexdigest() == checksum.text, "invalid member checksum")
        return data


def indexes(lon, lat, axes, projection):
    """Map radians to zero-based FCI row and column; sweep y, positive x west."""
    a, b, height = projection
    e2 = 1 - (b / a)**2
    n = a / np.sqrt(1 - e2 * np.sin(lat)**2)
    x = height + a - n * np.cos(lat) * np.cos(lon)
    y = n * np.cos(lat) * np.sin(lon)
    z = n * (1 - e2) * np.sin(lat)

    def nearest(angle, axis):
        result = np.rint((angle - axis[0]) / (axis[1] - axis[0]))
        require(np.all((result >= 0) & (result < SIDE)), "outside source grid")
        return result.astype(int)

    return nearest(np.arctan2(z, np.hypot(x, y)), axes[1]), nearest(-np.arctan2(y, x), axes[0])


SIZE = (400, 400)


def grid(f):
    pr = field(f, "mtg_geos_projection", ()).attrs
    require(pr["grid_mapping_name"] == b"geostationary" and pr["sweep_angle_axis"] == b"y"
            and pr["longitude_of_projection_origin"].item() == pr["latitude_of_projection_origin"].item() == 0,
            "unexpected projection")
    projection = tuple(pr[k].item() for k in ("semi_major_axis", "semi_minor_axis", "perspective_point_height"))
    require(projection == (6378137, 6356752, 35786400), "unexpected ellipsoid or satellite height")
    axes = []
    for name, direction in (("x", -1), ("y", 1)):
        d = field(f, name, (SIDE,))
        require(d.dtype.kind == "i" and d.attrs["unit"] == b"radian", "unknown axis")
        axis = d[:].astype(float) * d.attrs["scale_factor"].item() + d.attrs["add_offset"].item()
        require(np.allclose(np.diff(axis), direction * 5.5887776e-5, rtol=1e-6, atol=1e-12)
                and abs(axis[0] + axis[-1]) < 1e-7, "unexpected scan angles")
        axes.append(axis)

    # Inverse spherical AEQD at the centres of the half-resolution IMGW cells.
    x, y = np.meshgrid(-461757.9 + (np.arange(SIZE[1]) - (SIZE[1] - 400) + 0.5) * 2308.804,
                       463927.4 - (np.arange(SIZE[0]) + 0.5) * 2319.6104)
    rho = np.hypot(x, y)
    c = rho / 6370997
    p = np.deg2rad(52.3469)
    lat = np.arcsin(np.cos(c) * np.sin(p) + y * np.sin(c) * np.cos(p) / rho)
    lon = np.deg2rad(19.0926) + np.arctan2(x * np.sin(c), rho * np.cos(p) * np.cos(c) - y * np.sin(p) * np.sin(c))
    return indexes(lon, lat, axes, projection)


def classes(f, row, col, *, detailed=False):
    top, left = row.min(), col.min()
    window = np.s_[top:row.max()+1, left:col.max()+1]

    def read(name, meanings):
        d = field(f, name, SHAPE)
        enum = h5py.check_dtype(enum=d.dtype)
        require(enum and len(enum) == len(meanings) and d.dtype.itemsize == 1
                and [dim[0].name for dim in d.dims] == ["/number_of_rows", "/number_of_columns"]
                and d.attrs["grid_mapping"] == b"mtg_geos_projection", "unexpected mask layout")
        labels = {code: label.split(" (")[0] for label, code in enum.items()}
        require(labels == dict(enumerate(meanings)), "unknown enum")
        values = d[window][row - top, col - left]
        require(values.min() >= 0 and values.max() < len(meanings), "unknown class")
        return values

    state = read("cloud_state", CLOUD)
    quality = read("quality_overall_processing", QUALITY)
    # Do not present low confidence, snow, ice, ash or dust as clear skies.
    codes = np.array([0, 1, 2, 3 if detailed else 2, 0, 0, 0, 0, 0, 0], dtype=np.uint8)[state]
    codes[quality != 1] = 0
    require(codes.any(), "no usable observations")
    return codes


def png(codes):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", codes.shape[1], codes.shape[0], 8, 0, 0, 0, 0)
    rows = np.pad(codes, ((0, 0), (1, 0))).tobytes()
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


def convert(candidate, download, times, clock=time.time, *, detail=None):
    end, updated, product, digest = candidate
    raw = download(product, collection=COLLECTION)
    times.append(time.perf_counter())
    data = unpack(raw, product, digest)
    times.append(time.perf_counter())
    with h5py.File(BytesIO(data), "r") as f:
        platform, start, _ = ID.fullmatch(product).groups()
        require(f.attrs["platform"] == platform.encode() and f.attrs["product_id"] == b"FCI2CLMFDHSI"
                and f.attrs["time_coverage_start"] == start.encode(), "unexpected NetCDF")
        coords = grid(f)
        times.append(time.perf_counter())
        states = classes(f, *coords, detailed=True)
        codes = np.minimum(states, 2)
        if detail is not None:
            detail.append(png(states))
    times.append(time.perf_counter())
    image = png(codes)
    times.append(time.perf_counter())
    phases = ("catalog", "authDownload", "verifyUnpack", "geometry", "classify", "png")
    ms = {k: round((b - a) * 1000) for k, a, b in zip(phases, times, times[1:])}
    ms["total"] = round((times[-1] - times[0]) * 1000)
    return image, {"source": COLLECTION, "end": iso(end), "catalogLagSeconds": round(updated - end),
                   "ageSeconds": round(clock() - end), "zipBytes": len(raw), "netcdfBytes": len(data),
                   "states": np.bincount(states.ravel(), minlength=4).tolist(),
                   "pngBytes": len(image), "unknownClearCloud": np.bincount(codes.ravel(), minlength=3).tolist(),
                   "milliseconds": ms}


def measure(download, get=catalog, clock=time.time):
    times = [time.perf_counter()]
    candidate = latest(get(), clock())
    times.append(time.perf_counter())
    _, report = convert(candidate, download, times, clock)
    return json.dumps(report, sort_keys=True)
