// Kuro Sargas – frontend/js/format.js testai (paleidžiama: node tests/js/format.test.mjs).
// Be priklausomybių: format.js įkeliamas į vm kontekstą su netikru `window`.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';

const here = path.dirname(fileURLToPath(import.meta.url));
const src = readFileSync(path.join(here, '..', '..', 'frontend', 'js', 'format.js'), 'utf8');
const sandbox = { window: {}, Date, Math, Number, String, JSON };
vm.createContext(sandbox);
vm.runInContext(src, sandbox, { filename: 'format.js' });
const fmt = sandbox.window.KS.fmt;
assert.ok(fmt, 'window.KS.fmt neapibrėžtas');

let passed = 0;
const failures = [];
function test(name, fn) {
  try {
    fn();
    passed += 1;
  } catch (e) {
    failures.push(name + ': ' + e.message);
  }
}
const BAD = /\b(null|undefined|NaN|Infinity)\b/;
const BAD_INPUTS = [null, undefined, NaN, Infinity, -Infinity, 'abc', '1.479', {}, [], true];

// ---------------- kaina ----------------
test('price 1.479 -> "1,479 €"', () => assert.equal(fmt.price(1.479), '1,479 €'));
test('price 1.48 -> "1,480 €" (visada 3 skaitmenys)', () => assert.equal(fmt.price(1.48), '1,480 €'));
test('price be vieneto', () => assert.equal(fmt.price(1.479, false), '1,479'));
test('price naudoja kablelį, ne tašką', () => assert.ok(!fmt.price(2.019).includes('.')));
test('price 0 / neigiama -> —', () => {
  assert.equal(fmt.price(0), '—');
  assert.equal(fmt.price(-1.2), '—');
});
test('price netinkamos reikšmės -> —', () => {
  for (const v of BAD_INPUTS) assert.equal(fmt.price(v), '—', 'įvestis: ' + String(v));
});

// ---------------- pokytis ----------------
test('diff -0.02 -> "▼ -0,02 €"', () => {
  const d = fmt.diff(-0.02);
  assert.equal(d.text, '▼ -0,02 €');
  assert.equal(d.cls, 'down');
  assert.ok(d.label && !BAD.test(d.label));
});
test('diff +0.03 -> "▲ +0,03 €"', () => {
  const d = fmt.diff(0.03);
  assert.equal(d.text, '▲ +0,03 €');
  assert.equal(d.cls, 'up');
});
test('diff -0.015 -> 3 skaitmenys', () => assert.equal(fmt.diff(-0.015).text, '▼ -0,015 €'));
test('diff 0 ir slankaus kablelio triukšmas -> null', () => {
  assert.equal(fmt.diff(0), null);
  assert.equal(fmt.diff(1.479 - 1.479), null);
  assert.equal(fmt.diff(0.0001), null);
});
test('diff netinkamos reikšmės -> null (nerodoma)', () => {
  for (const v of BAD_INPUTS) assert.equal(fmt.diff(v), null, 'įvestis: ' + String(v));
});
test('diff slankaus kablelio rezultatas (1.459-1.479)', () => assert.equal(fmt.diff(1.459 - 1.479).text, '▼ -0,02 €'));

// ---------------- šviežumas ----------------
test('freshness fresh -> 🟢', () => {
  const f = fmt.freshness({ freshness: 'fresh', freshness_text: 'atnaujinta prieš 2 val.' });
  assert.equal(f.icon, '🟢');
  assert.equal(f.cls, 'fresh');
  assert.equal(f.text, 'Atnaujinta prieš 2 val.');
  assert.equal(f.old, false);
});
test('freshness aging -> 🟡', () => {
  const f = fmt.freshness({ freshness: 'aging', freshness_text: 'atnaujinta prieš 2 d.' });
  assert.equal(f.icon, '🟡');
  assert.equal(f.cls, 'aging');
  assert.equal(f.old, false);
});
test('freshness stale -> 🔴 „Sena kaina“', () => {
  const f = fmt.freshness({ freshness: 'stale', freshness_text: 'atnaujinta prieš 8 d.' });
  assert.equal(f.icon, '🔴');
  assert.equal(f.cls, 'stale');
  assert.equal(f.label, 'Sena kaina');
  assert.equal(f.old, true);
});
test('freshness nežinoma reikšmė -> traktuojama kaip sena', () => {
  const f = fmt.freshness({ freshness: 'weird', freshness_text: null });
  assert.equal(f.icon, '🔴');
  assert.ok(!BAD.test(f.text), f.text);
});
test('freshness null/undefined -> ⚪ „Nėra duomenų“', () => {
  for (const v of [null, undefined]) {
    const f = fmt.freshness(v);
    assert.equal(f.icon, '⚪');
    assert.equal(f.text, 'Nėra duomenų');
  }
});
test('freshness be teksto nerodo null/undefined', () => {
  for (const t of [null, undefined, '', 42]) {
    const f = fmt.freshness({ freshness: 'fresh', freshness_text: t });
    assert.ok(!BAD.test(f.text) && f.text.length > 0, String(f.text));
  }
});

