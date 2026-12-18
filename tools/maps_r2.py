"""Mirror a complete vector-tiles release to DEV, switching the R2 index last."""
from contextlib import closing, contextmanager
import argparse
import time
import uuid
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
LIMIT = 15_000_000_000
RESERVE = 1_000_000
GRACE_MS = 72 * 3600 * 1000
LOCK = ROOT + "writer.json"
# The legacy Tatry URLs always remain addressable, even without current.json.
PINNED = {
    "484d02d21e91e0c38c3ab494a3de8233547bb4107aa83161baa1986a49d4b278.pmtiles",
    "77fc1cb368e645c506129c8b271d776adcc7216ac445997f6d9b90a20bb21847.png",
    "ab4f7d6ca1961656790bdd90103e602e8037edb3298104469410b9c200025d9f.png",
    "09ef43e312deb0f3a09a5c2a6d0d27921546442154655c9e0d23f0807c7569e7.png",
}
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
                return self.s3.put_object(Body=f, **opts)['ETag']
        else:
            return self.s3.put_object(Body=data, **opts)['ETag']

    def exists(self, key, size):
        obj = self.get(key, head=True)
        if not obj:
            return False
        require(obj["ContentLength"] == size, "Conflicting immutable object: " + key)
        return True

    def budget(self):
        used = sum(o["Size"] for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET)
                   for o in page.get("Contents", []))
        return LIMIT - used - RESERVE

    def delete(self, key):
        require(re.fullmatch(r"[a-f0-9]{64}\.(pmtiles|png)", key) and key not in PINNED, "Protected key")
        self.s3.delete_object(Bucket=BUCKET, Key=key)


def keys(spec):
    yield spec["archive"]["sha256"] + ".pmtiles", spec["archive"]["size"]
    for item in spec["shades"].values():
        yield item["sha256"] + ".png", item["size"]


@contextmanager
def writer(store):
    # All CLI mutations share a conditional lock. A crashed writer needs operator review.
    previous = store.get(LOCK)
    if previous:
        require(json.loads(previous["Body"].read())["busy"] is False, "R2 map writer is locked")
    token = uuid.uuid4().hex
    etag = store.put(LOCK, encode(dict(busy=True, token=token)), "application/json",
                     previous["ETag"] if previous else None)
    try:
        yield
    finally:
        store.put(LOCK, encode(dict(busy=False, token=token)), "application/json", etag)


def revision_key(rev):
    require(re.fullmatch("[0-9a-f]{24}", rev), "Invalid revision")
    return ROOT + "revisions/" + rev + ".json"


def snapshot(store, rev):
    obj = store.get(revision_key(rev))
    require(obj, "Missing snapshot " + rev)
    data = json.loads(obj["Body"].read())
    require(data["schemaVersion"] == 1 and data["revision"] == rev and
            hashlib.sha256(encode(data["regions"])).hexdigest()[:24] == rev, "Snapshot mismatch")
    return data


def objects(regions):
    return {key: size for region in regions for key, size in keys(region)}


def verify(store, regions):
    for name, size in objects(regions).items():
        require(store.exists(name, size), "Missing immutable object: " + name)


def history(old, revision, now):
    if not old:
        return []
    keep = {e["revision"]: e["until"] for e in old.get("retained", [])}
    if old.get("previous"):
        keep[old["previous"]] = now + GRACE_MS
    keep.pop(old["revision"], None)
    keep.pop(revision, None)
    require(len(keep) <= 256, "Run --prune before publishing more revisions")
    return [dict(revision=k, until=v) for k, v in sorted(keep.items())]


def switch(store, original, old, target):
    index = dict(target)
    if old:
        index["previous"] = old["revision"]
        index["retained"] = history(old, target["revision"], int(time.time()*1000))
    body = encode(index)
    require(len(body) <= 262144, "Oversized index")
    etag = store.put(CURRENT, body, "application/json", original["ETag"] if original else None)
    try:
        require(store.get(CURRENT)["Body"].read() == body, "Index read-back failed")
    except Exception:
        if old and etag:
            # Never undo somebody else's newer write.
            store.put(CURRENT, encode(old), "application/json", etag)
        raise
    print("Published DEV maps", target["revision"])


def rollback(store, expected):
    original = store.get(CURRENT)
    old = json.loads(original["Body"].read())
    require(old["revision"] == expected and old.get("previous"), "Unexpected live version or no predecessor")
    target = snapshot(store, old["previous"])
    verify(store, target["regions"])
    switch(store, original, old, target)


