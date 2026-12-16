// Kuro Sargas – frontend/js/static_engine.js testai (paleidžiama: node tests/js/static_engine.test.mjs).
// Grynos funkcijos (nearby / cheapest / cities / batch / history / validacija / Photon) tikrinamos
// su fiksuotu laiku. Be priklausomybių: failas įkeliamas į vm kontekstą su netikru `window`.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';

const here = path.dirname(fileURLToPath(import.meta.url));
const src = readFileSync(path.join(here, '..', '..', 'frontend', 'js', 'static_engine.js'), 'utf8');
const sandbox = { window: {}, TextDecoder };
vm.createContext(sandbox);
vm.runInContext(src, sandbox, { filename: 'static_engine.js' });
const E = sandbox.window.KS.staticEngine;
assert.ok(E, 'window.KS.staticEngine neapibrėžtas');

let passed = 0;
const failures = [];
function test(name, fn) {
  try {
    fn();
    passed += 1;
  } catch (e) {
    failures.push(name + ': ' + (e && e.message ? e.message : e));
  }
}
// vm kontekste sukurti objektai turi kitus prototipus – lyginame per JSON.
const plain = (x) => JSON.parse(JSON.stringify(x));
const eq = (a, b, m) => assert.deepEqual(plain(a), plain(b), m);

const NOW = Date.parse('2026-12-16T12:00:00Z');
const H = 3600 * 1000;
const iso = (ms) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
const ago = (h) => iso(NOW - h * H);
const pr = (price, h, prev) => ({ price, prev_price: prev === undefined ? null : prev, price_diff: prev === undefined ? null : +(price - prev).toFixed(3), updated_at: h === null ? null : ago(h) });

// Vilniaus centras 54.6872, 25.2797
const RAW = {
  schema_version: 1,
  generated_at: ago(0.5),
  last_successful_sync: ago(0.5),
  sync_ok: true,
  cities: [
    { name: 'Vilnius', lat: 54.6872, lon: 25.2797, station_count: 3 },
    { name: 'Šiauliai', lat: 55.9349, lon: 23.3137, station_count: 2 },
    { name: 'Šilutė', lat: 55.3489, lon: 21.4806, station_count: 1 },
    { name: 'Kaunas', lat: 54.8985, lon: 23.9036, station_count: 1 },
  ],
  stations: [
    { id: 1, key: 'node/1', name: 'A centras', brand: 'Circle K', address: 'Gedimino pr. 1', city: 'Vilnius', lat: 54.6872, lon: 25.2797,
      prices: { 95: pr(1.659, 2, 1.689), 98: null, D: pr(2.109, 2), LPG: null } },
    { id: 2, key: 'node/2', name: 'B 1 km', brand: 'Neste', address: null, city: 'Vilnius', lat: 54.6962, lon: 25.2797,
      prices: { 95: pr(1.629, 30), 98: null, D: pr(1.999, 30), LPG: pr(0.899, 1) } },
    { id: 3, key: 'way/3', name: 'C 3 km be kainų', brand: null, address: null, city: 'Vilnius', lat: 54.7142, lon: 25.2797,
      prices: { 95: null, 98: null, D: null, LPG: null } },
    { id: 4, key: 'node/4', name: 'Šiaulių pigi', brand: 'Viada', address: 'Tilžės g. 1', city: 'Šiauliai', lat: 55.9349, lon: 23.3137,
      prices: { 95: pr(1.559, 100), 98: null, D: pr(1.899, 100), LPG: null } },
    { id: 5, key: 'node/5', name: 'Šiaulių šviežia', brand: 'Orlen', address: null, city: 'Siauliai', lat: 55.93, lon: 23.31,
      prices: { 95: pr(1.599, 5), 98: null, D: pr(1.949, 5), LPG: null } },
    { id: 6, key: 'node/6', name: 'Kaunas nežinomas laikas', brand: null, address: null, city: 'Kaunas', lat: 54.8985, lon: 23.9036,
      prices: { 95: pr(1.501, null), 98: null, D: pr(1.949, 10), LPG: null } },
  ],
};
const v = E.validateLatest(RAW);
assert.ok(v.ok, 'validateLatest(RAW) turi būti ok: ' + v.error);
const DB = v.db;