// ---------------- atstumas, laikas, kiti ----------------
test('distance', () => {
  assert.equal(fmt.distance(0.35), '350 m');
  assert.equal(fmt.distance(0.001), '10 m');
  assert.equal(fmt.distance(1.24), '1,2 km');
  assert.equal(fmt.distance(14.4), '14 km');
  for (const v of BAD_INPUTS) assert.equal(fmt.distance(v), '—', 'įvestis: ' + String(v));
});
test('plural / count (lietuviška daugiskaita)', () => {
  const c = (n) => fmt.count(n, 'degalinė', 'degalinės', 'degalinių');
  assert.equal(c(1), '1 degalinė');
  assert.equal(c(21), '21 degalinė');
  assert.equal(c(11), '11 degalinių');
  assert.equal(c(2), '2 degalinės');
  assert.equal(c(15), '15 degalinių');
  assert.equal(c(10), '10 degalinių');
  assert.equal(c(0), '0 degalinių');
});
test('ago', () => {
  const now = Date.UTC(2026, 11, 16, 12, 0, 0);
  assert.equal(fmt.ago(now, now), 'ką tik');
  assert.equal(fmt.ago(now - 5 * 60000, now), 'prieš 5 min.');
  assert.equal(fmt.ago(now - 2 * 3600000, now), 'prieš 2 val.');
  assert.equal(fmt.ago(now - 3 * 86400000, now), 'prieš 3 d.');
  assert.equal(fmt.ago(now + 60000, now), 'ką tik');
  for (const v of BAD_INPUTS) assert.ok(!BAD.test(fmt.ago(v, now)), 'įvestis: ' + String(v));
});
test('shortDate / dateTime netinkamos reikšmės -> —', () => {
  for (const v of [null, undefined, '', 'xx', NaN]) {
    assert.equal(fmt.shortDate(v), '—');
    assert.equal(fmt.dateTime(v), '—');
  }
  assert.match(fmt.dateTime('2026-12-15T14:05:00Z'), /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
  assert.match(fmt.shortDate('2026-12-15T14:05:00Z'), /^\d{2}-\d{2}$/);
});
test('fuelName / fuelShort', () => {
  assert.equal(fmt.fuelName('D'), 'Dyzelinas');
  assert.equal(fmt.fuelShort('LPG'), 'LPG');
  assert.equal(fmt.fuelName('X'), '—');
  assert.equal(fmt.fuelShort(undefined), '—');
});
test('haversineKm Vilnius–Kaunas ~ 92 km', () => {
  const d = fmt.haversineKm(54.6872, 25.2797, 54.8985, 23.9036);
  assert.ok(d > 85 && d < 100, String(d));
  assert.equal(fmt.haversineKm(null, 1, 2, 3), null);
});
test('stationTitle / stationAddress', () => {
  assert.equal(fmt.stationTitle({ name: '  ', brand: 'Viada' }), 'Viada');
  assert.equal(fmt.stationTitle(null), 'Degalinė');
  assert.equal(fmt.stationTitle({ name: null, brand: undefined }), 'Degalinė');
  assert.equal(fmt.stationAddress({ address: 'Savanorių pr. 1', city: 'Vilnius' }), 'Savanorių pr. 1, Vilnius');
  assert.equal(fmt.stationAddress({ address: 'Savanorių pr. 1, Vilnius', city: 'Vilnius' }), 'Savanorių pr. 1, Vilnius');
  assert.equal(fmt.stationAddress({ address: null, city: null }), '');
  assert.equal(fmt.stationAddress(null), '');
});
test('jokia funkcija negrąžina "NaN"/"null"/"undefined" tekste', () => {
  for (const name of ['price', 'distance', 'fuelName', 'fuelShort', 'shortDate', 'dateTime', 'stationTitle', 'stationAddress']) {
    for (const v of BAD_INPUTS) {
      const out = fmt[name](v);
      assert.ok(typeof out === 'string' && !BAD.test(out), name + '(' + String(v) + ') = ' + out);
    }
  }
});

console.log(`format.test: ${passed} praėjo, ${failures.length} nepavyko`);
for (const f of failures) console.log('  FAIL ' + f);
process.exit(failures.length ? 1 : 0);
