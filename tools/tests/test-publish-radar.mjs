import { createHash } from 'node:crypto';
import assert from 'node:assert/strict';
import { plan, validatePng, publishRelease, mirror, ensureFrames, retrying, objectStore } from '../publish-radar.mjs';

const base = 'https://github.com/WSDL-Studio/namiar-maps/releases/download/weather-radar/';
const grid = {projection:'aeqd',encoding:'log-rate-v1',lat0:49,lon0:20,x0:-1,y0:1,radius:6370997,dx:1,dy:1,width:2,height:2};
const example = minute => {
  const revision = '2026121507'+minute;
  const layers = ['radar','radar-sum'].map((id,i) => ({
    id, kind: i ? 'radar_precipitation_sum' : 'radar_precipitation',
    status:'ok', attribution:'fixture', maxLagSeconds:600, grid,
    frames:[{observedAt:'2026-12-15T07:'+minute+':00Z',url:base+id+'-'+revision+'.png'}],
    ...(i ? {frameCount:1,expectedFrames:36,windowSeconds:10800} : {})
  }));
  return {schemaVersion:1,region:'pl',revision,generatedAt:'2026-12-15T07:09:00Z',layers};
};
const prev = example('00');
const doc = example('05');
const now = Date.parse('2026-12-15T07:10:00Z');
const planNext = plan(doc,prev,now);
assert.equal(planNext.ageSeconds,300);
assert.equal(planNext.unchanged,false);
assert.equal(plan(doc,doc,now).unchanged,true);
assert.throws(() => plan(prev,doc,now), /rollback/);
for (const mutate of [
  d => d.layers.splice(0),
  d => d.layers[0].frames.splice(0),
  d => d.layers[1].frameCount++,
  d => d.layers[0].frames[0].url = 'https://example.invalid/a.png',
  d => d.layers[1].grid = {...grid,dx:2},
  d => d.layers[1].frames[0].observedAt = '2026-12-15T07:00:00Z',
  d => d.layers[0].status = 'unavailable'
]) {
  const broken = example('05');
  mutate(broken);
  assert.throws(() => plan(broken,prev,now));
}
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAAAAABX3VL4AAAAEUlEQVR4AQEGAPn/AAABAIHAAcwBQ/nKH8wAAAAASUVORK5CYII=','base64');
validatePng(png,grid);
assert.throws(() => validatePng(png,{...grid,width:3}));
assert.throws(() => validatePng(png.subarray(0,40),grid));
const corrupt = Buffer.from(png);
corrupt[45] ^= 1;
assert.throws(() => validatePng(corrupt,grid));
const old = Buffer.from(JSON.stringify(prev));
const next = Buffer.from(JSON.stringify(doc));
const files = new Map(planNext.files.map(n => [n,png]));
const index = 'weather-radar.json';
const previous = {layers:prev.layers,bytes:old};
const stale = 'radar-202612140100.png';
const retained = 'radar-202612150700.png';
function release(fail) {
  const remote = new Map([[index,old],[retained,png],[stale,png]]);
  const api = {
    list: () => [...remote.keys()],
    indexMissing: () => !remote.has(index),
    upload: name => remote.set(name,fail === 'frame' ? corrupt : png),
    download: name => remote.get(name),
    switchManifest: restore => remote.set(index, restore ? old : fail === 'manifest' ? corrupt : next),
    remove: name => remote.delete(name)
  };
  return {api,remote};
}
for (const fail of ['frame','manifest']) {
  const {api,remote} = release(fail);
  assert.throws(() => publishRelease(api,next,previous,files,false));
  assert.equal(remote.get(index),old);
  assert.ok(remote.has(stale));
}
const {api,remote} = release();
publishRelease(api,next,previous,files,false);
assert.equal(remote.get(index),next);
assert.ok(remote.has(retained));
assert.ok(!remote.has(stale));

