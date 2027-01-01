// Node 22+. Run only after radar.py has staged the complete window in out/.
import { readFileSync, writeFileSync, appendFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { crc32, inflateSync } from 'node:zlib';
import { Worker, isMainThread, threadId, workerData } from 'node:worker_threads';
import { pathToFileURL } from 'node:url';

const tag = 'weather-radar';
const index = 'weather-radar.json';
const base = 'https://github.com/WSDL-Studio/namiar-maps/releases/download/weather-radar/';
const hash = data => createHash('sha256').update(data).digest('hex');
const nameOf = frame => frame.url.split('/').at(-1);
const layers = doc => [doc.layers.find(l => l.id === 'radar'), doc.layers.find(l => l.id === 'radar-sum')];
const check = (ok, message) => { if (!ok) throw Error(message); };

export function plan(doc, previous, now) {
  check(doc.schemaVersion === 1 && doc.region === 'pl' && doc.layers.length === 2, 'unexpected manifest');
  const [rate, sum] = layers(doc);
  check(rate?.kind === 'radar_precipitation' && sum?.kind === 'radar_precipitation_sum', 'missing radar layer');
  check(sum.windowSeconds === 10800 && sum.expectedFrames === 36 && sum.frames.length === 1 &&
    sum.frameCount === rate.frames.length && sum.frameCount > 0 && sum.frameCount <= 36, 'invalid totals');
  const g = rate.grid;
  check(g?.projection === 'aeqd' && g.encoding === 'log-rate-v1' && JSON.stringify(g) === JSON.stringify(sum.grid)
    && [g.lat0,g.lon0,g.x0,g.y0,g.radius,g.dx,g.dy].every(Number.isFinite)
    && g.radius > 0 && g.dx > 0 && g.dy > 0 &&
    [g.width,g.height].every(n => Number.isInteger(n) && n > 0 && n <= 2048), 'invalid grid');
  const end = Date.parse(rate.frames.at(-1).observedAt);
  const generated = Date.parse(doc.generatedAt);
  check(end <= now && end <= generated && generated <= now, 'invalid publication time');
  const files = [];
  for (const layer of [rate, sum]) {
    check(layer.status === 'ok' && layer.maxLagSeconds === 600 && layer.attribution?.trim(), 'invalid layer');
    let last = end - 10800000;
    for (const frame of layer.frames) {
      const t = Date.parse(frame.observedAt);
      check(t > last && t <= end && t % 300000 === 0, 'duplicate, invalid or out-of-window observation');
      const stamp = new Date(t).toISOString().replace(/\D/g,'').slice(0,12);
      const name = layer.id + '-' + stamp + '.png';
      check(frame.url === base + name, 'unexpected frame URL');
      if (layer === sum) check(t === end && doc.revision === stamp, 'misaligned sum');
      files.push(name);
      last = t;
    }
  }
  check(previous.schemaVersion === 1 && previous.region === 'pl', 'cannot validate previous release');
  const [old] = layers(previous);
  const oldEnd = old?.status === 'unavailable' && old.frames.length === 0
    ? 0 : Math.max(...old.frames.map(f => Date.parse(f.observedAt)));
  check(Number.isFinite(oldEnd) && end >= oldEnd, 'invalid previous release or observation rollback');
  // Do not change the bytes behind an already published sum URL.
  const unchanged = oldEnd === end;
  if (unchanged) check(JSON.stringify(doc.layers) === JSON.stringify(previous.layers),
    'same timestamp with changed window: wait for a new scan');
  return { files, unchanged, end, ageSeconds: Math.floor((now - end) / 1000), count: sum.frameCount };
}

// radar.py writes one IDAT chunk, grayscale, 8 bits per pixel and no row filters.
export function validatePng(data, grid) {
  check(data.length <= 1048576 && data.subarray(0,8).toString('hex') === '89504e470d0a1a0a', 'invalid PNG');
  let offset = 8;
  for (const type of ['IHDR','IDAT','IEND']) {
    const length = data.readUInt32BE(offset);
    const start = offset + 8;
    const end = start + length;
    check(end + 4 <= data.length && data.toString('ascii',offset+4,start) === type &&
      crc32(data.subarray(offset+4,end)) === data.readUInt32BE(end), 'bad PNG chunk');
    if (type === 'IHDR') check(length === 13 && data.readUInt32BE(start) === grid.width &&
      data.readUInt32BE(start+4) === grid.height && data.subarray(start+8,end).toString('hex') === '0800000000',
      'unexpected PNG grid');
    if (type === 'IDAT') {
      const size = grid.height * (1 + grid.width);
      const raw = inflateSync(data.subarray(start,end), {maxOutputLength:size});
      check(raw.length === size, 'short frame');
      for (let i=0; i<size; i+=grid.width+1) check(raw[i] === 0, 'unexpected row filter');
    }
    if (type === 'IEND') check(length === 0, 'invalid IEND');
    offset = end + 4;
  }
  check(offset === data.length, 'trailing data');
}

function transient(error) {
  return error?.code === 'ETIMEDOUT' ||
    /\bHTTP (?:408|5\d\d)\b|\b(?:ECONNRESET|ETIMEDOUT|unexpected EOF|i\/o timeout)\b/i
      .test(String(error?.stderr ?? error?.message));
}

function readIndex(api) {
  try { return api.download(index); }
  catch (error) {
    // A transport failure alone cannot prove that the asset is missing.
    if (!api.indexMissing()) throw error;
    return null;
  }
}

function switchIndex(api, next, before, pause) {
  // A failed --clobber can leave the old asset, no asset, or a committed upload.
  // Read back before another write. A different valid index may belong to another writer.
  for (let attempt = 1; ; attempt++) {
    let failure;
    try { api.switchManifest(false); }
    catch (error) { failure = error; }
    const current = readIndex(api);
    if (current?.equals(next)) return;
    const intact = current?.equals(before);
    if (current && !intact) {
      let valid = false;
      try { valid = Array.isArray(JSON.parse(current).layers); } catch { /* Invalid data. */ }
      check(!valid, 'release changed during manifest upload');
    }
    if (attempt < 3 && transient(failure) && (intact || !current)) {
      console.warn('Transient GitHub manifest error. Rechecking before retry', attempt);
      pause(attempt * 1000);
      const latest = readIndex(api);
      if (latest?.equals(next)) return;
      check(!latest || latest.equals(before), 'release changed before retry');
      continue;
    }
    if (!intact) {
      api.switchManifest(true);
      check(api.download(index).equals(before), 'failed to restore manifest');
    }
    throw failure ?? Error('manifest verification failed');
  }
}

export function publishRelease(api, next, previous, files, unchanged, pause = sleep) {
  const assets = api.list();
  const previousFiles = new Set(previous.layers.flatMap(l => l.frames.map(nameOf)));
  const keep = new Set([...previousFiles, ...files.keys()]);
  for (const [name, data] of files) {
    if (!assets.includes(name)) api.upload(name);
    // The local bytes passed PNG validation. Compare to the GitHub asset digest when available.
    const remoteHash = assets.includes(name) && api.digest?.(name);
    if (remoteHash && /^sha256:[0-9a-f]{64}$/.test(remoteHash)) {
      check(remoteHash === 'sha256:'+hash(data), 'remote digest mismatch: ' + name);
      continue;
    }
    // Old releases and new uploads may lack a digest. Fall back to byte comparison.
    check(api.download(name).equals(data), 'remote frame mismatch: ' + name);
  }
  if (unchanged) return;
  check(api.download(index).equals(previous.bytes), 'release changed during build');
  switchIndex(api, next, previous.bytes, pause);
  for (const name of assets) {
    if (/^radar-(sum-)?\d{12}\.png$/.test(name) && !keep.has(name)) api.remove(name);
  }
}

function github() {
  const gh = (...args) => execFileSync('gh', ['release', ...args], {timeout:30000, maxBuffer:4*1024*1024});
  const assets = new Map(JSON.parse(gh('view',tag,'--json','assets')).assets.map(a => [a.name,a.digest]));
  return {
    list: () => [...assets.keys()],
    indexMissing: () => !JSON.parse(gh('view',tag,'--json','assets')).assets
      .some(asset => asset.name === index && asset.state !== 'starter'),
    digest: name => assets.get(name),
    upload: name => gh('upload',tag,'out/'+name),
    download: name => gh('download',tag,'--pattern',name,'--output','-'),
    switchManifest: restore => gh('upload',tag,(restore ? 'previous/' : 'out/')+index,'--clobber'),
    remove: name => gh('delete-asset',tag,name,'--yes')
  };
}

// No public bucket URL. Keys and manifests are scoped to DEV only.
const prefix = 'dev/weather/pl/radar/';
export async function mirror(store, doc, files, now) {
  const pointer = store.current();
  const next = JSON.parse(JSON.stringify(doc));
  const [rate] = layers(next);
  const end = Date.parse(rate.frames.at(-1).observedAt);
  if (pointer) check(end >= Date.parse(pointer.data.observedAt), 'R2 rollback refused');
  const unique = new Map();
  for (const layer of next.layers) {
    for (const frame of layer.frames) {
      const data = files.get(nameOf(frame));
      const digest = hash(data);
      unique.set(digest, data);
      frame.url = '/v1/weather/pl/radar/frames/' + digest + '.png';
    }
  }
  // Bind the revision to the exact source document, including its original generation time.
  next.revision = hash(JSON.stringify(next));
  // Never refresh checkedAt on the fast path. Audit every new index and at least every 30 minutes.
  if (pointer) {
    const {checkedAt, ...stored} = pointer.data;
    const age = now - Date.parse(checkedAt);
    const expected = {...next, observedAt:rate.frames.at(-1).observedAt};
    if (age >= 0 && age < 1800000 && JSON.stringify(stored) === JSON.stringify(expected)) {
      console.log('Verified unchanged radar index. Retaining last full check time', checkedAt);
      return pointer.data;
    }
  }
  // Only immutable frames can be checked in parallel. The revision and pointer stay single-writer.
  if (store.ensureFrames) await store.ensureFrames([...unique]);
  else for (const [digest, data] of unique) store.ensure('frames/'+digest+'.png', data, 'image/png');
  store.ensure('revisions/'+next.revision+'.json', Buffer.from(JSON.stringify(next)), 'application/json');
  // Write one self-contained index last so the Worker needs just one R2 read.
  const current = {...next, observedAt: rate.frames.at(-1).observedAt, checkedAt: new Date(now).toISOString()};
  store.replace(Buffer.from(JSON.stringify(current)), pointer?.etag);
  return pointer?.data ?? null;
}

const sleep = ms => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);

