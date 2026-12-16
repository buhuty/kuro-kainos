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

// ---------------- 6 etapas: stats.json (validateStats) ir dailyStats ----------------
// xfail: žinoma klaida – testas PRIVALO nepavykti (strict); jei praeina – laikoma klaida (XPASS).
const xfails = [];
function xfail(name, reason, fn) {
  try {
    fn();
  } catch (e) {
    xfails.push(name + ' – ' + reason);
    passed += 1;
    return;
  }
  failures.push('XPASS (pašalinkite xfail) ' + name);
}
const DAY = 24 * H;
const dayStr = (ms) => new Date(ms).toISOString().slice(0, 10);
const sItem = (d, o) => Object.assign({ d, min: 1.5, max: 1.7, avg: 1.6, med: 1.6, n: 10, min_s: 'Pigi', min_c: 'Vilnius',
  max_s: 'Brangi', max_c: 'Kaunas', u: d + 'T10:00:00Z' }, o || {});
const STATS_RAW = {
  schema_version: 1,
  generated_at: ago(1),
  fuels: {
    D: [sItem('2026-12-14', { min: 1.52 }), sItem('2026-12-12'), sItem('2026-12-13', { max: 1.75 })],
    95: [sItem('2026-12-15', { min: 1.6, max: 1.6, avg: 1.6, med: null })],
    LPG: [],
  },
};

test('validateStats: geras failas, rūšiavimas pagal datą, API laukų pavadinimai', () => {
  const r = E.validateStats(STATS_RAW);
  assert.ok(r.ok);
  eq(Object.keys(r.stats.fuels).sort(), ['95', '98', 'D', 'LPG']);
  eq(r.stats.fuels.D.map((p) => p.date), ['2026-12-12', '2026-12-13', '2026-12-14']);
  eq(r.stats.fuels['98'], []);
  const p = r.stats.fuels.D[2];
  eq(Object.keys(p).sort(), ['avg_price', 'date', 'max_city', 'max_price', 'max_station', 'median_price', 'min_city',
    'min_price', 'min_station', 'spread', 'station_count', 'updated_at']);
  assert.equal(p.min_price, 1.52);
  assert.equal(p.spread, 0.18);
  assert.equal(p.min_station, 'Pigi');
  assert.equal(r.stats.fuels['95'][0].median_price, null);
  assert.equal(r.stats.fuels['95'][0].spread, 0);
});
test('validateStats: blogas failas -> ok:false', () => {
  for (const bad of [null, undefined, 5, 'x', [], {}, { schema_version: 2, fuels: {} }, { schema_version: '1', fuels: {} },
    { schema_version: 1 }, { schema_version: 1, fuels: null }, { schema_version: 1, fuels: 'D' }]) {
    const r = E.validateStats(bad);
    assert.equal(r.ok, false, JSON.stringify(bad));
    assert.ok(typeof r.error === 'string' && r.error.length > 0);
  }
});
test('validateStats: blogi įrašai praleidžiami, geri lieka', () => {
  const good = sItem('2026-12-10');
  const r = E.validateStats({ schema_version: 1, fuels: {
    D: [good, null, 5, 'x', [], sItem('2026-12-1'), sItem(20261210), sItem('2026/12/10'), sItem(' 2026-12-10'),
      sItem('2026-12-11', { min: 1.8, max: 1.7 }), sItem('2026-12-11', { min: 'NaN' }), sItem('2026-12-11', { min: NaN }),
      sItem('2026-12-11', { max: Infinity }), sItem('2026-12-11', { avg: '1.6' }), sItem('2026-12-11', { min: true }),
      sItem('2026-12-11', { min: 99 }), sItem('2026-12-11', { min: 0 }), sItem('2026-12-11', { avg: -1 }),
      sItem('2026-12-09', { med: 'x', n: -5, u: 'NaN', min_s: 42, min_c: '  ', max_s: '<img src=x onerror=1>' }),
      sItem('2026-12-08', { n: 1.5, max_s: 'A‮B\u0000C', max_c: 'Š'.repeat(500) }),
      sItem('2026-12-07', { n: true })],
    95: 'ne sąrašas', LPG: { 0: sItem('2026-12-10') }, X: [good],
  } });
  assert.ok(r.ok);
  eq(r.stats.fuels.D.map((p) => p.date), ['2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10']);
  const p9 = r.stats.fuels.D[2];
  assert.equal(p9.median_price, null);
  assert.equal(p9.station_count, 0);
  assert.equal(p9.updated_at, null);
  assert.equal(p9.min_station, null);
  assert.equal(p9.min_city, null);
  assert.equal(p9.max_station, '<img src=x onerror=1>'); // tekstas, rodomas tik per textContent
  const p8 = r.stats.fuels.D[1];
  assert.equal(p8.station_count, 0);
  assert.equal(p8.max_station, 'AB C');
  assert.equal(p8.max_city.length, 80);
  assert.equal(r.stats.fuels.D[0].station_count, 0);
  eq(r.stats.fuels['95'], []);
  eq(r.stats.fuels.LPG, []);
  assert.ok(!('X' in r.stats.fuels));
  assert.ok(!/NaN|undefined|Infinity/.test(JSON.stringify(r.stats)));
});
test('validateStats: ilgas sąrašas apkarpomas iki 4000 naujausių', () => {
  const list = [];
  for (let i = 0; i < 4100; i++) list.push(sItem(dayStr(Date.parse('2010-01-01T00:00:00Z') + i * DAY)));
  const r = E.validateStats({ schema_version: 1, fuels: { D: list } });
  assert.equal(r.stats.fuels.D.length, 4000);
  assert.equal(r.stats.fuels.D[3999].date, list[4099].d);
  assert.equal(r.stats.fuels.D[0].date, list[100].d);
});
test('validateStats: ateities datos atmetamos (kaip backend restore_stats)', () => {
    const st = E.validateStats({ schema_version: 1, fuels: { D: [sItem('2026-12-15'), sItem('2099-01-01', { min: 0.5 })] } }).stats;
    const r = E.dailyStats(DB, st, 'D', 30, NOW);
    assert.equal(r.latest.date, '2026-12-16');
    assert.ok(!r.points.some((p) => p.date === '2099-01-01'));
  });