// A GitHub 500 can arrive before deletion, between delete and upload, or after commit.
for (const state of ['old','missing','committed','persistent','forbidden','concurrent','during-delay']) {
  const {api, remote} = release();
  const other = Buffer.from(JSON.stringify(example('10')));
  const pauses = [];
  let writes = 0;
  let restores = 0;
  api.switchManifest = restore => {
    if (restore) { restores++; remote.set(index,old); return; }
    writes++;
    if (writes > 1 && state !== 'persistent') { remote.set(index,next); return; }
    if (state === 'missing' || state === 'persistent') remote.delete(index);
    if (state === 'committed') remote.set(index,next);
    if (state === 'concurrent') remote.set(index,other);
    throw Object.assign(Error('gh failed'), {stderr:Buffer.from(state === 'forbidden' ? 'HTTP 403' : 'HTTP 500')});
  };
  const publish = () => publishRelease(api,next,previous,files,false,ms => {
    pauses.push(ms);
    if (state === 'during-delay') remote.set(index,other);
  });
  if (state === 'concurrent' || state === 'during-delay') {
    assert.throws(publish,/release changed/);
    assert.equal(remote.get(index),other);
    assert.equal(writes,1);
  } else if (state === 'persistent' || state === 'forbidden') {
    assert.throws(publish,/gh failed/);
    assert.equal(remote.get(index),old);
    assert.equal(writes,state === 'persistent' ? 3 : 1);
    assert.deepEqual(pauses,state === 'persistent' ? [1000,2000] : []);
  } else {
    publish();
    assert.equal(remote.get(index),next);
    assert.equal(writes,state === 'committed' ? 1 : 2);
    assert.deepEqual(pauses,state === 'committed' ? [] : [1000]);
  }
  assert.equal(restores,state === 'persistent' ? 1 : 0);
  assert.equal(remote.has(stale),remote.get(index) !== next);
}

{
  const {api,remote} = release();
  const download = api.download;
  let writes = 0;
  api.switchManifest = () => { writes++; remote.set(index,next); };
  api.download = name => {
    if (name === index && writes) throw Error('readback unavailable');
    return download(name);
  };
  assert.throws(() => publishRelease(api,next,previous,files,false),/readback unavailable/);
  assert.equal(writes,1);
  assert.equal(remote.get(index),next);
  assert.ok(remote.has(stale));
}

const events = [];
const store = {
  current: () => null,
  ensure: key => events.push(key),
  replace: data => events.push(JSON.parse(data))
};
await mirror(store,doc,files,now);
assert.equal(events.length,3); // one deduplicated image, revision, current
assert.ok(events[0].startsWith('frames/'));
assert.ok(events[1].startsWith('revisions/'));
assert.ok(events[2].layers[0].frames[0].url.startsWith('/v1/weather/pl/radar/frames/'));
assert.equal(events[2].observedAt,doc.layers[0].frames[0].observedAt);
await assert.rejects(() => mirror({...store,ensure:()=>{throw Error('write failed');}},doc,files,now), /write failed/);
await assert.rejects(() => mirror({...store,current:()=>({data:events[2]})},prev,files,now), /rollback/);
assert.equal(events.length,3);
// R2 store: transient faults are repeated, and a write that landed before its timeout is not an error.
const timeout = () => Error('spawnSync aws ETIMEDOUT');
const refused = () => Object.assign(Error('PreconditionFailed'), {precondition:true});
function bucket(fault = {}) {
  const objects = new Map();
  const calls = {exists:0, get:0, put:0};
  const fail = name => { if (fault[name]?.length) { const f = fault[name].shift(); if (f) throw f(); } };
  const raw = {
    exists: key => { calls.exists++; fail('exists'); return objects.has(key); },
    get: key => { calls.get++; fail('get'); return {bytes:objects.get(key).bytes, etag:objects.get(key).etag}; },
    put: (key,data,type,etag) => {
      calls.put++;
      const held = objects.get(key);
      if (etag ? held?.etag !== etag : held) throw refused();
      const lost = fault.put?.length ? fault.put.shift() : null;
      if (lost !== 'before') objects.set(key, {bytes:Buffer.from(data), etag:'"'+calls.put+'"'});
      if (lost) throw timeout();
    }
  };
  const pauses = [];
  const wrap = f => retrying(f, ms => pauses.push(ms));
  return {objects, calls, pauses, store:objectStore({exists:wrap(raw.exists), get:wrap(raw.get), put:wrap(raw.put)})};
}
const image = Buffer.from('frame');
// The failure of run 50357442654: one read timed out. It is read again and the mirror goes on.
let b = bucket({get:[timeout]});
b.store.ensure('frames/a.png',image,'image/png');
assert.deepEqual([b.calls.put,b.calls.get,b.pauses.length],[1,2,1]);
// A read that never answers still fails, after three attempts.
b = bucket({get:[timeout,timeout,timeout]});
assert.throws(() => b.store.ensure('frames/a.png',image,'image/png'), /ETIMEDOUT/);
assert.equal(b.calls.get,3);
// The upload reached R2 but its answer was lost: the repeat is refused, the bytes match, so it counts as written.
b = bucket({put:['after']});
b.store.ensure('frames/a.png',image,'image/png');
assert.equal(b.calls.put,2);
assert.ok(b.objects.get('frames/a.png').bytes.equals(image));
// The upload was lost on the way: the repeat writes it.
b = bucket({put:['before']});
b.store.ensure('frames/a.png',image,'image/png');
assert.ok(b.objects.get('frames/a.png').bytes.equals(image));
// An object that is already there with other bytes is never accepted.
b = bucket();
b.objects.set('frames/a.png',{bytes:Buffer.from('other'),etag:'"x"'});
assert.throws(() => b.store.ensure('frames/a.png',image,'image/png'), /verification failed/);
assert.equal(b.calls.put,0);
// Pointer: same rule with If-Match. A lost answer is fine, a concurrent writer is not.
const first = Buffer.from('{"n":1}'), second = Buffer.from('{"n":2}');
b = bucket({put:[null,'after']});
b.store.replace(first);
b.store.replace(second, b.store.current().etag);
assert.ok(b.objects.get('current.json').bytes.equals(second));
b = bucket();
b.store.replace(first);
const seen = b.store.current().etag;
b.objects.set('current.json',{bytes:Buffer.from('{"n":9}'),etag:'"other"'});
assert.throws(() => b.store.replace(second, seen), /pointer verification failed/);
assert.equal(bucket().store.current(), null);
console.log('Radar publication tests passed');

