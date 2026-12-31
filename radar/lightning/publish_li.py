"""Publish one verified regional LI snapshot. Never expose the upstream archive."""
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import logging
import os
import re
import sys
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from decode import decode, iso, REGION, WARNINGS, require

COLLECTION = "EO:EUM:DAT:0691"
CLOUD_PROBE = "FCI-2-CLM"
CATALOG = "https://api.eumetsat.int/data/search-products/2.0.0/os?pi=" + COLLECTION + "&format=json&c=6"
BUCKET = "namiar-weather-public"
PREFIX = "dev/weather/lightning/li/"
INDEX = PREFIX + "manifest.json"
MAX_BODY = 8 * 1024**2
MAX_INDEX = 65536
MAX_LAG = 900
ID = re.compile(r"W_XX-EUMETSAT-Darmstadt,IMG\+SAT,MTI\d\+LI-2-LFL--FD--x-x--ARC-x_C_EUMT_\d{14}_L2PF_OPE_(\d{14})_(\d{14})_N__O_\d{4}_\d{4}")


def encode(x):
    return json.dumps(x, separators=(",", ":"), allow_nan=False, sort_keys=True).encode()


def stamp(value):
    dt = datetime.fromisoformat(value)
    require(dt.tzinfo is not None, "UTC required")
    return dt.timestamp()


def key(data):
    return "frames/" + hashlib.sha256(data).hexdigest() + ".json"


def catalog():
    with urlopen(Request(CATALOG, headers={"User-Agent": "Namiar-LI/1.0", "Cache-Control": "no-cache"}),
                 timeout=15) as response:
        return json.loads(response.read(256 * 1024))["features"]


def select(items, now):
    candidates = []
    for item in items:
        match = ID.fullmatch(item["id"])
        props = item["properties"]
        require(match and props["parentIdentifier"] == COLLECTION, "bad collection or id")
        start, end = map(stamp, props["date"].split("/"))
        for t, name in zip((start, end), match.groups()):
            require(datetime.fromtimestamp(t, timezone.utc).strftime("%Y%m%d%H%M%S") == name, "window mismatch")
        updated = stamp(props["updated"])
        if end - start == 600 and end <= now + 5 and now - end <= MAX_LAG and updated <= now + 5:
            candidates.append((end, updated, item["id"]))
    return max(candidates, default=None)


