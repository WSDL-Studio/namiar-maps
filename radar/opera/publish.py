"""Incremental, opt-in DEV publisher for EUMETNET OPERA CIRRUS (Python 3.12)."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

import convert as c

UTC = dt.UTC
ORD = "https://s3.r1.cloud.eumetsat.int/openradar-24h/"
BUCKET = "namiar-weather-public"
PREFIX = "dev/weather/opera/"
INDEX = "manifest.json"
WINDOW = 10800
STEP = 300
LAG = 600
LIMIT = 16 * 1024 * 1024
PNG_LIMIT = 2 * 1024 * 1024
# ListObjectsV2 pages per UTC day. ORD returns up to 1000 keys per page and a day holds roughly 950 OPERA
# composites, so two pages are normal; the budget only bounds a misbehaving listing.
PAGES = 4
ISO = "%Y-%m-%dT%H:%M:%SZ"
TAG = re.compile(r'[A-Fa-f0-9]{32}(?:-\d+)?')
SHA = re.compile("[a-f0-9]{64}")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def fetch(url, etag=None):
    headers = {"User-Agent": "Namiar-OPERA-DEV/1 (+https://github.com/WSDL-Studio/namiar-maps)"}
    if etag:
        headers["If-Match"] = f'"{etag}"'
    with urlopen(Request(url, headers=headers), timeout=15) as response:
        c.require(response.geturl().startswith(ORD), "unexpected ORD origin")
        if etag:
            c.require(response.headers.get("ETag", "").strip('"') == etag, "source changed during download")
        raw = response.read(LIMIT + 1)
        c.require(0 < len(raw) <= LIMIT, "invalid response size")
        return raw


S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


def page_entries(root, prefix):
    """The entries of one ListObjectsV2 page and its continuation token (None on the last page).

    The root must be ListBucketResult in the S3 namespace or unqualified, with exactly one IsTruncated of "true" or
    "false". Every Contents holds exactly one nonempty Key. KeyCount and Prefix, when present, appear once and match
    the delimiter-free request (no CommonPrefixes). A truncated page carries exactly one nonblank continuation token,
    returned unchanged; the caller never logs it.
    """
    ns = root.tag[:-len("ListBucketResult")] if root.tag.endswith("ListBucketResult") else None
    c.require(ns in ("", S3_NS), "malformed ORD page")

    def only(name):
        found = root.findall(ns + name)
        c.require(len(found) <= 1, f"malformed ORD page: {name}")
        return (found[0].text or "") if found else None

    flags = root.findall(ns + "IsTruncated")
    truncated = flags[0].text if len(flags) == 1 else None
    c.require(truncated in ("true", "false"), "invalid ORD truncation flag")
    c.require(not root.findall(ns + "CommonPrefixes"), "malformed ORD page: CommonPrefixes")
    entries = root.findall(ns + "Contents")
    for entry in entries:
        keys = entry.findall(ns + "Key")
        c.require(len(keys) == 1 and (keys[0].text or "").strip(), "malformed ORD page: Key")
    count = only("KeyCount")
    c.require(count is None or (count.isascii() and count.isdigit() and int(count) == len(entries)),
              "malformed ORD page: KeyCount")
    listed = only("Prefix")
    c.require(listed is None or listed == prefix, "malformed ORD page: Prefix")
    token = only("NextContinuationToken") if truncated == "true" else None
    c.require(truncated == "false" or (token and token.strip()), "invalid ORD continuation token")
    return entries, token


def day_listing(prefix, get=fetch):
    """Every entry under one day prefix, or an error: a partial listing is never returned.

    Follows ListObjectsV2 pages within the PAGES budget; each page is checked by page_entries(). The opaque
    NextContinuationToken is URL-encoded once into the fixed ORD request and never logged. Nothing else in the XML is
    followed. A repeated token, a key listed twice, a failed page or an exhausted budget fails the whole day.
    """
    base = ORD + "?list-type=2&prefix=" + prefix
    entries, keys, tokens, token = [], set(), set(), None
    for _ in range(PAGES):
        url = base if token is None else base + "&continuation-token=" + quote(token, safe="")
        try:
            root = ET.fromstring(get(url))
        except ET.ParseError:
            raise ValueError("malformed ORD page") from None
        page, token = page_entries(root, prefix)
        for entry in page:
            key = entry.find(root.tag[:-len("ListBucketResult")] + "Key").text
            c.require(key not in keys, "duplicate ORD key")
            keys.add(key)
            entries.append(entry)
        if token is None:
            return entries
        c.require(token not in tokens, "invalid ORD continuation token")
        tokens.add(token)
    raise ValueError("incomplete ORD index: page limit reached")


def discover(now, get=fetch):
    """Use UTC keys, including yesterday across midnight. Never follow URLs from XML."""
    found = {}
    oldest = now - dt.timedelta(seconds=WINDOW + LAG)
    for day in sorted({now.date(), oldest.date()}, reverse=True):
        prefix = day.strftime("%Y/%m/%d/OPERA/COMP/")
        for entry in day_listing(prefix, get):
            key = entry.findtext("{*}Key", "")
            match = c.FILENAME.fullmatch(key.removeprefix(prefix))
            if not key.startswith(prefix) or not match or match[2] != "DBZH":
                continue
            when = dt.datetime.strptime(match[1], "%Y%m%dT%H%M").replace(tzinfo=UTC)
            if when.date() != day or not oldest < when <= now:
                continue
            tag = entry.findtext("{*}ETag", "").strip('"')
            c.require(TAG.fullmatch(tag) and when.minute % 5 == 0 and when not in found, "invalid scan")
            found[when] = (key, tag)
    return found


def render(when, source):
    key, tag = source
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "scan.h5"
        path.write_bytes(fetch(ORD + key, tag))
        return c.convert(path, "DBZH", when)


def manifest(frames, now):
    layer = dict(id="opera-dbzh", product="CIRRUS", quantity="DBZH", unit="dBZ",
                 grid=c.grid("DBZH"), cadenceSeconds=STEP, maxLagSeconds=LAG,
                 windowSeconds=WINDOW, expectedFrames=WINDOW // STEP, frames=frames)
    doc = dict(schemaVersion=2, previewOnly=True, source="EUMETNET OPERA", sourceUrl=c.SOURCE,
               license="https://creativecommons.org/licenses/by/4.0/", changes="crop-reproject-8bit",
               generatedAt=now.strftime(ISO), layers=[layer])
    return dict(doc, revision=digest(encode(doc)))


def previous(doc, now):
    if doc is None:
        return {}
    generated = dt.datetime.strptime(doc["generatedAt"], ISO).replace(tzinfo=UTC)
    frames = doc["layers"][0]["frames"]
    c.require(0 < len(frames) <= WINDOW // STEP and doc == manifest(frames, generated),
              "invalid previous manifest")
    result = {}
    for f in frames:
        when = dt.datetime.strptime(f["observedAt"], ISO).replace(tzinfo=UTC)
        c.require(when.strftime(ISO) == f["observedAt"] and when <= generated <= now
                  and when.second == 0 and when.minute % 5 == 0 and when not in result, "invalid time")
        c.require(SHA.fullmatch(f["sha256"]) and f["path"] == 'frames/' + f["sha256"] + '.png'
                  and 0 < f["size"] <= PNG_LIMIT and TAG.fullmatch(f["sourceETag"]), "invalid frame")
        result[when] = f
    c.require(list(result) == sorted(result) and (max(result)-min(result)).total_seconds() < WINDOW,
              "invalid frame order or window")
    return result


def publish(store, now, listing=discover, convert=render, batch=3, clock=None, after=None, metrics=None):
    """Validate all inputs before writes. The only mutable key is swapped last with CAS."""
    started = time.monotonic()
    raw, etag = store.read(INDEX)
    old = previous(json.loads(raw) if raw is not None else None, now)
    scans = listing(now)
    c.require(scans, "no recent DBZH")
    latest = max(scans)
    c.require(not old or latest >= max(old), "refusing rollback")
    c.require(0 <= (now - latest).total_seconds() <= LAG, "latest scan outside freshness window")
    kept = dict(old)
    pending = [t for t in sorted(scans, reverse=True)
               if (latest-t).total_seconds() < WINDOW and
               (t not in kept or kept[t]["sourceETag"] != scans[t][1])]
    if not pending:
        if after:
            after(raw)
        return "unchanged"
    conversion = time.monotonic()
    blobs = {}
    rejected = []
    accepted = []
    for t in pending[:batch]:
        try:
            png = convert(t, scans[t])
        except c.NoCoverage:
            # Missing coverage is a gap, never evidence of clear skies. Keep the
            # attempt budget bounded and retry corrected inputs on a later run.
            rejected.append(t)
            print(f"::warning::No regional DBZH coverage at {t.strftime(ISO)}", flush=True)
            continue
        accepted.append(t)
        sha = digest(png)
        path = "frames/" + sha + ".png"
        blobs[path] = png
        kept[t] = dict(observedAt=t.strftime(ISO), path=path, sha256=sha, size=len(png),
                       sourceETag=scans[t][1])
    if rejected:
        if metrics is not None:
            metrics["no_coverage"] = len(rejected)
        if latest in rejected:
            # Only advance to an actual fresh observation. Never move backwards,
            # republish an old window or change the index just to record a gap.
            if not accepted or (old and max(accepted) <= max(old)) or (now - max(accepted)).total_seconds() > LAG:
                raise c.NoCoverage("no fresh covered scan")
            latest = max(accepted)
        if not accepted:
            if after:
                after(raw)
            return "unchanged"
    frames = [kept[t] for t in sorted(kept) if (latest-t).total_seconds() < WINDOW]
    previous(manifest(frames, now), now)
    upload = time.monotonic()
    for path, data in blobs.items():
        store.ensure(path, data)
    verification = time.monotonic()
    # Verify even the reused part of the window before advancing the pointer.
    def verify(item):
        path, sha = item
        data, _ = store.read(path)
        c.require(data is not None and digest(data) == sha and
                  all(f["size"] == len(data) for f in frames if f["path"] == path),
                  "missing or corrupt frame")
    unique = {f["path"]: f["sha256"] for f in frames}
    # Reuse the S3 client's HTTP pool. No concurrent pointer writes or extra requests.
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(verify, unique.items()))
    finish = clock() if clock else now
    c.require(now <= finish and (finish-latest).total_seconds() <= LAG, "stale before commit")
    doc = manifest(frames, finish)
    committing = time.monotonic()
    store.commit(encode(doc), etag)
    if metrics is not None:
        end = time.monotonic()
        metrics.update(
            index_read_ms=round((conversion - started) * 1000),
            conversion_ms=round((upload - conversion) * 1000),
            upload_ms=round((verification - upload) * 1000),
            verify_ms=round((committing - verification) * 1000),
            commit_ms=round((end - committing) * 1000),
            scan_age_at_commit_s=round((finish - latest).total_seconds() + end - committing, 2),
            converted=len(accepted),
        )
    if after and raw:
        after(raw)
    return f'{doc["revision"]} {len(frames)}/36 latest={latest.strftime(ISO)}'


class Local:
    """Single-process dry run using a directory with the same layout as the R2 prefix."""
    def __init__(self, path):
        self.path = path
        (path / "frames").mkdir(parents=True, exist_ok=True)

    def read(self, key):
        p = self.path / key
        if not p.exists():
            return None, None
        data = p.read_bytes()
        return data, digest(data)

    def ensure(self, key, data):
        if not (self.path / key).exists():
            (self.path / key).write_bytes(data)

    def commit(self, data, etag):
        c.require(self.read(INDEX)[1] == etag, "local manifest changed")
        with tempfile.NamedTemporaryFile(dir=self.path, delete=False) as f:
            f.write(data)
        Path(f.name).replace(self.path / INDEX)


class Weather:
    def __init__(self):
        import boto3
        from botocore.config import Config
        from botocore.exceptions import ClientError
        self.error = ClientError
        account = os.environ["R2_ACCOUNT_ID"]
        c.require(os.getenv("OPERA_R2_DEV") == "true" and re.fullmatch("[0-9a-f]{32}", account)
                  and os.getenv("AWS_ACCESS_KEY_ID") and os.getenv("AWS_SECRET_ACCESS_KEY"),
                  "missing DEV opt-in or credentials")
        self.s3 = boto3.client("s3", region_name="auto",
                               endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                               config=Config(request_checksum_calculation="when_required",
                                             retries={"max_attempts": 3}))

    def read(self, key):
        try:
            obj = self.s3.get_object(Bucket=BUCKET, Key=PREFIX+key)
        except self.error as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None, None
            raise
        limit = 65536 if key == INDEX else PNG_LIMIT
        with obj["Body"] as body:
            data = body.read(limit+1)
        c.require(0 < len(data) <= limit, "invalid R2 object size")
        return data, obj["ETag"]

    def put(self, key, data, mime, etag=None):
        condition = {"IfMatch": etag} if etag else {"IfNoneMatch": "*"}
        self.s3.put_object(Bucket=BUCKET, Key=PREFIX+key, Body=data, ContentType=mime,
                           ContentMD5=base64.b64encode(hashlib.md5(data).digest()).decode(), **condition)

    def ensure(self, key, data):
        try:
            self.put(key, data, "image/png")
        except self.error as exc:
            # A duplicate is safe only after publish() reads back and hashes it.
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
                raise

    def commit(self, data, etag):
        self.put(INDEX, data, "application/json", etag)


def utcnow():
    return dt.datetime.now(UTC).replace(microsecond=0)


def await_scan(listing=discover, clock=utcnow, sleep=time.sleep, metrics=None):
    """Wait only for the selected cycle. Current 5-minute jobs usually need just one list."""
    start = clock()
    # Target the most recent five-minute scan at least four minutes old.
    epoch = int(start.timestamp())
    target = dt.datetime.fromtimestamp((epoch - 240) // STEP * STEP, UTC)
    offsets = (260, 270, 285, 300, 330, 390, 450)
    age = (start - target).total_seconds()
    # Start immediately when already in the normal delivery window. Do not retry
    # a request in the same second or catch up on every missed historic attempt.
    schedule = [max(age, offsets[0])]
    schedule += [t for t in offsets if t >= schedule[0] + 8]
    calls = 0
    for offset in schedule:
        before = clock()
        wait = offset - (before - target).total_seconds()
        if wait < -1 and calls and offset != schedule[-1]:
            continue
        if wait > 0:
            sleep(wait)
        now = clock()
        if calls and (now - target).total_seconds() > offsets[-1] + 2:
            break
        if metrics is not None and not calls:
            metrics["first_listing_age_s"] = round((now - target).total_seconds(), 2)
        scans = listing(now)
        calls += 1
        if scans and max(scans) >= target:
            break
    if metrics is not None:
        metrics["last_listing_age_s"] = round((clock() - target).total_seconds(), 2)
        metrics["listings"] = calls
    latest = max(scans).strftime(ISO) if scans else 'missing'
    print(f"OPERA target={target.strftime(ISO)} latest={latest} listings={calls}", flush=True)
    if not scans or max(scans) < target:
        print("::warning::ORD scan delayed beyond retry window", flush=True)
    return scans


# Only the scheduled DEV path writes incident state. A new verified manifest
# automatically rearms the alert, even after a short recovery between two gaps.
INCIDENT = "ops/last-stale-manifest.txt"


def scheduled(store, scans, now, metrics):
    no_coverage = False
    if scans and (now - max(scans)).total_seconds() <= LAG:
        try:
            return publish(store, now, listing=lambda _: scans, clock=utcnow,
                           after=retention, metrics=metrics)
        except c.NoCoverage:
            no_coverage = True

    # A complete listing with no fresh DBZH is different from a failed listing.
    # Preserve validation errors, including a rollback to an older source scan.
    raw, _ = store.read(INDEX)
    old = previous(json.loads(raw) if raw is not None else None, now)
    c.require(not scans or not old or max(scans) >= max(old), "refusing rollback")
    marker = digest(raw or b"").encode("ascii")
    prior, etag = store.read(INCIDENT)
    first = prior != marker
    if first:
        store.put(INCIDENT, marker, "text/plain", etag)
    metrics["source_status"] = "no_coverage" if no_coverage else "upstream_stale"
    metrics["published"] = False
    last = max(old).strftime(ISO) if old else "unavailable"
    reason = "no regional coverage" if no_coverage else "upstream stale"
    message = f"OPERA {reason}. No update published. Last verified DBZH: {last}."
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as output:
            print("### " + message, file=output)
    if first:
        raise RuntimeError(message)
    print("::warning::" + message, flush=True)
    return metrics["source_status"] + " (repeat, no publication)"


def retention(raw):
    if utcnow().hour == 2:
        script = Path(__file__).resolve().parents[1] / "ops" / "retention.py"
        subprocess.run([sys.executable, str(script), "opera"], check=True, input=raw, timeout=180)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    target = cli.add_mutually_exclusive_group(required=True)
    target.add_argument("--out", type=Path)
    target.add_argument("--r2-dev", action="store_true")
    cli.add_argument("--loop", action="store_true", help="Single producer, one check per minute")
    args = cli.parse_args()
    store = Weather() if args.r2_dev else Local(args.out)
    while True:
        started = time.monotonic()
        try:
            if args.r2_dev and not args.loop:
                metrics = {}
                try:
                    scans = await_scan(metrics=metrics)
                    result = scheduled(store, scans, utcnow(), metrics)
                finally:
                    print("OPERA_TIMING " + json.dumps(metrics, sort_keys=True), flush=True)
            else:
                result = publish(store, utcnow(), clock=utcnow, after=retention if args.r2_dev else None)
            print(utcnow(), result, flush=True)
        except Exception as exc:
            if not args.loop:
                raise
            print(utcnow(), "publish failed", type(exc).__name__, flush=True)
        if not args.loop:
            break
        time.sleep(max(1, 60 - (time.monotonic() - started)))