{
  const verified = release();
  for (const [name,data] of files) verified.remote.set(name,data);
  verified.api.digest = name => 'sha256:'+createHash('sha256').update(verified.remote.get(name)).digest('hex');
  verified.api.download = () => { throw Error('unexpected download'); };
  publishRelease(verified.api,next,previous,files,true);
  verified.remote.set([...files.keys()][0],corrupt);
  assert.throws(()=>publishRelease(verified.api,next,previous,files,true),/digest mismatch/);
  verified.api.digest = () => undefined;
  assert.throws(()=>publishRelease(verified.api,next,previous,files,true),/unexpected download/);
}
{
  const same = {...store,current:()=>({data:events[2]})};
  await mirror(same,doc,files,now+1799999);
  assert.equal(events.length,3);
  await mirror(same,doc,files,now+1800000);
  assert.equal(events.length,6);
  assert.equal(events[5].checkedAt,new Date(now+1800000).toISOString());
  const changed = new Map([...files].map(([n])=>[n,corrupt]));
  await mirror(same,doc,changed,now+1);
  assert.equal(events.length,9);
  assert.notEqual(events[8].revision,events[2].revision);
}
{
  const raw={readOptional:()=>({bytes:image})};
  objectStore(raw).ensure('frames/a.png',image,'image/png');
  assert.throws(()=>objectStore(raw).ensure('frames/a.png',corrupt,'image/png'),/verification/);
  let writes=0;
  objectStore({readOptional:()=>null,put:()=>writes++,get:()=>({bytes:image})})
    .ensure('frames/a.png',image,'image/png');
  assert.equal(writes,1);
}
console.log('Fast path tests passed');

{
  const ids = Array.from({length:37}, (_, i) => i);
  let active = 0, peak = 0;
  const checked = [];
  await ensureFrames(ids, async batch => {
    peak = Math.max(peak, ++active);
    await new Promise(resolve => setImmediate(resolve));
    checked.push(...batch);
    active--;
  });
  assert.equal(peak,4);
  assert.deepEqual(checked.sort((a,b)=>a-b),ids);
  let finished = 0;
  await assert.rejects(ensureFrames(ids,async batch=>{
    if (batch.includes(0)) throw Error('failed batch');
    await new Promise(resolve => setImmediate(resolve));
    finished++;
  }),/failed batch/);
  assert.equal(finished,3);
  const steps = [];
  const parallel = {
    ...store,
    ensureFrames: async frames => {
      assert.equal(frames.length,1);
      await new Promise(resolve => setImmediate(resolve));
      steps.push('checked');
    },
    ensure: key => steps.push(key.split('/')[0]),
    replace: () => steps.push('current')
  };
  await mirror(parallel,doc,files,now);
  assert.deepEqual(steps,['checked','revisions','current']);
  steps.length = 0;
  await assert.rejects(mirror({...parallel,ensureFrames:async()=>{throw Error('bad image');}},doc,files,now),/bad image/);
  assert.equal(steps.length,0);
}
console.log('Parallel frame checks passed');