// ---------------- šviežumas (kaip backend/freshness.py) ----------------
test('freshness: < 24 val. fresh, 24 val. aging, 72 val. aging, > 72 val. stale', () => {
  assert.equal(E.describe(iso(NOW - 24 * H + 1000), NOW).freshness, 'fresh');
  assert.equal(E.describe(iso(NOW - 24 * H), NOW).freshness, 'aging');
  assert.equal(E.describe(iso(NOW - 72 * H), NOW).freshness, 'aging');
  assert.equal(E.describe(iso(NOW - 72 * H - 1000), NOW).freshness, 'stale');
});
test('freshness: nežinomas laikas -> stale + „atnaujinimo laikas nežinomas“', () => {
  eq(E.describe(null, NOW), { age_minutes: null, freshness: 'stale', freshness_text: 'atnaujinimo laikas nežinomas' });
  eq(E.describe('2026-12-16 10:00', NOW).freshness_text, 'atnaujinimo laikas nežinomas');
});
test('freshness: tekstai ką tik / min. / val. / d.', () => {
  assert.equal(E.describe(iso(NOW - 30 * 1000), NOW).freshness_text, 'atnaujinta ką tik');
  assert.equal(E.describe(iso(NOW - 35 * 60 * 1000), NOW).freshness_text, 'atnaujinta prieš 35 min.');
  assert.equal(E.describe(iso(NOW - 3 * H - 5 * 60 * 1000), NOW).freshness_text, 'atnaujinta prieš 3 val.');
  assert.equal(E.describe(iso(NOW - 8 * 24 * H - H), NOW).freshness_text, 'atnaujinta prieš 8 d.');
  assert.equal(E.describe(iso(NOW - 35 * 60 * 1000), NOW).age_minutes, 35);
});
test('freshness: ateities laikas -> „ką tik“, ne neigiamas amžius', () => {
  const d = E.describe(iso(NOW + 5 * H), NOW);
  assert.equal(d.age_minutes, 0);
  assert.equal(d.freshness, 'fresh');
});
test('freshness: realaus laiko – tas pats įrašas po 3 d. tampa stale', () => {
  const p = DB.byId.get(1).prices['95'];
  assert.equal(E.priceObject(p, '95', NOW).freshness, 'fresh');
  assert.equal(E.priceObject(p, '95', NOW + 72 * H).freshness, 'stale');
});

// ---------------- nearby ----------------
const near = (o) => E.nearby(DB, Object.assign({ lat: 54.6872, lon: 25.2797, radius_km: 5, fuel: 'D', sort: 'price', limit: 100 }, o), NOW);
test('nearby: spindulys, total/priced/count, API laukai', () => {
  const r = near({});
  assert.equal(r.total, 3);
  assert.equal(r.priced, 2);
  assert.equal(r.count, 3);
  const s = r.stations[0];
  for (const k of ['id', 'name', 'brand', 'address', 'city', 'lat', 'lon', 'distance_km', 'prices', 'selected_price']) assert.ok(k in s, k);
  for (const k of ['price', 'prev_price', 'price_diff', 'updated_at', 'age_minutes', 'freshness', 'freshness_text']) assert.ok(k in s.selected_price, k);
  eq(Object.keys(s.prices).sort(), ['95', '98', 'D', 'LPG']);
  assert.equal(s.prices['98'], null);
});
test('nearby: sort=price – pigiausia pirma, be kainų gale', () => {
  eq(near({}).stations.map((s) => s.id), [2, 1, 3]);
});
test('nearby: sort=distance', () => {
  eq(near({ sort: 'distance' }).stations.map((s) => s.id), [1, 2, 3]);
});
test('nearby: sort=updated – naujausia pirma', () => {
  eq(near({ sort: 'updated' }).stations.map((s) => s.id), [1, 2, 3]);
  eq(near({ sort: 'updated', fuel: 'LPG' }).stations.map((s) => s.id), [2, 1, 3]);
});
test('nearby: only_priced ir limit', () => {
  eq(near({ only_priced: true }).stations.map((s) => s.id), [2, 1]);
  const r = near({ limit: 1 });
  assert.equal(r.count, 1);
  assert.equal(r.total, 3);
  assert.equal(r.stations.length, 1);
});
test('nearby: distance_km apvalinta 2 sk., ~1 km', () => {
  const s = near({ sort: 'distance' }).stations[1];
  assert.ok(Math.abs(s.distance_km - 1.0) < 0.02, String(s.distance_km));
  assert.equal(s.distance_km, Math.round(s.distance_km * 100) / 100);
});
test('nearby: mažas spindulys', () => {
  eq(near({ radius_km: 0.5 }).stations.map((s) => s.id), [1]);
});