// Repeats one remote call after a transient fault. A failed precondition is an answer, so it is never repeated.
export function retrying(call, pause = sleep, attempts = 3) {
  return (...args) => {
    for (let n = 1; ; n++) {
      try { return call(...args); }
      catch (error) {
        if (error.precondition || n === attempts) throw error;
        console.warn('R2 call failed (attempt ' + n + '/' + attempts + '): ' + error.message);
        pause(2000 * n);
      }
    }
  };
}

// The store mirror() writes to, on top of three remote calls: exists(key), get(key) and put(key,data,type,etag).
// A put that timed out may still have reached R2, and its repeat then fails the precondition. That case and a
// concurrent writer look the same here, so the bytes read back decide: equal bytes are a success.
export function objectStore(remote) {
  const put = (key, data, type, etag) => {
    try { remote.put(key, data, type, etag); }
    catch (error) { if (!error.precondition) throw error; }
  };
  return {
    current() {
      if (!remote.exists('current.json')) return null;
      const {bytes,etag} = remote.get('current.json');
      check(etag, 'missing R2 ETag');
      return {data:JSON.parse(bytes),etag};
    },
    ensure(key,data,type) {
      if (remote.readOptional) {
        const existing = remote.readOptional(key);
        if (existing) {
          check(existing.bytes.equals(data), 'R2 object verification failed');
          return;
        }
        put(key,data,type);
      } else if (!remote.exists(key)) put(key,data,type);
      check(remote.get(key).bytes.equals(data), 'R2 object verification failed');
    },
    replace(data,etag) {
      put('current.json',data,'application/json',etag);
      check(remote.get('current.json').bytes.equals(data), 'R2 pointer verification failed');
    }
  };
}

