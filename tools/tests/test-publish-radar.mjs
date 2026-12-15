import assert from 'node:assert/strict';
import { plan, validatePng, publishRelease, mirror } from '../publish-radar.mjs';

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

const events = [];
const store = {
  current: () => null,
  ensure: key => events.push(key),
  replace: data => events.push(JSON.parse(data))
};
mirror(store,doc,files,now);
assert.equal(events.length,3); // one deduplicated image, revision, current
assert.ok(events[0].startsWith('frames/'));
assert.ok(events[1].startsWith('revisions/'));
assert.ok(events[2].layers[0].frames[0].url.startsWith('/v1/weather/pl/radar/frames/'));
assert.equal(events[2].observedAt,doc.layers[0].frames[0].observedAt);
assert.throws(() => mirror({...store,ensure:()=>{throw Error('write failed');}},doc,files,now), /write failed/);
assert.throws(() => mirror({...store,current:()=>({data:events[2]})},prev,files,now), /rollback/);
assert.equal(events.length,3);
console.log('Radar publication tests passed');