// ---------------- cheapest ----------------
const cheap = (o) => E.cheapest(DB, Object.assign({ fuel: 'D', limit: 10, max_age_days: 3 }, o), NOW);
test('cheapest: max_age_days=3 išmeta senesnes nei 3 d.', () => {
  // 4 (100 val.) iškrenta; 6 D (10 val.)
  eq(cheap({}).stations.map((s) => s.id), [5, 6, 2, 1]);
});
test('cheapest: max_age_days=0 – visos, rank', () => {
  const r = cheap({ max_age_days: 0 });
  eq(r.stations.map((s) => s.id), [4, 5, 6, 2, 1]);
  eq(r.stations.map((s) => s.rank), [1, 2, 3, 4, 5]);
  assert.ok(r.stations[0].selected_price);
});
test('cheapest: lygios kainos – naujesnė pirma (kaip SQL)', () => {
  const r = cheap({ max_age_days: 0 });
  // 5 ir 6 abi 1.949: 5 (5 val.) naujesnė nei 6 (10 val.)
  assert.deepEqual([r.stations[1].id, r.stations[2].id], [5, 6]);
});
test('cheapest: nežinomas laikas iškrenta su max_age_days > 0', () => {
  assert.ok(!cheap({ fuel: '95' }).stations.some((s) => s.id === 6));
  assert.ok(cheap({ fuel: '95', max_age_days: 0 }).stations.some((s) => s.id === 6));
});
test('cheapest: miesto filtras nejautrus diakritikai ir raidžių dydžiui', () => {
  const a = cheap({ city: 'siauliai', max_age_days: 0 });
  const b = cheap({ city: 'ŠIAULIAI', max_age_days: 0 });
  eq(a.stations.map((s) => s.id), [4, 5]);
  eq(b.stations.map((s) => s.id), [4, 5]);
  assert.equal(a.city, 'siauliai');
  assert.equal(cheap({}).city, null);
});
test('cheapest: limit', () => {
  assert.equal(cheap({ max_age_days: 0, limit: 2 }).stations.length, 2);
});

// ---------------- cities / station / batch ----------------
test('cities: grupavimas diakritikai nejautrus, dažniausia rašyba', () => {
  const r = E.cities(DB);
  const sia = r.cities.find((c) => E.fold(c.city) === 'siauliai');
  assert.equal(sia.count, 2);
  assert.equal(r.cities[0].city, 'Vilnius');
  assert.equal(r.cities[0].count, 3);
});
test('station: payload be distance; nerasta -> null', () => {
  const s = E.station(DB, 1, NOW);
  assert.equal(s.id, 1);
  assert.ok(!('distance_km' in s));
  assert.equal(E.station(DB, 999, NOW), null);
});
test('batch: pagal id, senas formatas [id], missing', () => {
  const r = E.batch(DB, [1, 999, 2], NOW);
  eq(r.stations.map((s) => s.id), [1, 2]);
  eq(r.missing, [999]);
  eq(r.remapped, []);
});
test('batch: key fallback – id pasikeitė po eksporto', () => {
  const r = E.batch(DB, [{ id: 777, key: 'node/4' }, { id: 1, key: 'node/1' }], NOW);
  eq(r.stations.map((s) => s.id), [4, 1]);
  eq(r.remapped, [{ from: 777, to: 4, key: 'node/4' }]);
});
test('batch: tas pats id, bet kita degalinė (key nesutampa) -> pagal key', () => {
  const r = E.batch(DB, [{ id: 1, key: 'node/2' }], NOW);
  eq(r.stations.map((s) => s.id), [2]);
  eq(r.remapped, [{ from: 1, to: 2, key: 'node/2' }]);
});
test('batch: nerastas nei id, nei key', () => {
  const r = E.batch(DB, [{ id: 555, key: 'node/zzz' }], NOW);
  eq(r.missing, [555]);
  assert.equal(r.count, 0);
});