function startBatch(frames) {
  return new Promise((resolve, reject) => {
    const worker = new Worker(new URL(import.meta.url), {workerData:{frames}});
    worker.once('error', reject);
    worker.once('exit', code => code === 0 ? resolve() : reject(Error('R2 frame worker failed')));
  });
}

// Keep CLI concurrency bounded on a shared runner. Drain every batch even when one fails.
export async function ensureFrames(frames, run = startBatch) {
  if (frames.length === 0) return;
  const batches = Array.from({length:Math.min(4, frames.length)}, () => []);
  frames.forEach((frame, i) => batches[i % batches.length].push(frame));
  const results = await Promise.allSettled(batches.map(async batch => run(batch)));
  const failed = results.find(result => result.status === 'rejected');
  if (failed) throw failed.reason;
}

function r2() {
  const readPath = 'r2-read-' + threadId + '.tmp';
  const writePath = 'r2-write-' + threadId + '.tmp';
  const account = process.env.R2_ACCOUNT_ID;
  check(/^[0-9a-f]{32}$/.test(account ?? '') && process.env.AWS_ACCESS_KEY_ID &&
    process.env.AWS_SECRET_ACCESS_KEY, 'missing DEV R2 configuration');
  const endpoint = 'https://' + account + '.r2.cloudflarestorage.com';
  // The CLI gives up on a stalled socket first (10 s to connect, 20 s per read) and repeats the request itself.
  // The process limit is only a backstop above that, so a slow answer no longer kills a call the CLI could finish.
  const aws = retrying((action,...args) => {
    try {
      return JSON.parse(execFileSync('aws', ['--no-cli-pager','--output','json','--region','auto',
        '--cli-connect-timeout','10','--cli-read-timeout','20','--endpoint-url',endpoint,
        's3api',action,'--bucket','namiar-weather-public',...args],
        {timeout:120000,stdio:['ignore','pipe','pipe'],
          env:{...process.env,AWS_REQUEST_CHECKSUM_CALCULATION:'when_required',AWS_MAX_ATTEMPTS:'3'}}).toString() || '{}');
    } catch (cause) {
      const said = (cause.stderr ?? '').toString().trim().split('\n').at(-1);
      if (action === 'get-object' && /\(NoSuchKey\)|\(404\)/.test(said)) return null;
      const error = Error('aws s3api ' + action + ': ' + (said || cause.message));
      error.precondition = /PreconditionFailed|\(412\)/.test(said);
      throw error;
    }
  });
  const readOptional = key => {
    const meta = aws('get-object','--key',prefix+key,readPath);
    return meta && {bytes:readFileSync(readPath),etag:meta.ETag};
  };
  return objectStore({
    readOptional,
    exists: key => (aws('list-objects-v2','--prefix',prefix+key,'--no-paginate').Contents ?? [])
      .some(entry => entry.Key === prefix+key),
    get: key => {
      const obj = readOptional(key);
      check(obj, 'missing R2 object');
      return obj;
    },
    put: (key,data,type,etag) => {
      writeFileSync(writePath,data);
      aws('put-object','--key',prefix+key,'--body',writePath,'--content-type',type,
        ...(etag ? ['--if-match',etag] : ['--if-none-match','*']));
    }
  });
}

