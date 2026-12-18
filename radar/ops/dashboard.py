"""Generate a private, self-contained Namiar Operations dashboard. Standard library only."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import math
from pathlib import Path
import subprocess
import time

from observe import ROOT, WINDOW, PATHS, read


def fetch(url):
    status, data = read(url)
    if status != 200:
        raise ValueError('bad response')
    return data


def maps():
    doc = fetch(ROOT + '/v1/maps/catalog.json')
    regions = doc['regions']
    assets = {}
    for region in regions:
        for obj in [region['source'], *region['shadeImages'].values()]:
            assets[obj['sha256']] = obj['size']
    return dict(revision=doc['revision'], sets=len(regions), tiles=sum(r['tileCount'] for r in regions),
                sourceBytes=sum(assets.values()))


def snow():
    d = fetch('https://github.com/WSDL-Studio/namiar-maps/releases/download/conditions/conditions.json')
    stamp = lambda t: datetime.fromisoformat(t).timestamp()
    now = time.time()
    result = {}
    for org in ('TOPR','GOPR','HZS'):
        items = [x for x in d['avalanche'] if x['publisher'] == org]
        valid = [x for x in items if stamp(x.get('validFrom') or x['publishedAt']) <= now < stamp(x['validUntil'])
                 and len(x.get('bbox') or []) == 4]
        result[org] = dict(active=len(valid), invalid=len(items)-len(valid),
                           until=min((stamp(x['validUntil']) for x in valid), default=None),
                           future=sum(x['publisher'] == org and stamp(x['validFrom']) > now
                                      for x in d.get('upcomingAvalanche', [])))
    return dict(generated=stamp(d['generatedAt']), orgs=result, sources=d['sources'])


def actions(repo, full=False, old=None):
    base = 'repos/WSDL-Studio/' + repo + '/actions/'
    def api(path):
        if repo == 'namiar-maps':
            return fetch('https://api.github.com/'+base+path)
        out = subprocess.run(['gh','api','--hostname','github.com',base+path],
                             capture_output=True, timeout=14, check=True)
        return json.loads(out.stdout)

    def brief(run):
        return dict(id=run['id'], status=run['conclusion'] or run['status'], at=run['created_at'])

    if full or not old or old.get('snapshot'):
        listing = api('workflows?per_page=100')
        rows = {str(w['id']):dict(name=w['name'],state=w['state']) for w in listing['workflows']}
        def one(key):
            try:
                runs = api('workflows/'+key+'/runs?per_page=1')['workflow_runs']
                rows[key].update(brief(runs[0]) if runs else {'status':'empty'})
            except Exception:
                rows[key]['status'] = 'unknown'
        with ThreadPoolExecutor(3) as pool:
            list(pool.map(one, rows))
        return dict(rows=rows, total=listing['total_count'], inventory=time.time())
    rows = old['rows'].copy()
    runs = api('runs?per_page=50')['workflow_runs']
    for run in reversed(runs):
        key = str(run['workflow_id'])
        if key in rows and run['created_at'] >= rows[key].get('at',''):
            rows[key].update(brief(run))
    return dict(old, rows=rows)


def series(rows, end, key):
    states, delays, ages = [], [], []
    longest = streak = 0
    for i in range(end):
        if i not in rows:
            state = 'missing'
        elif key == 'either':
            pair = [rows[i][p]['state'] for p in PATHS]
            state = 'fresh' if 'fresh' in pair else 'error' if 'error' in pair else 'stale'
        else:
            rec = rows[i][key]
            state = rec['state']
            if 'age' in rec:
                ages.append(rec['age'])
            if rec.get('http') in (200,503):
                delays.append(rec['ms'])
        states.append(state)
        streak = streak+1 if state in ('error','stale') else 0
        longest = max(longest,streak)

    def percentile(values, p):
        return sorted(values)[math.ceil(len(values)*p)-1] if values else None
    return dict(states=states, fresh=states.count('fresh'), stale=states.count('stale'),
                errors=states.count('error'), missed=states.count('missing'), longest=longest,
                p50=percentile(delays,.5), p95=percentile(delays,.95),
                age50=percentile(ages,.5), age95=percentile(ages,.95))


def write(path, text):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(text, encoding='utf8')
    tmp.replace(path)


def render(folder, cache, rows, spec, now):
    for path in folder.glob('[0-9][0-9][0-9][0-9].json'):
        i = int(path.stem)
        if i not in rows:
            row = json.loads(path.read_bytes())
            if i == row['slot']:
                rows[i] = row
    # Allow a probe in progress to finish before counting it as a gap.
    end = max(0, min(WINDOW, max(max(rows, default=-1)+1, int((now-spec['start'])//60))))
    doc = dict(window=spec, latest=rows.get(max(rows)) if rows else None, at=now, count=len(rows),
               metrics={p:series(rows,end,p) for p in [*PATHS,'either']}, services=cache)
    payload = json.dumps(doc, allow_nan=False).replace('<',r'\u003c')
    template = Path(__file__).with_name('dashboard.html').read_text(encoding='utf8')
    write(folder/'index.html', template.replace('/*PAYLOAD*/',payload))
    write(folder/'summary.json', payload)


def main(folder, watch):
    spec = json.loads((folder/'window.json').read_bytes())
    rows = {}
    path = folder/'services.json'
    cache = json.loads(path.read_bytes()) if path.exists() else {}
    while True:
        now = time.time()
        def refresh(name):
            entry = cache.get(name,{})
            old = entry.get('data')
            if now-entry.get('attempt',0) < (1800 if name=='Namiar' and entry.get('error') else 300):
                return
            entry['attempt'] = now
            try:
                if name in ('Namiar','namiar-maps'):
                    full = now-(old or {}).get('inventory',0) > 7200
                    data = actions(name, full, old)
                else:
                    data = {'map':maps, 'snow':snow, 'api':lambda:fetch(ROOT+'/health')}[name]()
                cache[name] = dict(data=data, at=time.time(), attempt=now)
            except Exception as exc:
                cache[name] = dict(entry, error=type(exc).__name__)
        if now < spec['end']:
            with ThreadPoolExecutor(5) as pool:
                list(pool.map(refresh,['api','map','snow','namiar-maps','Namiar']))
        try:
            if now < spec['end']:
                write(path,json.dumps(cache))
            render(folder,cache,rows,spec,time.time())
        except OSError:
            if not watch:
                raise
            print('Local dashboard write failed. Retrying on next tick.', flush=True)
        if not watch or time.time() >= spec['end']:
            return
        time.sleep(min(30, max(1,spec['end']-time.time())))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('folder',type=Path)
    parser.add_argument('--watch',action='store_true')
    args = parser.parse_args()
    main(args.folder,args.watch)