// ---------------- history ----------------
const HIST = E.validateHistory({
  schema_version: 1, days: 30,
  stations: {
    1: { D: [[iso(NOW - 40 * 24 * H), 2.199], [iso(NOW - 5 * 24 * H), 2.149], [iso(NOW - 2 * H), 2.109]] },
    2: { D: [[iso(NOW - 3 * H), 1.999]], LPG: [['blogas', 1.1], [iso(NOW - H), 9.99], [iso(NOW - H), 0.899]] },
  },
}).hist;
test('history: prior -> carried lango pradžioje, galinis carried ties now', () => {
  const h = E.history(DB, HIST, 1, 'D', 30, NOW);
  assert.equal(h.points.length, 4);
  eq(h.points[0], { t: iso(NOW - 30 * 24 * H), price: 2.199, carried: true });
  assert.equal(h.points[3].carried, true);
  assert.equal(h.points[3].t, iso(NOW));
  assert.equal(h.points[3].price, 2.109);
  assert.equal(h.changes, 2);
  assert.equal(h.count, 4);
  assert.equal(h.min, 2.109);
  assert.equal(h.max, 2.199);
  assert.equal(h.enough_data, true);
  assert.equal(h.message, null);
  assert.equal(h.from, iso(NOW - 30 * 24 * H));
  assert.equal(h.to, iso(NOW));
  assert.equal(h.current.price, 2.109);
});
test('history: 7 d. langas', () => {
  const h = E.history(DB, HIST, 1, 'D', 7, NOW);
  eq(h.points.map((p) => !!p.carried), [true, false, false, true]);
  assert.equal(h.points[0].price, 2.199);
  assert.equal(h.changes, 2);
});
test('history: 1 įrašas < 24 val. -> „Kaupiama istorija“', () => {
  const h = E.history(DB, HIST, 2, 'D', 30, NOW);
  assert.equal(h.changes, 1);
  assert.equal(h.enough_data, false);
  assert.equal(h.message, 'Kaupiama istorija');
  assert.equal(h.points[h.points.length - 1].carried, true);
});
test('history: blogi taškai praleidžiami (ne ISO, kaina > 5)', () => {
  const h = E.history(DB, HIST, 2, 'LPG', 30, NOW);
  assert.equal(h.changes, 1);
  assert.equal(h.points[0].price, 0.899);
});
test('history: nėra istorijos -> dabartinė kaina kaip vienas taškas', () => {
  const h = E.history(DB, HIST, 5, 'D', 30, NOW);
  assert.equal(h.changes, 1);
  assert.equal(h.points[0].price, 1.949);
  assert.equal(h.enough_data, false);
});
test('history: nėra kainos -> tušti taškai, min/max null', () => {
  const h = E.history(DB, HIST, 3, 'D', 30, NOW);
  eq(h.points, []);
  assert.equal(h.min, null);
  assert.equal(h.enough_data, false);
  assert.equal(h.current, null);
});
test('history: nerasta degalinė -> null', () => {
  assert.equal(E.history(DB, HIST, 999, 'D', 30, NOW), null);
});