test('validateStats: neegzistuojanti kalendorinė data (2026-02-30, 2026-13-45) atmetama', () => {
    const st = E.validateStats({ schema_version: 1, fuels: { D: [sItem('2026-02-30'), sItem('2026-13-45'), sItem('2026-12-10')] } }).stats;
    eq(st.fuels.D.map((p) => p.date), ['2026-12-10']);
  });

test('validateStats: dublikatų datos deduplikuojamos (vienas įrašas per datą)', () => {
  const r = E.validateStats({ schema_version: 1, fuels: { D: [sItem('2026-12-10'), sItem('2026-12-10', { min: 1.4 }), sItem('2026-12-10', { min: 1.45 })] } });
  assert.ok(r.ok);
  eq(r.stats.fuels.D.map((p) => p.date), ['2026-12-10']);
});
test('validateStats: avg už min..max ribų (viršuje ir apačioje) atmetamas', () => {
  const r = E.validateStats({ schema_version: 1, fuels: { D: [
    sItem('2026-12-10'), sItem('2026-12-11', { avg: 1.8 }), sItem('2026-12-12', { avg: 1.4 }),
  ] } });
  eq(r.stats.fuels.D.map((p) => p.date), ['2026-12-10']);
});
test('validateStats: med už min..max ribų – visas įrašas atmetamas (kaip backend restore_stats)', () => {
  const r = E.validateStats({ schema_version: 1, fuels: { D: [sItem('2026-12-10'), sItem('2026-12-11', { med: 1.9 })] } });
  eq(r.stats.fuels.D.map((p) => p.date), ['2026-12-10']);
});

