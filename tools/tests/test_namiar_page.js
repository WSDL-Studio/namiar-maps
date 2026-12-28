#!/usr/bin/env node
// Tests the page that shows a received namiar (docs/namiar) without a browser and without npm. It takes decodeLine (the
// course of the trail) and gen (the genitive of a first name) out of page.js and checks them with namiar-vectors.json,
// which the app's Kotlin test reads too. Then it runs the page with a hostile link and a fake document: nothing from the
// link may reach the map as HTML. Run: node tools/tests/test_namiar_page.js
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = path.resolve(__dirname, '..', '..');
const html = fs.readFileSync(path.join(root, 'docs', 'namiar', 'index.html'), 'utf8');
const script = fs.readFileSync(path.join(root, 'docs', 'namiar', 'page.js'), 'utf8');
const vectors = JSON.parse(fs.readFileSync(path.join(__dirname, 'namiar-vectors.json'), 'utf8'));

// The source of the named function: from "function name(" to its closing brace (counts braces, no JS parser).
function extract(name) {
  const start = script.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('no function ' + name + ' in page.js');
  let depth = 0;
  for (let i = script.indexOf('{', start); i < script.length; i++) {
    if (script[i] === '{') depth++;
    else if (script[i] === '}' && --depth === 0) return script.slice(start, i + 1);
  }
  throw new Error('unclosed function ' + name);
}
const fns = new Function(extract('decodeLine') + '\n' + extract('gen') + '\nreturn { decodeLine: decodeLine, gen: gen };')();

let failed = 0;
function check(what, got, want) {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) failed++;
  console.log((ok ? 'OK   ' : 'BŁĄD ') + what + (ok ? '' : ': jest ' + JSON.stringify(got) + ', ma być ' + JSON.stringify(want)));
}

const pl = vectors.polyline;
check('the alphabet of the trail in page.js', script.includes("'" + pl.alphabet + "'"), true);
check('decodeLine(' + pl.encoded + ')', fns.decodeLine(pl.encoded), pl.points);
check('decodeLine(\'\')', fns.decodeLine(''), []);
check('decodeLine – znak spoza alfabetu urywa odczyt', fns.decodeLine(pl.encoded.slice(0, 10) + '~' + pl.encoded.slice(10)), pl.points.slice(0, 1));
for (const [name, want] of vectors.genitive) check('gen(' + name + ')', fns.gen(name), want);
check('gen – spacje po bokach', fns.gen(' Ania '), 'Ani');
check('gen – krótkie imię bez zmian', fns.gen('Jo'), 'Jo');

// Runs the page for one link. Returns what it gave the map as labels and what it wrote in its own elements.
function openPage(hash) {
  const elements = {};
  const labels = [];
  const element = id => elements[id] || (elements[id] = { textContent: '', hidden: true, style: {}, addEventListener() {} });
  const layer = () => new Proxy({}, {
    get: (_, name) => (...args) => {
      if (name === 'bindTooltip') labels.push(args[0]);
      return layer();
    },
  });
  const here = { coords: { latitude: 49.2, longitude: 19.9 } };
  vm.runInNewContext(script, {
    document: { getElementById: element, createTextNode: text => ({ textNode: String(text) }) },
    location: { hash, search: '', origin: 'https://example.org', pathname: '/namiar/' },
    navigator: { userAgent: 'test', geolocation: { getCurrentPosition: found => found(here) } },
    sessionStorage: { getItem: () => '1', setItem() {} },
    setTimeout() {},
    L: { map: layer, tileLayer: layer, circleMarker: layer, polyline: layer, latLngBounds: layer },
  });
  return { elements, labels };
}

const HOSTILE = '<img src=x onerror="steal()">';
const OWN_LABEL = 'Ty (Twój telefon)';
const enc = encodeURIComponent;
const links = {
  compact: '#2~49.232,19.982~1987~6~t3kz8q~' + enc(HOSTILE) + '~' + enc(HOSTILE) + '~49.27,19.98,' + enc(HOSTILE) + ';49.23,19.98,B',
  older: '#v=1&la=49.232&lo=19.982&e=1987&p=' + enc(HOSTILE) + '&f=' + enc(HOSTILE) + '&r=' + enc('49.27,19.98,' + HOSTILE + ';49.23,19.98,B'),
};
for (const form of Object.keys(links)) {
  const page = openPage(links[form]);
  check(form + ' link: map labels from the link are text nodes', page.labels.filter(l => typeof l === 'string'), [OWN_LABEL]);
  check(form + ' link: names are shown literally', page.labels.slice(0, 2).map(l => l.textNode), [HOSTILE, 'A · ' + HOSTILE]);
  check(form + ' link: heading', page.elements.place.textContent, HOSTILE);
}
const long = openPage('#2~49.232,19.982~1987~6~t3kz8q~' + 'x'.repeat(5000) + '~' + 'y'.repeat(5000));
check('a long place name is cut', [long.labels[0].textNode.length, long.elements.place.textContent.length], [81, 81]);
check('a long first name is cut', long.elements.from.textContent.length < 120, true);
check('an ordinary link: labels', openPage('#2~49.232,19.982~1987~6~t3kz8q~Kasprowy~Ania').labels.map(l => l.textNode || l), ['Kasprowy', OWN_LABEL]);

// The policy is the second line of defence: it holds only while the page has no inline script or event attribute.
const policy = (html.match(/http-equiv="Content-Security-Policy" content="([^"]*)"/) || [])[1] || '';
const allowed = (policy.match(/script-src ([^;]*)/) || [])[1] || '';
check('CSP: nothing by default', policy.startsWith("default-src 'none'"), true);
check('CSP: only our script and Leaflet', allowed.split(' '), ["'self'", 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js']);
check('CSP comes before the first resource', html.indexOf('Content-Security-Policy') < html.search(/<(link|script|img)\b/), true);
check('no inline script', /<script(?![^>]*\bsrc=)/.test(html), false);
check('no event attribute', /<[^>]*\son[a-z]+=/.test(html), false);
check('page.js writes no HTML', /innerHTML|outerHTML|insertAdjacentHTML|document\.write/.test(script), false);

if (failed) { console.error(failed + ' błędów'); process.exit(1); }
console.log('strona namiaru: wszystkie wektory zgodne');