// ---------------- validacija ----------------
test('validacija: schema_version != 1 / ne masyvas -> ne ok', () => {
  assert.equal(E.validateLatest({ schema_version: 2, stations: [] }).ok, false);
  assert.equal(E.validateLatest({ schema_version: 1, stations: {} }).ok, false);
  assert.equal(E.validateLatest(null).ok, false);
  assert.equal(E.validateLatest({ schema_version: 1, stations: [] }).ok, false);
});
test('validacija: blogi įrašai praleidžiami', () => {
  const r = E.validateLatest({
    schema_version: 1,
    stations: [
      { id: 1, lat: 54.7, lon: 25.3, prices: { D: { price: 1.9, updated_at: ago(1) } } },
      { id: 1, lat: 54.7, lon: 25.3, prices: {} },                 // dublikatas
      { id: 2, lat: 0, lon: 0, prices: {} },                        // ne LT
      { id: 3, lat: '54.7', lon: 25.3, prices: {} },               // koord. tekstas
      { id: -1, lat: 54.7, lon: 25.3, prices: {} },                 // blogas id
      { id: 4.5, lat: 54.7, lon: 25.3, prices: {} },
      null,
      { id: 5, lat: 54.8, lon: 25.1, prices: { D: { price: 7 }, 95: { price: 'x' }, LPG: { price: 0.2 }, 98: { price: NaN } } },
      { id: 6, lat: 54.8, lon: 25.1, prices: { D: { price: 1.9, prev_price: 99, price_diff: 1e9, updated_at: '2026-13-99' } } },
    ],
  });
  assert.ok(r.ok);
  eq(r.db.stations.map((s) => s.id), [1, 5, 6]);
  assert.equal(r.dropped, 6);
  eq(r.db.stations[1].prices, { 95: null, 98: null, D: null, LPG: null });
  eq(r.db.stations[2].prices.D, { price: 1.9, prev_price: null, price_diff: null, updated_at: null });
});
test('validacija: tekstai – tik string, valdymo simboliai pašalinami, ilgis ribotas', () => {
  const r = E.validateLatest({ schema_version: 1, stations: [{ id: 1, lat: 54.7, lon: 25.3, name: '<img src=x onerror=alert(1)>\u0000', brand: 5, address: 'x'.repeat(500), prices: {} }] });
  const s = r.db.stations[0];
  assert.equal(s.name, '<img src=x onerror=alert(1)>');
  assert.equal(s.brand, null);
  assert.ok(s.address.length <= 160);
});
test('validacija: price_diff perskaičiuojamas, jei nėra', () => {
  const r = E.validateLatest({ schema_version: 1, stations: [{ id: 1, lat: 54.7, lon: 25.3, prices: { D: { price: 1.9, prev_price: 1.95 } } }] });
  assert.equal(r.db.stations[0].prices.D.price_diff, -0.05);
});
test('validacija: serializeDb -> validateLatest (talpyklos ciklas)', () => {
  const again = E.validateLatest(plain(E.serializeDb(DB)));
  assert.ok(again.ok);
  assert.equal(again.db.stations.length, DB.stations.length);
  eq(E.nearby(again.db, { lat: 54.6872, lon: 25.2797, radius_km: 5, fuel: 'D' }, NOW), E.nearby(DB, { lat: 54.6872, lon: 25.2797, radius_km: 5, fuel: 'D' }, NOW));
});
test('validacija: sync_ok false išsaugomas', () => {
  const r = E.validateLatest(Object.assign({}, RAW, { sync_ok: false }));
  assert.equal(r.db.sync_ok, false);
});

// ---------------- miestai / Photon ----------------
test('searchCities: diakritikai nejautri, prefiksas pirmiau', () => {
  eq(E.searchCities(DB, 'siau').map((c) => c.name), ['Šiauliai']);
  eq(E.searchCities(DB, 'ŠI').map((c) => c.name), ['Šiauliai', 'Šilutė']);
  eq(E.searchCities(DB, 'nius').map((c) => c.name), ['Vilnius']);
  eq(E.searchCities(DB, 'x'), []);
  assert.equal(E.exactCity(DB, 'kaunas').name, 'Kaunas');
  assert.equal(E.exactCity(DB, 'kaun'), null);
});
test('parsePhoton: tik LT, LT bbox, skaitinės koordinatės, riboti tekstai', () => {
  const res = E.parsePhoton({
    features: [
      { geometry: { type: 'Point', coordinates: [25.2797, 54.6872] }, properties: { countrycode: 'LT', street: 'Gedimino prospektas', housenumber: '1', city: 'Vilnius' } },
      { geometry: { type: 'Point', coordinates: [21.0, 52.2] }, properties: { countrycode: 'PL', name: 'Warszawa' } },
      { geometry: { type: 'Point', coordinates: [24.1, 56.95] }, properties: { countrycode: 'LT', name: 'Ryga (ne LT bbox)' } },
      { geometry: { type: 'Point', coordinates: ['25.2', '54.6'] }, properties: { countrycode: 'LT', name: 'Tekstinės koord.' } },
      { geometry: { type: 'Point', coordinates: [23.9, 54.9] }, properties: { countrycode: 'LT', name: '<b>Kaunas</b>'.repeat(30), city: 'Kaunas' } },
      { geometry: { type: 'LineString', coordinates: [[23.9, 54.9]] }, properties: { countrycode: 'LT', name: 'Linija' } },
      null,
    ],
  });
  assert.equal(res.length, 2);
  eq(res[0], { label: 'Gedimino prospektas 1, Vilnius', lat: 54.6872, lon: 25.2797 });
  assert.ok(res[1].label.length <= 120);
  eq(E.parsePhoton(null), []);
  eq(E.parsePhoton({ features: 'x' }), []);
});
test('fold: kaip backend fold()', () => {
  assert.equal(E.fold('  Šiauliai   Rajonas '), 'siauliai rajonas');
  assert.equal(E.fold('ĄČĘĖĮŠŲŪŽ'), 'aceeisuuz');
  assert.equal(E.fold(null), null);
});

