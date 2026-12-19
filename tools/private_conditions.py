"""Private avalanche updates. Never emit downloaded content to Actions."""
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

BUCKET = "namiar-weather-public"
PREFIX = "private/avalanche/v1/"
FILES = ("avalanche-regions.json", "conditions.json")
MAX = 4 * 1024 * 1024


def client():
    import boto3
    from botocore.config import Config
    account = os.environ["R2_ACCOUNT_ID"]
    if not re.fullmatch("[a-f0-9]{32}", account):
        raise ValueError("account")
    return boto3.client("s3", region_name="auto",
                        endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
                        config=Config(request_checksum_calculation="when_required"))


def validate(name, data):
    if name not in FILES or not 0 < len(data) <= MAX:
        raise ValueError("object")
    doc = json.loads(data)
    if doc.get("version") != 1:
        raise ValueError("version")
    if name == FILES[0]:
        if not isinstance(doc.get("regions"), dict) or not doc["regions"]:
            raise ValueError("regions")
    elif not (doc.get("generatedAt") and isinstance(doc.get("avalanche"), list)
              and isinstance(doc.get("upcomingAvalanche"), list)):
        raise ValueError("conditions")


def get(s3, name):
    try:
        r = s3.get_object(Bucket=BUCKET, Key=PREFIX+name)
    except s3.exceptions.NoSuchKey:
        return None, None
    data = r["Body"].read(MAX+1)
    validate(name, data)
    return data, r["ETag"]


def refresh(s3, run=subprocess.run):
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        old = {name: get(s3, name) for name in FILES}
        args = [sys.executable, "tools/conditions.py", "--topr", "--slovakia", "--gopr",
                "--regions", str(folder / FILES[0])]
        for name, flag in zip(FILES, ("--keep-regions", "--keep")):
            if old[name][0] is not None:
                saved = folder / ("previous-" + name)
                saved.write_bytes(old[name][0])
                args.extend((flag, str(saved)))
        # The builder handles upstream data. It does not need any cloud credentials.
        clean_env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "SYSTEMROOT") if k in os.environ}
        run(args+[str(folder / FILES[1])], env=clean_env, check=True, timeout=960,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        result = {name: (folder / name).read_bytes() for name in FILES}
        for name, body in result.items():
            validate(name, body)
        for name, body in result.items():
            previous, tag = old[name]
            if previous != body:
                condition = {"IfMatch": tag} if tag else {"IfNoneMatch": "*"}
                s3.put_object(Bucket=BUCKET, Key=PREFIX+name, Body=body,
                              ContentType="application/json", CacheControl="private, no-store", **condition)
            if get(s3, name)[0] != body:
                raise RuntimeError("readback")


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        refresh(client())
    except Exception as exc:
        raise SystemExit("Private refresh failed: " + type(exc).__name__) from None
    print("Private avalanche objects verified in R2.")
