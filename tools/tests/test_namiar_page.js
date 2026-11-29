#!/usr/bin/env node
// Test strony namiaru (docs/namiar/index.html) bez przeglądarki i bez npm: wycina z HTML funkcje decodeLine (przebieg
// szlaku, polyline z alfabetem A-Za-z0-9.-) i gen (dopełniacz imienia) i sprawdza je na wektorach z namiar-vectors.json –
// tych samych, które czyta test Kotlina w aplikacji. Uruchomienie: node tools/tests/test_namiar_page.js
'use strict';
const fs = require('fs');
const path = require('path');

const root = path.resolve(__dirname, '..', '..');
const html = fs.readFileSync(path.join(root, 'docs', 'namiar', 'index.html'), 'utf8');
const vectors = JSON.parse(fs.readFileSync(path.join(__dirname, 'namiar-vectors.json'), 'utf8'));

// Źródło funkcji o danej nazwie: od „function nazwa(” do domykającej klamry (liczone nawiasy, bez parsera JS).
function extract(name) {
  const start = html.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('brak funkcji ' + name + ' w index.html');
  let depth = 0;
  for (let i = html.indexOf('{', start); i < html.length; i++) {
    if (html[i] === '{') depth++;
    else if (html[i] === '}' && --depth === 0) return html.slice(start, i + 1);
  }
  throw new Error('niedomknięta funkcja ' + name);
}
const fns = new Function(extract('decodeLine') + '\n' + extract('gen') + '\nreturn { decodeLine: decodeLine, gen: gen };')();

let failed = 0;
function check(what, got, want) {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) failed++;
  console.log((ok ? 'OK   ' : 'BŁĄD ') + what + (ok ? '' : ': jest ' + JSON.stringify(got) + ', ma być ' + JSON.stringify(want)));
}

const pl = vectors.polyline;
check('alfabet przebiegu w index.html', html.includes("'" + pl.alphabet + "'"), true);
check('decodeLine(' + pl.encoded + ')', fns.decodeLine(pl.encoded), pl.points);
check('decodeLine(\'\')', fns.decodeLine(''), []);
check('decodeLine – znak spoza alfabetu urywa odczyt', fns.decodeLine(pl.encoded.slice(0, 10) + '~' + pl.encoded.slice(10)), pl.points.slice(0, 1));
for (const [name, want] of vectors.genitive) check('gen(' + name + ')', fns.gen(name), want);
check('gen – spacje po bokach', fns.gen(' Ania '), 'Ani');
check('gen – krótkie imię bez zmian', fns.gen('Jo'), 'Jo');

if (failed) { console.error(failed + ' błędów'); process.exit(1); }
console.log('strona namiaru: wszystkie wektory zgodne');
