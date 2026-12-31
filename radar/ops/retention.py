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
    "sky": "dev/weather/icon-eu/sky/",
}
WRITERS = {
    "weather-radar": ("imgw",),
    "opera-dev": ("opera", "cells"),
    "lightning-dev": ("li", "mask", "tops"),
    "icon-eu-dev": ("icon", "sky"),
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
        elif source == "sky":
            check(doc["schemaVersion"] == 1 and doc["model"] == "ICON-EU" and doc["synthetic"] is False)
            check(HEX.fullmatch(doc["timelineRevision"]) and HEX.fullmatch(doc["revision"]))
            rows = doc["terms"]
            check(1 <= len(rows) <= 56 and len({r["validTime"] for r in rows}) == len(rows))
            if "timeline" in doc:
                check(doc["timelineRevision"] == doc["timeline"]["revision"])
                protect("icon", doc["timeline"], True)
                doc = {k: v for k, v in doc.items() if k != "timeline"}
            depth = [r["cloudDepth"] for r in rows if "cloudDepth" in r]
            if depth:
                collect(depth, 56)
            for field in ("cloudCover", "weatherCode"):
                collect([r[field] for r in rows], 56)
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
            if source == "mask":
                details = [f["detail"] for f in layer["frames"] if "detail" in f]
                if details:
                    collect(details, limit)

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


REGIONAL = {"mask", "tops", "icon", "sky"}


def location(store, source):
    if not getattr(store, "regional", False):
        return ROOTS[source]
    check(source in REGIONAL)
    return ROOTS[source].replace("dev/weather/", "dev/weather/regional/")


def pointers(store, source, verify_at=None):
    root = location(store, source)
    names = ["current.json" if source == "imgw" else "manifest.json"]
    if source == "icon":
        names.append("timeline.json")
    refs, tags = set(), []
    revision = None
    for name in names:
        doc, tag = store.pointer(root + name)
        check(tag)
        if verify_at is not None:
            if source == "icon":
                if name == "manifest.json":
                    revision = doc["revision"]
                    check(HEX.fullmatch(revision))
                else:
                    check(doc["baseRevision"] == revision)
                stamp, limit = doc["runTime"], 23400
            elif source == "sky":
                stamp, limit = doc["runTime"], 23400
            elif source == "li":
                stamp, limit = doc["windowEnd"], 900
            else:
                tail = doc["layers"][0]["frames"][-1]
                stamp, limit = tail["observedAt"], 1920 if source in ("tops", "mask") else 600
            check(0 <= (verify_at - dt.datetime.fromisoformat(stamp)).total_seconds() <= limit)
        refs.update(protect(source, doc, name == "timeline.json"))
        tags.append(tag)
    if source == "icon":
        # A concurrent handover can still expose the previous immutable frames via v4.
        paired, tag = store.pointer(root + "sky/manifest.json")
        check(tag)
        tags.append(tag)
        if "timeline" in paired:
            check(paired["timelineRevision"] == paired["timeline"]["revision"])
            refs.update(protect("icon", paired["timeline"], True))
    return refs, tags


def inventory(store, source, now, protected, removed=()):
    root = location(store, source)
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
            check(row["ETag"] and size > 0)
            old[name] = (stamp, size, row["ETag"])
    check(protected <= seen and seen.isdisjoint(removed))
    report = dict(source=source, mode="audit", objects=len(seen), bytes=total, ignored=ignored,
                  protected=len(protected), eligible=len(old), eligibleBytes=sum(v[1] for v in old.values()),
                  deleted=0, deletedBytes=0)
    return old, report


def sweep(store, source, now, previous=None, apply=False):
    current, tags = pointers(store, source, now if apply else None)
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
            store.delete([location(store, source) + k for k in keys])
            report.update(deleted=len(keys), deletedBytes=sum(old[k][1] for k in keys))
            check(pointers(store, source) == (current, tags))
            inventory(store, source, now, protected, keys)
    return report


def emit(report):
    line = "R2 retention " + json.dumps(report)
    print(line, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            print(line + "\n", file=out)


class Remote:
    def __init__(self, regional=False):
        self.regional = regional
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
        # AWS CLI v2 follows the service's continuation tokens in one process.
        # Keep each verification independent. Never resume from a partial inventory.
        result = self.aws('list-objects-v2', '--prefix', prefix, '--page-size', '1000',
                          '--max-items', '50000')
        rows = result.get('Contents', [])
        check(isinstance(rows, list) and 0 < len(rows) < 50000)
        check(not result.get('CommonPrefixes') and result.get('Prefix', prefix) == prefix)
        check(not result.get('NextToken') and not result.get('NextContinuationToken'))
        check(result.get('IsTruncated', False) is False)
        check(result.get('KeyCount', len(rows)) == len(rows))
        yield from rows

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


def due(writer, now):
    # ICON can produce 2496 frames per day. Its timer can slip by hours.
    # Radar and satellite snapshots run in two short windows instead of every scan.
    if writer == "icon-eu-dev":
        return True
    return now.hour in (9, 21) and 30 <= now.minute < 42


def enabled(source, switch):
    policy = json.loads(Path(__file__).with_name("retention.json").read_bytes())
    check(set(policy) == set(ROOTS) and set(policy.values()) <= {"audit", "apply"})
    return policy[source] == "apply" and switch in ("", "apply")


def eligible_writer(writer):
    event = os.environ["GITHUB_EVENT_NAME"]
    check(event == "workflow_dispatch" or
          (writer == "icon-eu-dev" and event in ("schedule", "push")))
    check(not os.getenv("LI_INSPECT_PRODUCT"))


def run(phase, now):
    writer = guarded_writer()
    eligible_writer(writer)
    check(phase in ("before", "after"))
    switch = os.getenv("WEATHER_RETENTION", "")
    if switch not in ("audit", "apply", "") or (phase == "before" and not due(writer, now)):
        return
    identity = [writer, os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"], os.environ["GITHUB_SHA"]]

    def process(source, regional):
        label = ("regional-" if regional else "") + source
        file = Path(os.environ["RUNNER_TEMP"]) / ("weather-snapshot-" + label + ".json")
        try:
            if phase == "before":
                refs, _ = pointers(Remote(regional), source)
                with file.open("x") as out:
                    json.dump(dict(job=identity, frames=sorted(refs), time=now.isoformat()), out)
                return
            if not file.exists() or (source in ("cells", "icon", "sky", "mask", "tops") and
                                     os.getenv("RESULT_"+source.upper()) != "success"):
                return
            snapshot = json.loads(file.read_bytes())
            age = now - dt.datetime.fromisoformat(snapshot["time"])
            check(snapshot["job"] == identity and dt.timedelta() <= age <= dt.timedelta(minutes=24))
            refs = set(snapshot["frames"])
            check(refs and all(valid(source, k) for k in refs))
            report = sweep(Remote(regional), source, now, refs, enabled(source, switch))
            emit(dict(report, source=label))
        except Exception as exc:
            # Do not log account details, paths, response bodies or credentials.
            print(f"::warning::Weather retention {phase} incomplete for {label} ({type(exc).__name__})", flush=True)


    # Both inventories run under the existing writer lock and timeout. No cross-grid deletes.
    def sweep_group(regional):
        for source in WRITERS[writer]:
            if not regional or source in REGIONAL:
                process(source, regional)

    if REGIONAL.intersection(WRITERS[writer]):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(sweep_group, (False, True)))
    else:
        sweep_group(False)


if __name__ == "__main__":
    phase, = sys.argv[1:]
    run(phase, dt.datetime.now(dt.UTC))
