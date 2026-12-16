/* Kuro Sargas – API klientas: fetch su 10 s timeout ir offline talpykla localStorage. */
(function () {
  'use strict';
  const KS = (window.KS = window.KS || {});

  class ApiError extends Error {
    /** kind: 'config' | 'network' | 'timeout' | 'http' | 'parse' */
    constructor(message, opts = {}) {
      super(message);
      this.name = 'ApiError';
      this.kind = opts.kind || 'http';
      this.status = opts.status || 0;
      this.retryAfter = opts.retryAfter || null;
    }
  }

  const CACHE_INDEX = 'cacheIndex';
  const CACHE_MAX = 25; // įrašų skaičius – kad neperpildytume localStorage (~5 MB)

  function cacheRead(key) {
    const e = KS.store.get('c:' + key, null);
    return e && typeof e.t === 'number' && e.data && typeof e.data === 'object' ? e : null;
  }

  function cacheWrite(key, data) {
    const entry = { t: Date.now(), data };
    let idx = KS.store.get(CACHE_INDEX, []);
    if (!Array.isArray(idx)) idx = [];
    idx = idx.filter((k) => k !== key);
    idx.push(key);
    while (idx.length > CACHE_MAX) KS.store.remove('c:' + idx.shift());
    if (!KS.store.set('c:' + key, entry)) {
      // Vietos trūksta – išmetami seniausi įrašai ir bandoma dar kartą.
      while (idx.length > 1) KS.store.remove('c:' + idx.shift());
      if (!KS.store.set('c:' + key, entry)) idx = [];
    }
    KS.store.set(CACHE_INDEX, idx);
  }

  function emit(name, detail) {
    document.dispatchEvent(new CustomEvent(name, { detail }));
  }

  async function fetchJson(url, timeoutMs) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      let resp;
      try {
        resp = await fetch(url, {
          signal: ctrl.signal,
          headers: { Accept: 'application/json' },
          cache: 'no-store',
          credentials: 'omit',
          referrerPolicy: 'no-referrer',
        });
      } catch (e) {
        if (e && e.name === 'AbortError') {
          throw new ApiError('Serveris neatsako per ' + Math.round(timeoutMs / 1000) + ' s. Patikrinkite ryšį ir bandykite dar kartą.', { kind: 'timeout' });
        }
        throw new ApiError('Nepavyko prisijungti prie serverio. Patikrinkite interneto ryšį arba serverio adresą nustatymuose (⚙).', { kind: 'network' });
      }
      let body = null;
      try {
        body = await resp.json();
      } catch (e) {
        body = null;
      }
      if (!resp.ok) {
        let msg = body && typeof body.detail === 'string' ? body.detail : 'Serverio klaida (' + resp.status + ').';
        if (resp.status === 404 && !(body && typeof body.detail === 'string')) msg = 'Nerasta (404). Ar teisingas serverio adresas?';
        throw new ApiError(msg, {
          kind: 'http',
          status: resp.status,
          retryAfter: body && typeof body.retry_after === 'number' ? body.retry_after : null,
        });
      }
      if (!body || typeof body !== 'object') {
        throw new ApiError('Serveris grąžino netinkamą atsakymą. Ar tai tikrai Kuro Sargas serveris?', { kind: 'parse' });
      }
      return body;
    } finally {
      clearTimeout(timer);
    }
  }

  function buildUrl(base, path, params) {
    let url = base + path;
    if (params) {
      const qs = new URLSearchParams();
      Object.keys(params).forEach((k) => {
        const v = params[k];
        if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
      });
      const s = qs.toString();
      if (s) url += '?' + s;
    }
    return url;
  }

  function canFallback(err) {
    return err.kind === 'network' || err.kind === 'timeout' || err.kind === 'parse' ||
      (err.kind === 'http' && (err.status >= 500 || err.status === 429));
  }

  /**
   * GET užklausa. Grąžina {data, cached: false} arba, nepavykus prisijungti ir esant
   * talpyklai, {data, cached: true, cachedAt}. opts.cacheKey – talpyklos raktas
   * (numatyta – pilnas kelias su parametrais), opts.cache=false – netalpinti.
   */
  async function get(path, params, opts = {}) {
    const base = KS.config.apiBase;
    const key = opts.cacheKey || buildUrl('', path, params);
    const useCache = opts.cache !== false;
    if (!base) {
      const err = new ApiError('Nenurodytas serverio adresas. Atidarykite nustatymus (⚙) ir įveskite backend adresą.', { kind: 'config' });
      const hit = useCache ? cacheRead(key) : null;
      if (hit) {
        emit('ks:cached', { cachedAt: hit.t, reason: err.message });
        return { data: hit.data, cached: true, cachedAt: hit.t };
      }
      throw err;
    }
    try {
      const data = await fetchJson(buildUrl(base, path, params), opts.timeout || KS.config.REQUEST_TIMEOUT_MS);
      if (useCache) cacheWrite(key, data);
      emit('ks:online', {});
      return { data, cached: false, cachedAt: null };
    } catch (err) {
      if (useCache && err instanceof ApiError && canFallback(err)) {
        const hit = cacheRead(key);
        if (hit) {
          emit('ks:cached', { cachedAt: hit.t, reason: err.message });
          return { data: hit.data, cached: true, cachedAt: hit.t };
        }
      }
      if (err instanceof ApiError && (err.kind === 'network' || err.kind === 'timeout')) emit('ks:offline', { reason: err.message });
      throw err;
    }
  }

  /** Ryšio patikra nustatymuose su konkrečiu (dar neišsaugotu) adresu. */
  function checkStatus(base) {
    return fetchJson(buildUrl(base, '/api/status'), KS.config.REQUEST_TIMEOUT_MS);
  }

  KS.ApiError = ApiError;
  KS.api = {
    get,
    checkStatus,
    nearby: (p) => get('/api/nearby', p, { cacheKey: 'nearby:' + p.fuel + ':' + p.radius_km + ':' + p.sort + ':' + (p.limit || '') }),
    cheapest: (p) => get('/api/cheapest-lt', p),
    cities: () => get('/api/cities', null),
    station: (id) => get('/api/station/' + encodeURIComponent(id), null),
    history: (id, fuel, days) => get('/api/station/' + encodeURIComponent(id) + '/history', { fuel, days }),
    batch: (ids) => get('/api/stations/batch', { ids: ids.join(',') }, { cacheKey: 'favorites' }),
    geocode: (q) => get('/api/geocode', { q }, { cache: false }),
  };
})();