def discover(clock=time.time, get=catalog, sleep=time.sleep):
    target = int(clock() // 600) * 600
    # Check at start and after 30, 60 and 90 seconds, only while waiting for the current cycle.
    for delay in (0, 30, 30, 30):
        if delay:
            sleep(delay)
        try:
            candidate = select(get(), clock())
        except HTTPError as exc:
            if exc.code == 429:
                raise RuntimeError("rate limited, defer to next cycle") from None
            if exc.code < 500:
                raise
            continue
        except (OSError, TimeoutError):
            continue
        if candidate and candidate[0] >= target - 10:
            return candidate
    raise RuntimeError("no complete current cycle")


def download(product_id, *, collection=COLLECTION, limit=32 * 1024**2):
    from eumdac import DataStore
    from eumdac.auth import Creds
    from eumdac.token import OAuth2Token
    token = OAuth2Token()
    if os.getenv("EUMDAC_USER") and os.getenv("EUMDAC_PW"):
        token.set_credentials(Creds(os.environ["EUMDAC_USER"], os.environ["EUMDAC_PW"]))
    product = DataStore(token).get_product(collection, product_id)
    with product.open() as stream:
        raw = stream.read(limit + 1)
    require(0 < len(raw) <= limit, "ZIP size")
    return raw


class Weather:
    def __init__(self):
        import boto3
        from botocore.config import Config
        account = os.environ["R2_ACCOUNT_ID"]
        require(re.fullmatch("[a-f0-9]{32}", account), "invalid account")
        self.s3 = boto3.client("s3", region_name="auto",
                               endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                               config=Config(request_checksum_calculation="when_required", retries={"max_attempts": 2}))

    def get(self, name):
        try:
            res = self.s3.get_object(Bucket=BUCKET, Key=name)
        except self.s3.exceptions.NoSuchKey:
            return None, None
        require(res["ContentLength"] <= (MAX_INDEX if name == INDEX else MAX_BODY), "oversize object")
        return res["Body"].read(), res["ETag"]

    def put(self, name, data, previous=None, *, content_type="application/json"):
        condition = {"IfMatch": previous} if previous else {"IfNoneMatch": "*"}
        self.s3.put_object(Bucket=BUCKET, Key=name, Body=data, ContentType=content_type, **condition)


class QualityError(ValueError):
    """Report only known flag names. Never interpolate upstream text into workflow logs."""

    def __init__(self, flags, end, scope=None):
        names = [name for name in (*WARNINGS, "truncated_flashes") if name in flags]
        if len(names) != len(flags):
            names.append("unknown_flag")
        self.reasons = ",".join(names) or "unknown_flag"
        if "truncated_flashes" in names:
            safe = scope if scope in ("unknown", "possible_regional", "outside") else "unknown"
            self.reasons += f" scope={safe}"
        self.window = iso(end)
        super().__init__("degraded input")


def checked_snapshot(product, end, fetch, *, allow_outside=False):
    doc = decode(BytesIO(fetch(product)), assess_truncation=True)
    scope = doc.pop("truncationScope", None)
    require(stamp(doc["windowEnd"]) == end and stamp(doc["windowStart"]) == end - 600, "wrong window")
    require(doc["platform"] == product.split("IMG+SAT,")[1].split("+")[0], "wrong platform")
    require(doc["bbox"] == list(REGION) and doc["previewOnly"] is True, "invalid preview scope")
    if doc["warnings"]:
        require(doc["state"] == "degraded", "invalid preview state")
        if not (allow_outside and scope == "outside" and doc["warnings"] == ["truncated_flashes"]):
            raise QualityError(doc["warnings"], end, scope)
        # No selected row is truncated under either possible index convention.
        doc["warnings"] = []
        doc["state"] = "detections" if doc["flashes"] else "no_detections"
        print(f"LI regional check {iso(end)}: truncated_flashes outside selection only")
    require(doc["state"] == ("detections" if doc["flashes"] else "no_detections"), "invalid preview state")
    return doc


def publish(store, candidate, fetch=download, clock=time.time, *, allow_outside=False):
    end, updated, product = candidate
    existing, etag = store.get(INDEX)
    previous = json.loads(existing) if existing else None
    if previous:
        require(previous["source"] == COLLECTION and previous["schemaVersion"] == 1, "invalid previous index")
        prior = (stamp(previous["windowEnd"]), stamp(previous["catalogUpdatedAt"]))
        if (end, updated) <= prior:
            return "already published"
    doc = checked_snapshot(product, end, fetch, allow_outside=allow_outside)
    data = encode(doc)
    require(len(data) <= MAX_BODY, "regional payload too large")
    path = key(data)
    full = PREFIX + path
    before, _ = store.get(full)
    if before is None:
        store.put(full, data)
    require(store.get(full)[0] == data, "readback mismatch")
    now = clock()
    require(-5 <= now - end <= MAX_LAG, "expired cycle")
    frame = dict(path=path, size=len(data), count=len(doc["flashes"]),
                 windowStart=doc["windowStart"], windowEnd=doc["windowEnd"])
    history = []
    for old in (previous or {}).get("frames", []):
        t = stamp(old["windowEnd"])
        if end - 3600 < t <= end - 600:
            require(re.fullmatch(r"frames/[0-9a-f]{64}\.json", old["path"]), "bad previous path")
            history.append(old)
    frames = history[-5:] + [frame]
    gaps = [b["windowStart"] for a, b in zip(frames, frames[1:]) if a["windowEnd"] != b["windowStart"]]
    index = {k: v for k, v in doc.items() if k != "flashes"}
    index.update(schemaVersion=1, frames=frames, gapsBefore=gaps, maxLagSeconds=MAX_LAG,
                 catalogUpdatedAt=iso(updated), publishedAt=iso(now))
    body = encode(index)
    require(len(body) <= MAX_INDEX, "oversize index")
    store.put(INDEX, body, etag)
    require(store.get(INDEX)[0] == body, "index readback mismatch")
    return f"verified {doc['windowEnd']} regional={frame['count']} frames={len(frames)} gaps={len(gaps)}"


def inspect_product(product, fetch=download):
    match = ID.fullmatch(product)
    require(match is not None, "invalid product ID")
    start, end = [datetime.strptime(s, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp()
                  for s in match.groups()]
    require(end - start == 600, "wrong window")
    try:
        checked_snapshot(product, end, fetch)
    except QualityError as exc:
        return f"::warning title=LI inspection::Rejected {exc.window} flags={exc.reasons}. Read-only."
    return f"LI inspection: {iso(end)} passed quality checks. Read-only."


def run(args):
    if args == ["--inspect"]:
        product = os.getenv("LI_INSPECT_PRODUCT", "")
        if product == CLOUD_PROBE:
            from inspect_clm import measure
            return measure(download)
        return inspect_product(product)
    require(not args and not os.getenv("LI_INSPECT_PRODUCT"), "invalid mode")
    return publish(Weather(), discover(), allow_outside=os.getenv("LI_REGIONAL_TRUNCATION_DEV") == "true")


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        require(os.getenv("LI_DEV") == "true", "disabled")
        require(bool(os.getenv("EUMDAC_USER") and os.getenv("EUMDAC_PW")), "missing credentials")
        if sys.argv[1:] == ["--inspect"] and os.getenv("LI_INSPECT_PRODUCT") == CLOUD_PROBE:
            # The manual cloud probe on Ubuntu has a separate time budget.
            import signal
            signal.alarm(60)
        print(run(sys.argv[1:]))
    except QualityError as exc:
        print(f"::error title=LI quality gate::Rejected {exc.window} flags={exc.reasons}. "
              "No frame or manifest written. Check the age of the last verified observation.")
        raise SystemExit(1) from None
    except Exception as exc:
        # Never print an upstream exception, URL, credentials or response body in public logs.
        safe = str(exc) if type(exc) in (RuntimeError, ValueError) and str(exc) in (
            "missing credentials", "disabled", "invalid preview scope", "invalid preview state", "expired cycle",
            "invalid mode", "invalid product ID", "wrong window", "wrong platform",
            "no complete current cycle", "readback mismatch", "index readback mismatch",
            "rate limited, defer to next cycle") else type(exc).__name__
        action = "Inspection" if sys.argv[1:] == ["--inspect"] else "LI publication"
        raise SystemExit(action + " failed: " + safe) from None
