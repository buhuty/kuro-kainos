/* Kuro Sargas – statinio HTTPS režimo variklis.
 * Iš latest.json / history.json naršyklėje atkartoja FastAPI atsakymus (tokius pačius objektus):
 * nearby, cheapest-lt, cities, station, stations/batch, history. Šviežumas skaičiuojamas pagal
 * Date.now() kaskart (slenksčiai ir tekstai – kaip backend/freshness.py).
 * SAUGUMAS: duomenys griežtai validuojami; į DOM jie patenka tik per textContent (ui.js). */
(function () {
  'use strict';
  const KS = (window.KS = window.KS || {});

  const FUELS = ['95', '98', 'D', 'LPG'];
  const FRESH_MAX_S = 24 * 3600; // < 24 val. -> fresh
  const AGING_MAX_S = 72 * 3600; // <= 72 val. -> aging, > 72 val. -> stale
  const EARTH_RADIUS_KM = 6371.0088;
  const PRICE_MIN = 0.3;
  const PRICE_MAX = 5;
  const BOUNDS = { minLat: 53.5, maxLat: 56.8, minLon: 20.5, maxLon: 27.0 };
  const ISO_RX = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;
  const MAX_STR = 160;
  const MAX_LATEST_BYTES = 8 * 1024 * 1024;
  const MAX_HISTORY_BYTES = 15 * 1024 * 1024;
  const MAX_STATS_BYTES = 5 * 1024 * 1024;
  const MAX_PHOTON_BYTES = 1024 * 1024;
  const MAX_STATIONS = 20000;
  const MAX_SERIES_POINTS = 2000;
  const MAX_STATS_DAYS = 4000;
  const DATE_RX = /^\d{4}-\d{2}-\d{2}$/;

  /* ------------------------------------------------------- Pagalbinės */
  function isNum(v) {
    return typeof v === 'number' && Number.isFinite(v);
  }

  function parseIso(v) {
    if (typeof v !== 'string' || !ISO_RX.test(v)) return null;
    const t = Date.parse(v);
    return Number.isFinite(t) ? t : null;
  }

  function toIso(ms) {
    return new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
  }

  function round(v, d) {
    const k = Math.pow(10, d);
    return Math.round(v * k) / k;
  }

  /** „Šiauliai“ -> „siauliai“ (kaip backend fold()). */
  function fold(text) {
    if (text === null || text === undefined) return null;
    return String(text).normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase()
      .split(/\s+/).filter(Boolean).join(' ');
  }

  function haversineKm(lat1, lon1, lat2, lon2) {
    const rad = Math.PI / 180;
    const p1 = lat1 * rad;
    const p2 = lat2 * rad;
    const dphi = p2 - p1;
    const dl = (lon2 - lon1) * rad;
    const a = Math.sin(dphi / 2) ** 2 + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) ** 2;
    return 2 * EARTH_RADIUS_KM * Math.asin(Math.min(1, Math.sqrt(a)));
  }

  function inLt(lat, lon) {
    return isNum(lat) && isNum(lon) && lat >= BOUNDS.minLat && lat <= BOUNDS.maxLat &&
      lon >= BOUNDS.minLon && lon <= BOUNDS.maxLon;
  }

  function str(v, max) {
    if (typeof v !== 'string') return null;
    const s = v.replace(/[\u0000-\u001f\u007f]/g, ' ')
      .replace(/[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]/g, '') // bidi valdymo simboliai
      .trim();
    return s ? s.slice(0, max || MAX_STR) : null;
  }

  function validPrice(v) {
    return isNum(v) && v >= PRICE_MIN && v <= PRICE_MAX ? v : null;
  }

  /* -------------------------------------------------------- Šviežumas */
  function freshnessStatus(ageSec) {
    if (ageSec === null) return 'stale';
    if (ageSec < FRESH_MAX_S) return 'fresh';
    if (ageSec <= AGING_MAX_S) return 'aging';
    return 'stale';
  }

  function freshnessText(ageMin) {
    if (ageMin === null) return 'atnaujinimo laikas nežinomas';
    if (ageMin < 1) return 'atnaujinta ką tik';
    if (ageMin < 60) return 'atnaujinta prieš ' + ageMin + ' min.';
    const hours = Math.floor(ageMin / 60);
    if (hours < 24) return 'atnaujinta prieš ' + hours + ' val.';
    return 'atnaujinta prieš ' + Math.floor(hours / 24) + ' d.';
  }

  /** {age_minutes, freshness, freshness_text} – kaip backend freshness.describe(). */
  function describe(updatedIso, nowMs) {
    const t = parseIso(updatedIso);
    const sec = t === null ? null : Math.max(0, (nowMs - t) / 1000);
    const mins = sec === null ? null : Math.floor(sec / 60);
    return { age_minutes: mins, freshness: freshnessStatus(sec), freshness_text: freshnessText(mins) };
  }

  /** Validuotas kompaktiškas kainos įrašas -> API kainos objektas. */
  function priceObject(p, fuel, nowMs) {
    if (!p) return null;
    const obj = {
      fuel,
      price: p.price,
      prev_price: p.prev_price,
      price_diff: p.price_diff,
      updated_at: p.updated_at,
      checked_at: null,
      source: 'ena',
    };
    return Object.assign(obj, describe(p.updated_at, nowMs));
  }

  /* -------------------------------------------------------- Validacija */
  /** latest.json -> {ok, db, dropped, error}. Blogi įrašai praleidžiami. */
  function validateLatest(raw) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return { ok: false, error: 'Netinkamas duomenų failas.' };
    if (raw.schema_version !== 1) return { ok: false, error: 'Nepalaikoma duomenų versija (schema_version).' };
    if (!Array.isArray(raw.stations)) return { ok: false, error: 'Duomenų faile nėra degalinių sąrašo.' };
    if (raw.stations.length > MAX_STATIONS) return { ok: false, error: 'Duomenų faile per daug degalinių.' };
    const stations = [];
    const byId = new Map();
    const byKey = new Map();
    let dropped = 0;
    raw.stations.forEach((s) => {
      if (!s || typeof s !== 'object') { dropped++; return; }
      const id = s.id;
      if (!Number.isSafeInteger(id) || id < 1 || byId.has(id) || !inLt(s.lat, s.lon)) { dropped++; return; }
      const prices = {};
      const src = s.prices && typeof s.prices === 'object' ? s.prices : {};
      FUELS.forEach((f) => {
        const p = src[f];
        const price = p && typeof p === 'object' ? validPrice(p.price) : null;
        if (price === null) { prices[f] = null; return; }
        const prev = validPrice(p.prev_price);
        let diff = null;
        if (prev !== null) diff = isNum(p.price_diff) && Math.abs(p.price_diff) <= PRICE_MAX ? round(p.price_diff, 3) : round(price - prev, 3);
        prices[f] = {
          price: round(price, 3),
          prev_price: prev === null ? null : round(prev, 3),
          price_diff: diff,
          updated_at: parseIso(p.updated_at) === null ? null : p.updated_at,
        };
      });
      const key = str(s.key, 80);
      const st = {
        id,
        key,
        name: str(s.name),
        brand: str(s.brand, 80),
        address: str(s.address),
        city: str(s.city, 80),
        lat: s.lat,
        lon: s.lon,
        prices,
      };
      stations.push(st);
      byId.set(id, st);
      if (key && !byKey.has(key)) byKey.set(key, st);
    });
    if (!stations.length) return { ok: false, error: 'Duomenų faile nėra tinkamų degalinių.' };
    const cities = (Array.isArray(raw.cities) ? raw.cities : []).map((c) => {
      if (!c || typeof c !== 'object') return null;
      const name = str(c.name, 60);
      if (!name || !inLt(c.lat, c.lon)) return null;
      return { name, lat: c.lat, lon: c.lon, station_count: Number.isSafeInteger(c.station_count) && c.station_count >= 0 ? c.station_count : 0 };
    }).filter(Boolean);
    const db = {
      generated_at: parseIso(raw.generated_at) === null ? null : raw.generated_at,
      last_successful_sync: parseIso(raw.last_successful_sync) === null ? null : raw.last_successful_sync,
      last_osm_sync: parseIso(raw.last_osm_sync) === null ? null : raw.last_osm_sync,
      sync_ok: raw.sync_ok !== false,
      cities,
      stations,
      byId,
      byKey,
    };
    return { ok: true, db, dropped };
  }

  /** Kompaktiška forma localStorage talpyklai (be Map). */
  function serializeDb(db) {
    return {
      schema_version: 1,
      generated_at: db.generated_at,
      last_successful_sync: db.last_successful_sync,
      last_osm_sync: db.last_osm_sync,
      sync_ok: db.sync_ok,
      cities: db.cities,
      stations: db.stations,
    };
  }

  /** history.json -> {stations: {id: {fuel: [[ms, price], ...]}}}, blogi taškai praleidžiami. */
  function validateHistory(raw) {
    if (!raw || typeof raw !== 'object' || raw.schema_version !== 1 || !raw.stations || typeof raw.stations !== 'object') {
      return { ok: false, error: 'Netinkamas istorijos failas.' };
    }
    const keys = Object.keys(raw.stations);
    if (keys.length > MAX_STATIONS) return { ok: false, error: 'Istorijos faile per daug degalinių.' };
    const out = {};
    keys.forEach((sid) => {
      if (!/^\d{1,15}$/.test(sid)) return;
      const per = raw.stations[sid];
      if (!per || typeof per !== 'object') return;
      const fuels = {};
      FUELS.forEach((f) => {
        if (!Array.isArray(per[f])) return;
        const pts = per[f].slice(-MAX_SERIES_POINTS).map((x) => (Array.isArray(x) ? [parseIso(x[0]), validPrice(x[1])] : [null, null]))
          .filter((x) => x[0] !== null && x[1] !== null)
          .sort((a, b) => a[0] - b[0]);
        if (pts.length) fuels[f] = pts;
      });
      out[sid] = fuels;
    });
    return { ok: true, hist: { stations: out } };
  }

  /** Tikra kalendorinė data (atmeta 2026-02-30, 2026-13-45). */
  function isRealDate(d) {
    const y = Number(d.slice(0, 4));
    const m = Number(d.slice(5, 7));
    const dd = Number(d.slice(8, 10));
    const t = new Date(Date.UTC(y, m - 1, dd));
    return t.getUTCFullYear() === y && t.getUTCMonth() === m - 1 && t.getUTCDate() === dd;
  }

  /** stats.json -> {ok, stats: {fuels: {fuel: [...]}}}. Blogi įrašai praleidžiami. */
  function validateStats(raw) {
    if (!raw || typeof raw !== 'object' || raw.schema_version !== 1 || !raw.fuels || typeof raw.fuels !== 'object') {
      return { ok: false, error: 'Netinkamas statistikos failas.' };
    }
    const fuels = {};
    const today = localDateStr(Date.now());
    FUELS.forEach((f) => {
      const src = Array.isArray(raw.fuels[f]) ? raw.fuels[f].slice(-MAX_STATS_DAYS) : [];
      const byDate = new Map();
      src.forEach((it) => {
        if (!it || typeof it !== 'object' || typeof it.d !== 'string' || !DATE_RX.test(it.d)) return;
        if (!isRealDate(it.d) || it.d > today) return;
        const minP = validPrice(it.min);
        const maxP = validPrice(it.max);
        const avgP = validPrice(it.avg);
        if (minP === null || maxP === null || avgP === null || minP > maxP) return;
        if (avgP < minP || avgP > maxP) return;
        const medP = validPrice(it.med);
        if (medP !== null && (medP < minP || medP > maxP)) return;
        const n = Number.isSafeInteger(it.n) && it.n >= 0 && it.n <= MAX_STATIONS ? it.n : 0;
        byDate.set(it.d, {
          date: it.d,
          min_price: round(minP, 3),
          max_price: round(maxP, 3),
          avg_price: round(avgP, 3),
          median_price: medP === null ? null : round(medP, 3),
          spread: round(Math.max(0, maxP - minP), 3),
          min_station: str(it.min_s, 120),
          min_city: str(it.min_c, 80),
          max_station: str(it.max_s, 120),
          max_city: str(it.max_c, 80),
          station_count: n,
          updated_at: parseIso(it.u) === null ? null : it.u,
        });
      });
      const list = Array.from(byDate.values());
      list.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
      fuels[f] = list;
    });
    return { ok: true, stats: { fuels } };
  }

  function localDateStr(ms) {
    try {
      const fmt = new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Vilnius', year: 'numeric', month: '2-digit', day: '2-digit' });
      const v = fmt.format(new Date(ms));
      if (DATE_RX.test(v)) return v;
    } catch (e) { /* fallback UTC */ }
    return new Date(ms).toISOString().slice(0, 10);
  }

  function liveSnapshotForDay(db, fuel, nowMs) {
    if (!db || !Array.isArray(db.stations)) return null;
    const since = nowMs - 3 * 86400 * 1000;
    const rows = [];
    db.stations.forEach((s) => {
      const pr = s.prices && s.prices[fuel];
      if (!pr) return;
      const t = parseIso(pr.updated_at);
      if (t === null || t < since) return;
      rows.push({ s, price: pr.price, t });
    });
    if (!rows.length) return null;
    rows.sort((a, b) => (a.price - b.price) || (b.t - a.t) || (a.s.id - b.s.id));
    const n = rows.length;
    const mid = Math.floor(n / 2);
    const med = n % 2 === 1 ? rows[mid].price : (rows[mid - 1].price + rows[mid].price) / 2;
    const avg = rows.reduce((acc, r) => acc + r.price, 0) / n;
    const lo = rows[0];
    const hi = rows[n - 1];
    const label = (st) => st.brand || st.name || 'Degalinė';
    return {
      date: localDateStr(nowMs),
      min_price: round(lo.price, 3),
      max_price: round(hi.price, 3),
      avg_price: round(avg, 3),
      median_price: round(med, 3),
      spread: round(Math.max(0, hi.price - lo.price), 3),
      min_station: label(lo.s),
      min_city: lo.s.city || null,
      max_station: label(hi.s),
      max_city: hi.s.city || null,
      station_count: n,
      updated_at: db.last_successful_sync || db.generated_at || toIso(nowMs),
    };
  }

  /** /api/stats/daily atitikmuo statiniame režime. */
  function dailyStats(db, statsDoc, fuelRaw, daysRaw, nowMs) {
    const fuel = fuelOf(fuelRaw);
    const days = Math.round(clamp(daysRaw, 0, 3650, 30));
    const all = statsDoc && statsDoc.fuels && Array.isArray(statsDoc.fuels[fuel]) ? statsDoc.fuels[fuel].slice() : [];
    const today = localDateStr(nowMs);
    if (!all.length || all[all.length - 1].date < today) {
      const live = liveSnapshotForDay(db, fuel, nowMs);
      if (live) all.push(live);
    }
    let points = all;
    if (days > 0) {
      const cutoff = localDateStr(nowMs - (days - 1) * 86400 * 1000);
      points = all.filter((p) => p.date >= cutoff);
    }
    const latest = points.length ? points[points.length - 1] : null;
    let period = null;
    if (points.length) {
      const mins = points.map((p) => p.min_price);
      const maxs = points.map((p) => p.max_price);
      const avg = points.reduce((acc, p) => acc + p.avg_price, 0) / points.length;
      period = {
        from: points[0].date,
        to: points[points.length - 1].date,
        min_price: Math.min(...mins),
        max_price: Math.max(...maxs),
        avg_price: round(avg, 3),
      };
    }
    return {
      fuel,
      days,
      count: points.length,
      enough_data: points.length >= 2,
      latest,
      period,
      points,
      generated_at: toIso(nowMs),
    };
  }

  /* ----------------------------------------------------------- Užklausos */
  function stationBase(s) {
    return { id: s.id, key: s.key, name: s.name, brand: s.brand, address: s.address, city: s.city, lat: s.lat, lon: s.lon, source: 'osm' };
  }

  function payload(s, nowMs, fuel, dist) {
    const st = stationBase(s);
    if (dist !== undefined) st.distance_km = round(dist, 2);
    const prices = {};
    FUELS.forEach((f) => { prices[f] = priceObject(s.prices[f], f, nowMs); });
    st.prices = prices;
    if (fuel) st.selected_price = prices[fuel];
    return st;
  }

  function clamp(v, lo, hi, def) {
    const n = Number(v);
    if (!Number.isFinite(n)) return def;
    return Math.min(hi, Math.max(lo, n));
  }

  function fuelOf(f) {
    return FUELS.indexOf(f) !== -1 ? f : 'D';
  }

  /** /api/nearby atitikmuo. */
  function nearby(db, p, nowMs) {
    const lat = Number(p.lat);
    const lon = Number(p.lon);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) throw new Error('Netinkamos koordinatės.');
    const radius = clamp(p.radius_km, 0.5, 50, 5);
    const fuel = fuelOf(p.fuel);
    const sort = ['price', 'distance', 'updated'].indexOf(p.sort) !== -1 ? p.sort : 'price';
    const limit = Math.round(clamp(p.limit, 1, 200, 100));
    const found = [];
    db.stations.forEach((s) => {
      const d = haversineKm(lat, lon, s.lat, s.lon);
      if (d <= radius) found.push([s, d]);
    });
    found.sort((a, b) => a[1] - b[1]);
    let stations = found.map(([s, d]) => payload(s, nowMs, fuel, d));
    if (p.only_priced === true || p.only_priced === 'true') stations = stations.filter((s) => s.selected_price !== null);
    const priced = stations.filter((s) => s.selected_price !== null);
    const unpriced = stations.filter((s) => s.selected_price === null);
    if (sort === 'price') {
      priced.sort((a, b) => (a.selected_price.price - b.selected_price.price) || (a.distance_km - b.distance_km));
      stations = priced.concat(unpriced);
    } else if (sort === 'updated') {
      const age = (s) => (s.selected_price.age_minutes !== null ? s.selected_price.age_minutes : 1e9);
      priced.sort((a, b) => (age(a) - age(b)) || (a.distance_km - b.distance_km));
      stations = priced.concat(unpriced);
    }
    const total = stations.length;
    return {
      lat, lon, radius_km: radius, fuel, sort,
      count: Math.min(total, limit), total, priced: priced.length,
      generated_at: toIso(nowMs),
      stations: stations.slice(0, limit),
    };
  }

  /** /api/cheapest-lt atitikmuo. */
  function cheapest(db, p, nowMs) {
    const fuel = fuelOf(p.fuel);
    const limit = Math.round(clamp(p.limit, 1, 50, 10));
    const maxAge = Math.round(clamp(p.max_age_days, 0, 365, 3));
    const cityRaw = typeof p.city === 'string' ? p.city.slice(0, 60) : '';
    const cityF = cityRaw ? fold(cityRaw) : '';
    const since = nowMs - maxAge * 86400 * 1000;
    const rows = [];
    db.stations.forEach((s) => {
      const pr = s.prices[fuel];
      if (!pr) return;
      const t = parseIso(pr.updated_at);
      if (maxAge > 0 && (t === null || t < since)) return;
      if (cityF && fold(s.city) !== cityF) return;
      rows.push([s, pr.price, t]);
    });
    // Kaip SQL: kaina ASC, laikas DESC (NULL – gale), id ASC.
    rows.sort((a, b) => (a[1] - b[1]) || ((b[2] === null ? -Infinity : b[2]) - (a[2] === null ? -Infinity : a[2])) || (a[0].id - b[0].id));
    const stations = rows.slice(0, limit).map(([s], i) => Object.assign(payload(s, nowMs, fuel), { rank: i + 1 }));
    return {
      fuel, limit, max_age_days: maxAge, city: cityF ? cityRaw : null,
      count: stations.length, generated_at: toIso(nowMs), stations,
    };
  }

  /** /api/cities atitikmuo (grupavimas kaip backend). */
  function cities(db) {
    const groups = new Map();
    const raw = new Map();
    db.stations.forEach((s) => {
      if (!s.city) return;
      raw.set(s.city, (raw.get(s.city) || 0) + 1);
    });
    raw.forEach((n, city) => {
      const key = fold(city);
      const g = groups.get(key) || { city, count: 0, best: 0 };
      g.count += n;
      if (n > g.best) { g.city = city; g.best = n; }
      groups.set(key, g);
    });
    const items = Array.from(groups.values()).sort((a, b) => (b.count - a.count) || (a.city < b.city ? -1 : a.city > b.city ? 1 : 0));
    return { count: items.length, cities: items.map((g) => ({ city: g.city, count: g.count })) };
  }

  function station(db, id, nowMs) {
    const s = db.byId.get(Number(id));
    return s ? payload(s, nowMs) : null;
  }

  /**
   * /api/stations/batch atitikmuo. items: [{id, key}] arba [id]. Jei yra key – pirmiausia
   * ieškoma pagal key (DB id gali pasikeisti po naujo eksporto), kitaip pagal id.
   * Papildomai grąžina remapped: [{from, to, key}].
   */
  function batch(db, items, nowMs) {
    const out = [];
    const missing = [];
    const remapped = [];
    const seen = new Set();
    (Array.isArray(items) ? items : []).forEach((it) => {
      const id = typeof it === 'object' && it ? it.id : it;
      const key = typeof it === 'object' && it && typeof it.key === 'string' ? it.key : null;
      let s = key ? db.byKey.get(key) : null;
      if (!s) {
        const byId = db.byId.get(id);
        if (byId && (!key || !byId.key || byId.key === key)) s = byId;
      }
      if (!s) { missing.push(id); return; }
      if (s.id !== id) remapped.push({ from: id, to: s.id, key: s.key });
      if (seen.has(s.id)) return;
      seen.add(s.id);
      out.push(payload(s, nowMs));
    });
    return { count: out.length, missing, remapped, stations: out };
  }

  /** /api/station/{id}/history atitikmuo. */
  function history(db, hist, id, fuelIn, daysIn, nowMs) {
    const s = db.byId.get(Number(id));
    if (!s) return null;
    const fuel = fuelOf(fuelIn);
    const days = Math.round(clamp(daysIn, 1, 90, 30));
    const sinceMs = nowMs - days * 86400 * 1000;
    const since = toIso(sinceMs);
    const nowIso = toIso(nowMs);
    let series = hist && hist.stations && hist.stations[String(s.id)] ? hist.stations[String(s.id)][fuel] : null;
    if (!series || !series.length) {
      // Nėra istorijos – bent dabartinė kaina (kaip backend: kiekviena kaina turi istorijos įrašą).
      const cur = s.prices[fuel];
      const t = cur ? parseIso(cur.updated_at) : null;
      series = cur && t !== null ? [[t, cur.price]] : [];
    }
    const points = [];
    let prior = null;
    series.forEach(([t, price]) => {
      if (t >= sinceMs) points.push({ t: toIso(t), price: round(price, 3) });
      else prior = price;
    });
    const changes = points.length;
    if (prior !== null) points.unshift({ t: since, price: round(prior, 3), carried: true });
    if (points.length && points[points.length - 1].t < nowIso) {
      points.push({ t: nowIso, price: points[points.length - 1].price, carried: true });
    }
    const prices = points.map((x) => x.price);
    const firstT = points.length ? parseIso(points[0].t) : null;
    const enough = changes >= 2 || (firstT !== null && nowMs - firstT >= 86400 * 1000);
    return {
      station_id: s.id, name: s.name, brand: s.brand,
      fuel, days, from: since, to: nowIso,
      count: points.length, changes,
      min: prices.length ? Math.min(...prices) : null,
      max: prices.length ? Math.max(...prices) : null,
      enough_data: enough,
      message: enough ? null : 'Kaupiama istorija',
      current: priceObject(s.prices[fuel], fuel, nowMs),
      points,
    };
  }

  /** 1 lygio paieška: miestai iš latest.json (diakritikai nejautri, prefiksas pirmiau). */
  function searchCities(db, q, max) {
    const f = fold(q);
    if (!f || f.length < 2) return [];
    const starts = [];
    const contains = [];
    db.cities.forEach((c) => {
      const cf = fold(c.name);
      if (cf.startsWith(f)) starts.push(c);
      else if (cf.indexOf(f) !== -1) contains.push(c);
    });
    const by = (a, b) => b.station_count - a.station_count;
    return starts.sort(by).concat(contains.sort(by)).slice(0, max || 5);
  }

  function exactCity(db, q) {
    const f = fold(q);
    return db.cities.find((c) => fold(c.name) === f) || null;
  }

  /** Photon GeoJSON -> [{label, lat, lon}] (tik LT, koordinatės LT bbox, riboti tekstai). */
  function parsePhoton(json) {
    const feats = json && Array.isArray(json.features) ? json.features : [];
    const out = [];
    const seen = new Set();
    feats.slice(0, 10).forEach((f) => {
      if (!f || typeof f !== 'object') return;
      const g = f.geometry;
      const pr = f.properties && typeof f.properties === 'object' ? f.properties : {};
      if (!g || g.type !== 'Point' || !Array.isArray(g.coordinates)) return;
      const lon = g.coordinates[0];
      const lat = g.coordinates[1];
      if (!isNum(lat) || !isNum(lon) || lat < 53.8 || lat > 56.5 || lon < 20.9 || lon > 26.9) return;
      if (pr.countrycode !== 'LT') return;
      const name = str(pr.name, 60);
      const street = str(pr.street, 60);
      const hn = str(pr.housenumber, 12);
      const city = str(pr.city, 40) || str(pr.county, 40);
      const streetPart = street ? street + (hn ? ' ' + hn : '') : null;
      const parts = [];
      if (name && name !== streetPart) parts.push(name);
      if (streetPart) parts.push(streetPart);
      if (city && parts.indexOf(city) === -1) parts.push(city);
      const label = parts.join(', ').slice(0, 120);
      if (!label || seen.has(label)) return;
      seen.add(label);
      out.push({ label, lat, lon });
    });
    return out.slice(0, 5);
  }

  /* ============================================================ EV (7 etapas) */
  /* Šaltinis: AB „Via Lietuva“ OCPI (CC BY 4.0). ev.json – kompaktiškas formatas (kontraktas §9);
   * evNearby / evCheapest / evDailyStats grąžina tą pačią formą kaip FastAPI /api/ev/* (§8). */
  const EV_BOUNDS = { minLat: 53.8, maxLat: 56.5, minLon: 20.9, maxLon: 26.9 };
  const MAX_EV_BYTES = 3 * 1024 * 1024;
  const MAX_EV_STATS_BYTES = 1024 * 1024;
  const MAX_EV_STATIONS = 8000;
  const EV_KEY_RX = /^[A-Za-z0-9]{1,8}:\d{1,9}$/;
  const EV_ISO_RX = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$/;
  const EV_PC = ['AC', 'DC', 'HPC'];
  const EV_CONN = ['CCS2', 'TYPE2', 'CHADEMO', 'OTHER'];
  const EV_POWERS = ['all', 'AC', 'DC', 'HPC'];
  const EV_CONNS = ['all', 'CCS2', 'TYPE2', 'CHADEMO'];
  const EV_STAT_CLASSES = ['ALL', 'AC', 'DC', 'HPC'];
  const EV_PRICE_MIN = 0.05; // komercinė kaina (statistikai / TOP)
  const EV_PRICE_MAX = 2.5;
  const EV_BAD_RATIO = 0.2;

  /** ISO (su arba be Z / poslinkio) -> ms arba null. Be zonos laikoma UTC. */
  function evParseIso(v) {
    if (typeof v !== 'string' || v.length > 40 || !EV_ISO_RX.test(v)) return null;
    const t = Date.parse(/(Z|[+-]\d{2}:?\d{2})$/.test(v) ? v : v + 'Z');
    return Number.isFinite(t) ? t : null;
  }

  function isInt(v, lo, hi) {
    return typeof v === 'number' && Number.isInteger(v) && v >= lo && v <= hi;
  }

  function evPriceOrNull(v) {
    if (v === null || v === undefined) return null;
    return isNum(v) && v >= 0 && v <= EV_PRICE_MAX ? v : undefined; // undefined = netinkama
  }

  function evKwOrNull(v) {
    if (v === null || v === undefined) return null;
    return isNum(v) && v >= 0 && v <= 1000 ? v : undefined;
  }

  /** Vienas jungčių grupės įrašas `cn[]` -> normalizuotas arba null (netinkamas). */
  function evCleanGroup(g) {
    if (!g || typeof g !== 'object' || Array.isArray(g)) return null;
    if (EV_CONN.indexOf(g.t) === -1 || EV_PC.indexOf(g.pc) === -1) return null;
    const kw = evKwOrNull(g.kw);
    const p = evPriceOrNull(g.p);
    if (kw === undefined || p === undefined) return null;
    if (!isInt(g.a, 0, 200) || !isInt(g.n, 0, 200) || g.a > g.n) return null;
    let fn = null;
    if (g.fn !== undefined && g.fn !== null) {
      if (typeof g.fn !== 'string' || g.fn.length > 120) return null;
      fn = str(g.fn, 120);
    }
    const out = { t: g.t, pc: g.pc, kw: kw === null ? null : Math.round(kw), p, a: g.a, n: g.n };
    if (g.fee || fn) { out.fee = 1; out.fn = fn; }
    if (g.tod) out.tod = 1;
    return out;
  }

  /** Vienas ev.json stotelės įrašas `T` -> normalizuotas arba null (atmesta). */
  function evCleanStation(s) {
    if (!s || typeof s !== 'object' || Array.isArray(s)) return null;
    if (typeof s.k !== 'string' || !EV_KEY_RX.test(s.k)) return null;
    if (!isNum(s.la) || !isNum(s.lo) || s.la < EV_BOUNDS.minLat || s.la > EV_BOUNDS.maxLat ||
      s.lo < EV_BOUNDS.minLon || s.lo > EV_BOUNDS.maxLon) return null;
    const p = evPriceOrNull(s.p);
    const kw = evKwOrNull(s.kw);
    if (p === undefined || kw === undefined) return null;
    if (EV_PC.indexOf(s.pc) === -1) return null;
    if (!isInt(s.a, 0, 200) || !isInt(s.t, 0, 200) || !isInt(s.d, 0, 200) || !isInt(s.u, 0, 200) || s.a > s.t || s.a + s.d + s.u > s.t) return null;
    if (!Array.isArray(s.cn) || s.cn.length < 1 || s.cn.length > 8) return null;
    const cn = [];
    for (let i = 0; i < s.cn.length; i++) {
      const g = evCleanGroup(s.cn[i]);
      if (!g) return null;
      cn.push(g);
    }
    const out = {
      k: s.k,
      n: str(s.n, 120) || 'Įkrovimo stotelė',
      o: str(s.o, 40) || 'Kita',
      ad: str(s.ad, 120) || '',
      c: str(s.c, 60) || '',
      la: s.la,
      lo: s.lo,
      kw: kw === null ? null : Math.round(kw),
      pc: s.pc,
      p,
      a: s.a,
      t: s.t,
      d: s.d,
      u: s.u,
      cn,
    };
    if (evParseIso(s.ts) !== null) out.ts = s.ts;
    return out;
  }

  /**
   * ev.json -> {ok, db, dropped, error}. Blogi įrašai praleidžiami; jei jų >20 % – visas failas
   * netinkamas (kviečiantysis naudoja talpyklą).
   */
  function validateEv(raw) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return { ok: false, error: 'Netinkamas EV duomenų failas.' };
    if (raw.schema_version !== 1) return { ok: false, error: 'Nepalaikoma EV duomenų versija (schema_version).' };
    if (!Array.isArray(raw.stations)) return { ok: false, error: 'EV faile nėra stotelių sąrašo.' };
    if (raw.stations.length > MAX_EV_STATIONS) return { ok: false, error: 'EV faile per daug stotelių.' };
    const stations = [];
    const byKey = new Map();
    let dropped = 0;
    raw.stations.forEach((s) => {
      const c = evCleanStation(s);
      if (!c || byKey.has(c.k)) { dropped++; return; }
      stations.push(c);
      byKey.set(c.k, c);
    });
    if (dropped > raw.stations.length * EV_BAD_RATIO) return { ok: false, error: 'EV duomenų failas sugadintas (per daug netinkamų įrašų).', dropped };
    if (!stations.length) return { ok: false, error: 'EV faile nėra tinkamų stotelių.', dropped };
    const gen = evParseIso(raw.generated_at);
    const syn = evParseIso(raw.ev_synced_at);
    const db = {
      generated_at: gen === null ? null : toIso(gen),
      synced_at: syn === null ? null : toIso(syn),
      sync_ok: raw.ev_sync_ok !== false,
      source: str(raw.source, 120) || 'AB „Via Lietuva“ (OCPI 2.3.0)',
      license: str(raw.license, 40) || 'CC BY 4.0',
      stations,
      byKey,
    };
    return { ok: true, db, dropped };
  }

  /** Kompaktiška forma localStorage talpyklai. */
  function serializeEv(db) {
    return {
      schema_version: 1,
      generated_at: db.generated_at,
      ev_sync_ok: db.sync_ok,
      ev_synced_at: db.synced_at,
      source: db.source,
      license: db.license,
      count: db.stations.length,
      stations: db.stations,
    };
  }

  /** ev_stats.json -> {ok, stats: {classes: {ALL|AC|DC|HPC: [taškas §8]}}}. Blogi taškai praleidžiami. */
  function validateEvStats(raw) {
    if (!raw || typeof raw !== 'object' || raw.schema_version !== 1 || !raw.classes || typeof raw.classes !== 'object') {
      return { ok: false, error: 'Netinkamas EV statistikos failas.' };
    }
    const today = localDateStr(Date.now());
    const classes = {};
    const inRange = (v) => isNum(v) && v >= EV_PRICE_MIN && v <= EV_PRICE_MAX;
    EV_STAT_CLASSES.forEach((cls) => {
      const src = Array.isArray(raw.classes[cls]) ? raw.classes[cls].slice(-MAX_STATS_DAYS) : [];
      const byDate = new Map();
      src.forEach((it) => {
        if (!it || typeof it !== 'object' || typeof it.d !== 'string' || !DATE_RX.test(it.d)) return;
        if (!isRealDate(it.d) || it.d > today) return;
        if (!inRange(it.min) || !inRange(it.max) || !inRange(it.avg) || it.min > it.max || it.avg < it.min || it.avg > it.max) return;
        const med = it.med === null || it.med === undefined ? null : (inRange(it.med) && it.med >= it.min && it.med <= it.max ? it.med : undefined);
        if (med === undefined) return;
        const u = evParseIso(it.u);
        byDate.set(it.d, {
          date: it.d,
          min: round(it.min, 3),
          max: round(it.max, 3),
          avg: round(it.avg, 3),
          median: med === null ? null : round(med, 3),
          count: isInt(it.n, 0, MAX_EV_STATIONS) ? it.n : 0,
          min_operator: str(it.min_o, 40),
          min_city: str(it.min_c, 60),
          max_operator: str(it.max_o, 40),
          max_city: str(it.max_c, 60),
          updated_at: u === null ? null : toIso(u),
        });
      });
      const list = Array.from(byDate.values());
      list.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
      classes[cls] = list;
    });
    return { ok: true, stats: { classes } };
  }

  /* ---- Filtrai ir atsakymų formos ---- */
  function evPowerOf(v) {
    return EV_POWERS.indexOf(v) !== -1 ? v : 'all';
  }

  function evConnOf(v) {
    return EV_CONNS.indexOf(v) !== -1 ? v : 'all';
  }

  /** Grupė atitinka galios (AC / DC=DC+HPC / HPC) ir jungties filtrus (§3). */
  function evGroupMatch(g, power, conn) {
    if (power === 'AC' && g.pc !== 'AC') return false;
    if (power === 'DC' && g.pc !== 'DC' && g.pc !== 'HPC') return false;
    if (power === 'HPC' && g.pc !== 'HPC') return false;
    if (conn !== 'all' && g.t !== conn) return false;
    return true;
  }

  /** Pigiausia kainuota atitinkanti grupė (arba null). */
  function evBestGroup(groups) {
    let best = null;
    groups.forEach((g) => { if (g.p !== null && (best === null || g.p < best.p)) best = g; });
    return best;
  }

  /** Rodomas max kW: be filtro – stotelės, su filtru – atitinkančių grupių maksimumas (null jei nežinoma). */
  function evMaxKw(t, groups) {
    if (groups === t.cn) return t.kw;
    let m = null;
    groups.forEach((g) => { if (g.kw !== null && (m === null || g.kw > m)) m = g.kw; });
    return m;
  }

  function evOccupancyOf(t) {
    if (t.t === 0 || t.u === t.t) return 'unknown';
    if (t.a > 0) return 'available';
    if (t.d === t.t) return 'down';
    return 'busy';
  }

  /** Kompaktinė stotelė -> API forma S (§8). groups – jau atfiltruotos grupės (min kainai). */
  function evPayload(db, t, groups, dist) {
    const best = evBestGroup(groups);
    const minPrice = best ? best.p : null;
    const s = {
      id: t.k,
      name: t.n,
      operator: t.o,
      address: t.ad || null,
      city: t.c || null,
      lat: t.la,
      lon: t.lo,
      max_kw: evMaxKw(t, groups),
      power_class: t.pc,
      min_price: minPrice,
      is_free: minPrice === 0,
      has_extra_fee: !!(best && best.fee),
      fee_note: best && best.fee && best.fn ? best.fn : null,
      available: t.a,
      total: t.t,
      down: t.d,
      unknown: t.u,
      occupancy: evOccupancyOf(t),
      connectors: t.cn.map((g) => ({
        type: g.t,
        power_class: g.pc,
        max_kw: g.kw,
        price_kwh: g.p,
        has_extra_fee: !!g.fee,
        fee_note: g.fee && g.fn ? g.fn : null,
        time_of_day: !!g.tod,
        available: g.a,
        total: g.n,
      })),
      updated_at: t.ts ? toIso(evParseIso(t.ts)) : null,
      checked_at: db.synced_at || db.generated_at,
    };
    if (dist !== undefined && dist !== null) s.distance_km = round(dist, 2);
    return s;
  }

  /** Atitinkančios filtrus stotelės: [{t, groups}] */
  function evFiltered(db, power, conn) {
    const filtering = power !== 'all' || conn !== 'all';
    const out = [];
    db.stations.forEach((t) => {
      const groups = filtering ? t.cn.filter((g) => evGroupMatch(g, power, conn)) : t.cn;
      if (groups.length) out.push({ t, groups });
    });
    return out;
  }

  function evMinPrice(groups) {
    const b = evBestGroup(groups);
    return b ? b.p : null;
  }

  /** /api/ev/nearby atitikmuo. */
  function evNearby(db, p, nowMs) {
    const lat = Number(p.lat);
    const lon = Number(p.lon);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) throw new Error('Netinkamos koordinatės.');
    const radius = clamp(p.radius_km, 0.5, 50, 5);
    const power = evPowerOf(p.power);
    const connector = evConnOf(p.connector);
    const sort = ['price', 'distance', 'power'].indexOf(p.sort) !== -1 ? p.sort : 'price';
    const limit = Math.round(clamp(p.limit, 1, 200, 100));
    const availOnly = p.available_only === true || p.available_only === 'true';
    const rows = [];
    evFiltered(db, power, connector).forEach((r) => {
      if (availOnly && r.t.a <= 0) return;
      const d = haversineKm(lat, lon, r.t.la, r.t.lo);
      if (d <= radius) rows.push({ r, d, price: evMinPrice(r.groups) });
    });
    const byDist = (a, b) => (a.d - b.d) || (a.r.t.k < b.r.t.k ? -1 : a.r.t.k > b.r.t.k ? 1 : 0);
    if (sort === 'price') {
      rows.sort((a, b) => {
        if ((a.price === null) !== (b.price === null)) return a.price === null ? 1 : -1;
        return (a.price !== null ? a.price - b.price : 0) || byDist(a, b);
      });
    } else if (sort === 'power') {
      const kw = (x) => { const m = evMaxKw(x.r.t, x.r.groups); return m === null ? -1 : m; };
      rows.sort((a, b) => (kw(b) - kw(a)) || byDist(a, b));
    } else {
      rows.sort(byDist);
    }
    const total = rows.length;
    const priced = rows.filter((x) => x.price !== null).length;
    return {
      lat, lon, radius_km: radius, power, connector, sort,
      count: Math.min(total, limit), total, priced,
      generated_at: toIso(nowMs),
      stations: rows.slice(0, limit).map((x) => evPayload(db, x.r.t, x.r.groups, x.d)),
    };
  }

  /** /api/ev/cheapest-lt atitikmuo: tik komercinės (0.05 <= kaina <= 2.5) stotelės. */
  function evCheapest(db, p, nowMs) {
    const power = evPowerOf(p.power);
    const connector = evConnOf(p.connector);
    const limit = Math.round(clamp(p.limit, 1, 50, 10));
    const cityRaw = typeof p.city === 'string' ? p.city.slice(0, 60) : '';
    const cityF = cityRaw ? fold(cityRaw) : '';
    const rows = [];
    evFiltered(db, power, connector).forEach((r) => {
      if (cityF && fold(r.t.c) !== cityF) return;
      if (r.t.t > 0 && r.t.d === r.t.t) return; // visos EVSE neveikia
      const price = evMinPrice(r.groups);
      if (price === null || price < EV_PRICE_MIN || price > EV_PRICE_MAX) return;
      rows.push({ r, price });
    });
    rows.sort((a, b) => (a.price - b.price) || (a.r.t.k < b.r.t.k ? -1 : a.r.t.k > b.r.t.k ? 1 : 0));
    const stations = rows.slice(0, limit).map((x) => evPayload(db, x.r.t, x.r.groups));
    return { power, connector, city: cityF ? cityRaw : null, count: stations.length, generated_at: toIso(nowMs), stations };
  }

  function evStation(db, id, nowMs) {
    if (typeof id !== 'string' || !EV_KEY_RX.test(id)) return null;
    const t = db.byKey.get(id);
    return t ? evPayload(db, t, t.cn) : null;
  }

  /** /api/ev/stations/batch atitikmuo: max 50 id, dublikatai pašalinami, netinkami -> missing. */
  function evBatch(db, ids, nowMs) {
    const seen = new Set();
    const stations = [];
    const missing = [];
    (Array.isArray(ids) ? ids : []).slice(0, 50).forEach((id) => {
      if (typeof id !== 'string' || seen.has(id)) return;
      seen.add(id);
      const s = evStation(db, id, nowMs);
      if (s) stations.push(s); else missing.push(id);
    });
    return { count: stations.length, missing, stations };
  }

  /** Šiandienos „gyvas“ taškas iš ev.json (kai ev_stats.json dar neturi šiandienos). */
  function evLivePoint(db, cls, nowMs) {
    const power = cls === 'ALL' ? 'all' : cls;
    const rows = [];
    evFiltered(db, power, 'all').forEach((r) => {
      const price = evMinPrice(r.groups);
      if (price !== null && price >= EV_PRICE_MIN && price <= EV_PRICE_MAX) rows.push({ t: r.t, price });
    });
    if (!rows.length) return null;
    rows.sort((a, b) => (a.price - b.price) || (a.t.k < b.t.k ? -1 : 1));
    const n = rows.length;
    const mid = Math.floor(n / 2);
    const med = n % 2 === 1 ? rows[mid].price : (rows[mid - 1].price + rows[mid].price) / 2;
    const avg = rows.reduce((acc, x) => acc + x.price, 0) / n;
    const lo = rows[0];
    const hi = rows[n - 1];
    return {
      date: localDateStr(nowMs),
      min: round(lo.price, 3), max: round(hi.price, 3), avg: round(avg, 3), median: round(med, 3), count: n,
      min_operator: lo.t.o, min_city: lo.t.c || null, max_operator: hi.t.o, max_city: hi.t.c || null,
      updated_at: db.synced_at || db.generated_at || toIso(nowMs),
    };
  }

  /**
   * /api/ev/stats/daily atitikmuo. db – neprivalomas (šiandienos taškas iš ev.json, jei
   * ev_stats.json jo dar neturi). power: ALL|AC|DC|HPC (arba all). days: 0 = visa istorija.
   */
  function evDailyStats(db, statsDoc, powerRaw, daysRaw, nowMs) {
    const up = typeof powerRaw === 'string' ? powerRaw.toUpperCase() : 'ALL';
    const power = EV_STAT_CLASSES.indexOf(up) !== -1 ? up : 'ALL';
    const days = Math.round(clamp(daysRaw, 0, 3650, 30));
    const all = statsDoc && statsDoc.classes && Array.isArray(statsDoc.classes[power]) ? statsDoc.classes[power].slice() : [];
    const today = localDateStr(nowMs);
    if (db && (!all.length || all[all.length - 1].date < today)) {
      const live = evLivePoint(db, power, nowMs);
      if (live) all.push(live);
    }
    let points = all;
    if (days > 0) {
      const cutoff = localDateStr(nowMs - (days - 1) * 86400 * 1000);
      points = all.filter((x) => x.date >= cutoff);
    }
    return { power, days, points, generated_at: toIso(nowMs) };
  }

  /* --------------------------------------------------------- Įkėlimas */
  const CACHE_KEY = 'static.latest';
  const state = {
    db: null,
    base: '',
    fetchedAt: 0,        // kada paskutinį kartą sėkmingai parsiųsta (ms)
    memoryOnly: false,   // nepavyko išsaugoti localStorage
    fromCache: false,
    lastError: null,
    inflight: null,
    hist: null,
    histInflight: null,
    stats: null,
    statsInflight: null,
  };

  function emit(detail) {
    if (typeof document === 'undefined') return;
    document.dispatchEvent(new CustomEvent('ks:data', { detail }));
  }

  function status() {
    const db = state.db;
    return {
      loaded: !!db,
      generatedAt: db ? db.generated_at : null,
      lastSync: db ? (db.last_successful_sync || db.generated_at) : null,
      syncOk: db ? db.sync_ok : true,
      fetchedAt: state.fetchedAt,
      fromCache: state.fromCache,
      memoryOnly: state.memoryOnly,
      error: state.lastError,
      stations: db ? db.stations.length : 0,
    };
  }

  function ApiErr(msg, kind, st) {
    const E = KS.ApiError || Error;
    return new E(msg, { kind, status: st || 0 });
  }

  /**
   * Atsakymo kūnas -> JSON su dydžio riba: atmetama pagal Content-Length, o be jo – skaičiuojami
   * gauti baitai (ReadableStream); jei getReader nėra – resp.text() su ilgio patikra.
   */
  async function readLimited(resp, maxBytes) {
    const tooBig = () => ApiErr('Duomenų failas per didelis (daugiau nei ' + Math.round(maxBytes / 1048576) + ' MB).', 'data');
    const lenHdr = resp.headers && typeof resp.headers.get === 'function' ? resp.headers.get('content-length') : null;
    const len = lenHdr === null || lenHdr === '' ? NaN : Number(lenHdr);
    if (Number.isFinite(len) && len > maxBytes) throw tooBig();
    let text;
    if (resp.body && typeof resp.body.getReader === 'function') {
      const reader = resp.body.getReader();
      const chunks = [];
      let total = 0;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        total += value.byteLength;
        if (total > maxBytes) {
          try { reader.cancel(); } catch (e) { /* ignoruojama */ }
          throw tooBig();
        }
        chunks.push(value);
      }
      const buf = new Uint8Array(total);
      let off = 0;
      chunks.forEach((c) => { buf.set(c, off); off += c.byteLength; });
      text = new TextDecoder('utf-8').decode(buf);
    } else {
      text = await resp.text();
      if (text.length > maxBytes) throw tooBig();
    }
    try {
      return JSON.parse(text);
    } catch (e) {
      throw ApiErr('Duomenų failas sugadintas (ne JSON).', 'parse');
    }
  }

  async function fetchJson(url, timeoutMs, maxBytes) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      let resp;
      try {
        resp = await fetch(url, { cache: 'no-cache', credentials: 'omit', signal: ctrl.signal, referrerPolicy: 'no-referrer' });
      } catch (e) {
        if (e && e.name === 'AbortError') throw ApiErr('Duomenų serveris neatsako per ' + Math.round(timeoutMs / 1000) + ' s.', 'timeout');
        throw ApiErr('Nepavyko parsisiųsti duomenų. Patikrinkite interneto ryšį.', 'network');
      }
      if (!resp.ok) throw ApiErr('Duomenų failas nepasiekiamas (' + resp.status + '). Patikrinkite duomenų adresą nustatymuose (⚙).', 'http', resp.status);
      return await readLimited(resp, maxBytes || MAX_LATEST_BYTES);
    } finally {
      clearTimeout(timer);
    }
  }

  function readCache(base) {
    const c = KS.store ? KS.store.get(CACHE_KEY, null) : null;
    if (!c || typeof c !== 'object' || c.base !== base || typeof c.fetchedAt !== 'number') return null;
    const v = validateLatest(c.data);
    return v.ok ? { db: v.db, fetchedAt: c.fetchedAt } : null;
  }

  function writeCache(base, db, fetchedAt) {
    if (!KS.store) return false;
    const entry = { base, fetchedAt, data: serializeDb(db) };
    if (KS.store.set(CACHE_KEY, entry)) return true;
    // Vietos trūksta – išvalome API atsakymų talpyklą ir bandome dar kartą.
    const idx = KS.store.get('cacheIndex', []);
    (Array.isArray(idx) ? idx : []).forEach((k) => KS.store.remove('c:' + k));
    KS.store.remove('cacheIndex');
    KS.store.remove(CACHE_KEY);
    return KS.store.set(CACHE_KEY, entry);
  }

  async function refresh(base, timeoutMs) {
    const raw = await fetchJson(base + 'latest.json', timeoutMs, MAX_LATEST_BYTES);
    const v = validateLatest(raw);
    if (!v.ok) throw ApiErr(v.error, 'data');
    const changed = !state.db || state.db.generated_at !== v.db.generated_at;
    state.db = v.db;
    state.base = base;
    state.fetchedAt = Date.now();
    state.fromCache = false;
    state.lastError = null;
    state.memoryOnly = !writeCache(base, v.db, state.fetchedAt);
    if (changed) {
      state.hist = null; // nauja istorija – perkrausime atidarius detalų langą
      state.stats = null;
    }
    emit(Object.assign(status(), { changed }));
    return state.db;
  }

  /**
   * Grąžina duomenų bazę. Pirmą kartą – iš localStorage (jei yra) arba tinklo; jei talpykla
   * senesnė nei 30 min. (arba force) – atnaujina fone (arba laukia, jei duomenų dar nėra).
   */
  async function getDb(base, opts = {}) {
    const refreshMs = (KS.config && KS.config.STATIC_REFRESH_MS) || 30 * 60 * 1000;
    const timeoutMs = (KS.config && KS.config.REQUEST_TIMEOUT_MS) || 10000;
    if (state.base !== base) {
      state.db = null;
      state.hist = null;
      state.stats = null;
      state.base = base;
      state.inflight = null;
      const c = readCache(base);
      if (c) {
        state.db = c.db;
        state.fetchedAt = c.fetchedAt;
        state.fromCache = true;
        emit(status());
      }
    }
    const old = !state.db || opts.force || Date.now() - state.fetchedAt > refreshMs;
    if (old && !state.inflight) {
      state.inflight = refresh(base, timeoutMs).catch((e) => {
        state.lastError = e && e.message ? e.message : 'Nepavyko atnaujinti duomenų.';
        if (state.db) {
          state.fromCache = true;
          emit(status());
        }
        throw e;
      }).finally(() => { state.inflight = null; });
    }
    if (state.db && !opts.force) {
      if (state.inflight) state.inflight.catch(() => {}); // fono atnaujinimas
      return state.db;
    }
    try {
      return await state.inflight;
    } catch (e) {
      if (state.db) return state.db; // force nepavyko – likę seni duomenys
      throw e;
    }
  }

  async function getHistory(base) {
    if (state.hist) return state.hist;
    if (!state.histInflight) {
      const timeoutMs = (KS.config && KS.config.REQUEST_TIMEOUT_MS) || 10000;
      state.histInflight = fetchJson(base + 'history.json', timeoutMs, MAX_HISTORY_BYTES).then((raw) => {
        const v = validateHistory(raw);
        if (!v.ok) throw ApiErr(v.error, 'data');
        state.hist = v.hist;
        return v.hist;
      }).finally(() => { state.histInflight = null; });
    }
    return state.histInflight;
  }

  async function getStats(base) {
    if (state.stats) return state.stats;
    if (!state.statsInflight) {
      const timeoutMs = (KS.config && KS.config.REQUEST_TIMEOUT_MS) || 10000;
      state.statsInflight = fetchJson(base + 'stats.json', timeoutMs, MAX_STATS_BYTES).then((raw) => {
        const v = validateStats(raw);
        if (!v.ok) throw ApiErr(v.error, 'data');
        state.stats = v.stats;
        return v.stats;
      }).catch((e) => {
        // 404 (failo dar nėra) – kešuojame tuščią rezultatą, kad nekartotume užklausos; šiandiena skaičiuojama iš latest.json.
        // Tinklo/validacijos klaida – nekešuojame (state.stats lieka null), kita užklausa bandys iš naujo.
        if (e && e.status === 404) {
          const empty = {};
          FUELS.forEach((f) => { empty[f] = []; });
          state.stats = { fuels: empty };
          return state.stats;
        }
        return null;
      }).finally(() => { state.statsInflight = null; });
    }
    return state.statsInflight;
  }

  /** Nustatymų „Tikrinti“: parsiunčia ir validuoja latest.json nurodytu adresu. */
  async function check(base) {
    const raw = await fetchJson(base + 'latest.json', (KS.config && KS.config.REQUEST_TIMEOUT_MS) || 10000, MAX_LATEST_BYTES);
    const v = validateLatest(raw);
    if (!v.ok) throw ApiErr(v.error, 'data');
    return { stations: v.db.stations.length, generatedAt: v.db.generated_at, lastSync: v.db.last_successful_sync || v.db.generated_at, syncOk: v.db.sync_ok, dropped: v.dropped };
  }

  async function photon(q) {
    const cfg = KS.config || {};
    const url = (cfg.PHOTON_URL || 'https://photon.komoot.io/api/') + '?q=' + encodeURIComponent(String(q).slice(0, 120)) +
      '&bbox=' + (cfg.PHOTON_BBOX || '20.9,53.8,26.9,56.5') + '&limit=5&lang=default';
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), cfg.REQUEST_TIMEOUT_MS || 10000);
    try {
      let resp;
      try {
        resp = await fetch(url, { credentials: 'omit', signal: ctrl.signal, referrerPolicy: 'no-referrer' });
      } catch (e) {
        throw ApiErr('Adresų paieška nepasiekiama. Patikrinkite ryšį arba pasirinkite miestą.', e && e.name === 'AbortError' ? 'timeout' : 'network');
      }
      if (!resp.ok) throw ApiErr('Adresų paieška laikinai nepasiekiama (' + resp.status + ').', 'http', resp.status);
      let json;
      try {
        json = await readLimited(resp, MAX_PHOTON_BYTES);
      } catch (e) {
        throw ApiErr('Adresų paieška grąžino netinkamą atsakymą.', 'parse');
      }
      return parsePhoton(json);
    } finally {
      clearTimeout(timer);
    }
  }

  /* ---- EV įkėlimas (lazy: tik pasirinkus ⚡ EV) ---- */
  const EV_CACHE_KEY = 'static.ev';
  const EV_STATS_CACHE_KEY = 'static.evstats';
  const evState = {
    db: null,
    base: '',
    fetchedAt: 0,
    memoryOnly: false,
    fromCache: false,
    lastError: null,
    inflight: null,
    stats: null,
    statsInflight: null,
  };

  function evStatus() {
    const db = evState.db;
    return {
      loaded: !!db,
      generatedAt: db ? db.generated_at : null,
      lastSync: db ? (db.synced_at || db.generated_at) : null,
      syncOk: db ? db.sync_ok : true,
      fetchedAt: evState.fetchedAt,
      fromCache: evState.fromCache,
      memoryOnly: evState.memoryOnly,
      error: evState.lastError,
      stations: db ? db.stations.length : 0,
      source: db ? db.source : null,
      license: db ? db.license : null,
    };
  }

  function readEvCache(base) {
    const c = KS.store ? KS.store.get(EV_CACHE_KEY, null) : null;
    if (!c || typeof c !== 'object' || c.base !== base || typeof c.fetchedAt !== 'number') return null;
    const v = validateEv(c.data);
    return v.ok ? { db: v.db, fetchedAt: c.fetchedAt } : null;
  }

  function writeEvCache(base, db, fetchedAt) {
    if (!KS.store) return false;
    const entry = { base, fetchedAt, data: serializeEv(db) };
    if (KS.store.set(EV_CACHE_KEY, entry)) return true;
    // Vietos trūksta – išvalome API atsakymų talpyklą ir bandome dar kartą (degalų duomenų neliečiame).
    const idx = KS.store.get('cacheIndex', []);
    (Array.isArray(idx) ? idx : []).forEach((k) => KS.store.remove('c:' + k));
    KS.store.remove('cacheIndex');
    KS.store.remove(EV_CACHE_KEY);
    return KS.store.set(EV_CACHE_KEY, entry);
  }

  async function refreshEv(base, timeoutMs) {
    let raw;
    try {
      raw = await fetchJson(base + 'ev.json', timeoutMs, MAX_EV_BYTES);
    } catch (e) {
      if (e && e.status === 404) throw ApiErr('EV duomenų kol kas nėra.', 'http', 404);
      throw e;
    }
    const v = validateEv(raw);
    if (!v.ok) throw ApiErr(v.error, 'data');
    const changed = !evState.db || evState.db.generated_at !== v.db.generated_at;
    evState.db = v.db;
    evState.base = base;
    evState.fetchedAt = Date.now();
    evState.fromCache = false;
    evState.lastError = null;
    evState.memoryOnly = !writeEvCache(base, v.db, evState.fetchedAt);
    if (changed) evState.stats = null;
    if (typeof document !== 'undefined') document.dispatchEvent(new CustomEvent('ks:evdata', { detail: Object.assign(evStatus(), { changed }) }));
    return evState.db;
  }

  /** EV duomenų bazė: pirmiausia talpykla, fone atnaujinama po 30 min.; nėra duomenų – laukiama tinklo. */
  async function getEvDb(base, opts = {}) {
    const refreshMs = (KS.config && KS.config.STATIC_REFRESH_MS) || 30 * 60 * 1000;
    const timeoutMs = (KS.config && KS.config.REQUEST_TIMEOUT_MS) || 10000;
    if (evState.base !== base) {
      evState.db = null;
      evState.stats = null;
      evState.base = base;
      evState.inflight = null;
      const c = readEvCache(base);
      if (c) {
        evState.db = c.db;
        evState.fetchedAt = c.fetchedAt;
        evState.fromCache = true;
      }
    }
    const old = !evState.db || opts.force || Date.now() - evState.fetchedAt > refreshMs;
    if (old && !evState.inflight) {
      evState.inflight = refreshEv(base, timeoutMs).catch((e) => {
        evState.lastError = e && e.message ? e.message : 'Nepavyko atnaujinti EV duomenų.';
        if (evState.db) evState.fromCache = true;
        throw e;
      }).finally(() => { evState.inflight = null; });
    }
    if (evState.db && !opts.force) {
      if (evState.inflight) evState.inflight.catch(() => {}); // fono atnaujinimas
      return evState.db;
    }
    try {
      return await evState.inflight;
    } catch (e) {
      if (evState.db) return evState.db;
      throw e;
    }
  }

  /** ev_stats.json (neprivalomas): 404 / klaida -> talpykla arba tuščia statistika (UI naudoja tik ev.json). */
  async function getEvStats(base) {
    if (evState.stats) return evState.stats;
    if (!evState.statsInflight) {
      const timeoutMs = (KS.config && KS.config.REQUEST_TIMEOUT_MS) || 10000;
      const empty = () => ({ classes: { ALL: [], AC: [], DC: [], HPC: [] } });
      evState.statsInflight = fetchJson(base + 'ev_stats.json', timeoutMs, MAX_EV_STATS_BYTES).then((raw) => {
        const v = validateEvStats(raw);
        if (!v.ok) throw ApiErr(v.error, 'data');
        evState.stats = v.stats;
        if (KS.store) {
          try {
            if (JSON.stringify(raw).length < 600000) KS.store.set(EV_STATS_CACHE_KEY, { base, data: raw });
          } catch (e) { /* ignoruojama */ }
        }
        return v.stats;
      }).catch((e) => {
        if (e && e.status === 404) { evState.stats = empty(); return evState.stats; }
        const c = KS.store ? KS.store.get(EV_STATS_CACHE_KEY, null) : null;
        if (c && c.base === base) {
          const v = validateEvStats(c.data);
          if (v.ok) { evState.stats = v.stats; return v.stats; }
        }
        return empty(); // nekešuojame – kita užklausa bandys iš naujo
      }).finally(() => { evState.statsInflight = null; });
    }
    return evState.statsInflight;
  }

  KS.staticEngine = {
    // grynos funkcijos (testuojamos Node)
    fold, haversineKm, parseIso, toIso, describe, freshnessStatus, freshnessText, priceObject,
    validateLatest, validateHistory, validateStats, serializeDb, nearby, cheapest, cities, station, batch, history,
    dailyStats, searchCities, exactCity, parsePhoton, readLimited,
    validateEv, validateEvStats, serializeEv, evNearby, evCheapest, evStation, evBatch, evDailyStats,
    LIMITS: { MAX_LATEST_BYTES, MAX_HISTORY_BYTES, MAX_STATS_BYTES, MAX_PHOTON_BYTES, MAX_STATIONS, MAX_SERIES_POINTS, MAX_EV_BYTES, MAX_EV_STATS_BYTES, MAX_EV_STATIONS },
    // įkėlimas
    getDb, getHistory, getStats, check, photon, status,
    getEvDb, getEvStats, evStatus,
    get evDb() { return evState.db; },
    get db() { return state.db; },
    _state: state,
  };
})();
