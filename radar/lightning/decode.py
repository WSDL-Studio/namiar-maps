"""Offline preview of original EUMETSAT Data Store LI L2 LFL full-disk ZIPs."""
from datetime import datetime, timezone
from hashlib import md5
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile
import argparse
import json

import h5py
import numpy as np

UTC = timezone.utc
EPOCH = datetime(2000, 1, 1, tzinfo=UTC).timestamp()
REGION = (11, 47, 25, 56)  # west, south, east, north, includes neighbouring areas
MAX_FLASHES = 500_000
WARNINGS = ("l1b_missing_warning", "l1b_geolocation_warning", "l1b_radiometric_warning")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def iso(t):
    return datetime.fromtimestamp(round(t * 1000) / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def stamp(f, name):
    return datetime.strptime(f.attrs[name].decode("ascii"), "%Y%m%d%H%M%S").replace(tzinfo=UTC).timestamp()


def read_archive(path):
    """Read only the two declared NetCDF files, without unpacking to disk."""
    with ZipFile(path) as z:
        names = z.namelist()
        require(len(names) <= 32 and len(names) == len(set(names)), "unexpected ZIP layout")
        require(z.getinfo("manifest.xml").file_size <= 256 * 1024, "manifest too large")
        root = ElementTree.fromstring(z.read("manifest.xml"))
        entries = [e for e in root.findall("./{*}dataSection/{*}dataObject")
                   if e.findtext("{*}format") == "NetCDF"]
        require(len(entries) == 2, "expected one LFL body and one trailer")
        files = {}
        for entry in entries:
            name = entry.findtext("{*}path")
            require(name in names and name.endswith(".nc") and "LI-2-LFL--FD--" in name,
                    "unexpected product member")
            kind = "body" if "CHK-BODY" in name else "trailer" if "CHK-TRAIL" in name else None
            require(kind and kind not in files, "unrecognized or duplicate chunk")
            size = z.getinfo(name).file_size
            require(0 < size == int(entry.findtext("{*}size")) <= 32 * 1024**2, "bad member size")
            data = z.read(name)
            digest = entry.find("{*}checksum")
            # EUMETSAT's packaged checksum checks corruption, not authenticity.
            require(digest is not None and digest.get("algorithm") == "md5" and
                    md5(data, usedforsecurity=False).hexdigest() == digest.text, "bad member checksum")
            files[kind] = (name, data)
        return files


def field(f, name, shape=None):
    require(isinstance(f.get(name, getlink=True), h5py.HardLink), "bad link: " + name)
    d = f[name]
    require(isinstance(d, h5py.Dataset) and not d.is_virtual and not d.external
            and (d.ndim == 1 if shape is None else d.shape == shape), "bad dataset: " + name)
    return d


def packed(f, name, n, units=None):
    d = field(f, name, (n,))
    if units:
        require(d.attrs["units"] == units, "bad units: " + name)
    raw = d[:]
    require(not np.any(raw == np.asarray(d.attrs["_FillValue"]).item()), "fill value: " + name)
    scale = np.asarray(d.attrs["scale_factor"]).item()
    offset = np.asarray(d.attrs["add_offset"]).item()
    require(np.isfinite(scale) and scale > 0 and np.isfinite(offset), "bad packing: " + name)
    return raw.astype(np.float64) * scale + offset


def truncation_scope(indices, selected):
    """Classify full-disk truncations without assuming a zero- or one-based index."""
    n = selected.size
    if (indices.dtype.kind != "u" or indices.dtype.itemsize != 2 or not 0 < indices.size <= n
            or n > 65535 or any(attr in indices.attrs for attr in
                                ("_FillValue", "missing_value", "scale_factor", "add_offset"))
            or indices.attrs.get("long_name") != b"Truncated flash indices"):
        return "unknown"
    rows = indices[:].astype(np.int64)
    # Require both indexing conventions to be valid. Reject endpoints rather than
    # inferring a convention from an unexpected sentinel or out-of-range value.
    if rows.min() < 1 or rows.max() >= n or np.unique(rows).size != rows.size:
        return "unknown"
    if selected[rows].any() or selected[rows - 1].any():
        return "possible_regional"
    return "outside"


def decode(path, bbox=REGION, *, assess_truncation=False):
    west, south, east, north = bbox
    require(-180 <= west < east <= 180 and -90 <= south < north <= 90, "invalid bounding box")
    files = read_archive(path)
    name, data = files["body"]
    with h5py.File(BytesIO(data), "r") as f, h5py.File(BytesIO(files["trailer"][1]), "r") as trailer:
        for chunk in (f, trailer):
            require(chunk.attrs["product_id"] == b"LI-2-LFL-x-FD" and
                    chunk.attrs["environment"] == b"OPE", "not operational LFL")
        for key in ("platform", "time_coverage_start", "time_coverage_end", "repeat_cycle_in_day"):
            require(f.attrs[key] == trailer.attrs[key], "inconsistent " + key)
        require(field(trailer, "available_body_chunks", (1,))[0].decode() == name,
                "body missing from trailer")
        start, end = stamp(f, "time_coverage_start"), stamp(f, "time_coverage_end")
        require(end - start == 600, "unexpected product duration")
        platform = f.attrs["platform"].decode("ascii")
        warnings = [key for key in WARNINGS if field(f, key, ())[()] != 0]
        truncated = field(f, "truncated_flashes")
        if truncated.size:
            warnings.append("truncated_flashes")
        n = field(f, "flash_id").size
        require(n <= MAX_FLASHES, "too many flashes")
        ids = field(f, "flash_id", (n,))[:]
        require(ids.dtype.kind == "u" and len(np.unique(ids)) == n, "invalid or duplicate flash IDs")
        clock = field(f, "flash_time", (n,))
        require(clock.attrs["units"] == b"seconds since 2000-01-01 00:00:00.0" and
                clock.attrs["time_standard"] == b"UTC", "unsupported time reference")
        require(clock.dtype.kind == "f" and clock.dtype.itemsize == 8, "bad time precision")
        times = clock[:] + EPOCH
        # The first contributing event can precede the nominal interval.
        require(np.all((times >= start - 10) & (times < end + 1)), "unexpected time outside cycle")
        lat = packed(f, "latitude", n, b"degrees_north")
        lon = packed(f, "longitude", n, b"degrees_east")
        require(np.all((abs(lat) <= 90) & (abs(lon) <= 180)), "bad coordinates")
        score = packed(f, "flash_filter_confidence", n)
        require(np.all((score >= 0) & (score <= 1.000001)), "bad filter score")
        selected = (lat >= south) & (lat <= north) & (lon >= west) & (lon <= east)
        rows = [{"id": int(ids[i]), "observedAt": iso(times[i]),
                 "lat": round(float(lat[i]), 6), "lon": round(float(lon[i]), 6),
                 "filterScore": round(float(score[i]), 6)}
                for i in np.flatnonzero(selected)]
        rows.sort(key=lambda row: (row['observedAt'], row['id']))
        year = datetime.fromtimestamp(stamp(trailer, "date_created"), UTC).year
        result = {
            "previewOnly": True, "source": "EO:EUM:DAT:0691", "platform": platform,
            "sourceUrl": "https://data.eumetsat.int/product/EO:EUM:DAT:0691",
            "attribution": f"Contains modified EUMETSAT Meteosat data {year}",
            "license": "https://creativecommons.org/licenses/by/4.0/",
            "changes": "UTC timestamp conversion, unpacking, field and geographic selection",
            "windowStart": iso(start), "windowEnd": iso(end),
            "productCreatedAt": iso(stamp(trailer, "date_created")),
            "bbox": list(bbox), "warnings": warnings, "coverageVerified": False,
            "state": "degraded" if warnings else "detections" if rows else "no_detections",
            "sourceCount": n, "flashes": rows,
        }
        if assess_truncation and truncated.size:
            result["truncationScope"] = truncation_scope(truncated, selected)
        return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path)
    cli.add_argument("--bbox", nargs=4, type=float, default=REGION, metavar=("W", "S", "E", "N"))
    args = cli.parse_args()
    print(json.dumps(decode(args.archive, args.bbox), allow_nan=False, separators=(",", ":")))