async function main(mode) {
  const previous = readFileSync('previous/'+index);
  const next = readFileSync('out/'+index);
  check(next.length <= 262144, 'manifest too large');
  const doc = JSON.parse(next);
  const old = JSON.parse(previous);
  const now = Date.now();
  const result = plan(doc,old,now);
  const files = new Map();
  for (const name of result.files) {
    const bytes = readFileSync('out/'+name);
    validatePng(bytes, layers(doc)[0].grid);
    files.set(name,bytes);
  }
  const summary = 'Radar UTC ' + new Date(result.end).toISOString() + ' | age ' + result.ageSeconds +
    ' s | scans ' + result.count + '/36 | unchanged ' + result.unchanged;
  console.log(summary);
  if (process.env.GITHUB_STEP_SUMMARY) appendFileSync(process.env.GITHUB_STEP_SUMMARY, summary+'\n');
  if (result.ageSeconds > 600) console.warn('::warning::Radar is archival');
  if (result.count < 36) console.warn('::warning::Partial radar accumulation');
  if (mode === 'github') publishRelease(github(),next,{layers:old.layers,bytes:previous},files,result.unchanged);
  else if (mode === 'r2') {
    const started = Date.now();
    await mirror({...r2(),ensureFrames},result.unchanged ? old : doc,files,now);
    console.log('Verified R2 radar mirror in ' + (Date.now() - started) + ' ms');
  }
  else check(mode === 'check','expected check, github or r2');
}

if (!isMainThread && workerData?.frames) {
  const store = r2();
  for (const [digest, bytes] of workerData.frames) {
    const data = Buffer.from(bytes);
    check(digest === hash(data), 'frame worker received an invalid digest');
    store.ensure('frames/'+digest+'.png', data, 'image/png');
  }
} else if (isMainThread && process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  await main(process.argv[2]);
}
