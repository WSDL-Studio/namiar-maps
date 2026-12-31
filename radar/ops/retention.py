"""Bounded retention for immutable DEV weather frames. Never list or mutate a maps bucket."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

BUCKET = "namiar-weather-public"
ROOTS = {
    "imgw": "dev/weather/pl/radar/",
    "opera": "dev/weather/opera/",
    "cells": "dev/weather/storm-cells/",
    "li": "dev/weather/lightning/li/",
    "mask": "dev/weather/clouds/fci/",
    "tops": "dev/weather/cloud-tops/",
    "icon": "dev/weather/icon-eu/",
}
WRITERS = {
    "weather-radar": ("imgw",),
    "opera-dev": ("opera", "cells"),
    "lightning-dev": ("li", "mask", "tops"),
    "icon-eu-dev": ("icon",),
}
LAYERS = {"opera": ("opera-dbzh", 36), "cells": ("storm-cells", 12),
          "mask": ("fci-clm", 18), "tops": ("fci-ctth", 18)}
FIELDS = {"total", "rain", "snow", "speed", "gust", "from"}
GRACE = dt.timedelta(hours=72)
MAX_KEYS = 800
HEX = re.compile("[0-9a-f]{64}")


def check(ok):
    if not ok:
        raise ValueError("unsafe retention inventory or pointer")


def valid(source, name):
    suffix = ".json" if source in ("cells", "li") else ".png"
    return name.startswith("frames/") and name.endswith(suffix) and bool(HEX.fullmatch(name[7:-len(suffix)]))


def protect(source, doc, timeline=False):
    refs = set()

    def collect(frames, limit, exact=None):
        check(isinstance(frames, list) and 1 <= len(frames) <= limit)
        if exact is not None:
            check(len(frames) == exact)
        for f in frames:
            if source == "imgw":
                check(f["url"].startswith("/v1/weather/pl/radar/"))
                path = f["url"].removeprefix("/v1/weather/pl/radar/")
            else:
                path = f["path"]
                if source != "li":
                    check(path[7:71] == f["sha256"])
            check(valid(source, path))
            refs.add(path)

    if source == "imgw":
        check(doc["schemaVersion"] == 1 and doc["region"] == "pl" and HEX.fullmatch(doc["revision"]))
        rate, total = doc["layers"]
        check(rate["id"] == "radar" and total["id"] == "radar-sum")
        collect(rate["frames"], 36, total["frameCount"])
        collect(total["frames"], 1)
    else:
        check(doc["previewOnly"] is True)
        if source == "li":
            check(doc["schemaVersion"] == 1 and doc["source"] == "EO:EUM:DAT:0691")
            collect(doc["frames"], 6)
        elif source == "icon":
            check(doc["schemaVersion"] == (3 if timeline else 2) and doc["model"] == "ICON-EU")
            groups = doc["runs"] if timeline else [doc]
            check(1 <= len(groups) <= 32)
            for g in groups:
                layers = g["layers"]
                check(len(layers) == 6 and {x["id"] for x in layers} == FIELDS)
                terms = [f["validTime"] for f in layers[0]["frames"]]
                if timeline:
                    check(g["segment"] in ("hourly", "extended"))
                for layer in layers:
                    collect(layer["frames"], 48, None if timeline else 24)
                    check([f["validTime"] for f in layer["frames"]] == terms)
                    check(all(f["runTime"] == g["runTime"] for f in layer["frames"]))
        else:
            layer, = doc["layers"]
            expected, limit = LAYERS[source]
            check(doc["schemaVersion"] == 2 and layer["id"] == expected)
            collect(layer["frames"], limit)

    # Refuse unknown additional frame-bearing structures instead of ignoring them.
    def walk(v):
        if isinstance(v, dict):
            for value in v.values():
                walk(value)
        elif isinstance(v, list):
            for value in v:
                walk(value)
        elif isinstance(v, str) and "frames/" in v:
            check(v.removeprefix("/v1/weather/pl/radar/") in refs)
    walk(doc)
    return refs


def pointers(store, source):
    root = ROOTS[source]
    names = ["current.json" if source == "imgw" else "manifest.json"]
    if source == "icon":
        names.append("timeline.json")
    refs, tags = set(), []
    for name in names:
        doc, tag = store.pointer(root + name)
        check(tag)
        refs.update(protect(source, doc, name == "timeline.json"))
        tags.append(tag)
    return refs, tags


def inventory(store, source, now, protected):
    root = ROOTS[source]
    prefix = root + "frames/"
    seen, old = set(), {}
    total = ignored = 0
    for row in store.list(prefix):
        key = row["Key"]
        name = key[len(root):]
        check(key.startswith(prefix) and name not in seen and len(seen) < 50000)
        seen.add(name)
        size = row["Size"]
        check(type(size) is int and size >= 0)
        total += size
        if not valid(source, name):
            ignored += 1
            continue
        if name in protected:
            check(size > 0)
            continue
        stamp = dt.datetime.fromisoformat(row["LastModified"])
        check(stamp.tzinfo and stamp <= now + dt.timedelta(minutes=1))
        if now - stamp >= GRACE:
            old[name] = (stamp, size, row["ETag"])
    check(protected <= seen)
    report = dict(source=source, mode="audit", objects=len(seen), bytes=total, ignored=ignored,
                  protected=len(protected), eligible=len(old), eligibleBytes=sum(v[1] for v in old.values()),
                  deleted=0, deletedBytes=0)
    return old, report


def sweep(store, source, now, previous=None, apply=False):
    current, tags = pointers(store, source)
    protected = current | (previous or set())
    old, report = inventory(store, source, now, protected)
    check(pointers(store, source) == (current, tags))
    if apply:
        check(previous and all(valid(source, x) for x in previous))
        report["mode"] = "apply"
        if old:
            # Stay under the serialized writer lock. Re-list to reject refreshed objects.
            again, _ = inventory(store, source, now, protected)
            check(again == old)
            keys = sorted(old, key=lambda k: (old[k][0], k))[:MAX_KEYS]
            check(keys and not protected.intersection(keys) and all(valid(source, k) for k in keys))
            check(pointers(store, source) == (current, tags))
            store.delete([ROOTS[source] + k for k in keys])
            report.update(deleted=len(keys), deletedBytes=sum(old[k][1] for k in keys))
            check(pointers(store, source) == (current, tags))
    return report


def emit(report):
    line = "R2 retention " + json.dumps(report)
    print(line, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            print(line + "\n", file=out)


class Remote:
    def __init__(self):
        account = os.environ['R2_ACCOUNT_ID']
        check(re.fullmatch('[0-9a-f]{32}', account))
        self.endpoint = 'https://' + account + '.r2.cloudflarestorage.com'

    def aws(self, action, *args):
        cmd = ['aws', '--no-cli-pager', '--output', 'json', '--region', 'auto',
               '--endpoint-url', self.endpoint, 's3api', action, '--bucket', BUCKET, *args]
        proc = subprocess.run(cmd, capture_output=True, timeout=12, env={
            **os.environ, 'AWS_REQUEST_CHECKSUM_CALCULATION': 'when_required', 'AWS_MAX_ATTEMPTS': '2'})
        if proc.returncode:
            raise RuntimeError(action + ' failed')
        return json.loads(proc.stdout)

    def pointer(self, key):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'index'
            reply = self.aws('get-object', '--key', key, str(path))
            check(0 < path.stat().st_size <= 262144)
            return json.loads(path.read_bytes()), reply['ETag']

    def list(self, prefix):
        cursor = []
        for _ in range(50):
            page = self.aws('list-objects-v2', '--prefix', prefix, '--no-paginate', *cursor)
            yield from page.get('Contents', [])
            if page['IsTruncated'] is False:
                return
            cursor = ['--continuation-token', page['NextContinuationToken']]
        raise RuntimeError('inventory exceeds safety limit')

    def delete(self, keys):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'batch.json'
            path.write_text(json.dumps({'Objects': [{'Key': k} for k in keys], 'Quiet': False}))
            reply = self.aws('delete-objects', '--delete', 'file://'+str(path))
            check(not reply.get('Errors') and {d['Key'] for d in reply['Deleted']} == set(keys))


def guarded_writer():
    repo = "WSDL-Studio/namiar-maps"
    check(os.environ["GITHUB_REPOSITORY"] == repo and os.environ["GITHUB_REF"] == "refs/heads/main")
    for writer in WRITERS:
        if os.environ["GITHUB_WORKFLOW_REF"] == f"{repo}/.github/workflows/{writer}.yml@refs/heads/main":
            return writer
    raise ValueError("unexpected workflow")


def audit_all():
    check(guarded_writer() == "icon-eu-dev" and os.environ["GITHUB_EVENT_NAME"] == "push")
    from concurrent.futures import ThreadPoolExecutor

    def audit(source):
        try:
            return sweep(Remote(), source, dt.datetime.now(dt.UTC))
        except Exception as exc:
            return dict(source=source, mode="audit", error=type(exc).__name__)

    with ThreadPoolExecutor(max_workers=3) as pool:
        for report in pool.map(audit, ROOTS):
            emit(report)


if __name__ == "__main__":
    if sys.argv[1:] == ["audit-all"]:
        audit_all()
    else:
        source, = sys.argv[1:]
        check(source in ("imgw", "opera"))
        now = dt.datetime.now(dt.UTC)
        if now.hour == 2 and now.minute < 10 and source in WRITERS[guarded_writer()]:
            # Keep both existing readers in audit mode until the inventories have been reviewed.
            emit(sweep(Remote(), source, now, protect(source, json.load(sys.stdin))))
