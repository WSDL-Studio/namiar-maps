"""Mirror a complete vector-tiles release to DEV, switching the R2 index last."""
from contextlib import closing
import base64
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from pmtiles.convert import mbtiles_to_pmtiles
from pmtiles.reader import MmapSource, Reader, all_tiles

BUCKET = "namiar-maps-public"
ROOT = "dev/maps/v1/"
CURRENT = ROOT + "current.json"
PLAN = json.loads(Path(__file__).with_name("map-sets.json").read_text())
SHADES = (".shade.png", ".shade-noc.png", ".shade-szlak-noc.png")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(file, algo="sha256"):
    with file.open("rb") as f:
        return hashlib.file_digest(f, algo).digest()


def validate(regions, plan=PLAN):
    require(set(regions) == set(plan), "Incomplete or unknown sets: " + str(sorted(set(regions) ^ set(plan))))
    for key, (kind, deps) in plan.items():
        r = regions[key]
        require(r["id"] == key and r.get("kind") == kind, key + ": kind")
        require(sorted(r.get("includes", [])) == sorted(deps), key + ": includes")
        require(r["minzoom"] == 8 and r["maxzoom"] == (14 if kind == "country" else 15), key + ": zoom")
        w, s, e, n = r["bbox"]
        require(-180 <= w < e <= 180 and -85.06 <= s < n <= 85.06, key + ": bbox")
        dt.datetime.strptime(r["built"], "%Y-%m-%dT%H:%MZ")
        expected = {key + ".mbtiles"}
        if kind != "country":
            expected.update(key + suffix for suffix in SHADES)
        require(set(r["files"]) == expected, key + ": files")
        for name, f in r["files"].items():
            limit = 16 * 1024**2 if name.endswith(".png") else 2 * 1024**3
            require(type(f["size"]) is int and 0 < f["size"] <= limit and
                    re.fullmatch("[0-9a-f]{64}", f["sha256"]), name + ": invalid metadata")


