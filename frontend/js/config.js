/* Kuro Sargas – konfigūracija ir localStorage pagalbinės funkcijos. */
(function () {
  'use strict';
  const KS = (window.KS = window.KS || {});
  const PREFIX = 'ks.';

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

  /**
   * Numatytasis API adresas: jei puslapis atidarytas per http(s) iš backend serverio,
   * naudojamas tas pats origin. Capacitor APK (http://localhost be porto – androidScheme
   * „http“, žr. capacitor.config.json; taip pat https://localhost, capacitor://) ar file://
   * atveju – tuščias (vartotojas turi nurodyti serverį nustatymuose).
   */
  function defaultApiBase() {
    const loc = window.location;
    if (loc.protocol !== 'http:' && loc.protocol !== 'https:') return '';
    if (loc.hostname === 'localhost' && !loc.port) return '';
    return loc.origin;
  }

  /** Vartotojo įvesto adreso validacija: tik http/https, be kredencialų, ? ir #. */
  function normalizeApiBase(input) {
    const s = String(input == null ? '' : input).trim();
    if (!s) return { ok: false, error: 'Įveskite serverio adresą, pvz. http://192.168.1.10:8000' };
    if (s.length > 200) return { ok: false, error: 'Adresas per ilgas.' };
    let u;
    try {
      u = new URL(s);
    } catch (e) {
      return { ok: false, error: 'Netinkamas adresas. Pavyzdys: http://192.168.1.10:8000' };
    }
    if (u.protocol !== 'http:' && u.protocol !== 'https:') {
      return { ok: false, error: 'Leidžiami tik http:// arba https:// adresai.' };
    }
    if (u.username || u.password) return { ok: false, error: 'Adrese negali būti vartotojo vardo ar slaptažodžio.' };
    if (u.search || u.hash) return { ok: false, error: 'Adrese neturi būti „?“ ar „#“ dalies.' };
    let path = u.pathname.replace(/\/+$/, '');
    if (/\/api$/i.test(path)) path = path.slice(0, -4); // „…/api“ – nukerpama
    return { ok: true, value: u.origin + path };
  }

  KS.store = store;
  KS.config = {
    VERSION: '0.4.0',
    REQUEST_TIMEOUT_MS: 10000,
    GEO_TIMEOUT_MS: 10000,
    get apiBase() {
      return this.savedApiBase || defaultApiBase();
    },
    /** Išsaugotas adresas, iš naujo validuotas (localStorage galėjo būti pakeistas). */
    get savedApiBase() {
      const saved = store.get('apiBase', '');
      if (typeof saved !== 'string' || !saved) return '';
      const v = normalizeApiBase(saved);
      return v.ok ? v.value : '';
    },
    setApiBase(value) {
      store.set('apiBase', value);
    },
    resetApiBase() {
      store.remove('apiBase');
    },
    defaultApiBase,
    normalizeApiBase,
    FUELS: ['95', '98', 'D', 'LPG'],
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
  };
})();