def prune(store, apply=False):
    # Only snapshots explicitly retired by this publisher can nominate files.
    original = store.get(CURRENT)
    if not original:
        return 0
    data = json.loads(original["Body"].read())
    require(snapshot(store, data["revision"])["regions"] == data["regions"], "Unexpected current index")
    protected = set(PINNED)
    for rev in {data["revision"], data.get("previous", data["revision"])}:
        regions = snapshot(store, rev)["regions"]
        verify(store, regions)
        protected.update(objects(regions))
    now = int(time.time()*1000)
    candidates, retained = {}, []
    for record in data.get("retained", []):
        files = objects(snapshot(store, record["revision"])["regions"])
        require(type(record["until"]) is int and record["until"] > 0, "Invalid retirement time")
        if record["until"] > now:
            protected.update(files)
            retained.append(record)
        else:
            candidates.update(files)
    obsolete = sorted(candidates.keys() - protected)
    total = sum(candidates[k] for k in obsolete if store.exists(k, candidates[k]))
    print("Expired unique assets:", len(obsolete), "reclaimable bytes:", total)
    if apply and retained != data.get("retained", []):
        require(store.get(CURRENT, head=True)["ETag"] == original["ETag"], "Index changed")
        for key in obsolete:
            store.delete(key)
        data["retained"] = retained
        store.put(CURRENT, encode(data), "application/json", original["ETag"])
    return total


def publish(store, read=catalog, fetch=download, plan=PLAN):
    original = store.get(CURRENT)
    old = json.loads(original["Body"].read()) if original else None
    prior = {r["id"]: r for r in old["regions"]} if old else {}
    entries = read()
    validate(entries, plan)
    require(set(prior) <= set(entries), "Unexpected region removal")
    for key, spec in prior.items():
        require(entries[key]["built"] >= spec["built"], key + ": refusing older build")
    regions, pending = [], {}
    with tempfile.TemporaryDirectory() as stage:
        for key, item in sorted(entries.items()):
            fingerprint = hashlib.sha256(encode(item)).hexdigest()
            spec = prior.get(key, {})
            if spec.get("fingerprint") != fingerprint or not all(store.exists(k, n) for k,n in keys(spec)):
                with tempfile.TemporaryDirectory(dir=stage) as tmp:
                    folder = Path(tmp)
                    fetch(folder, sorted(item["files"]))
                    spec, assets = convert(folder, item)
                    spec["fingerprint"] = fingerprint
                    for name, data in assets.items():
                        if name not in pending and not store.exists(name, data.stat().st_size):
                            pending[name] = data.replace(Path(stage) / name)
            regions.append(spec)
            print(key, spec["tileCount"], spec["archive"]["size"], flush=True)
        require(encode(read()) == encode(entries), "Release changed during mirroring")
        revision = hashlib.sha256(encode(regions)).hexdigest()[:24]
        index = dict(schemaVersion=1, revision=revision, regions=regions)
        body = encode(index)
        require(len(body) <= 262144, "Oversized index")
        if old:
            require(snapshot(store, old["revision"])["regions"] == old["regions"], "Invalid live index")
        needed = sum(p.stat().st_size for p in pending.values())
        left = store.budget()
        peak = LIMIT - left + needed
        print("DEV maps projected bytes including reserve:", peak, "new:", needed)
        for threshold in (8, 12):
            if peak >= threshold * 10**9:
                print(f"::warning::DEV maps projected usage reaches {threshold} GB")
        require(needed <= left, "DEV map budget 15 GB exceeded. Run --audit before --prune.")
        for name, data in pending.items():
            store.put(name, data, "image/png" if name.endswith(".png") else "application/octet-stream")
        verify(store, regions)
        if old and old["revision"] == revision:
            print("Already published", revision)
            return
        if old:
            verify(store, old["regions"])
        require(encode(read()) == encode(entries), "Release changed during upload")
        key = revision_key(revision)
        if not store.get(key, head=True):
            store.put(key, body, "application/json")
        require(store.get(key)["Body"].read() == body, "Invalid revision")
        switch(store, original, old, index)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--audit", action="store_true")
    mode.add_argument("--prune", action="store_true")
    mode.add_argument("--rollback", metavar="EXPECTED_CURRENT")
    args = parser.parse_args()
    store = Store()
    if args.audit:
        prune(store)
    else:
        with writer(store):
            if args.rollback:
                rollback(store, args.rollback)
            elif args.prune:
                prune(store, apply=True)
            else:
                publish(store)
