"""Retention for the two serialized DEV weather writers. Python 3.12 and AWS CLI v2."""
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

BUCKET = 'namiar-weather-public'
ROOTS = {'imgw': ('dev/weather/pl/radar/', 'current.json'),
         'opera': ('dev/weather/opera/', 'manifest.json')}
PNG = re.compile(r'frames/[a-f0-9]{64}\.png')
REV = re.compile(r'revisions/[a-f0-9]{64}\.json')
GRACE = 72 * 3600
MAX_KEYS = 800


def check(ok):
    if not ok:
        raise ValueError('unsafe retention inventory or pointer')


def protect(source, doc):
    refs = set()
    layers = doc['layers']
    if source == 'imgw':
        check(doc['schemaVersion'] == 1 and doc['region'] == 'pl' and
              [layer['id'] for layer in layers] == ['radar', 'radar-sum'])
        key = 'revisions/' + doc['revision'] + '.json'
        check(REV.fullmatch(key) and len(layers[1]['frames']) == 1 and
              len(layers[0]['frames']) == layers[1]['frameCount'])
        refs.add(key)
    else:
        check(source == 'opera' and doc['schemaVersion'] == 2 and
              len(layers) == 1 and layers[0]['id'] == 'opera-dbzh')
    for layer in layers:
        check(1 <= len(layer['frames']) <= 36)
        for f in layer['frames']:
            if source == 'opera':
                path = f['path']
                check(path == 'frames/' + f['sha256'] + '.png')
            else:
                check(f['url'].startswith('/v1/weather/pl/radar/'))
                path = f['url'].removeprefix('/v1/weather/pl/radar/')
            check(PNG.fullmatch(path))
            refs.add(path)
    return refs


def sweep(store, source, now, apply=False, previous=None):
    prefix, index = ROOTS[source]
    doc, etag = store.pointer(prefix+index)
    live = protect(source, doc)
    protected = live | (protect(source, previous) if previous else set())
    seen, old = set(), {}
    total = 0
    for row in store.list(prefix):
        key = row['Key']
        check(key.startswith(prefix) and key not in seen and len(seen) < 50000)
        seen.add(key)
        name = key[len(prefix):]
        size = row['Size']
        check(type(size) is int and size >= 0)
        total += size
        if name in protected or not (PNG.fullmatch(name) or source == 'imgw' and REV.fullmatch(name)):
            continue
        stamp = dt.datetime.fromisoformat(row['LastModified'])
        if (now - stamp).total_seconds() >= GRACE:
            old[key] = (stamp, size)
    check(etag and prefix+index in seen and all(prefix+k in seen for k in live))
    keys = sorted(old, key=old.get)[:MAX_KEYS]
    report = dict(source=source, mode='apply' if apply else 'audit', objects=len(seen), bytes=total,
                  eligible=len(old), eligibleBytes=sum(v[1] for v in old.values()), deleted=0)
    if apply and keys:
        check(previous and store.pointer(prefix+index)[1] == etag)
        store.delete(keys)
        report['deleted'] = len(keys)
    return report


class Remote:
    def __init__(self):
        account = os.environ['R2_ACCOUNT_ID']
        check(re.fullmatch('[0-9a-f]{32}', account))
        self.endpoint = 'https://' + account + '.r2.cloudflarestorage.com'

    def aws(self, action, *args):
        cmd = ['aws', '--no-cli-pager', '--output', 'json', '--region', 'auto',
               '--endpoint-url', self.endpoint, 's3api', action, '--bucket', BUCKET, *args]
        proc = subprocess.run(cmd, capture_output=True, timeout=60, env={
            **os.environ, 'AWS_REQUEST_CHECKSUM_CALCULATION': 'when_required'})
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


if __name__ == '__main__':
    source = sys.argv[1]
    now = dt.datetime.now(dt.UTC)
    # Calls are inside each producer's own Actions concurrency group, after its verified write.
    config = json.loads(Path(__file__).with_name('retention.json').read_bytes())
    policy = config[source]
    check(policy in ('audit', 'apply'))
    if now.hour == 2 and now.minute < 10:
        previous = json.load(sys.stdin)
        if os.getenv('GITHUB_REF') == 'refs/heads/main' and previous:
            check(os.environ['GITHUB_REPOSITORY'] == 'WSDL-Studio/namiar-maps')
            check(os.environ['GITHUB_WORKFLOW_REF'].split('@')[0] ==
                  'WSDL-Studio/namiar-maps/.github/workflows/' +
                  {'imgw': 'weather-radar.yml', 'opera': 'opera-dev.yml'}[source])
            report = sweep(Remote(), source, now, policy == 'apply', previous)
            line = 'R2 retention ' + json.dumps(report)
            print(line)
            if os.getenv('GITHUB_STEP_SUMMARY'):
                with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
                    print(line, file=summary)
