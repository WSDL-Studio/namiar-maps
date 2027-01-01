"""Only content-addressed DEV frames and a conditional, read-back verified index."""
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

BUCKET = "namiar-weather-public"
ROOT = "dev/weather/"
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
FEATURES = {"storm-cells": "STORM_CELLS_R2_DEV", "icon-eu": "ICON_EU_R2_DEV"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    t = datetime.fromisoformat(value)
    require(t.utcoffset() is not None, "UTC offset missing")
    return t.astimezone(timezone.utc)


def iso(t):
    return t.isoformat().replace("+00:00", "Z")


def encode(doc):
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def header(name, sources, year=""):
    words = json.loads(Path(__file__).with_name(name + ".json").read_text("utf8").replace("{year}", year))
    return dict(schemaVersion=2, previewOnly=True, synthetic=False, label="TEST", license=LICENSE,
                source=" + ".join(s["name"] for s in sources), sourceUrl=sources[0]["url"],
                sources=sources, translations=words, **words["en"])


def frame(raw, ext, files, **attrs):
    sha = digest(raw)
    path = f"frames/{sha}.{ext}"
    files[path] = raw
    return dict(path=path, sha256=sha, size=len(raw), **attrs)


class Store:
    def __init__(self, name):
        import boto3
        from botocore.config import Config
        account = os.environ["R2_ACCOUNT_ID"]
        require(os.environ.get(FEATURES[name]) == "true" and re.fullmatch("[0-9a-f]{32}", account)
                and os.getenv("AWS_ACCESS_KEY_ID") and os.getenv("AWS_SECRET_ACCESS_KEY"), "DEV disabled")
        self.prefix = name + "/"
        self.s3 = boto3.client("s3", region_name="auto", endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                               config=Config(request_checksum_calculation="when_required", connect_timeout=5,
                                             read_timeout=8, retries={"max_attempts": 2}))

    def get(self, key):
        try:
            r = self.s3.get_object(Bucket=BUCKET, Key=ROOT + key)
        except self.s3.exceptions.NoSuchKey:
            return None, None
        with r["Body"] as stream:
            require(0 < r["ContentLength"] <= 8000000, "unexpected size")
            return stream.read(), r["ETag"]

    def put(self, key, data, etag=None):
        condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
        self.s3.put_object(Bucket=BUCKET, Key=ROOT + self.prefix + key, Body=data,
                           ContentType="image/png" if key.endswith(".png") else "application/json", **condition)

    def verify(self, ref, files):
        path = ref["path"]
        if path in files:
            try:
                self.put(path, files[path])
            except self.s3.exceptions.ClientError as exc:
                if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
                    raise
        data = self.get(self.prefix + path)[0]
        require(data and digest(data) == ref["sha256"] and len(data) == ref["size"], "frame verification failed")
        if ROOT == "dev/weather/regional/" and self.prefix.startswith("icon-eu/") and os.getenv("RUNNER_TEMP"):
            # Reuse this job's already verified PNGs. Cache failures never affect the primary publication.
            try:
                folder = Path(os.environ["RUNNER_TEMP"]) / "icon-regional"
                folder.mkdir(exist_ok=True)
                (folder / ref["sha256"]).write_bytes(data)
            except OSError:
                pass


def current(store):
    data, tag = store.get(store.prefix + "manifest.json")
    return (json.loads(data) if data else None), tag


def publish(store, doc, files, tag, check):
    refs = {f["path"]: f for layer in doc["layers"] for f in layer["frames"]}
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda f: store.verify(f, files), refs.values()))
    doc["generatedAt"] = iso(now())
    check(doc)
    doc["revision"] = digest(encode(doc))
    store.put("manifest.json", encode(doc), tag)
    require(current(store)[0] == doc, "index verification failed")
    print(store.prefix, doc["revision"], len(refs), "verified objects", sum(f["size"] for f in refs.values()), "bytes")