def convert(folder, entry):
    key = entry["id"]
    assets = {}
    shades = {}
    for name, info in entry["files"].items():
        file = folder / name
        require(file.stat().st_size == info["size"] and digest(file).hex() == info["sha256"], name + ": hash")
        if name.endswith(".png"):
            with file.open("rb") as f:
                require(f.read(8) == b"\x89PNG\r\n\x1a\n", name + ": png")
            assets[info["sha256"] + ".png"] = file
            shades[name] = info
    mb = folder / (key + ".mbtiles")
    pm = folder / "tiles.pmtiles"
    mbtiles_to_pmtiles(str(mb), str(pm), None)
    with pm.open("rb") as f, closing(sqlite3.connect(mb.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        source = MmapSource(f)
        header = Reader(source).header()
        hashes = {xyz: hashlib.sha256(b).digest() for xyz, b in all_tiles(source)}
        count = len(hashes)
        require(count and count == header["addressed_tiles_count"], key + ": tile count")
        for z, x, row, blob in db.execute("SELECT zoom_level,tile_column,tile_row,tile_data FROM tiles"):
            y = (1 << z) - 1 - row
            require(entry["minzoom"] <= z <= entry["maxzoom"] and 0 <= x < 2**z and 0 <= y < 2**z,
                    key + ": coordinates")
            require(0 < len(blob) <= 2097152 and hashes.pop((z, x, y), None) == hashlib.sha256(blob).digest()
                    and gzip.decompress(blob), key + ": tile mismatch")
        require(not hashes, key + ": unexpected tiles")
        del source
    sha = digest(pm).hex()
    assets[sha + ".pmtiles"] = pm
    spec = {k: entry[k] for k in ("id", "kind", "bbox", "minzoom", "maxzoom", "built")}
    spec.update(includes=entry.get("includes", []), source=entry["files"][mb.name], shades=shades,
                tileCount=count, archive=dict(size=pm.stat().st_size, sha256=sha))
    return spec, assets


def download(folder, names):
    # Only literal names from the reviewed set plan. No release-provided URLs or shell.
    args = ["gh", "release", "download", "vector-tiles", "--repo", "WSDL-Studio/namiar-maps",
            "--dir", str(folder)]
    for name in names:
        args += ["--pattern", name]
    subprocess.run(args, check=True, env={k: v for k, v in os.environ.items()
                                         if not k.startswith(("AWS_", "R2_"))})


def catalog():
    with tempfile.TemporaryDirectory() as tmp:
        download(tmp, ["vector-tiles.json"])
        return json.loads((Path(tmp) / "vector-tiles.json").read_bytes())["regions"]


class Store:
    def __init__(self):
        import boto3
        from botocore.config import Config
        from botocore.exceptions import ClientError
        self.error = ClientError
        account = os.environ["R2_ACCOUNT_ID"]
        require(re.fullmatch("[a-f0-9]{32}", account) and os.getenv("AWS_ACCESS_KEY_ID")
                and os.getenv("AWS_SECRET_ACCESS_KEY"), "Check MAPS_R2 secrets and R2_ACCOUNT_ID")
        self.s3 = boto3.client("s3", region_name="auto",
            endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
            config=Config(request_checksum_calculation="when_required", retries={"max_attempts": 4}))

    def get(self, key, head=False):
        try:
            op = self.s3.head_object if head else self.s3.get_object
            return op(Bucket=BUCKET, Key=key)
        except self.error as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                return None
            raise

    def put(self, key, data, mime, etag=None):
        opts = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
        checksum = digest(data, "md5") if isinstance(data, Path) else hashlib.md5(data).digest()
        opts.update(Bucket=BUCKET, Key=key, ContentType=mime,
                    ContentMD5=base64.b64encode(checksum).decode())
        if isinstance(data, Path):
            with data.open("rb") as f:
                self.s3.put_object(Body=f, **opts)
        else:
            self.s3.put_object(Body=data, **opts)

    def exists(self, key, size):
        obj = self.get(key, head=True)
        if not obj:
            return False
        require(obj["ContentLength"] == size, "Conflicting immutable object: " + key)
        return True

    def budget(self):
        used = sum(o["Size"] for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET)
                   for o in page.get("Contents", []))
        return 8_000_000_000 - used - 1_000_000


def keys(spec):
    yield spec["archive"]["sha256"] + ".pmtiles", spec["archive"]["size"]
    for item in spec["shades"].values():
        yield item["sha256"] + ".png", item["size"]


def publish(store, read=catalog, fetch=download, plan=PLAN):
    original = store.get(CURRENT)
    old = json.loads(original["Body"].read()) if original else None
    prior = {r["id"]: r for r in old["regions"]} if old else {}
    entries = read()
    validate(entries, plan)
    require(set(prior) <= set(entries), "Unexpected region removal")
    for key, spec in prior.items():
        require(entries[key]["built"] >= spec["built"], key + ": refusing older build")
    left = store.budget()
    regions = []
    for key, item in sorted(entries.items()):
        fingerprint = hashlib.sha256(encode(item)).hexdigest()
        spec = prior.get(key, {})
        if spec.get("fingerprint") != fingerprint or not all(store.exists(k, n) for k,n in keys(spec)):
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                fetch(folder, sorted(item["files"]))
                spec, assets = convert(folder, item)
                spec["fingerprint"] = fingerprint
                for name, data in assets.items():
                    size = data.stat().st_size
                    if not store.exists(name, size):
                        left -= size
                        require(left >= 0, "DEV map budget 8 GB reached. Review retained revisions.")
                        store.put(name, data, "image/png" if name.endswith(".png") else "application/octet-stream")
                        require(store.exists(name, size), name + ": upload missing")
        regions.append(spec)
        print(key, spec["tileCount"], spec["archive"]["size"], flush=True)
    require(encode(read()) == encode(entries), "Release changed during mirroring")
    revision = hashlib.sha256(encode(regions)).hexdigest()[:24]
    if old and old["revision"] == revision:
        print("Already published", revision)
        return
    index = dict(schemaVersion=1, revision=revision, regions=regions)
    body = encode(index)
    require(len(body) <= 262144, "Oversized index")
    key = ROOT + "revisions/" + revision + ".json"
    if not store.get(key, head=True):
        store.put(key, body, "application/json")
    require(store.get(key)["Body"].read() == body, "Invalid revision")
    if old:
        index["previous"] = old["revision"]
    store.put(CURRENT, encode(index), "application/json", original["ETag"] if original else None)
    require(store.get(CURRENT)["Body"].read() == encode(index), "Index read-back failed")
    print("Published DEV maps", revision)


if __name__ == "__main__":
    publish(Store())