// ---------------- QA: bidi, kiekio ir dydžio ribos ----------------
test('str(): bidi valdymo simboliai pašalinami', () => {
  const name = 'A‮gnp.exe‬⁦x⁩‎‏ B';
  const r = E.validateLatest({ schema_version: 1, stations: [{ id: 1, lat: 54.7, lon: 25.3, name, city: '‫Vilnius‪', prices: {} }] });
  assert.equal(r.db.stations[0].name, 'Agnp.exex B');
  assert.equal(r.db.stations[0].city, 'Vilnius');
  assert.ok(!/[‎‏‪-‮⁦-⁩]/.test(JSON.stringify(plain(r.db.stations))));
});
test('ribos: stations > 20000 -> klaida', () => {
  const many = { schema_version: 1, stations: new Array(E.LIMITS.MAX_STATIONS + 1).fill(null) };
  const r = E.validateLatest(many);
  assert.equal(r.ok, false);
  assert.match(r.error, /per daug/);
});
test('ribos: history stočių > 20000 -> klaida', () => {
  const st = {};
  for (let i = 1; i <= E.LIMITS.MAX_STATIONS + 1; i++) st[i] = {};
  assert.equal(E.validateHistory({ schema_version: 1, stations: st }).ok, false);
});
test('ribos: history serija apkerpama iki 2000 paskutinių taškų', () => {
  const pts = [];
  for (let i = 0; i < 2500; i++) pts.push([iso(NOW - (2500 - i) * 60000), 1.5 + (i % 2) * 0.01]);
  const h = E.validateHistory({ schema_version: 1, stations: { 1: { D: pts } } }).hist;
  assert.equal(h.stations['1'].D.length, 2000);
  assert.equal(h.stations['1'].D[1999][0], Date.parse(pts[2499][0]));
});

// readLimited – async testai
const asyncTests = [];
function atest(name, fn) { asyncTests.push([name, fn]); }
const MB = 1024 * 1024;
atest('readLimited: Content-Length > riba -> atmetama neskaitant kūno', async () => {
  let read = false;
  const resp = { headers: new Headers({ 'content-length': String(9 * MB) }), body: { getReader() { read = true; return null; } } };
  await assert.rejects(E.readLimited(resp, 8 * MB), /per didelis/);
  assert.equal(read, false);
});
atest('readLimited: be Content-Length – srautas skaičiuojamas ir nutraukiamas', async () => {
  let cancelled = false;
  let n = 0;
  const chunk = new Uint8Array(256 * 1024);
  const resp = { headers: new Headers(), body: { getReader() {
    return { read: async () => (n++ < 100 ? { done: false, value: chunk } : { done: true }), cancel() { cancelled = true; } };
  } } };
  await assert.rejects(E.readLimited(resp, 1 * MB), /per didelis/);
  assert.ok(cancelled);
  assert.ok(n <= 6, 'nuskaityta per daug: ' + n);
});
atest('readLimited: tikras Response su UTF-8 -> JSON', async () => {
  const resp = new Response(JSON.stringify({ a: 'Šiauliai', b: [1, 2] }));
  const j = await E.readLimited(resp, MB);
  assert.equal(j.a, 'Šiauliai');
});
atest('readLimited: be getReader – text() ilgio patikra', async () => {
  const big = { headers: new Headers(), body: null, text: async () => 'x'.repeat(2000) };
  await assert.rejects(E.readLimited(big, 1000), /per didelis/);
  const ok = { headers: new Headers(), body: null, text: async () => '{"x":1}' };
  assert.equal((await E.readLimited(ok, 1000)).x, 1);
});
atest('readLimited: ne JSON -> parse klaida', async () => {
  await assert.rejects(E.readLimited(new Response('<html>'), MB), /ne JSON/);
});
atest('ribos: konstantos 8 MB / 15 MB', async () => {
  assert.equal(E.LIMITS.MAX_LATEST_BYTES, 8 * MB);
  assert.equal(E.LIMITS.MAX_HISTORY_BYTES, 15 * MB);
});
for (const [name, fn] of asyncTests) {
  try {
    await fn();
    passed += 1;
  } catch (e) {
    failures.push(name + ': ' + (e && e.message ? e.message : e));
  }
}

console.log(`static_engine.js: ${passed} praėjo, ${failures.length} nepavyko`);
if (failures.length) {
  failures.forEach((f) => console.log('  FAIL ' + f));
  process.exit(1);
}
