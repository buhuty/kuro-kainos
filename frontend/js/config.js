/* Kuro Sargas – konfigūracija, režimo (API / statinis HTTPS) parinkimas ir localStorage. */
(function () {
  'use strict';
  const KS = (window.KS = window.KS || {});
  const PREFIX = 'ks.';
  const BUILD = (window.KS_BUILD && typeof window.KS_BUILD === 'object') ? window.KS_BUILD : {};

  /** Saugus localStorage apvalkalas (JSON, klaidos nutildomos – pvz. privatus režimas). */
  const store = {
    get(key, def) {
      try {
        const raw = localStorage.getItem(PREFIX + key);
        return raw === null ? def : JSON.parse(raw);
      } catch (e) {
        return def;
      }
    },
    set(key, value) {
      try {
        localStorage.setItem(PREFIX + key, JSON.stringify(value));
        return true;
      } catch (e) {
        return false;
      }
    },
    remove(key) {
      try {
        localStorage.removeItem(PREFIX + key);
      } catch (e) { /* ignoruojama */ }
    },
  };

  /** Bendra klaidos klasė (API ir statiniam režimui).
   * kind: 'config' | 'network' | 'timeout' | 'http' | 'parse' | 'data' */
  class ApiError extends Error {
    constructor(message, opts = {}) {
      super(message);
      this.name = 'ApiError';
      this.kind = opts.kind || 'http';
      this.status = opts.status || 0;
      this.retryAfter = opts.retryAfter || null;
    }
  }

  /**
   * Same-origin kandidatas į API: puslapis atidarytas per http(s), bet ne iš Capacitor APK
   * (http(s)://localhost be porto – androidScheme „http“) ir ne iš capacitor:// / file://.
   */
  function defaultApiBase() {
    const loc = window.location;
    if (loc.protocol !== 'http:' && loc.protocol !== 'https:') return '';
    if (loc.hostname === 'localhost' && !loc.port) return '';
    return loc.origin;
  }

  function parseUrl(input) {
    const s = String(input == null ? '' : input).trim();
    if (!s) return { error: 'empty' };
    if (s.length > 300) return { error: 'Adresas per ilgas.' };
    let u;
    try {
      u = new URL(s);
    } catch (e) {
      return { error: 'bad' };
    }
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return { error: 'Leidžiami tik http:// arba https:// adresai.' };
    if (u.username || u.password) return { error: 'Adrese negali būti vartotojo vardo ar slaptažodžio.' };
    if (u.search || u.hash) return { error: 'Adrese neturi būti „?“ ar „#“ dalies.' };
    return { url: u };
  }

  /** FastAPI adreso validacija: tik http/https, be kredencialų, ? ir #; „…/api“ nukerpama. */
  function normalizeApiBase(input) {
    const r = parseUrl(input);
    if (r.error === 'empty') return { ok: false, error: 'Įveskite serverio adresą, pvz. http://192.168.1.10:8000' };
    if (r.error === 'bad') return { ok: false, error: 'Netinkamas adresas. Pavyzdys: http://192.168.1.10:8000' };
    if (r.error) return { ok: false, error: r.error };
    if (r.url.protocol === 'http:' && !isLocalHost(r.url.hostname)) {
      return { ok: false, error: 'Viešam serveriui reikia https://. http:// leidžiamas tik vietiniam tinklui (192.168.x.x, 10.x.x.x, Tailscale 100.64.x.x, localhost, *.local).' };
    }
    let path = r.url.pathname.replace(/\/+$/, '');
    if (/\/api$/i.test(path)) path = path.slice(0, -4);
    return { ok: true, value: r.url.origin + path };
  }

  /** Vietinis / privatus adresas (http leidžiamas tik tokiems). */
  function isLocalHost(host) {
    const h = String(host || '').toLowerCase().replace(/^\[|\]$/g, '');
    if (h === 'localhost' || h.endsWith('.localhost') || h.endsWith('.local') || h === '::1') return true;
    const m = h.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
    if (!m) return /^f[cd][0-9a-f]{2}:/.test(h) || /^fe80:/.test(h); // IPv6 ULA / link-local
    const [a, b] = [Number(m[1]), Number(m[2])];
    return a === 127 || a === 10 || (a === 192 && b === 168) || (a === 172 && b >= 16 && b <= 31) ||
      (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254); // + Tailscale CGNAT
  }

  /**
   * Statinių duomenų (katalogo su latest.json) adreso validacija: https, arba http tik
   * localhost / privatiems IP; be kredencialų. Grąžina katalogo URL su „/“ gale.
   */
  function normalizeDataBase(input) {
    const r = parseUrl(input);
    if (r.error === 'empty') return { ok: false, error: 'Įveskite duomenų adresą, pvz. https://vartotojas.github.io/kuro-sargas/data/' };
    if (r.error === 'bad') return { ok: false, error: 'Netinkamas adresas. Pavyzdys: https://vartotojas.github.io/kuro-sargas/data/' };
    if (r.error) return { ok: false, error: r.error };
    const u = r.url;
    if (u.protocol === 'http:' && !isLocalHost(u.hostname)) {
      return { ok: false, error: 'Viešiems adresams reikia https://. http:// leidžiamas tik vietiniam tinklui (192.168.x.x, localhost).' };
    }
    let path = u.pathname.replace(/\/(latest|history|stats)\.json$/i, '/');
    if (!path.endsWith('/')) path += '/';
    return { ok: true, value: u.origin + path };
  }

  function savedValid(key, normalize) {
    const saved = store.get(key, '');
    if (typeof saved !== 'string' || !saved) return '';
    const v = normalize(saved);
    return v.ok ? v.value : '';
  }

  function buildDataUrl() {
    const raw = typeof BUILD.DEFAULT_DATA_URL === 'string' ? BUILD.DEFAULT_DATA_URL : '';
    if (!raw) return '';
    const v = normalizeDataBase(raw);
    return v.ok ? v.value : '';
  }

  function localDataUrl() {
    const loc = window.location;
    if (loc.protocol !== 'http:' && loc.protocol !== 'https:') return '';
    try {
      return new URL('data/', loc.href).href;
    } catch (e) {
      return '';
    }
  }

  async function probe(url, timeoutMs, method) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const resp = await fetch(url, { method: method || 'GET', cache: 'no-cache', credentials: 'omit', signal: ctrl.signal });
      return { ok: resp.ok, status: resp.status, resp };
    } catch (e) {
      return { ok: false, status: 0, network: true };
    } finally {
      clearTimeout(timer);
    }
  }

  /* Dabartinis režimas: {kind: 'api'|'static'|'none', apiBase, dataBase, source} */
  let mode = { kind: 'none', apiBase: '', dataBase: '', source: 'none' };

  /**
   * Režimo parinkimas:
   *  a) vartotojo įvestas FastAPI adresas -> API;
   *  b) puslapis atidarytas iš FastAPI (same-origin /api/status atsako) -> API;
   *  c) statinis: vartotojo dataBase -> DEFAULT_DATA_URL (build_config.js) -> ./data/ (jei yra latest.json);
   *  d) nieko -> 'none' (rodomi nustatymai). Be ryšio – paskutinis žinomas režimas.
   */
  async function resolveMode() {
    const userApi = savedValid('apiBase', normalizeApiBase);
    if (userApi) return setMode({ kind: 'api', apiBase: userApi, dataBase: '', source: 'user' });

    const origin = defaultApiBase();
    let offline = false;
    if (origin) {
      const r = await probe(origin + '/api/status', 4000);
      if (r.ok) {
        let body = null;
        try { body = await r.resp.json(); } catch (e) { body = null; }
        if (body && typeof body.stations === 'number') return setMode({ kind: 'api', apiBase: origin, dataBase: '', source: 'origin' });
      }
      offline = !!r.network;
    }
    const userData = savedValid('dataBase', normalizeDataBase);
    if (userData) return setMode({ kind: 'static', apiBase: '', dataBase: userData, source: 'user' });
    const build = buildDataUrl();
    if (build) return setMode({ kind: 'static', apiBase: '', dataBase: build, source: 'build' });
    const local = localDataUrl();
    if (local) {
      let r = await probe(local + 'latest.json', 4000, 'HEAD');
      if (!r.ok && (r.status === 405 || r.status === 501)) r = await probe(local + 'latest.json', 6000, 'GET');
      if (r.ok) return setMode({ kind: 'static', apiBase: '', dataBase: local, source: 'local' });
      offline = offline || !!r.network;
    }
    const last = store.get('lastMode', null);
    if (offline && last && (last.kind === 'api' || last.kind === 'static')) {
      const lastOk = last.kind === 'api' ? normalizeApiBase(last.apiBase) : normalizeDataBase(last.dataBase);
      if (lastOk.ok) {
        return setMode(last.kind === 'api'
          ? { kind: 'api', apiBase: lastOk.value, dataBase: '', source: last.source || 'origin' }
          : { kind: 'static', apiBase: '', dataBase: lastOk.value, source: last.source || 'local' }, false);
      }
    }
    return setMode({ kind: 'none', apiBase: '', dataBase: '', source: 'none' }, false);
  }

  function setMode(m, persist = true) {
    mode = Object.freeze(Object.assign({}, m));
    if (persist && m.kind !== 'none') store.set('lastMode', { kind: m.kind, apiBase: m.apiBase, dataBase: m.dataBase, source: m.source });
    return mode;
  }

  function modeLabel(m) {
    const x = m || mode;
    if (x.kind === 'api') return x.source === 'user' ? 'Nuosavas serveris (FastAPI)' : 'Serveris (FastAPI, tas pats adresas)';
    if (x.kind === 'static') return x.source === 'user' ? 'Statiniai HTTPS duomenys (nurodyti rankiniu būdu)' : 'Automatinis (HTTPS duomenys)';
    return 'Nenustatyta';
  }

  KS.store = store;
  KS.ApiError = ApiError;
  KS.config = {
    VERSION: '0.7.0',
    REQUEST_TIMEOUT_MS: 10000,
    GEO_TIMEOUT_MS: 10000,
    STATIC_REFRESH_MS: 30 * 60 * 1000,
    get mode() { return mode; },
    /** API adresas tik API režime (kitaip tuščias). */
    get apiBase() { return mode.kind === 'api' ? mode.apiBase : ''; },
    get dataBase() { return mode.kind === 'static' ? mode.dataBase : ''; },
    get savedApiBase() { return savedValid('apiBase', normalizeApiBase); },
    get savedDataBase() { return savedValid('dataBase', normalizeDataBase); },
    get buildDataUrl() { return buildDataUrl(); },
    setApiBase(value) { store.set('apiBase', value); },
    setDataBase(value) { store.set('dataBase', value); },
    resetApiBase() { store.remove('apiBase'); },
    resetDataBase() { store.remove('dataBase'); },
    resolveMode,
    setMode,
    modeLabel,
    defaultApiBase,
    normalizeApiBase,
    normalizeDataBase,
    isLocalHost,
    FUELS: ['95', '98', 'D', 'LPG'],
    get showFuel98() { return store.get('show98', false) === true; },
    setShowFuel98(v) { store.set('show98', !!v); },
    activeFuels() { return this.showFuel98 ? this.FUELS.slice() : ['95', 'D', 'LPG']; },
    STATS_DAYS: [
      { id: 7, label: '7 d.' },
      { id: 30, label: '30 d.' },
      { id: 365, label: '1 m.' },
      { id: 0, label: 'Visi' },
    ],
    RADII: [3, 5, 10, 25],
    SORTS: [
      { id: 'price', label: 'Pigiausios' },
      { id: 'distance', label: 'Artimiausios' },
      { id: 'updated', label: 'Naujausios' },
    ],
    AGES: [
      { id: 1, label: '≤ 1 d.' },
      { id: 3, label: '≤ 3 d.' },
      { id: 0, label: 'Visos' },
    ],
    /* Greitieji miestai – koordinatės kode, geocode nereikia. */
    QUICK_CITIES: [
      { name: 'Vilnius', lat: 54.6872, lon: 25.2797 },
      { name: 'Kaunas', lat: 54.8985, lon: 23.9036 },
      { name: 'Klaipėda', lat: 55.7033, lon: 21.1443 },
      { name: 'Šiauliai', lat: 55.9349, lon: 23.3137 },
      { name: 'Panevėžys', lat: 55.7348, lon: 24.3575 },
    ],
    /* Miestų filtras, jei /api/cities nepasiekiamas. */
    DEFAULT_CITY_FILTER: ['Vilnius', 'Kaunas', 'Klaipėda', 'Šiauliai', 'Panevėžys', 'Alytus',
      'Marijampolė', 'Mažeikiai', 'Jonava', 'Utena', 'Kėdainiai', 'Telšiai'],
    CITY_FILTER_SIZE: 12,
    LT_CENTER: [55.17, 23.88],
    LT_ZOOM: 7,
    /* Lietuvos (su paraštėmis) ribos – koordinatėms validuoti. */
    LT_BOUNDS: { minLat: 53.5, maxLat: 56.8, minLon: 20.5, maxLon: 27.0 },
    PHOTON_URL: 'https://photon.komoot.io/api/',
    PHOTON_BBOX: '20.9,53.8,26.9,56.5',
  };
})();
