"""Bounded public API observation window. No credentials. Python 3.11+."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, UTC
import json
from pathlib import Path
import sys
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT = 'https://namiar-dev.ws-digitallab-studio.workers.dev'
PATHS = {'imgw': '/v1/weather/pl/radar/status.json', 'opera': '/v2/weather/opera/status.json'}
WINDOW = 2880


def iso(t):
    return datetime.fromtimestamp(t, UTC).isoformat(timespec='seconds').replace('+00:00', 'Z')


def read(url):
    req = Request(url, headers={'User-Agent': 'Namiar-Operations/1.0', 'Cache-Control': 'no-cache'})
    try:
        res = urlopen(req, timeout=12)
    except HTTPError as exc:
        res = exc
    with res:
        data = res.read(2097153)
        if len(data) > 2097152:
            raise ValueError('too large')
        return res.status, json.loads(data)


def probe(key):
    start = time.monotonic()
    out = {'state': 'error'}
    try:
        status, doc = read(ROOT + PATHS[key])
        out['http'] = status
        observed = datetime.fromisoformat(doc['observedAt'])
        if not observed.tzinfo:
            raise ValueError('missing timezone')
        age = round(time.time() - observed.timestamp())
        out.update(age=age, observed=doc['observedAt'], frames=doc.get('availableFrames'),
                   alerts=doc.get('alerts') or [doc.get('reason') or doc.get('status')])
        if status in (200, 503) and 0 <= age:
            if age > 600:
                out['state'] = 'stale'
            elif status == 200 and doc.get('fresh') is True:
                out['state'] = 'fresh'
    except Exception as exc:
        out['error'] = type(exc).__name__
    out['ms'] = round((time.monotonic() - start) * 1000)
    return out


def sample(slot):
    row = {'slot': slot, 'at': iso(time.time())}
    with ThreadPoolExecutor(2) as pool:
        row.update(zip(PATHS, pool.map(probe, PATHS)))
    return row


def run(folder):
    folder.mkdir(parents=True, exist_ok=True)
    spec = folder / 'window.json'
    if not spec.exists():
        start = int(time.time())
        with spec.open('x') as f:
            json.dump(dict(start=start, end=start+60*WINDOW, utc=iso(start), until=iso(start+60*WINDOW)), f)
    start = json.loads(spec.read_text())['start']
    while time.time() < start + WINDOW*60:
        slot = int((time.time()-start)//60)
        if 0 <= slot < WINDOW:
            target = folder / f'{slot:04}.json'
            if not target.exists():
                row = sample(slot)
                tmp = target.with_suffix('.tmp')
                tmp.write_text(json.dumps(row), encoding='utf8')
                tmp.replace(target)
        time.sleep(max(0, start+(slot+1)*60-time.time()))


if __name__ == '__main__':
    run(Path(sys.argv[1]))