const STATS = E.validateStats(STATS_RAW).stats;
test('dailyStats: su stats.json + gyvas šiandienos taškas iš latest.json', () => {
  const r = E.dailyStats(DB, STATS, 'D', 30, NOW);
  eq(r.points.map((p) => p.date), ['2026-12-12', '2026-12-13', '2026-12-14', '2026-12-16']);
  assert.equal(r.fuel, 'D');
  assert.equal(r.days, 30);
  assert.equal(r.count, 4);
  assert.equal(r.enough_data, true);
  const live = r.latest;
  // šviežios (≤ 3 d.) D kainos: id5 1.949 (5 val.), id6 1.949 (10 val.), id2 1.999, id1 2.109; id4 (100 val.) atmesta
  assert.equal(live.date, '2026-12-16');
  assert.equal(live.min_price, 1.949);
  assert.equal(live.min_station, 'Orlen');             // vienoda kaina – naujesnė pirmiau
  assert.equal(live.max_price, 2.109);
  assert.equal(live.max_station, 'Circle K');
  assert.equal(live.max_city, 'Vilnius');
  assert.equal(live.station_count, 4);
  assert.equal(live.median_price, 1.974);
  assert.ok(Math.abs(live.avg_price - 2.0015) <= 0.0006);
  assert.equal(live.spread, 0.16);
  assert.equal(live.updated_at, RAW.last_successful_sync);
  eq(r.period, { from: '2026-12-12', to: '2026-12-16', min_price: 1.5, max_price: 2.109,
    avg_price: Math.round(((1.6 * 3 + live.avg_price) / 4) * 1000) / 1000 });
  assert.equal(r.generated_at, iso(NOW));
  assert.ok(!/NaN|undefined|Infinity/.test(JSON.stringify(r)));
});
test('dailyStats: be stats.json (null) – tik gyvas šiandienos taškas (live snapshot fallback)', () => {
  for (const doc of [null, undefined, { fuels: {} }, { fuels: { D: 'x' } }]) {
    const r = E.dailyStats(DB, doc, 'D', 30, NOW);
    assert.equal(r.count, 1);
    assert.equal(r.enough_data, false);
    assert.equal(r.latest.date, '2026-12-16');
    assert.equal(r.latest.min_price, 1.949);
    eq(r.period, { from: '2026-12-16', to: '2026-12-16', min_price: 1.949, max_price: 2.109, avg_price: r.latest.avg_price });
  }
});
test('dailyStats: šiandienos įrašas stats.json – gyvas taškas nepridedamas', () => {
  const st = E.validateStats({ schema_version: 1, fuels: { D: [sItem('2026-12-15'), sItem('2026-12-16', { min: 1.4 })] } }).stats;
  const r = E.dailyStats(DB, st, 'D', 30, NOW);
  eq(r.points.map((p) => p.date), ['2026-12-15', '2026-12-16']);
  assert.equal(r.latest.min_price, 1.4);
});
test('dailyStats: nekeičia stats objekto (gyvas taškas tik atsakyme)', () => {
  const before = JSON.stringify(STATS);
  E.dailyStats(DB, STATS, 'D', 30, NOW);
  E.dailyStats(DB, STATS, 'D', 0, NOW);
  assert.equal(JSON.stringify(STATS), before);
});
test('dailyStats: days=7 / 1 / 0 ir Vilniaus vidurnaktis', () => {
  const list = [];
  for (let i = 1; i <= 16; i++) list.push(sItem('2026-12-' + String(i).padStart(2, '0'), { min: 1.5 + i / 1000 }));
  const st = E.validateStats({ schema_version: 1, fuels: { D: list } }).stats;
  eq(E.dailyStats(DB, st, 'D', 7, NOW).points.map((p) => p.date),
    ['2026-12-10', '2026-12-11', '2026-12-12', '2026-12-13', '2026-12-14', '2026-12-15', '2026-12-16']);
  eq(E.dailyStats(DB, st, 'D', 1, NOW).points.map((p) => p.date), ['2026-12-16']);
  assert.equal(E.dailyStats(DB, st, 'D', 0, NOW).count, 16);
  assert.equal(E.dailyStats(DB, st, 'D', 0, NOW).days, 0);
  // 2026-12-15 22:30 UTC = 2026-12-16 00:30 Vilniuje
  eq(E.dailyStats(DB, st, 'D', 2, Date.parse('2026-12-15T22:30:00Z')).points.map((p) => p.date), ['2026-12-15', '2026-12-16']);
  // 21:59 UTC – Vilniuje dar 15 d.: days=1 langas prasideda 15 d.
  eq(E.dailyStats(DB, st, 'D', 1, Date.parse('2026-12-15T21:59:00Z')).points[0].date, '2026-12-15');
});
test('dailyStats: netinkami parametrai – fuel -> D, days apribojamas', () => {
  assert.equal(E.dailyStats(DB, STATS, 'X', 30, NOW).fuel, 'D');
  assert.equal(E.dailyStats(DB, STATS, '<script>', 30, NOW).fuel, 'D');
  assert.equal(E.dailyStats(DB, STATS, 'D', 'abc', NOW).days, 30);
  assert.equal(E.dailyStats(DB, STATS, 'D', -5, NOW).days, 0);
  assert.equal(E.dailyStats(DB, STATS, 'D', 99999, NOW).days, 3650);
  assert.equal(E.dailyStats(DB, STATS, 'D', 6.6, NOW).days, 7);
});
test('dailyStats: 98 / LPG / be DB / pasenusios kainos', () => {
  const r98 = E.dailyStats(DB, STATS, '98', 30, NOW);
  eq([r98.count, r98.latest, r98.period, r98.enough_data], [0, null, null, false]);
  const lpg = E.dailyStats(DB, STATS, 'LPG', 30, NOW);
  assert.equal(lpg.count, 1);
  assert.equal(lpg.latest.min_price, 0.899);
  assert.equal(lpg.latest.spread, 0);
  const noDb = E.dailyStats(null, STATS, 'D', 30, NOW);
  eq(noDb.points.map((p) => p.date), ['2026-12-12', '2026-12-13', '2026-12-14']);
  const later = E.dailyStats(DB, null, 'D', 30, NOW + 10 * DAY); // visos kainos > 3 d.
  eq([later.count, later.latest], [0, null]);
  const r95 = E.dailyStats(DB, STATS, '95', 7, NOW);
  eq(r95.points.map((p) => p.date), ['2026-12-15', '2026-12-16']);
  assert.ok(!/NaN|undefined|Infinity/.test(JSON.stringify([r98, lpg, noDb, later, r95])));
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
atest('getStats: 200 -> validuota ir talpinama; 500 / blogas failas / tinklo klaida -> null (404 – žr. žemiau)', async () => {
  Object.assign(sandbox, { setTimeout, clearTimeout, AbortController });
  const calls = [];
  const respond = { mode: 'ok' };
  sandbox.fetch = async (url) => {
    calls.push(url);
    if (respond.mode === '404') return new Response('nf', { status: 404 });
    if (respond.mode === '500') return new Response('err', { status: 500 });
    if (respond.mode === 'bad') return new Response(JSON.stringify({ schema_version: 2, fuels: {} }), { status: 200 });
    if (respond.mode === 'net') throw new TypeError('Failed to fetch');
    return new Response(JSON.stringify(STATS_RAW), { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
  try {
    E._state.stats = null;
    const a = await E.getStats('https://x.test/data/');
    eq(calls, ['https://x.test/data/stats.json']);
    eq(a.fuels.D.map((p) => p.date), ['2026-12-12', '2026-12-13', '2026-12-14']);
    const b = await E.getStats('https://x.test/data/');
    assert.equal(calls.length, 1, 'antras kvietimas – iš atminties');
    assert.equal(a, b);
    for (const mode of ['500', 'bad', 'net']) {
      E._state.stats = null;
      respond.mode = mode;
      const r = await E.getStats('https://x.test/data/');
      assert.equal(r, null, mode);
      assert.equal(E._state.stats, null, mode);
    }
    assert.equal(E.LIMITS.MAX_STATS_BYTES, 5 * MB);
  } finally {
    delete sandbox.fetch;
    E._state.stats = null;
  }
});
atest('getStats: 404 kešuoja tuščią rezultatą – antras kvietimas nedaro antros užklausos', async () => {
  Object.assign(sandbox, { setTimeout, clearTimeout, AbortController });
  // config.js nėra įkeltas į sandbox – ApiError su status laukeliu imituojamas (kaip produkcijoje)
  const prevApiError = sandbox.window.KS.ApiError;
  sandbox.window.KS.ApiError = class extends Error {
    constructor(m, o = {}) { super(m); this.kind = o.kind; this.status = o.status || 0; }
  };
  const calls = [];
  sandbox.fetch = async (url) => { calls.push(url); return new Response('nf', { status: 404 }); };
  try {
    E._state.stats = null;
    const a = await E.getStats('https://x.test/data/');
    assert.ok(a && a.fuels, 'tuščias stats objektas');
    eq(a.fuels.D, []);
    eq(a.fuels['98'], []);
    const b = await E.getStats('https://x.test/data/');
    assert.equal(calls.length, 1, 'antras kvietimas – be naujos fetch užklausos');
    assert.equal(b, a);
  } finally {
    delete sandbox.fetch;
    sandbox.window.KS.ApiError = prevApiError;
    E._state.stats = null;
  }
});
atest('getStats: tinklo klaida nekešuojama – kitas kvietimas bando iš naujo', async () => {
  Object.assign(sandbox, { setTimeout, clearTimeout, AbortController });
  const calls = [];
  let fail = true;
  sandbox.fetch = async (url) => {
    calls.push(url);
    if (fail) throw new TypeError('Failed to fetch');
    return new Response(JSON.stringify(STATS_RAW), { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
  try {
    E._state.stats = null;
    assert.equal(await E.getStats('https://x.test/data/'), null);
    assert.equal(E._state.stats, null, 'klaida neturi būti kešuojama');
    fail = false;
    const r = await E.getStats('https://x.test/data/');
    assert.equal(calls.length, 2, 'antras kvietimas turi kreiptis į tinklą');
    eq(r.fuels.D.map((p) => p.date), ['2026-12-12', '2026-12-13', '2026-12-14']);
  } finally {
    delete sandbox.fetch;
    E._state.stats = null;
  }
});
// ---- EV (7 etapas) ----
const EVN = Date.parse('2026-12-16T12:00:00Z');
const evSt = (over) => Object.assign({
  k: 'IBG:1', n: 'EV A', o: 'Inbalance grid', ad: 'Gedimino 1', c: 'Vilnius', la: 54.6872, lo: 25.2797,
  kw: 50, pc: 'DC', p: 0.3, a: 1, t: 2, d: 0, u: 0,
  cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.3, a: 1, n: 1 }, { t: 'TYPE2', pc: 'AC', kw: 22, p: 0.35, a: 0, n: 1 }],
}, over || {});
const evDoc = (stations) => ({ schema_version: 1, generated_at: '2026-12-16T11:00:00Z', ev_sync_ok: true,
  ev_synced_at: '2026-12-16T11:00:00Z', source: 'AB „Via Lietuva“ (OCPI 2.3.0)', license: 'CC BY 4.0', stations });
const evDb = (stations) => { const r = E.validateEv(evDoc(stations)); assert.ok(r.ok, 'validateEv turi būti ok: ' + r.error); return r.db; };

test('ev validateEv: geras failas priimamas', () => {
  const r = E.validateEv(evDoc([evSt(), evSt({ k: 'ELD:2', la: 54.7, lo: 25.3 })]));
  assert.equal(r.ok, true); assert.equal(r.db.stations.length, 2); assert.equal(r.dropped, 0);
  assert.equal(r.db.sync_ok, true);
});
test('ev validateEv: schema_version ir struktūra', () => {
  assert.equal(E.validateEv(Object.assign(evDoc([evSt()]), { schema_version: 2 })).ok, false);
  assert.equal(E.validateEv(Object.assign(evDoc([]), { stations: 'x' })).ok, false);
  assert.equal(E.validateEv(null).ok, false);
  assert.equal(E.validateEv([]).ok, false);
  assert.equal(E.validateEv(evDoc(Array.from({ length: 8001 }, () => evSt()))).ok, false);
});
test('ev validateEv: kiekvienas blogas įrašas atmetamas (kiti išlieka)', () => {
  const bad = [
    evSt({ k: 'XX-1' }), evSt({ k: 'ABCDEFGHI:1' }), evSt({ la: 50 }), evSt({ lo: 30 }), evSt({ la: 'x' }),
    evSt({ p: 3.0 }), evSt({ p: -1 }), evSt({ p: '0.3' }), evSt({ pc: 'XX' }), evSt({ kw: 1500 }),
    evSt({ a: 3, t: 2 }), evSt({ a: 1, d: 1, u: 1, t: 2 }), evSt({ cn: [] }),
    evSt({ cn: [{ t: 'FOO', pc: 'DC', kw: 1, p: 0.3, a: 0, n: 1 }] }),
    evSt({ cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.3, a: 2, n: 1 }] }),
    evSt({ cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.3, a: 0, n: 1, fn: 'x'.repeat(130), fee: 1 }] }),
  ];
  const good = Array.from({ length: 10 }, (_, i) => evSt({ k: 'OK:' + (i + 9) }));
  bad.forEach((b, i) => {
    const rr = E.validateEv(evDoc([...good, b]));
    assert.equal(rr.db ? rr.db.stations.length : 0, 10, 'blogas įrašas #' + i + ' turi būti atmestas');
  });
});
test('ev validateEv: >20 % blogų -> visas failas netinkamas; 20 % – dar priimtas', () => {
  const good = Array.from({ length: 80 }, (_, i) => evSt({ k: 'G:' + (i + 1) }));
  const bad20 = Array.from({ length: 20 }, (_, i) => evSt({ k: 'B:' + (i + 1), p: 9 }));
  assert.equal(E.validateEv(evDoc([...good, ...bad20])).ok, true);
  const bad21 = bad20.concat([evSt({ k: 'B:99', p: 9 })]);
  const r = E.validateEv(evDoc([...good.slice(0, 79), ...bad21]));
  assert.equal(r.ok, false);
});
test('ev validateEv: dublikatai ir absurdiški laukai', () => {
  const pad = Array.from({ length: 10 }, (_, i) => evSt({ k: 'P:' + (i + 1) }));
  const r = E.validateEv(evDoc([...pad, evSt(), evSt({ k: 'Z:5', ts: 'ne-data' }), evSt({ k: 'Y:6', ts: '0001-01-01T00:00:00Z' })]));
  assert.equal(r.ok, true);
  assert.equal(r.db.stations.length, 13, 'dublikatas atmetamas');
  assert.equal(r.db.stations.find((s) => s.k === 'Z:5').ts, undefined, 'netinkamas ts praleidžiamas');
});
test('ev validateEv: tekstų apkarpymas ir bidi valymas', () => {
  const r = E.validateEv(evDoc([evSt({ n: 'A‮B' + 'x'.repeat(300), o: 'o'.repeat(90), ad: 'a'.repeat(300), c: 'c'.repeat(100) })]));
  const s = r.db.stations[0];
  assert.ok(s.n.length <= 120 && !s.n.includes('‮'));
  assert.ok(s.o.length <= 40 && s.ad.length <= 120 && s.c.length <= 60);
});
test('ev validateEv: <script> tekstas lieka duomenimis (renderinama tik textContent)', () => {
  const r = E.validateEv(evDoc([evSt({ n: '<img src=x onerror=alert(1)>' })]));
  assert.equal(r.db.stations[0].n, '<img src=x onerror=alert(1)>');
});
test('ev validateEvStats: schema, tvarkingumas, netinkami taškai', () => {
  assert.equal(E.validateEvStats({ schema_version: 2, classes: {} }).ok, false);
  assert.equal(E.validateEvStats({ schema_version: 1 }).ok, false);
  const pt = (d, o) => Object.assign({ d, min: 0.2, max: 0.5, avg: 0.3, med: 0.3, n: 10, min_o: 'A', min_c: 'V', max_o: 'B', max_c: 'K', u: '2026-12-15T10:00:00Z' }, o || {});
  const r = E.validateEvStats({ schema_version: 1, classes: {
    ALL: [pt('2026-12-15'), pt('2026-12-10'), pt('2026-02-30'), pt('2026-12-30'), pt('2026-12-12', { min: 0.6 }),
      pt('2026-12-13', { min: 0.1 }), pt('2026-12-14', { med: 0.9 }), pt('2026-12-11', { min: 0.0 })],
    AC: 'nėra', DC: [], HPC: [pt('2026-12-15', { min: 2.9, max: 2.9, avg: 2.9 })],
  } });
  assert.equal(r.ok, true);
  const dates = r.stats.classes.ALL.map((x) => x.date);
  eq(dates, ['2026-12-10', '2026-12-13', '2026-12-15']);
  eq(r.stats.classes.AC, []);
  eq(r.stats.classes.HPC, []);
});
test('evNearby: power AC/DC/HPC filtrai ir kaina iš atitinkančios grupės', () => {
  const db = evDb([evSt({ k: 'A:1' }), evSt({ k: 'A:2', pc: 'AC', cn: [{ t: 'TYPE2', pc: 'AC', kw: 22, p: 0.25, a: 1, n: 1 }] }),
    evSt({ k: 'A:3', pc: 'HPC', kw: 300, cn: [{ t: 'CCS2', pc: 'HPC', kw: 300, p: 0.5, a: 1, n: 1 }] })]);
  const base = { lat: 54.6872, lon: 25.2797, radius_km: 5 };
  const ac = E.evNearby(db, Object.assign({}, base, { power: 'AC' }), EVN);
  eq(ac.stations.map((s) => s.id).sort(), ['A:1', 'A:2']);
  const a1 = ac.stations.find((s) => s.id === 'A:1');
  assert.equal(a1.min_price, 0.35, 'AC filtre kaina – tik AC grupės');
  assert.equal(a1.max_kw, 22, 'AC filtre max kW – iš AC grupės');
  const dc = E.evNearby(db, Object.assign({}, base, { power: 'DC' }), EVN);
  eq(dc.stations.map((s) => s.id).sort(), ['A:1', 'A:3']);
  const hpc = E.evNearby(db, Object.assign({}, base, { power: 'HPC' }), EVN);
  eq(hpc.stations.map((s) => s.id), ['A:3']);
  const all = E.evNearby(db, base, EVN);
  assert.equal(all.stations.find((s) => s.id === 'A:1').max_kw, 50, 'be filtro – stotelės kW');
});
test('evNearby: connector filtras ir available_only', () => {
  const db = evDb([evSt({ k: 'B:1' }), evSt({ k: 'B:2', a: 0, t: 2, d: 0, u: 0, cn: [{ t: 'CHADEMO', pc: 'DC', kw: 50, p: 0.4, a: 0, n: 1 }] })]);
  const base = { lat: 54.6872, lon: 25.2797, radius_km: 5 };
  eq(E.evNearby(db, Object.assign({}, base, { connector: 'CHADEMO' }), EVN).stations.map((s) => s.id), ['B:2']);
  eq(E.evNearby(db, Object.assign({}, base, { connector: 'TYPE2' }), EVN).stations.map((s) => s.id), ['B:1']);
  eq(E.evNearby(db, Object.assign({}, base, { available_only: true }), EVN).stations.map((s) => s.id), ['B:1']);
});
test('evNearby: rūšiavimas price (null gale), distance, power; radius ribos', () => {
  const db = evDb([
    evSt({ k: 'S:1', p: 0.5, la: 54.6872, lo: 25.3, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.5, a: 1, n: 1 }] }),
    evSt({ k: 'S:2', p: null, la: 54.6872, lo: 25.2797, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: null, a: 1, n: 1 }] }),
    evSt({ k: 'S:3', p: 0.2, kw: 150, la: 54.70, lo: 25.2797, cn: [{ t: 'CCS2', pc: 'DC', kw: 150, p: 0.2, a: 1, n: 1 }] }),
    evSt({ k: 'S:4', p: 0.0, kw: 300, la: 54.69, lo: 25.2797, cn: [{ t: 'CCS2', pc: 'DC', kw: 300, p: 0.0, a: 1, n: 1 }] }),
  ]);
  const base = { lat: 54.6872, lon: 25.2797, radius_km: 50 };
  const byPrice = E.evNearby(db, base, EVN).stations.map((s) => s.id);
  eq(byPrice, ['S:4', 'S:3', 'S:1', 'S:2'], 'nemokama 0 pirma, null – gale');
  const byDist = E.evNearby(db, Object.assign({}, base, { sort: 'distance', radius_km: 0.1 }), EVN);
  assert.equal(byDist.radius_km, 0.5, 'radius clamp į 0.5');
  const dist = E.evNearby(db, Object.assign({}, base, { sort: 'distance' }), EVN).stations.map((s) => s.distance_km);
  eq(dist, [...dist].sort((a, b) => a - b));
  const pw = E.evNearby(db, Object.assign({}, base, { sort: 'power' }), EVN).stations.map((s) => s.id);
  assert.equal(pw[0], 'S:4', 'didžiausia galia pirma');
  const lim = E.evNearby(db, Object.assign({}, base, { limit: 2 }), EVN);
  assert.equal(lim.count, 2); assert.equal(lim.total, 4); assert.equal(lim.stations.length, 2);
});
test('evCheapest: 0.05–2.5 ribos, nemokamos ir be kainos neįtraukiamos, t>0&&d==t išmetamas', () => {
  const db = evDb([
    evSt({ k: 'C:1', p: 0.3, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.3, a: 1, n: 1 }] }),
    evSt({ k: 'C:2', p: 0.0, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.0, a: 1, n: 1 }] }),
    evSt({ k: 'C:3', p: null, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: null, a: 1, n: 1 }] }),
    evSt({ k: 'C:4', p: 2.5, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 2.5, a: 1, n: 1 }] }),
    evSt({ k: 'C:5', p: 0.1, a: 0, d: 2, u: 0, t: 2, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.1, a: 0, n: 2 }] }),
    evSt({ k: 'C:6', p: 0.2, a: 0, d: 0, u: 2, t: 2, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.2, a: 0, n: 2 }] }),
  ]);
  const r = E.evCheapest(db, {}, EVN);
  eq(r.stations.map((s) => s.id), ['C:6', 'C:1', 'C:4'], 'kaina 2.50 įeina (riba įtraukianti)');
  assert.equal(r.stations.length, r.count);
});
test('evCheapest: miesto filtras fold-u, limit clamp, galios filtras', () => {
  const db = evDb([evSt({ k: 'M:1', c: 'Vilnius' }), evSt({ k: 'M:2', c: 'Kaunas', p: 0.2, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.2, a: 1, n: 1 }] })]);
  const v = E.evCheapest(db, { city: 'vilnius' }, EVN);
  eq(v.stations.map((s) => s.id), ['M:1']);
  assert.equal(v.city, 'vilnius');
  assert.equal(E.evCheapest(db, { limit: 0 }, EVN).stations.length, 1, 'limit clamp į 1');
  assert.equal(E.evCheapest(db, { power: 'AC' }, EVN).stations.length, 1, 'AC: tik AC grupės kaina');
});
test('evStation / evBatch: regex, max 50, dublikatai, missing', () => {
  const db = evDb([evSt({ k: 'IBG:1' }), evSt({ k: 'ELD:2' })]);
  assert.equal(E.evStation(db, 'bad', EVN), null);
  assert.equal(E.evStation(db, 'IBG:1', EVN).id, 'IBG:1');
  const b = E.evBatch(db, ['IBG:1', 'IBG:1', 'NO:9', 'ELD:2'], EVN);
  assert.equal(b.count, 2); eq(b.missing, ['NO:9']);
  const many = Array.from({ length: 60 }, (_, i) => 'X:' + (i + 1));
  const m = E.evBatch(db, many, EVN);
  assert.equal(m.missing.length, 50, 'apdorojama tik 50');
});
test('evDailyStats: power/days, gyvas šiandienos taškas', () => {
  const db = evDb([evSt({ k: 'D:1', p: 0.3, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.3, a: 1, n: 1 }] }),
    evSt({ k: 'D:2', p: 0.6, cn: [{ t: 'CCS2', pc: 'DC', kw: 50, p: 0.6, a: 1, n: 1 }] })]);
  const stats = { classes: { ALL: [{ date: '2026-12-10', min: 0.2, max: 0.9, avg: 0.5, median: 0.5, count: 5 }], AC: [], DC: [], HPC: [] } };
  const r = E.evDailyStats(db, stats, 'all', 0, EVN);
  assert.equal(r.power, 'ALL');
  const last = r.points[r.points.length - 1];
  assert.equal(last.date, '2026-12-16');
  assert.equal(last.min, 0.3); assert.equal(last.max, 0.6); assert.equal(last.count, 2);
  assert.equal(E.evDailyStats(db, stats, 'XX', 30, EVN).power, 'ALL');
  assert.equal(E.evDailyStats(null, stats, 'ALL', 1, EVN).points.length, 0, 'days=1 – tik šiandiena (be gyvo taško)');
  const dc = E.evDailyStats(db, stats, 'DC', 0, EVN);
  assert.equal(dc.points.length, 1, 'DC: tik gyvas taškas');
});
test('evCleanStation: a+d+u <= t (sugadinti skaičiai atmetami)', () => {
  const r = E.validateEv(evDoc([evSt({ k: 'Q:1', a: 1, d: 1, u: 1, t: 2 })]));
  assert.equal(r.db ? r.db.stations.length : 0, 0);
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
if (xfails.length) {
  console.log(`  xfail (žinomos klaidos, įskaičiuotos į „praėjo“): ${xfails.length}`);
  xfails.forEach((x) => console.log('  XFAIL ' + x));
}
if (failures.length) {
  failures.forEach((f) => console.log('  FAIL ' + f));
  process.exit(1);
}
