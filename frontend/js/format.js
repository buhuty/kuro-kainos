/* Kuro Sargas – lietuviškas formatavimas. Niekada negrąžina „null“, „undefined“ ar „NaN“. */
(function () {
  'use strict';
  const KS = (window.KS = window.KS || {});
  const DASH = '—';

  function num(v) {
    return typeof v === 'number' && Number.isFinite(v) ? v : null;
  }

  /** 1.479 -> 3 skaitmenys po kablelio, 1.48 -> 2. */
  function decimalsFor(v) {
    return Math.abs(Math.round(v * 1000)) % 10 === 0 ? 2 : 3;
  }

  function decimal(v, digits) {
    return v.toFixed(digits).replace('.', ',');
  }

  /** „1,479 €“ (visada 3 skaitmenys – kaip degalinių švieslentėse, kad sąraše
   * kainos būtų lengvai palyginamos); netinkama reikšmė -> „—“. */
  function price(v, withUnit = true) {
    const n = num(v);
    if (n === null || n <= 0) return DASH;
    return decimal(n, 3) + (withUnit ? ' €' : '');
  }

  /** Kainos pokytis: {text: '▼ -0,02 €', cls: 'down', label} arba null (nėra / 0). */
  function diff(v) {
    const n = num(v);
    if (n === null || Math.abs(n) < 0.0005) return null;
    const abs = Math.abs(n);
    const s = decimal(abs, decimalsFor(abs)) + ' €';
    if (n < 0) return { text: '▼ -' + s, cls: 'down', label: 'Kaina sumažėjo ' + s };
    return { text: '▲ +' + s, cls: 'up', label: 'Kaina padidėjo ' + s };
  }

  const FRESH = {
    fresh: { icon: '🟢', cls: 'fresh', label: 'Šviežia kaina' },
    aging: { icon: '🟡', cls: 'aging', label: 'Kaina 1–3 d. senumo' },
    stale: { icon: '🔴', cls: 'stale', label: 'Sena kaina' },
  };

  function capitalize(s) {
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : s;
  }

  /** Šviežumo ženklelio duomenys iš API kainos objekto. */
  function freshness(p) {
    if (!p) return { icon: '⚪', cls: 'none', text: 'Nėra duomenų', old: false, label: 'Kainos nėra' };
    const key = FRESH[p.freshness] ? p.freshness : 'stale';
    const f = FRESH[key];
    const raw = typeof p.freshness_text === 'string' && p.freshness_text ? p.freshness_text
      : 'atnaujinimo laikas nežinomas';
    return { icon: f.icon, cls: f.cls, text: capitalize(raw), old: key === 'stale', label: f.label };
  }

  /** „350 m“, „1,2 km“, „14 km“. */
  function distance(km) {
    const n = num(km);
    if (n === null || n < 0) return DASH;
    if (n < 1) return Math.max(10, Math.round(n * 100) * 10) + ' m';
    if (n < 10) return decimal(n, 1) + ' km';
    return Math.round(n) + ' km';
  }

  /** Lietuviška daugiskaita: plural(5, 'degalinė', 'degalinės', 'degalinių'). */
  function plural(n, one, few, many) {
    const m10 = n % 10;
    const m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 9 && (m100 < 11 || m100 > 19)) return few;
    return many;
  }

  function count(n, one, few, many) {
    return n + ' ' + plural(n, one, few, many);
  }

  const FUEL_NAMES = { '95': 'Benzinas 95', '98': 'Benzinas 98', D: 'Dyzelinas', LPG: 'Dujos (LPG)' };
  const FUEL_SHORT = { '95': '95', '98': '98', D: 'D', LPG: 'LPG' };

  function fuelName(f) {
    return FUEL_NAMES[f] || DASH;
  }

  function fuelShort(f) {
    return FUEL_SHORT[f] || DASH;
  }

  /** Santykinis laikas nuo ms žymos: „ką tik“, „prieš 5 min.“, „prieš 2 val.“, „prieš 3 d.“ */
  function ago(ms, now = Date.now()) {
    const n = num(ms);
    if (n === null) return 'nežinia kada';
    const min = Math.max(0, Math.floor((now - n) / 60000));
    if (min < 1) return 'ką tik';
    if (min < 60) return 'prieš ' + min + ' min.';
    const h = Math.floor(min / 60);
    if (h < 24) return 'prieš ' + h + ' val.';
    return 'prieš ' + Math.floor(h / 24) + ' d.';
  }

  /** ISO -> „12-15“ (mėnuo-diena, vietos laiku). */
  function shortDate(iso) {
    const t = Date.parse(iso);
    if (!Number.isFinite(t)) return DASH;
    const d = new Date(t);
    return String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
  }

  /** ISO -> „2026-12-15 14:05“. */
  function dateTime(iso) {
    const t = Date.parse(iso);
    if (!Number.isFinite(t)) return DASH;
    const d = new Date(t);
    const p = (x) => String(x).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  /** Atstumas km tarp dviejų taškų (haversine). */
  function haversineKm(lat1, lon1, lat2, lon2) {
    if ([lat1, lon1, lat2, lon2].some((v) => num(v) === null)) return null;
    const R = 6371.0088;
    const rad = Math.PI / 180;
    const dLat = (lat2 - lat1) * rad;
    const dLon = (lon2 - lon1) * rad;
    const a = Math.sin(dLat / 2) ** 2 + Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
  }

  /** Galiojantis kainos objektas (baigtinė teigiama kaina) arba null. */
  function priceOf(s, fuel) {
    const p = s && s.prices && typeof s.prices === 'object' ? s.prices[fuel] : null;
    return p && num(p.price) !== null && p.price > 0 ? p : null;
  }

  function stationTitle(s) {
    const name = s && typeof s.name === 'string' && s.name.trim() ? s.name.trim() : '';
    const brand = s && typeof s.brand === 'string' && s.brand.trim() ? s.brand.trim() : '';
    return name || brand || 'Degalinė';
  }

  function stationAddress(s) {
    if (!s) return '';
    const parts = [];
    if (typeof s.address === 'string' && s.address.trim()) parts.push(s.address.trim());
    if (typeof s.city === 'string' && s.city.trim()) {
      const city = s.city.trim();
      if (!parts.length || parts[0].toLowerCase().indexOf(city.toLowerCase()) === -1) parts.push(city);
    }
    return parts.join(', ');
  }


  /* ------------------------------------------------------------------ EV */
  const CONN_NAMES = { CCS2: 'CCS2', TYPE2: 'Type 2', CHADEMO: 'CHAdeMO', OTHER: 'Kita' };
  const POWER_NAMES = { AC: 'AC', DC: 'DC', HPC: 'HPC 150+' };

  /** EV kaina €/kWh: „0,290 €/kWh“, 0 -> „Nemokama“, null -> „Kaina nenurodyta“. */
  function evPrice(v) {
    if (v === 0) return 'Nemokama';
    const n = num(v);
    if (n === null || n < 0) return 'Kaina nenurodyta';
    return decimal(n, 3) + ' €/kWh';
  }

  /** Trumpa kaina žymekliui: „0,29“ (2 sk., jei 3-ias nulis), 0 -> „0“, null -> „“. */
  function evPriceShort(v) {
    if (v === 0) return '0';
    const n = num(v);
    if (n === null || n < 0) return '';
    return decimal(n, decimalsFor(n));
  }

  function evKw(kw) {
    const n = num(kw);
    return n === null || n <= 0 ? DASH : Math.round(n) + ' kW';
  }

  function connName(t) {
    return CONN_NAMES[t] || CONN_NAMES.OTHER;
  }

  function powerName(pc) {
    return POWER_NAMES[pc] || DASH;
  }

  /** Užimtumas pagal §4: {kind, icon, cls, text}. cls – kaip freshness (fresh/aging/stale/none). */
  function evOccupancy(s) {
    const t = s ? num(s.total) : null;
    const a = s ? num(s.available) : null;
    const d = s ? num(s.down) : null;
    const u = s ? num(s.unknown) : null;
    if (t === null || t <= 0 || (u !== null && u === t)) return { kind: 'unknown', icon: '⚪', cls: 'none', text: 'Būsena nežinoma' };
    if (a !== null && a > 0) return { kind: 'available', icon: '🟢', cls: 'fresh', text: a + '/' + t + ' laisvos' };
    if (d !== null && d === t) return { kind: 'down', icon: '🔴', cls: 'stale', text: 'Neveikia' };
    return { kind: 'busy', icon: '🟠', cls: 'aging', text: 'Užimta' };
  }

  function evAddress(s) {
    return stationAddress(s);
  }

  function evTitle(s) {
    const name = s && typeof s.name === 'string' && s.name.trim() ? s.name.trim() : '';
    return name || 'Įkrovimo stotelė';
  }

  KS.fmt = {
    DASH, num, price, diff, freshness, distance, plural, count, fuelName, fuelShort,
    ago, shortDate, dateTime, haversineKm, priceOf, stationTitle, stationAddress,
    evPrice, evPriceShort, evKw, connName, powerName, evOccupancy, evAddress, evTitle,
  };
})();
