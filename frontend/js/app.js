/* Kuro Sargas – programėlės logika (skirtukai, būsena, detalus langas, nustatymai). */
(function () {
  'use strict';
  const KS = (window.KS = window.KS || {});
  const { el, clear, $, toast } = KS.ui;
  const ui = KS.ui;
  const fmt = KS.fmt;
  const cfg = KS.config;
  const store = KS.store;

  /* ---------------------------------------------------------------- Būsena */
  const TABS = ['nearby', 'map', 'cheapest', 'favorites'];
  const pick = (v, allowed, def) => (allowed.indexOf(v) !== -1 ? v : def);
  const EV_POWER_OPTS = [
    { id: 'all', label: 'Visi', aria: 'Visos galios' },
    { id: 'AC', label: 'AC ≤22 kW', aria: 'AC iki 22 kW' },
    { id: 'DC', label: 'DC', aria: 'DC greitieji' },
    { id: 'HPC', label: 'HPC 150+', aria: 'HPC nuo 150 kW' },
  ];
  const EV_CONN_OPTS = [
    { id: 'all', label: 'Visi', aria: 'Visos jungtys' },
    { id: 'CCS2', label: 'CCS2' },
    { id: 'TYPE2', label: 'Type 2' },
    { id: 'CHADEMO', label: 'CHAdeMO' },
  ];
  const EV_SORTS = [
    { id: 'price', label: 'Pigiausios' },
    { id: 'distance', label: 'Artimiausios' },
    { id: 'power', label: 'Galingiausios' },
  ];
  const EV_SOURCE_URL = 'https://ev.vialietuva.lt';

  const state = {
    tab: pick(store.get('tab', 'nearby'), TABS, 'nearby'),
    fuel: pick(store.get('fuel', 'D'), cfg.activeFuels(), 'D'),
    radius: pick(store.get('radius', 5), cfg.RADII, 5),
    sort: pick(store.get('sort', 'price'), cfg.SORTS.map((s) => s.id), 'price'),
    cheapAge: pick(store.get('cheapAge', 3), cfg.AGES.map((a) => a.id), 3),
    cheapCity: typeof store.get('cheapCity', '') === 'string' ? store.get('cheapCity', '').slice(0, 60) : '',
    statsDays: pick(store.get('statsDays', 30), cfg.STATS_DAYS.map((d) => d.id), 30),
    histDays: pick(store.get('histDays', 7), [7, 30], 7),
    theme: pick(store.get('theme', 'auto'), ['auto', 'light', 'dark'], 'auto'),
    loc: validLoc(store.get('loc', null)),
    // EV režimas (⚡ EV kuro juostoje). state.fuel lieka paskutinė degalų rūšis.
    ev: store.get('evMode', false) === true,
    evPower: pick(store.get('evPower', 'all'), EV_POWER_OPTS.map((o) => o.id), 'all'),
    evConn: pick(store.get('evConn', 'all'), EV_CONN_OPTS.map((o) => o.id), 'all'),
    evAvail: store.get('evAvail', false) === true,
    evSort: pick(store.get('evSort', 'price'), EV_SORTS.map((o) => o.id), 'price'),
  };
  const dirty = { nearby: true, map: true, cheapest: true, favorites: true };
  const seq = { nearby: 0, map: 0, cheapest: 0, stats: 0, favorites: 0, geo: 0, hist: 0 };
  const scrollPos = {};
  const segs = {};
  let hiddenAt = null;

  function validLoc(l) {
    if (!l || typeof l !== 'object') return null;
    const lat = Number(l.lat);
    const lon = Number(l.lon);
    if (!Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) return null;
    return {
      lat, lon,
      label: typeof l.label === 'string' ? l.label.slice(0, 120) : 'Pasirinkta vieta',
      src: typeof l.src === 'string' ? l.src : 'city',
      acc: fmt.num(l.acc),
    };
  }

  function distanceTo(s) {
    // Visada nuo vartotojo vietos (ne nuo „Ieškoti šioje vietoje“ centro).
    if (state.loc && fmt.num(s.lat) !== null && fmt.num(s.lon) !== null) {
      return fmt.haversineKm(state.loc.lat, state.loc.lon, s.lat, s.lon);
    }
    return state.loc ? null : fmt.num(s.distance_km);
  }

  /* ---------------------------------------------------------------- Tema */
  const THEME_LABEL = { auto: 'automatinis', light: 'šviesus', dark: 'tamsus' };
  const THEME_ICON = { auto: 'auto', light: 'sun', dark: 'moon' };
  const darkMq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

  function applyTheme(theme, persist) {
    state.theme = theme;
    if (persist) store.set('theme', theme);
    const root = document.documentElement;
    if (theme === 'auto') root.removeAttribute('data-theme'); else root.setAttribute('data-theme', theme);
    const dark = theme === 'dark' || (theme === 'auto' && darkMq && darkMq.matches);
    $('meta-theme-color').setAttribute('content', dark ? '#12161c' : '#ffffff');
    const btn = $('btn-theme');
    const holder = btn.querySelector('.theme-icon');
    clear(holder);
    holder.appendChild(ui.icon(THEME_ICON[theme]));
    btn.setAttribute('aria-label', 'Spalvų režimas: ' + THEME_LABEL[theme] + '. Paspauskite, kad pakeistumėte.');
    btn.title = 'Spalvų režimas: ' + THEME_LABEL[theme];
  }

  function cycleTheme() {
    const next = { auto: 'light', light: 'dark', dark: 'auto' }[state.theme];
    applyTheme(next, true);
    toast('Spalvų režimas: ' + THEME_LABEL[next]);
  }

  /* ------------------------------------------------------------ Skirtukai */
  function showTab(tab, opts = {}) {
    if (TABS.indexOf(tab) === -1) tab = 'nearby';
    const main = $('main');
    if (state.tab && !opts.initial) scrollPos[state.tab] = main.scrollTop;
    state.tab = tab;
    store.set('tab', tab);
    document.querySelectorAll('.panel').forEach((p) => { p.hidden = p.dataset.tab !== tab; });
    document.querySelectorAll('.nav-btn').forEach((b) => {
      if (b.dataset.tab === tab) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
    });
    main.classList.toggle('map-mode', tab === 'map');
    main.scrollTop = scrollPos[tab] || 0;
    if (tab === 'map') enterMap();
    else if (dirty[tab]) loaders[tab]();
  }

  const loaders = {
    nearby: () => loadNearby(),
    map: () => loadMap(true),
    cheapest: () => loadCheapest(),
    favorites: () => loadFavorites(),
  };

  function markAllDirty() {
    TABS.forEach((t) => { dirty[t] = true; });
  }

  function reloadCurrent() {
    markAllDirty();
    if (state.tab === 'map') loadMap(false); else loaders[state.tab]();
  }

  /* ------------------------------------------------------- Kuro pasirinkimas */
  function fuelOpts() {
    const fuels = cfg.activeFuels();
    if (state.fuel === '98' && fuels.indexOf('98') === -1) fuels.splice(1, 0, '98');
    const opts = fuels.map((f) => ({ id: f, label: f, aria: fmt.fuelName(f) }));
    opts.push({ id: 'EV', label: '⚡ EV', aria: 'Elektromobilių įkrovimas' });
    return opts;
  }

  const curFuelId = () => (state.ev ? 'EV' : state.fuel);

  /** Perjungia EV / degalų kontekstinius valdiklius (CSS klasės .ev-only / .fuel-only). */
  function applyEvMode() {
    document.body.classList.toggle('ev-mode', state.ev);
    $('cheapest-title').textContent = state.ev ? 'Pigiausia Lietuvoje · TOP 10 · ⚡ EV' : 'Pigiausia Lietuvoje · TOP 10';
    $('map').setAttribute('aria-label', state.ev ? 'Įkrovimo stotelių žemėlapis' : 'Degalinių žemėlapis');
  }

  function buildFuelSegs() {
    const opts = fuelOpts();
    const cur = curFuelId();
    segs.fuel = ui.segmented($('fuel-seg'), opts, cur, setFuel);
    segs.mapFuel = ui.segmented($('map-fuel-seg'), opts, cur, setFuel);
    segs.cheapFuel = ui.segmented($('cheap-fuel-seg'), opts, cur, setFuel);
    segs.favFuel = ui.segmented($('fav-fuel-seg'), opts, cur, setFuel);
  }

  function setShow98(enabled) {
    cfg.setShowFuel98(enabled);
    if (!enabled && state.fuel === '98') {
      state.fuel = 'D';
      store.set('fuel', 'D');
      markAllDirty();
    }
    buildFuelSegs();
    toast(enabled ? '98 benzinas įjungtas kaip papildoma opcija' : '98 benzinas paslėptas');
    if (state.tab === 'map') loadMap(false); else loaders[state.tab]();
  }

  function setFuel(f) {
    if (curFuelId() === f) return;
    if (f === 'EV') {
      state.ev = true;
      store.set('evMode', true);
    } else {
      state.ev = false;
      store.set('evMode', false);
      state.fuel = f;
      store.set('fuel', f);
    }
    applyEvMode();
    ['fuel', 'mapFuel', 'cheapFuel', 'favFuel'].forEach((k) => segs[k] && segs[k].set(f));
    markAllDirty();
    if (f === '98') toast('98 benzino kainų šaltinis (ENA) neteikia');
    if (state.tab === 'map') loadMap(false); else loaders[state.tab]();
  }

  /* ---- EV filtrai (bendri: Artimiausios, Žemėlapis, Pigiausia LT) ---- */
  function evFiltersChanged() {
    markAllDirty();
    if (state.tab === 'map') loadMap(false); else loaders[state.tab]();
  }

  function setEvPower(v) {
    state.evPower = v;
    store.set('evPower', v);
    ['evPower', 'evCheapPower', 'evMapPower'].forEach((k) => segs[k] && segs[k].set(v));
    evFiltersChanged();
  }

  function setEvConn(v) {
    state.evConn = v;
    store.set('evConn', v);
    ['evConn', 'evCheapConn'].forEach((k) => segs[k] && segs[k].set(v));
    evFiltersChanged();
  }

  function setEvAvail(on) {
    state.evAvail = on;
    store.set('evAvail', on);
    $('ev-avail-btn').setAttribute('aria-checked', on ? 'true' : 'false');
    evFiltersChanged();
  }

  function initEvFilters() {
    segs.evPower = ui.segmented($('ev-power-seg'), EV_POWER_OPTS, state.evPower, setEvPower);
    segs.evCheapPower = ui.segmented($('ev-cheap-power-seg'), EV_POWER_OPTS, state.evPower, setEvPower);
    segs.evMapPower = ui.segmented($('map-ev-power-seg'), EV_POWER_OPTS, state.evPower, setEvPower);
    segs.evConn = ui.segmented($('ev-conn-seg'), EV_CONN_OPTS, state.evConn, setEvConn);
    segs.evCheapConn = ui.segmented($('ev-cheap-conn-seg'), EV_CONN_OPTS, state.evConn, setEvConn);
    segs.evSort = ui.segmented($('ev-sort-seg'), EV_SORTS, state.evSort, (v) => {
      state.evSort = v;
      store.set('evSort', v);
      dirty.nearby = true;
      loadNearby();
    });
    const btn = $('ev-avail-btn');
    btn.setAttribute('aria-checked', state.evAvail ? 'true' : 'false');
    btn.addEventListener('click', () => setEvAvail(btn.getAttribute('aria-checked') !== 'true'));
  }

  function evFiltersActive() {
    return state.evPower !== 'all' || state.evConn !== 'all' || state.evAvail;
  }

  function resetEvFilters() {
    state.evPower = 'all';
    state.evConn = 'all';
    state.evAvail = false;
    store.set('evPower', 'all');
    store.set('evConn', 'all');
    store.set('evAvail', false);
    ['evPower', 'evCheapPower', 'evMapPower'].forEach((k) => segs[k] && segs[k].set('all'));
    ['evConn', 'evCheapConn'].forEach((k) => segs[k] && segs[k].set('all'));
    $('ev-avail-btn').setAttribute('aria-checked', 'false');
    evFiltersChanged();
  }

  /* --------------------------------------------------------------- Vieta */
  function setLoc(loc, opts = {}) {
    state.loc = validLoc(loc);
    if (opts.persist !== false) store.set('loc', state.loc);
    renderLocLabel();
    markAllDirty();
    if (KS.map.ready && state.loc) {
      if (state.loc.src === 'gps') KS.map.setMe(state.loc.lat, state.loc.lon, state.loc.acc);
      else KS.map.clearMe();
    }
    if (state.tab === 'map') loadMap(true);
    else loaders[state.tab]();
  }

  function renderLocLabel(extra) {
    const node = $('loc-label');
    clear(node);
    if (!state.loc) {
      node.textContent = 'Vieta nepasirinkta';
      return;
    }
    let label = state.loc.label;
    if (state.loc.src === 'gps' && fmt.num(state.loc.acc) !== null) label += ' (±' + Math.round(state.loc.acc) + ' m)';
    node.append(el('span', { class: 'muted', text: 'Ieškoma šalia: ' }), el('strong', { text: label }));
    if (extra) node.append(el('span', { class: 'warn-text', text: ' · ' + extra }));
  }

  function geoErrorText(err) {
    if (!err) return 'Nepavyko nustatyti vietos.';
    if (err.code === 1) return 'Vietos nustatymas atmestas. Leiskite programėlei naudoti vietą (telefono nustatymai → Programos → Leidimai) arba pasirinkite miestą / įveskite adresą.';
    if (err.code === 2) return 'Nepavyko nustatyti vietos. Ar įjungtas GPS? Pabandykite dar kartą arba pasirinkite miestą.';
    if (err.code === 3) return 'Vietos nustatymas užtruko per ilgai (10 s). Pabandykite dar kartą arba pasirinkite miestą.';
    return 'Nepavyko nustatyti vietos.';
  }

  function locate() {
    return new Promise((resolve, reject) => {
      if (!('geolocation' in navigator)) {
        reject(new Error('Šis įrenginys nepalaiko vietos nustatymo. Pasirinkite miestą arba įveskite adresą.'));
        return;
      }
      if (window.isSecureContext === false) {
        reject(new Error('Vietos nustatymas veikia tik programėlėje arba per https:// adresą. Pasirinkite miestą arba įveskite adresą.'));
        return;
      }
      const fail = (err) => reject(new Error(geoErrorText(err)));
      navigator.geolocation.getCurrentPosition(
        (pos) => resolve(pos.coords),
        (err) => {
          // Nėra GPS signalo / baigėsi laikas – vienas bandymas su tinklo vieta.
          if (err && (err.code === 2 || err.code === 3)) {
            navigator.geolocation.getCurrentPosition((pos) => resolve(pos.coords), fail,
              { enableHighAccuracy: false, maximumAge: 300000, timeout: 8000 });
          } else {
            fail(err);
          }
        },
        { enableHighAccuracy: true, timeout: cfg.GEO_TIMEOUT_MS, maximumAge: 60000 });
    });
  }

  async function useGps(button) {
    const btns = [$('btn-gps'), $('btn-map-locate')];
    btns.forEach((b) => { b.disabled = true; b.classList.add('busy'); });
    const prev = $('btn-gps').lastChild.textContent;
    $('btn-gps').lastChild.textContent = ' Nustatoma vieta…';
    showLocError(null);
    try {
      const c = await locate();
      setLoc({ lat: c.latitude, lon: c.longitude, label: 'Mano vieta', src: 'gps', acc: c.accuracy });
    } catch (e) {
      showLocError(e.message);
      toast('Vieta nenustatyta');
    } finally {
      btns.forEach((b) => { b.disabled = false; b.classList.remove('busy'); });
      $('btn-gps').lastChild.textContent = prev;
      if (button) button.blur();
    }
  }

  function showLocError(msg) {
    let box = $('loc-error');
    if (!msg) {
      if (box) box.remove();
      return;
    }
    if (!box) {
      box = el('p', { class: 'inline-error', attrs: { id: 'loc-error', role: 'alert' } });
      $('loc-label').before(box);
    }
    box.textContent = msg;
    if (state.tab === 'map') showMapHint(msg);
  }

  /* -------------------------------------------------------- Adreso paieška */
  let lastQuery = '';

  function hideSuggest() {
    const box = $('search-suggest');
    clear(box);
    box.hidden = true;
  }

  /** Pasiūlymų sąrašas po paieškos lauku. items: [{label, sub, lat, lon, src}] */
  function showSuggest(items, title) {
    const box = $('search-suggest');
    clear(box);
    if (!items.length) { box.hidden = true; return; }
    if (title) box.appendChild(el('p', { class: 'suggest-title', text: title }));
    items.forEach((it) => {
      box.appendChild(el('button', {
        class: 'suggest-item', attrs: { type: 'button' },
        on: {
          click: () => {
            hideSuggest();
            $('search-input').value = it.label;
            lastQuery = it.label;
            showLocError(null);
            setLoc({ lat: it.lat, lon: it.lon, label: it.label.slice(0, 80), src: it.src });
          },
        },
      }, el('span', { class: 'suggest-label', text: it.label }), it.sub ? el('span', { class: 'suggest-sub', text: it.sub }) : null));
    });
    box.hidden = false;
  }

  /** 1 lygis (statinis režimas): miestai iš latest.json – lokaliai, be tinklo užklausų. */
  function citySuggestions(q) {
    return KS.api.searchCities(q).map((c) => ({
      label: c.name, sub: fmt.count(c.station_count, 'degalinė', 'degalinės', 'degalinių'), lat: c.lat, lon: c.lon, src: 'city',
    }));
  }

  async function runSearch(q) {
    q = q.trim();
    if (q.length < 2) {
      showLocError('Įveskite bent 2 simbolius (pvz. „Gedimino pr. 1, Vilnius“).');
      return;
    }
    lastQuery = q;
    hideSuggest();
    showLocError(null);
    // Tikslus miesto pavadinimas – be tinklo (veikia ir be ryšio).
    const city = KS.api.exactCity(q);
    if (city) {
      setLoc({ lat: city.lat, lon: city.lon, label: city.name, src: 'city' });
      return;
    }
    const my = ++seq.geo;
    const btn = $('search-btn');
    btn.disabled = true;
    btn.textContent = 'Ieškoma…';
    try {
      const res = await KS.api.geocode(q);
      if (my !== seq.geo) return;
      const ok = (Array.isArray(res) ? res : []).filter((r) => fmt.num(r.lat) !== null && fmt.num(r.lon) !== null);
      if (!ok.length) throw new Error('Adresas nerastas.');
      if (ok.length === 1) {
        // API režime rodomas įvestas tekstas (Nominatim display_name prasideda namo numeriu).
        const label = KS.api.mode === 'api' ? q : ok[0].label;
        setLoc({ lat: ok[0].lat, lon: ok[0].lon, label: String(label).slice(0, 80), src: 'search' });
      } else {
        showSuggest(ok.map((r) => ({ label: r.label, lat: r.lat, lon: r.lon, src: 'search' })), 'Pasirinkite adresą:');
      }
    } catch (e) {
      if (my !== seq.geo) return;
      const cities = citySuggestions(q);
      showLocError(e.message || 'Paieška nepavyko.');
      if (cities.length) showSuggest(cities, 'Gal ieškote miesto?');
    } finally {
      if (my === seq.geo) {
        btn.disabled = false;
        btn.textContent = 'Ieškoti';
      }
    }
  }

  function initSearch() {
    // Tinklo paieška – tik Enter / „Ieškoti“ (Nominatim / Photon naudojimo politika draudžia
    // autocomplete). Rašant rodomi tik LOKALŪS miestų pasiūlymai (statiniame režime).
    const input = $('search-input');
    input.addEventListener('input', () => {
      const q = input.value.trim();
      if (q.length < 2) { hideSuggest(); return; }
      showSuggest(citySuggestions(q));
    });
    input.addEventListener('keydown', (e) => { if (e.key === 'Escape') hideSuggest(); });
    $('search-form').addEventListener('submit', (e) => {
      e.preventDefault();
      input.blur(); // paslepia klaviatūrą
      runSearch(input.value);
    });
  }

  /* --------------------------------------------------------- Artimiausios */
  function renderCityChips() {
    const box = $('city-chips');
    clear(box);
    cfg.QUICK_CITIES.forEach((c) => {
      box.appendChild(el('button', {
        class: 'chip', text: c.name, attrs: { type: 'button' },
        on: { click: () => { $('search-input').value = ''; lastQuery = ''; hideSuggest(); showLocError(null); setLoc({ lat: c.lat, lon: c.lon, label: c.name, src: 'city' }); } },
      }));
    });
  }

  function cheapestSet(stations, fuel) {
    const priced = stations.filter((s) => fmt.priceOf(s, fuel));
    if (priced.length < 2) return () => false;
    const min = Math.min(...priced.map((s) => fmt.priceOf(s, fuel).price));
    return (s) => { const p = fmt.priceOf(s, fuel); return !!p && Math.abs(p.price - min) < 0.0005; };
  }

  function fuel98Block(onPick) {
    return el('div', { class: 'note-wrap' }, ui.no98Note(),
      el('div', { class: 'state-actions' },
        ['95', 'D', 'LPG'].map((f) => el('button', {
          class: 'btn btn-secondary', text: 'Rodyti ' + f, attrs: { type: 'button' },
          on: { click: () => (onPick || setFuel)(f) },
        }))));
  }

  async function loadNearby() {
    dirty.nearby = false;
    const list = $('nearby-list');
    const summary = $('nearby-summary');
    clear(summary);
    clear(list);
    if (!state.loc) {
      list.appendChild(ui.emptyState('Pasirinkite vietą',
        'Paspauskite „📍 Mano vieta“, pasirinkite miestą arba įveskite adresą – parodysime artimiausias degalines ir jų kainas.', null, 'info'));
      return;
    }
    if (state.ev) { loadEvNearby(); return; }
    if (state.fuel === '98') {
      list.appendChild(fuel98Block());
      return;
    }
    const my = ++seq.nearby;
    list.appendChild(ui.skeletonList(4));
    summary.textContent = 'Ieškoma degalinių…';
    const loc = state.loc;
    try {
      const r = await KS.api.nearby({ lat: loc.lat, lon: loc.lon, radius_km: state.radius, fuel: state.fuel, sort: state.sort, limit: 60 });
      if (my !== seq.nearby) return;
      const d = r.data;
      const stations = Array.isArray(d.stations) ? d.stations : [];
      clear(list);
      clear(summary);
      let elsewhere = false;
      if (r.cached && fmt.num(d.lat) !== null) {
        const off = fmt.haversineKm(loc.lat, loc.lon, d.lat, d.lon);
        elsewhere = off !== null && off > 1;
      }
      renderLocLabel(elsewhere ? 'rodoma paskutinė išsaugota paieška' : null);
      if (!stations.length) {
        list.appendChild(ui.emptyState('Šalia degalinių nerasta',
          'Per ' + state.radius + ' km degalinių nėra. Padidinkite spindulį arba pasirinkite kitą vietą.', state.radius < 25 ? [
            el('button', { class: 'btn btn-primary', text: 'Ieškoti 25 km spinduliu', attrs: { type: 'button' }, on: { click: () => setRadius(25) } }),
          ] : null, 'info'));
        return;
      }
      const priced = stations.filter((s) => fmt.priceOf(s, state.fuel));
      const isCheap = cheapestSet(stations, state.fuel);
      const total = fmt.num(d.total) !== null ? d.total : stations.length;
      summary.append(el('span', { text: fmt.count(total, 'degalinė', 'degalinės', 'degalinių') + ' per ' + state.radius + ' km' }));
      if (priced.length) {
        const min = Math.min(...priced.map((s) => fmt.priceOf(s, state.fuel).price));
        summary.append(el('span', { class: 'sum-sep', text: ' · ' }),
          el('span', { text: fmt.fuelShort(state.fuel) + ' nuo ' }), el('strong', { text: fmt.price(min) }));
      }
      if (r.cached) summary.append(el('span', { class: 'cached-tag', text: 'išsaugota ' + fmt.ago(r.cachedAt) }));
      let unpricedHeader = false;
      stations.forEach((s) => {
        const hasPrice = !!fmt.priceOf(s, state.fuel);
        if (!hasPrice && !unpricedHeader && priced.length) {
          unpricedHeader = true;
          list.appendChild(el('h3', { class: 'list-divider', text: 'Be ' + fmt.fuelShort(state.fuel) + ' kainos' }));
        }
        list.appendChild(ui.stationCard(s, { fuel: state.fuel, distanceKm: distanceTo(s), cheapest: isCheap(s), onOpen: openStation }));
      });
      if (!priced.length) {
        list.prepend(el('p', { class: 'inline-note', text: 'Šalia esančios degalinės ' + fmt.fuelName(state.fuel) + ' kainų nepateikia. Pabandykite kitą kuro rūšį arba didesnį spindulį.' }));
      }
    } catch (e) {
      if (my !== seq.nearby) return;
      clear(list);
      clear(summary);
      dirty.nearby = true;
      list.appendChild(ui.errorState(e, () => loadNearby()));
    }
  }

  function setRadius(r) {
    state.radius = r;
    store.set('radius', r);
    if (segs.radius) segs.radius.set(r);
    dirty.map = true;
    loadNearby();
  }

  /* ------------------------------------------------------------ Žemėlapis */
  function showMapHint(msg) {
    const h = $('map-hint');
    if (!msg) {
      h.hidden = true;
      h.textContent = '';
      return;
    }
    h.textContent = msg;
    h.hidden = false;
  }

  function enterMap() {
    if (!KS.map.available()) {
      showMapHint('Žemėlapio biblioteka neįkelta. Perkraukite programėlę.');
      return;
    }
    const first = !KS.map.ready;
    KS.map.ensure();
    setTimeout(() => KS.map.invalidate(), 0);
    if (first) {
      KS.map.onSelect(openMapSummary);
      KS.map.onMove(({ far, zoomOk }) => { $('btn-map-search-here').hidden = !(far && zoomOk); });
      if (state.loc && state.loc.src === 'gps') KS.map.setMe(state.loc.lat, state.loc.lon, state.loc.acc);
    }
    if (dirty.map || first) loadMap(true);
  }

  async function loadMap(fit, at) {
    dirty.map = false;
    if (state.tab !== 'map') { dirty.map = true; return; }
    if (!KS.map.available()) return;
    KS.map.ensure();
    const center = at || (state.loc ? { lat: state.loc.lat, lon: state.loc.lon } : null);
    $('btn-map-search-here').hidden = true;
    if (!center) {
      showMapHint('Paspauskite ◎ (Mano vieta) arba priartinkite norimą vietą ir spauskite „Ieškoti šioje vietoje“.');
      if (state.ev) KS.map.renderEv([], {}); else KS.map.render([], { fuel: state.fuel });
      return;
    }
    if (state.ev) { loadEvMap(center, fit); return; }
    if (state.fuel === '98') {
      showMapHint('98 benzino kainų šaltinis (Lietuvos energetikos agentūra) neteikia. Pasirinkite 95, D arba LPG.');
      KS.map.render([], { fuel: state.fuel, center: [center.lat, center.lon], radius: state.radius, fit });
      return;
    }
    const my = ++seq.map;
    showMapHint('Kraunamos degalinės…');
    try {
      const r = await KS.api.nearby({ lat: center.lat, lon: center.lon, radius_km: state.radius, fuel: state.fuel, sort: 'price', limit: 200 });
      if (my !== seq.map) return;
      const stations = Array.isArray(r.data.stations) ? r.data.stations : [];
      const c = r.cached && fmt.num(r.data.lat) !== null ? { lat: r.data.lat, lon: r.data.lon } : center;
      KS.map.render(stations, { fuel: state.fuel, center: [c.lat, c.lon], radius: state.radius, fit: fit || r.cached });
      if (!stations.length) showMapHint('Per ' + state.radius + ' km degalinių nerasta. Padidinkite spindulį skirtuke „Artimiausios“.');
      else if (r.cached) showMapHint('Rodomi išsaugoti duomenys (' + fmt.ago(r.cachedAt) + ').');
      else showMapHint(null);
    } catch (e) {
      if (my !== seq.map) return;
      dirty.map = true;
      showMapHint(e.message);
    }
  }

  function navLinks(s) {
    const lat = s.lat;
    const lon = s.lon;
    if (typeof lat !== 'number' || typeof lon !== 'number' || !Number.isFinite(lat) || !Number.isFinite(lon) ||
      Math.abs(lat) > 90 || Math.abs(lon) > 180) return null;
    const ll = encodeURIComponent(lat.toFixed(6)) + ',' + encodeURIComponent(lon.toFixed(6));
    return {
      waze: 'https://waze.com/ul?ll=' + ll + '&navigate=yes',
      gmaps: 'https://www.google.com/maps/dir/?api=1&destination=' + ll,
    };
  }

  function navButtons(s, compact) {
    const links = navLinks(s);
    if (!links) return el('p', { class: 'muted small', text: 'Koordinatės nežinomos – navigacija negalima.' });
    return el('div', { class: 'nav-actions' + (compact ? ' compact' : '') },
      el('a', { class: 'btn btn-nav waze', text: 'Waze', attrs: { href: links.waze, target: '_blank', rel: 'noopener noreferrer', 'aria-label': 'Vykti su Waze' } }),
      el('a', { class: 'btn btn-nav gmaps', text: 'Google Maps', attrs: { href: links.gmaps, target: '_blank', rel: 'noopener noreferrer', 'aria-label': 'Vykti su Google Maps' } }));
  }

  function openMapSummary(s) {
    if (s && typeof s.power_class === 'string') { openEvMapSummary(s); return; }
    const p = fmt.priceOf(s, state.fuel);
    const dist = distanceTo(s);
    const addr = fmt.stationAddress(s);
    const box = el('div', { class: 'sheet-summary' },
      el('div', { class: 'sheet-head' },
        el('div', { class: 'sheet-titles' },
          el('h2', { class: 'sheet-title', text: fmt.stationTitle(s), attrs: { id: 'sheet-title' } }),
          addr ? el('p', { class: 'sheet-sub', text: addr }) : null),
        ui.favButton(s, 'in-sheet')),
      el('div', { class: 'sum-price-row' },
        el('span', { class: 'fuel-tag', text: fmt.fuelShort(state.fuel) }),
        p ? el('span', { class: 'price-big', text: fmt.price(p.price) }) : el('span', { class: 'price-none', text: state.fuel + ' – nėra duomenų' }),
        p ? ui.diffBadge(p) : null,
        dist !== null ? el('span', { class: 'dist' }, ui.icon('pin', 'icon-sm'), fmt.distance(dist)) : null),
      p ? ui.freshBadge(p) : null,
      el('div', { class: 'sum-actions' },
        el('button', { class: 'btn btn-primary', text: 'Daugiau', attrs: { type: 'button' }, on: { click: () => openStation(s) } }),
        navButtons(s, true)));
    ui.openSheet(box, { compact: true, label: fmt.stationTitle(s) });
  }

  /* -------------------------------------------------------- Pigiausia LT */
  async function loadCities() {
    const sel = $('city-select');
    let names = cfg.DEFAULT_CITY_FILTER.slice();
    try {
      const r = await KS.api.cities();
      const list = Array.isArray(r.data.cities) ? r.data.cities : [];
      const top = list.filter((c) => c && typeof c.city === 'string' && c.city.trim())
        .slice(0, cfg.CITY_FILTER_SIZE).map((c) => c.city.trim());
      if (top.length >= 3) names = top;
    } catch (e) { /* numatytas sąrašas */ }
    if (state.cheapCity && names.indexOf(state.cheapCity) === -1) names.push(state.cheapCity);
    clear(sel);
    sel.appendChild(el('option', { text: 'Visa Lietuva', attrs: { value: '' } }));
    names.forEach((n) => sel.appendChild(el('option', { text: n, attrs: { value: n } })));
    sel.value = state.cheapCity;
  }

  function statsWhere(station, city) {
    return [city, station].filter(Boolean).join(' · ') || 'Lietuva';
  }

  async function loadDailyStats() {
    const box = $('lt-stats');
    if (!box) return;
    clear(box);
    if (state.fuel === '98') {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    const my = ++seq.stats;
    box.appendChild(el('div', { class: 'sk sk-title', attrs: { 'aria-hidden': 'true' } }));
    try {
      const r = await KS.api.dailyStats(state.fuel, state.statsDays);
      if (my !== seq.stats) return;
      const d = r.data;
      clear(box);
      const latest = d && d.latest;
      if (!latest) {
        box.hidden = true;
        return;
      }

      const periodSeg = el('div', { class: 'seg seg-sm stats-days', attrs: { role: 'radiogroup', 'aria-label': 'Statistikos laikotarpis' } });
      ui.segmented(periodSeg, cfg.STATS_DAYS, state.statsDays, (v) => {
        state.statsDays = v;
        store.set('statsDays', v);
        loadDailyStats();
      });

      const head = el('div', { class: 'stats-head' },
        el('div', { class: 'stats-titles' },
          el('h3', { class: 'stats-title', text: 'Lietuvos statistika · ' + fmt.fuelShort(state.fuel) }),
          el('span', { class: 'stats-sub', text: latest.date + ' · ' + fmt.count(latest.station_count || 0, 'degalinė', 'degalinės', 'degalinių') })),
        periodSeg);

      const kpis = el('div', { class: 'stats-kpis' },
        el('div', { class: 'stats-kpi kpi-min' },
          el('span', { class: 'kpi-label', text: 'Žemiausia' }),
          el('strong', { class: 'kpi-val', text: fmt.price(latest.min_price) }),
          el('span', { class: 'kpi-meta', text: statsWhere(latest.min_station, latest.min_city) })),
        el('div', { class: 'stats-kpi kpi-avg' },
          el('span', { class: 'kpi-label', text: 'Vidurkis' }),
          el('strong', { class: 'kpi-val', text: fmt.price(latest.avg_price) }),
          el('span', { class: 'kpi-meta', text: latest.median_price ? 'mediana ' + fmt.price(latest.median_price) : 'Lietuva' })),
        el('div', { class: 'stats-kpi kpi-max' },
          el('span', { class: 'kpi-label', text: 'Aukščiausia' }),
          el('strong', { class: 'kpi-val', text: fmt.price(latest.max_price) }),
          el('span', { class: 'kpi-meta', text: statsWhere(latest.max_station, latest.max_city) })));

      const spread = fmt.num(latest.spread);
      const spreadRow = spread !== null && spread > 0 ? el('p', {
        class: 'stats-spread',
        text: 'Skirtumas šiandien: ' + Math.round(spread * 100) + ' ct/l (' + fmt.price(spread) + ')',
      }) : null;

      box.append(head, kpis, spreadRow);

      const chart = d.enough_data ? ui.dailyStatsChart(d) : null;
      if (chart) {
        box.appendChild(chart);
        box.appendChild(el('div', { class: 'stats-legend' },
          el('span', { class: 'st-lg st-lg-min' }, el('i', { attrs: { 'aria-hidden': 'true' } }), 'Žemiausia'),
          el('span', { class: 'st-lg st-lg-avg' }, el('i', { attrs: { 'aria-hidden': 'true' } }), 'Vidurkis'),
          el('span', { class: 'st-lg st-lg-max' }, el('i', { attrs: { 'aria-hidden': 'true' } }), 'Aukščiausia'),
          el('span', { class: 'st-lg-days', text: fmt.count(d.count, 'diena', 'dienos', 'dienų') })));
      } else {
        box.appendChild(el('p', {
          class: 'stats-note',
          text: 'Kasdienė min / vid. / maks. statistika pradėta kaupti šiandien – kainų kreivė atsiras sukauptus bent 2 dienas.',
        }));
      }
    } catch (e) {
      if (my !== seq.stats) return;
      clear(box);
      box.hidden = true;
    }
  }

  async function loadCheapest() {
    dirty.cheapest = false;
    const list = $('cheapest-list');
    const summary = $('cheapest-summary');
    clear(list);
    clear(summary);
    if (state.ev) {
      loadEvStats();
      loadEvCheapest();
      return;
    }
    loadDailyStats();
    if (state.fuel === '98') {
      list.appendChild(fuel98Block());
      return;
    }
    const my = ++seq.cheapest;
    list.appendChild(ui.skeletonList(4));
    try {
      const r = await KS.api.cheapest({ fuel: state.fuel, limit: 10, max_age_days: state.cheapAge, city: state.cheapCity || null });
      if (my !== seq.cheapest) return;
      const stations = Array.isArray(r.data.stations) ? r.data.stations : [];
      clear(list);
      const ageTxt = state.cheapAge === 0 ? 'visos kainos' : 'kainos ≤ ' + state.cheapAge + ' d.';
      summary.append(el('span', { text: fmt.fuelName(state.fuel) + ' · ' + (state.cheapCity || 'Visa Lietuva') + ' · ' + ageTxt }));
      if (r.cached) summary.append(el('span', { class: 'cached-tag', text: 'išsaugota ' + fmt.ago(r.cachedAt) }));
      if (!stations.length) {
        const actions = state.cheapAge !== 0 ? [el('button', {
          class: 'btn btn-primary', text: 'Rodyti visas kainas', attrs: { type: 'button' },
          on: { click: () => { state.cheapAge = 0; store.set('cheapAge', 0); segs.age.set(0); loadCheapest(); } },
        })] : null;
        list.appendChild(ui.emptyState('Kainų nerasta',
          'Pagal pasirinktus filtrus kainų nėra. Pabandykite kitą miestą arba platesnį šviežumo filtrą.', actions, 'info'));
        return;
      }
      stations.forEach((s, i) => {
        list.appendChild(ui.stationCard(s, {
          fuel: state.fuel, distanceKm: distanceTo(s), rank: fmt.num(s.rank) || i + 1, cheapest: i === 0, onOpen: openStation,
        }));
      });
    } catch (e) {
      if (my !== seq.cheapest) return;
      clear(list);
      dirty.cheapest = true;
      list.appendChild(ui.errorState(e, () => loadCheapest()));
    }
  }

  /* -------------------------------------------------------- Mano degalinės */
  async function loadFavorites() {
    dirty.favorites = false;
    const list = $('favorites-list');
    clear(list);
    if (state.ev) { loadEvFavorites(); return; }
    const entries = ui.favs.entries();
    const ids = entries.map((e) => e.id);
    if (!ids.length) {
      list.appendChild(ui.emptyState('Dar neturite mėgstamų degalinių',
        'Paspauskite ☆ žvaigždutę ant bet kurios degalinės kortelės ar detaliame lange – ji atsiras čia, kad greitai matytumėte savo degalinių kainas.',
        [el('button', { class: 'btn btn-primary', text: 'Rasti artimiausias', attrs: { type: 'button' }, on: { click: () => showTab('nearby') } })]));
      return;
    }
    const my = ++seq.favorites;
    list.appendChild(ui.skeletonList(Math.min(ids.length, 3)));
    try {
      const r = await KS.api.batch(entries);
      if (my !== seq.favorites) return;
      if (Array.isArray(r.data.remapped) && r.data.remapped.length) ui.favs.remap(r.data.remapped);
      const byId = {};
      (Array.isArray(r.data.stations) ? r.data.stations : []).forEach((s) => { byId[s.id] = s; });
      const current = ui.favs.list();
      const stations = current.map((id) => byId[id]).filter(Boolean);
      clear(list);
      if (state.fuel === '98') list.appendChild(ui.no98Note());
      if (r.cached) list.appendChild(el('p', { class: 'inline-note', text: 'Rodomi išsaugoti duomenys (' + fmt.ago(r.cachedAt) + ').' }));
      if (!stations.length) {
        list.appendChild(ui.emptyState('Degalinių duomenų nėra', 'Išsaugotų degalinių šiuo metu rasti nepavyko. Bandykite vėliau.', null, 'info'));
        return;
      }
      const isCheap = cheapestSet(stations, state.fuel);
      stations.forEach((s) => list.appendChild(ui.stationCard(s, {
        fuel: state.fuel, distanceKm: distanceTo(s), cheapest: isCheap(s), onOpen: openStation,
      })));
    } catch (e) {
      if (my !== seq.favorites) return;
      clear(list);
      dirty.favorites = true;
      list.appendChild(ui.errorState(e, () => loadFavorites()));
    }
  }

  /* ------------------------------------------------------- Detalus langas */
  function openStation(s) {
    const fuels = cfg.showFuel98 || fmt.priceOf(s, '98') ? cfg.FUELS : ['95', 'D', 'LPG'];
    const priced = fuels.filter((f) => fmt.priceOf(s, f));
    let histFuel = priced.indexOf(state.fuel) !== -1 ? state.fuel : (priced[0] || state.fuel);
    const dist = distanceTo(s);
    const addr = fmt.stationAddress(s);
    const brand = typeof s.brand === 'string' && s.brand && s.brand.toLowerCase() !== fmt.stationTitle(s).toLowerCase() ? s.brand : '';

    const rows = el('div', { class: 'price-table', attrs: { role: 'list' } });
    fuels.forEach((f) => {
      const p = fmt.priceOf(s, f);
      const row = el('div', { class: 'pt-row' + (f === state.fuel ? ' selected' : '') + (p ? '' : ' empty'), attrs: { role: 'listitem' } },
        el('div', { class: 'pt-fuel' },
          el('span', { class: 'fuel-tag', text: f }),
          el('span', { class: 'pt-name', text: fmt.fuelName(f) })),
        p ? el('div', { class: 'pt-price' }, el('span', { class: 'price-mid', text: fmt.price(p.price) }), ui.diffBadge(p))
          : el('div', { class: 'pt-price' }, el('span', { class: 'price-none', text: 'nėra duomenų' })),
        p ? el('div', { class: 'pt-fresh' }, ui.freshBadge(p, true))
          : el('div', { class: 'pt-fresh muted small', text: f === '98' ? 'Šaltinis (ENA) 98 kainų neteikia' : 'Ši degalinė kainos nepateikė' }));
      rows.appendChild(row);
    });

    const chartBox = el('div', { class: 'chart-box', attrs: { 'aria-live': 'polite' } });
    const histFuelSeg = el('div', { class: 'seg seg-sm', attrs: { role: 'radiogroup', 'aria-label': 'Grafiko kuro rūšis' } });
    const daysSeg = el('div', { class: 'seg seg-sm seg-days', attrs: { role: 'radiogroup', 'aria-label': 'Laikotarpis' } });

    const loadHist = async () => {
      const my = ++seq.hist;
      clear(chartBox);
      if (!fmt.priceOf(s, histFuel)) {
        chartBox.appendChild(el('p', { class: 'chart-msg', text: histFuel === '98' ? '98 benzino kainų šaltinis neteikia.' : 'Šios kuro rūšies kainos nėra.' }));
        return;
      }
      chartBox.appendChild(el('div', { class: 'sk sk-chart', attrs: { 'aria-hidden': 'true' } }));
      try {
        const r = await KS.api.history(s.id, histFuel, state.histDays);
        if (my !== seq.hist) return;
        const h = r.data;
        clear(chartBox);
        if (!h.enough_data) {
          chartBox.appendChild(el('div', { class: 'chart-msg' },
            el('strong', { text: typeof h.message === 'string' && h.message ? h.message : 'Kaupiama istorija' }),
            el('span', { text: ' – kainų istorija pradėta kaupti neseniai. Grafikas atsiras, kai turėsime bent parą duomenų.' })));
          return;
        }
        const chart = ui.priceChart(h);
        if (!chart) {
          chartBox.appendChild(el('p', { class: 'chart-msg', text: 'Kaupiama istorija' }));
          return;
        }
        chartBox.appendChild(chart);
        const changes = fmt.num(h.changes) !== null ? h.changes : 0;
        chartBox.appendChild(el('p', { class: 'chart-foot' },
          el('span', { text: 'Min. ' + fmt.price(h.min) + ' · Maks. ' + fmt.price(h.max) + ' · ' + fmt.count(changes, 'pokytis', 'pokyčiai', 'pokyčių') }),
          el('span', { class: 'chart-legend' }, el('span', { class: 'lg-solid', attrs: { 'aria-hidden': 'true' } }), ' kaina ',
            el('span', { class: 'lg-dash', attrs: { 'aria-hidden': 'true' } }), ' nepasikeitė')));
        if (r.cached) chartBox.appendChild(el('p', { class: 'inline-note', text: 'Išsaugoti duomenys (' + fmt.ago(r.cachedAt) + ').' }));
      } catch (e) {
        if (my !== seq.hist) return;
        clear(chartBox);
        chartBox.appendChild(el('div', { class: 'chart-msg' }, el('span', { text: e.message + ' ' }),
          el('button', { class: 'link-btn', text: 'Bandyti dar kartą', attrs: { type: 'button' }, on: { click: loadHist } })));
      }
    };

    const content = el('div', { class: 'detail' },
      el('div', { class: 'sheet-head' },
        el('div', { class: 'sheet-titles' },
          el('h2', { class: 'sheet-title', text: fmt.stationTitle(s), attrs: { id: 'sheet-title' } }),
          (brand || addr) ? el('p', { class: 'sheet-sub', text: [brand, addr].filter(Boolean).join(' · ') }) : null,
          dist !== null ? el('p', { class: 'sheet-dist' }, ui.icon('pin', 'icon-sm'), fmt.distance(dist) + ' nuo ' + (state.loc ? state.loc.label : 'jūsų')) : null),
        ui.favButton(s, 'in-sheet')),
      navButtons(s, false),
      el('h3', { class: 'section-title', text: 'Kainos' }),
      rows,
      el('div', { class: 'hist-head' }, el('h3', { class: 'section-title', text: 'Kainų istorija' }), daysSeg),
      priced.length > 1 ? histFuelSeg : null,
      chartBox,
      el('p', { class: 'source-note', text: 'Kainos: Lietuvos energetikos agentūra (be lojalumo nuolaidų) · Žemėlapis © OpenStreetMap' }));

    ui.segmented(daysSeg, [{ id: 7, label: '7 d.', aria: '7 dienos' }, { id: 30, label: '30 d.', aria: '30 dienų' }], state.histDays, (v) => {
      state.histDays = v;
      store.set('histDays', v);
      loadHist();
    });
    if (priced.length > 1) {
      ui.segmented(histFuelSeg, priced.map((f) => ({ id: f, label: f, aria: fmt.fuelName(f) })), histFuel, (v) => {
        histFuel = v;
        loadHist();
      });
    }
    ui.openSheet(content, { label: fmt.stationTitle(s) });
    loadHist();
  }

  /* ===================================================================== EV */
  /** Pastaba apie EV duomenų šviežumą (statinis režimas): šaltinis nepasiekiamas / be ryšio. */
  function evStatusNote() {
    const st = KS.api.evStatus();
    if (!st || !st.loaded) return null;
    const t = Date.parse(st.lastSync);
    const ago = Number.isFinite(t) ? fmt.ago(t) : 'nežinia kada';
    if (!st.syncOk) return el('p', { class: 'inline-note ev-note', text: 'EV šaltinis laikinai nepasiekiamas – rodomi paskutiniai žinomi duomenys (' + ago + ').' });
    if (st.fromCache && st.error) return el('p', { class: 'inline-note ev-note', text: 'Nėra ryšio – rodomi išsaugoti EV duomenys (' + ago + ').' });
    return null;
  }

  /** Klaida EV įkėlimo metu: 404 (ev.json nėra) -> „EV duomenų nėra“. */
  function evErrorBox(e, retry) {
    if (e && e.status === 404 && KS.api.mode === 'static') {
      return ui.emptyState('EV duomenų nėra',
        'Šiame duomenų šaltinyje EV stotelių failo (ev.json) dar nėra. Pasirinkite degalų rūšį arba bandykite vėliau.',
        [el('button', { class: 'btn btn-primary', text: 'Rodyti degalines', attrs: { type: 'button' }, on: { click: () => setFuel(state.fuel === '98' && !cfg.showFuel98 ? 'D' : state.fuel) } })], 'info');
    }
    return ui.errorState(e, retry);
  }

  /** Pigiausios kainos (≥2 kainuotos) žymėjimas. */
  function evCheapestSet(stations) {
    const priced = stations.filter((s) => fmt.num(s.min_price) !== null);
    if (priced.length < 2) return () => false;
    const min = Math.min(...priced.map((s) => s.min_price));
    return (s) => fmt.num(s.min_price) !== null && Math.abs(s.min_price - min) < 0.0005;
  }

  function evFilterSummary() {
    const parts = [];
    const pw = EV_POWER_OPTS.find((o) => o.id === state.evPower);
    const cn = EV_CONN_OPTS.find((o) => o.id === state.evConn);
    if (state.evPower !== 'all' && pw) parts.push(pw.label);
    if (state.evConn !== 'all' && cn) parts.push(cn.label);
    if (state.evAvail) parts.push('tik laisvos');
    return parts.join(' · ');
  }

  async function loadEvNearby() {
    const list = $('nearby-list');
    const summary = $('nearby-summary');
    const my = ++seq.nearby;
    list.appendChild(ui.skeletonList(4));
    summary.textContent = 'Ieškoma įkrovimo stotelių…';
    const loc = state.loc;
    try {
      const r = await KS.api.evNearby({
        lat: loc.lat, lon: loc.lon, radius_km: state.radius, power: state.evPower, connector: state.evConn,
        available_only: state.evAvail, sort: state.evSort, limit: 60,
      });
      if (my !== seq.nearby) return;
      const d = r.data;
      const stations = Array.isArray(d.stations) ? d.stations : [];
      clear(list);
      clear(summary);
      renderLocLabel(r.cached && fmt.num(d.lat) !== null && (fmt.haversineKm(loc.lat, loc.lon, d.lat, d.lon) || 0) > 1 ? 'rodoma paskutinė išsaugota paieška' : null);
      const note = evStatusNote();
      if (note) list.appendChild(note);
      if (!stations.length) {
        const actions = [];
        if (evFiltersActive()) actions.push(el('button', { class: 'btn btn-secondary', text: 'Atstatyti filtrus', attrs: { type: 'button' }, on: { click: resetEvFilters } }));
        if (state.radius < 25) actions.push(el('button', { class: 'btn btn-primary', text: 'Ieškoti 25 km spinduliu', attrs: { type: 'button' }, on: { click: () => setRadius(25) } }));
        list.appendChild(ui.emptyState('Šalia įkrovimo stotelių nerasta',
          'Per ' + state.radius + ' km stotelių pagal pasirinktus filtrus nėra. Pakeiskite filtrus arba padidinkite spindulį.', actions.length ? actions : null, 'info'));
        return;
      }
      const priced = stations.filter((s) => fmt.num(s.min_price) !== null);
      const isCheap = evCheapestSet(stations);
      const total = fmt.num(d.total) !== null ? d.total : stations.length;
      summary.append(el('span', { text: fmt.count(total, 'stotelė', 'stotelės', 'stotelių') + ' per ' + state.radius + ' km' }));
      if (priced.length) {
        const min = Math.min(...priced.map((s) => s.min_price));
        summary.append(el('span', { class: 'sum-sep', text: ' · ' }), el('span', { text: 'nuo ' }), el('strong', { text: fmt.evPrice(min) }));
      }
      const fs = evFilterSummary();
      if (fs) summary.append(el('span', { class: 'sum-sep', text: ' · ' }), el('span', { text: fs }));
      if (stations.length < total) summary.append(el('span', { class: 'sum-sep', text: ' · ' }), el('span', { text: 'rodoma ' + stations.length }));
      if (r.cached) summary.append(el('span', { class: 'cached-tag', text: 'išsaugota ' + fmt.ago(r.cachedAt) }));
      let divider = false;
      stations.forEach((s) => {
        if (fmt.num(s.min_price) === null && !divider && priced.length) {
          divider = true;
          list.appendChild(el('h3', { class: 'list-divider', text: 'Kaina nenurodyta' }));
        }
        list.appendChild(ui.evCard(s, { distanceKm: distanceTo(s), cheapest: isCheap(s), onOpen: openEvStation }));
      });
    } catch (e) {
      if (my !== seq.nearby) return;
      clear(list);
      clear(summary);
      dirty.nearby = true;
      list.appendChild(evErrorBox(e, () => loadNearby()));
    }
  }

  async function loadEvMap(center, fit) {
    const my = ++seq.map;
    showMapHint('Kraunamos įkrovimo stotelės…');
    try {
      const r = await KS.api.evNearby({
        lat: center.lat, lon: center.lon, radius_km: state.radius, power: state.evPower, connector: state.evConn,
        available_only: state.evAvail, sort: 'price', limit: 200,
      });
      if (my !== seq.map) return;
      const stations = Array.isArray(r.data.stations) ? r.data.stations : [];
      const c = r.cached && fmt.num(r.data.lat) !== null ? { lat: r.data.lat, lon: r.data.lon } : center;
      KS.map.renderEv(stations, { center: [c.lat, c.lon], radius: state.radius, fit: fit || r.cached });
      const total = fmt.num(r.data.total) !== null ? r.data.total : stations.length;
      if (!stations.length) showMapHint('Per ' + state.radius + ' km įkrovimo stotelių nerasta. Pakeiskite filtrus arba padidinkite spindulį skirtuke „Artimiausios“.');
      else if (r.cached) showMapHint('Rodomi išsaugoti duomenys (' + fmt.ago(r.cachedAt) + ').');
      else if (total > stations.length) showMapHint('Rodoma ' + stations.length + ' pigiausių iš ' + total + '. Priartinkite ir spauskite „Ieškoti šioje vietoje“.');
      else showMapHint(null);
    } catch (e) {
      if (my !== seq.map) return;
      dirty.map = true;
      showMapHint(e && e.status === 404 && KS.api.mode === 'static' ? 'EV duomenų nėra.' : e.message);
    }
  }

  async function loadEvCheapest() {
    const list = $('cheapest-list');
    const summary = $('cheapest-summary');
    const my = ++seq.cheapest;
    list.appendChild(ui.skeletonList(4));
    try {
      const r = await KS.api.evCheapest({ power: state.evPower, connector: state.evConn, city: state.cheapCity || null, limit: 10 });
      if (my !== seq.cheapest) return;
      const stations = Array.isArray(r.data.stations) ? r.data.stations : [];
      clear(list);
      const bits = ['⚡ EV', state.cheapCity || 'Visa Lietuva'];
      const fs = evFilterSummary();
      if (fs) bits.push(fs);
      summary.append(el('span', { text: bits.join(' · ') }));
      if (r.cached) summary.append(el('span', { class: 'cached-tag', text: 'išsaugota ' + fmt.ago(r.cachedAt) }));
      const note = evStatusNote();
      if (note) list.appendChild(note);
      if (!stations.length) {
        const actions = evFiltersActive() ? [el('button', { class: 'btn btn-secondary', text: 'Atstatyti filtrus', attrs: { type: 'button' }, on: { click: resetEvFilters } })] : null;
        list.appendChild(ui.emptyState('Kainų nerasta', 'Pagal pasirinktus filtrus stotelių su žinoma kaina nėra. Pabandykite kitą miestą ar filtrus.', actions, 'info'));
        return;
      }
      stations.forEach((s, i) => list.appendChild(ui.evCard(s, {
        distanceKm: distanceTo(s), rank: i + 1, cheapest: i === 0, onOpen: openEvStation,
      })));
    } catch (e) {
      if (my !== seq.cheapest) return;
      clear(list);
      dirty.cheapest = true;
      list.appendChild(evErrorBox(e, () => loadCheapest()));
    }
  }

  async function loadEvStats() {
    const box = $('lt-stats');
    clear(box);
    box.hidden = false;
    const my = ++seq.stats;
    box.appendChild(el('div', { class: 'sk sk-title', attrs: { 'aria-hidden': 'true' } }));
    try {
      const r = await KS.api.evDailyStats(state.evPower, state.statsDays);
      if (my !== seq.stats) return;
      const d = r.data;
      const points = Array.isArray(d.points) ? d.points : [];
      clear(box);
      const latest = points.length ? points[points.length - 1] : null;
      if (!latest) { box.hidden = true; return; }

      const periodSeg = el('div', { class: 'seg seg-sm stats-days', attrs: { role: 'radiogroup', 'aria-label': 'Statistikos laikotarpis' } });
      ui.segmented(periodSeg, cfg.STATS_DAYS, state.statsDays, (v) => {
        state.statsDays = v;
        store.set('statsDays', v);
        loadEvStats();
      });
      const pw = EV_POWER_OPTS.find((o) => o.id === state.evPower);
      const head = el('div', { class: 'stats-head' },
        el('div', { class: 'stats-titles' },
          el('h3', { class: 'stats-title', text: 'Lietuvos EV statistika · ' + (state.evPower === 'all' ? 'visos' : pw.label) + ' (€/kWh)' }),
          el('span', { class: 'stats-sub', text: latest.date + ' · ' + fmt.count(latest.count || 0, 'stotelė', 'stotelės', 'stotelių') })),
        periodSeg);
      const where = (o, c) => [c, o].filter(Boolean).join(' · ') || 'Lietuva';
      const kpis = el('div', { class: 'stats-kpis' },
        el('div', { class: 'stats-kpi kpi-min' },
          el('span', { class: 'kpi-label', text: 'Žemiausia' }),
          el('strong', { class: 'kpi-val', text: fmt.price(latest.min) }),
          el('span', { class: 'kpi-meta', text: where(latest.min_operator, latest.min_city) })),
        el('div', { class: 'stats-kpi kpi-avg' },
          el('span', { class: 'kpi-label', text: 'Vidurkis' }),
          el('strong', { class: 'kpi-val', text: fmt.price(latest.avg) }),
          el('span', { class: 'kpi-meta', text: latest.median ? 'mediana ' + fmt.price(latest.median) : 'Lietuva' })),
        el('div', { class: 'stats-kpi kpi-max' },
          el('span', { class: 'kpi-label', text: 'Aukščiausia' }),
          el('strong', { class: 'kpi-val', text: fmt.price(latest.max) }),
          el('span', { class: 'kpi-meta', text: where(latest.max_operator, latest.max_city) })));
      box.append(head, kpis);

      const chart = points.length >= 2 ? ui.dailyStatsChart({
        points: points.map((x) => ({ date: x.date, min_price: x.min, avg_price: x.avg, max_price: x.max })),
      }) : null;
      if (chart) {
        box.appendChild(chart);
        box.appendChild(el('div', { class: 'stats-legend' },
          el('span', { class: 'st-lg st-lg-min' }, el('i', { attrs: { 'aria-hidden': 'true' } }), 'Žemiausia'),
          el('span', { class: 'st-lg st-lg-avg' }, el('i', { attrs: { 'aria-hidden': 'true' } }), 'Vidurkis'),
          el('span', { class: 'st-lg st-lg-max' }, el('i', { attrs: { 'aria-hidden': 'true' } }), 'Aukščiausia'),
          el('span', { class: 'st-lg-days', text: fmt.count(points.length, 'diena', 'dienos', 'dienų') })));
      } else {
        box.appendChild(el('p', { class: 'stats-note', text: 'EV kainų statistika kaupiama – kreivė atsiras sukauptus bent 2 dienas. Į statistiką įtraukiamos tik žinomos mokamos kainos.' }));
      }
    } catch (e) {
      if (my !== seq.stats) return;
      clear(box);
      box.hidden = true;
    }
  }

  async function loadEvFavorites() {
    const list = $('favorites-list');
    const ids = ui.evFavs.list();
    if (!ids.length) {
      list.appendChild(ui.emptyState('Dar neturite mėgstamų stotelių',
        'Paspauskite ☆ žvaigždutę ant bet kurios įkrovimo stotelės kortelės ar detaliame lange – ji atsiras čia.',
        [el('button', { class: 'btn btn-primary', text: 'Rasti artimiausias', attrs: { type: 'button' }, on: { click: () => showTab('nearby') } })]));
      return;
    }
    const my = ++seq.favorites;
    list.appendChild(ui.skeletonList(Math.min(ids.length, 3)));
    try {
      const r = await KS.api.evBatch(ids);
      if (my !== seq.favorites) return;
      const byId = {};
      (Array.isArray(r.data.stations) ? r.data.stations : []).forEach((s) => { byId[s.id] = s; });
      const stations = ui.evFavs.list().map((k) => byId[k]).filter(Boolean);
      clear(list);
      const note = evStatusNote();
      if (note) list.appendChild(note);
      if (r.cached) list.appendChild(el('p', { class: 'inline-note', text: 'Rodomi išsaugoti duomenys (' + fmt.ago(r.cachedAt) + ').' }));
      if (!stations.length) {
        list.appendChild(ui.emptyState('Stotelių duomenų nėra', 'Išsaugotų stotelių šiuo metu rasti nepavyko. Bandykite vėliau.', null, 'info'));
        return;
      }
      const isCheap = evCheapestSet(stations);
      stations.forEach((s) => list.appendChild(ui.evCard(s, { distanceKm: distanceTo(s), cheapest: isCheap(s), onOpen: openEvStation })));
      const miss = Array.isArray(r.data.missing) ? r.data.missing.length : ids.length - stations.length;
      if (miss > 0) list.appendChild(el('p', { class: 'inline-note', text: fmt.count(miss, 'išsaugota stotelė', 'išsaugotos stotelės', 'išsaugotų stotelių') + ' šiuo metu duomenyse nerasta.' }));
    } catch (e) {
      if (my !== seq.favorites) return;
      clear(list);
      dirty.favorites = true;
      list.appendChild(evErrorBox(e, () => loadFavorites()));
    }
  }

  function evSourceLine(cls) {
    return el('p', { class: cls || 'source-note' }, 'EV: ',
      el('a', { text: 'AB „Via Lietuva“', attrs: { href: EV_SOURCE_URL, target: '_blank', rel: 'noopener noreferrer' } }),
      ' (CC BY 4.0)');
  }

  function openEvMapSummary(s) {
    const price = fmt.num(s.min_price);
    const dist = distanceTo(s);
    const addr = [s.operator, fmt.evAddress(s)].filter(Boolean).join(' · ');
    const box = el('div', { class: 'sheet-summary' },
      el('div', { class: 'sheet-head' },
        el('div', { class: 'sheet-titles' },
          el('h2', { class: 'sheet-title', text: fmt.evTitle(s), attrs: { id: 'sheet-title' } }),
          addr ? el('p', { class: 'sheet-sub', text: addr }) : null),
        ui.evFavButton(s, 'in-sheet')),
      el('div', { class: 'sum-price-row' },
        fmt.num(s.max_kw) ? el('span', { class: 'fuel-tag ev-tag', text: '⚡ ' + fmt.evKw(s.max_kw) }) : null,
        ui.evPriceNode(price, 'price-big'),
        dist !== null ? el('span', { class: 'dist' }, ui.icon('pin', 'icon-sm'), fmt.distance(dist)) : null),
      el('div', { class: 'ev-big-row' }, ui.occBadge(s), ui.evTags(s.connectors, s.has_extra_fee, s.fee_note)),
      el('div', { class: 'sum-actions' },
        el('button', { class: 'btn btn-primary', text: 'Daugiau', attrs: { type: 'button' }, on: { click: () => openEvStation(s) } }),
        navButtons(s, true)));
    ui.openSheet(box, { compact: true, label: fmt.evTitle(s) });
  }

  /** Detalus EV stotelės langas: jungčių grupės, mokesčiai, ★, Waze / Google Maps. */
  function openEvStation(s) {
    const price = fmt.num(s.min_price);
    const dist = distanceTo(s);
    const conns = Array.isArray(s.connectors) ? s.connectors : [];
    const addr = [s.operator, fmt.evAddress(s)].filter(Boolean).join(' · ');

    const rows = el('div', { class: 'ev-conn-list', attrs: { role: 'list' } });
    conns.forEach((c) => {
      const cp = fmt.num(c.price_kwh);
      const free = cp === 0;
      const avail = fmt.num(c.available) || 0;
      const tot = fmt.num(c.total) || 0;
      rows.appendChild(el('div', { class: 'ev-conn-row', attrs: { role: 'listitem' } },
        el('span', { class: 'ev-conn-name', text: fmt.connName(c.type) + ' · ' + fmt.powerName(c.power_class) + (fmt.num(c.max_kw) ? ' · ' + fmt.evKw(c.max_kw) : '') }),
        el('span', { class: 'ev-conn-price' + (free ? ' free' : cp === null ? ' none' : ''), text: fmt.evPrice(cp) }),
        el('div', { class: 'ev-conn-sub' },
          el('span', { class: 'fresh-badge small ' + (avail > 0 ? 'fresh' : 'aging') },
            el('span', { class: 'fresh-dot', text: avail > 0 ? '🟢' : '🟠', attrs: { 'aria-hidden': 'true' } }),
            el('span', { text: avail + '/' + tot + ' laisvos' })),
          c.time_of_day ? el('span', { class: 'ev-chip tod', text: 'dabar*' }) : null,
          c.fee_note ? el('span', { text: c.fee_note }) : null)));
    });

    const feeNotes = [];
    conns.forEach((c) => { if (c.fee_note && feeNotes.indexOf(c.fee_note) === -1) feeNotes.push(c.fee_note); });
    const hasTod = conns.some((c) => c && c.time_of_day);

    const updated = Date.parse(s.updated_at || s.checked_at || '');
    const occ = fmt.evOccupancy(s);
    const detailCounts = [];
    if (fmt.num(s.down) > 0) detailCounts.push('neveikia: ' + s.down);
    if (fmt.num(s.unknown) > 0) detailCounts.push('būsena nežinoma: ' + s.unknown);

    const content = el('div', { class: 'detail ev-detail' },
      el('div', { class: 'sheet-head' },
        el('div', { class: 'sheet-titles' },
          el('h2', { class: 'sheet-title', text: fmt.evTitle(s), attrs: { id: 'sheet-title' } }),
          addr ? el('p', { class: 'sheet-sub', text: addr }) : null,
          dist !== null ? el('p', { class: 'sheet-dist' }, ui.icon('pin', 'icon-sm'), fmt.distance(dist) + ' nuo ' + (state.loc ? state.loc.label : 'jūsų')) : null),
        ui.evFavButton(s, 'in-sheet')),
      el('div', { class: 'ev-big-row' },
        fmt.num(s.max_kw) ? el('span', { class: 'fuel-tag ev-tag', text: '⚡ ' + fmt.evKw(s.max_kw) }) : null,
        ui.evPriceNode(price, 'price-big'),
        ui.evTags(conns, false, null)),
      el('div', { class: 'ev-big-row' }, ui.occBadge(s),
        detailCounts.length ? el('span', { class: 'muted small', text: detailCounts.join(' · ') }) : null),
      navButtons(s, false),
      el('h3', { class: 'section-title', text: 'Jungtys' }),
      rows,
      feeNotes.length || s.has_extra_fee ? el('h3', { class: 'section-title', text: 'Papildomi mokesčiai' }) : null,
      feeNotes.length ? el('div', { class: 'ev-fee-list' }, feeNotes.map((n) => el('p', { class: 'ev-fee-note', text: n }))) : null,
      hasTod ? el('p', { class: 'field-help', text: '* Kaina keičiasi pagal paros laiką – rodoma duomenų atnaujinimo momento kaina.' }) : null,
      el('p', { class: 'ev-sheet-meta', text: Number.isFinite(updated)
        ? 'Duomenys atnaujinti ' + fmt.ago(updated) + '. Kaina – €/kWh su PVM (pigiausia jungtis), be lojalumo nuolaidų.'
        : 'Kaina – €/kWh su PVM (pigiausia jungtis), be lojalumo nuolaidų.' }),
      evSourceLine('source-note'));
    ui.openSheet(content, { label: fmt.evTitle(s) });
  }

  /* ------------------------------------------------------------ Nustatymai */
  async function applyNewMode(msg) {
    if (msg) toast(msg);
    ui.closeSheet(false);
    await cfg.resolveMode();
    renderDataStatus();
    loadCities();
    reloadCurrent();
    if (cfg.mode.kind === 'none') openSettings('Duomenų šaltinis nerastas. Įveskite duomenų (HTTPS) arba serverio adresą.');
  }

  function settingsField(o) {
    const input = el('input', {
      class: 'input', attrs: {
        type: 'url', id: o.id, inputmode: 'url', autocomplete: 'off', spellcheck: 'false',
        placeholder: o.placeholder, maxlength: '300', 'aria-describedby': o.id + '-help',
      },
    });
    input.value = o.value || '';
    const result = el('p', { class: 'settings-result', attrs: { role: 'status', 'aria-live': 'polite' } });
    const setResult = (ok, text) => {
      result.className = 'settings-result ' + (ok === null ? '' : ok ? 'ok' : 'err');
      result.textContent = text;
    };
    const testBtn = el('button', { class: 'btn btn-secondary', text: 'Tikrinti', attrs: { type: 'button' } });
    const saveBtn = el('button', { class: 'btn btn-primary', text: 'Išsaugoti', attrs: { type: 'submit' } });
    testBtn.addEventListener('click', async () => {
      const v = o.normalize(input.value);
      if (!v.ok) { setResult(false, v.error); return; }
      testBtn.disabled = true;
      setResult(null, 'Tikrinama…');
      try {
        setResult(true, '✅ ' + await o.test(v.value));
      } catch (e) {
        setResult(false, '❌ ' + (e && e.message ? e.message : 'Ryšio klaida.'));
      } finally {
        testBtn.disabled = false;
      }
    });
    const form = el('form', { class: 'settings-form', attrs: { novalidate: true } },
      el('label', { class: 'field-label', text: o.label, attrs: { for: o.id } }),
      input,
      el('p', { class: 'field-help', attrs: { id: o.id + '-help' } }, o.help),
      el('div', { class: 'settings-actions' }, testBtn, saveBtn),
      result);
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const v = o.normalize(input.value);
      if (!v.ok) { setResult(false, v.error); input.focus(); return; }
      o.save(v.value);
    });
    return form;
  }

  function syncText(iso) {
    const t = Date.parse(iso);
    return Number.isFinite(t) ? 'duomenys atnaujinti ' + fmt.ago(t) : 'atnaujinimo laikas nežinomas';
  }

  function openSettings(reason) {
    const m = cfg.mode;
    const where = m.kind === 'api' ? m.apiBase : m.kind === 'static' ? m.dataBase : '';
    const ds = KS.api.dataStatus();
    const modeBox = el('div', { class: 'mode-box ' + m.kind, attrs: { role: 'status' } },
      el('span', { class: 'mode-label', text: 'Režimas: ' }),
      el('strong', { text: cfg.modeLabel(m) }),
      where ? el('span', { class: 'mode-where', text: where }) : null,
      ds && ds.loaded ? el('span', { class: 'mode-where', text: fmt.count(ds.stations, 'degalinė', 'degalinės', 'degalinių') + ' · ' + syncText(ds.lastSync) }) : null);

    const defData = cfg.buildDataUrl || '';
    const dataForm = settingsField({
      id: 'data-input',
      label: 'Duomenų adresas (HTTPS)',
      value: cfg.savedDataBase,
      placeholder: defData || 'https://vartotojas.github.io/kuro-sargas/data/',
      help: [
        'Katalogas su latest.json (pvz. GitHub Pages). Veikia be savo serverio, 24/7. ',
        defData ? el('span', { text: 'Numatytasis: ' + defData }) : el('span', { text: 'Tuščia – naudojamas numatytasis (jei yra).' }),
      ],
      normalize: cfg.normalizeDataBase,
      test: async (v) => {
        const r = await KS.api.checkData(v);
        return fmt.count(r.stations, 'degalinė', 'degalinės', 'degalinių') + ', ' + syncText(r.lastSync).replace(/\.$/, '') + '.' +
          (r.syncOk ? '' : ' Kainų šaltinis laikinai nepasiekiamas.');
      },
      save: (v) => {
        cfg.setDataBase(v);
        cfg.resetApiBase(); // aiškiai pasirinktas statinis režimas
        applyNewMode('Duomenų adresas išsaugotas');
      },
    });

    const apiForm = settingsField({
      id: 'api-input',
      label: 'Nuosavas serveris (FastAPI)',
      value: cfg.savedApiBase,
      placeholder: 'http://192.168.1.10:8000',
      help: ['Nebūtina. Jei nurodytas – naudojamas vietoj HTTPS duomenų, pvz. ',
        el('code', { text: 'http://192.168.1.10:8000' }), ' (tas pats Wi-Fi) arba Tailscale adresas.'],
      normalize: cfg.normalizeApiBase,
      test: async (v) => {
        const st = await KS.api.checkStatus(v);
        const n = fmt.num(st.stations);
        const pr = fmt.num(st.prices);
        if (n === null) throw new Error('Atsakymas gautas, bet tai ne Kuro Sargas serveris.');
        const sync = st.last_sync && typeof st.last_sync.freshness_text === 'string' ? st.last_sync.freshness_text : 'nežinoma';
        return 'Ryšys veikia: ' + fmt.count(n, 'degalinė', 'degalinės', 'degalinių') +
          (pr !== null ? ', ' + fmt.count(pr, 'kaina', 'kainos', 'kainų') : '') + '. Kainos: ' + sync + '.';
      },
      save: (v) => {
        cfg.setApiBase(v);
        applyNewMode('Serverio adresas išsaugotas');
      },
    });

    const resetBtn = (cfg.savedApiBase || cfg.savedDataBase) ? el('button', {
      class: 'btn btn-secondary btn-block', text: 'Grįžti prie numatytojo', attrs: { type: 'button' },
      on: { click: () => { cfg.resetApiBase(); cfg.resetDataBase(); applyNewMode('Atstatyti numatytieji nustatymai'); } },
    }) : null;

    const themeSeg = el('div', { class: 'seg', attrs: { role: 'radiogroup', 'aria-label': 'Spalvų režimas' } });
    ui.segmented(themeSeg, [{ id: 'auto', label: 'Auto' }, { id: 'light', label: 'Šviesus' }, { id: 'dark', label: 'Tamsus' }], state.theme,
      (v) => applyTheme(v, true));

    const fuel98Seg = el('div', { class: 'seg seg-sm', attrs: { role: 'radiogroup', 'aria-label': '98 benzino rodymas' } });
    ui.segmented(fuel98Seg, [{ id: 'off', label: 'Paslėptas' }, { id: 'on', label: 'Rodomas' }], cfg.showFuel98 ? 'on' : 'off',
      (v) => setShow98(v === 'on'));

    const clearBtn = el('button', {
      class: 'btn btn-secondary', text: 'Išvalyti išsaugotus duomenis', attrs: { type: 'button' },
      on: {
        click: () => {
          const idx = store.get('cacheIndex', []);
          (Array.isArray(idx) ? idx : []).forEach((k) => store.remove('c:' + k));
          store.remove('cacheIndex');
          store.remove('static.latest');
          store.remove('static.ev');
          store.remove('static.evstats');
          toast('Išsaugoti duomenys išvalyti');
        },
      },
    });

    const content = el('div', { class: 'settings' },
      el('h2', { class: 'sheet-title', text: 'Nustatymai', attrs: { id: 'sheet-title' } }),
      reason ? el('p', { class: 'inline-error', text: reason, attrs: { role: 'alert' } }) : null,
      modeBox,
      dataForm,
      apiForm,
      resetBtn,
      el('h3', { class: 'section-title', text: 'Spalvų režimas' }),
      themeSeg,
      el('h3', { class: 'section-title', text: 'Kuro rūšys · 98 benzinas (opcija)' }),
      el('p', { class: 'field-help', text: 'ENA šaltinis 98 benzino kainų neteikia, todėl pagal nutylėjimą jis paslėptas.' }),
      fuel98Seg,
      el('h3', { class: 'section-title', text: '⚡ EV įkrovimo stotelės' }),
      el('p', { class: 'field-help', text: 'EV duomenys kraunami tik pasirinkus „⚡ EV“ kuro juostoje. Mėgstamos EV stotelės saugomos atskirai nuo degalinių.' }),
      evSourceLine('source-note ev-source-settings'),
      el('h3', { class: 'section-title', text: 'Duomenys' }),
      el('p', { class: 'field-help', text: 'Praradus ryšį kelyje rodomi paskutiniai išsaugoti duomenys (HTTPS režime – visos Lietuvos degalinės).' }),
      clearBtn,
      el('p', { class: 'source-note', text: 'Kuro Sargas ' + cfg.VERSION + ' · Kainos: Lietuvos energetikos agentūra (be lojalumo nuolaidų) · Degalinės ir žemėlapis © OpenStreetMap · Adresų paieška: Nominatim / Photon (komoot)' }));
    ui.openSheet(content, { label: 'Nustatymai' });
  }

  /* ------------------------------------------------------- Ryšio juosta */
  let hadStaticData = false;
  const dot = (t) => (/[.!?]$/.test(t) ? t : t + '.');

  function showBanner(msg, kind, btnText) {
    const banner = $('status-banner');
    $('status-text').textContent = msg;
    banner.className = 'status-banner ' + (kind || 'warn');
    $('status-retry').textContent = btnText || 'Atnaujinti';
    banner.hidden = false;
  }

  /** Statinio režimo duomenų būsena: „Duomenys atnaujinti prieš X min.“ / įspėjimai. */
  function renderDataStatus() {
    const st = KS.api.dataStatus();
    if (!st) {
      if ($('status-banner').classList.contains('info')) $('status-banner').hidden = true;
      return;
    }
    const t = Date.parse(st.lastSync);
    const ago = Number.isFinite(t) ? fmt.ago(t) : 'nežinia kada';
    if (!st.loaded) {
      if (st.error) showBanner(st.error, 'warn', 'Bandyti dar kartą');
      return;
    }
    if (st.fromCache && st.error) showBanner('Nėra ryšio – rodomi išsaugoti duomenys (atnaujinti ' + ago + ').', 'warn');
    else if (!st.syncOk) showBanner('Kainų šaltinis laikinai nepasiekiamas – rodomos paskutinės žinomos kainos (' + ago + ').', 'warn');
    else if (st.memoryOnly) showBanner(dot('Duomenys atnaujinti ' + ago) + ' Nepavyko išsaugoti įrenginyje – be ryšio jie nebus pasiekiami.', 'warn');
    else showBanner(dot('Duomenys atnaujinti ' + ago), 'info');
  }

  async function refreshStatic() {
    const btn = $('status-retry');
    btn.disabled = true;
    try {
      await KS.api.refreshData();
      const st = KS.api.dataStatus();
      if (st && st.error) toast('Nepavyko atnaujinti – rodomi išsaugoti duomenys');
      else toast('Duomenys atnaujinti');
    } catch (e) {
      toast(e && e.message ? e.message : 'Nepavyko atnaujinti duomenų');
    } finally {
      btn.disabled = false;
      renderDataStatus();
      reloadCurrent();
    }
  }

  function initStatusBanner() {
    const banner = $('status-banner');
    const isStatic = () => KS.api.mode === 'static';
    document.addEventListener('ks:cached', (e) => {
      showBanner('Rodomi išsaugoti duomenys (' + fmt.ago(e.detail.cachedAt) + '). Nėra ryšio su serveriu.', 'warn');
    });
    document.addEventListener('ks:offline', () => showBanner('Nėra ryšio su serveriu.', 'warn'));
    document.addEventListener('ks:online', () => { if (navigator.onLine !== false && !isStatic()) banner.hidden = true; });
    document.addEventListener('ks:data', (e) => {
      renderDataStatus();
      if (e.detail && e.detail.changed && hadStaticData) reloadCurrent(); // fone gauti nauji duomenys
      if (e.detail && e.detail.loaded) hadStaticData = true;
    });
    window.addEventListener('offline', () => showBanner('Nėra interneto ryšio. Rodomi išsaugoti duomenys.', 'warn'));
    window.addEventListener('online', () => {
      if (isStatic()) renderDataStatus(); else banner.hidden = true;
      reloadCurrent();
    });
    $('status-retry').addEventListener('click', () => (isStatic() ? refreshStatic() : reloadCurrent()));
    setInterval(() => { if (!document.hidden && isStatic()) renderDataStatus(); }, 60000);
  }

  /* ---------------------------------------------------- URL parametrai */
  /**
   * Demo / testavimo parametrai (nesaugomi localStorage):
   *   ?lat=54.6872&lon=25.2797[&label=...]  – vieta
   *   ?city=Vilnius                         – greitasis miestas
   *   ?tab=nearby|map|cheapest|favorites    – skirtukas
   *   ?fuel=95|98|D|LPG|EV                  – kuro rūšis (EV – ⚡ įkrovimo režimas)
   *   ?theme=light|dark|auto                – spalvų režimas (tik šiai sesijai)
   */
  function readUrlParams() {
    let q;
    try {
      q = new URLSearchParams(window.location.search);
    } catch (e) {
      return {};
    }
    const out = {};
    const lat = parseFloat(q.get('lat'));
    const lon = parseFloat(q.get('lon'));
    if (Number.isFinite(lat) && Number.isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180) {
      const label = (q.get('label') || 'Pasirinkta vieta').slice(0, 60);
      out.loc = { lat, lon, label, src: 'url' };
    }
    const city = q.get('city');
    if (!out.loc && city) {
      const fold = (t) => t.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
      const c = cfg.QUICK_CITIES.find((x) => fold(x.name) === fold(city));
      if (c) out.loc = { lat: c.lat, lon: c.lon, label: c.name, src: 'city' };
    }
    if (TABS.indexOf(q.get('tab')) !== -1) out.tab = q.get('tab');
    if (cfg.FUELS.indexOf(q.get('fuel')) !== -1) out.fuel = q.get('fuel');
    if (q.get('fuel') === 'EV') out.ev = true;
    if (['light', 'dark', 'auto'].indexOf(q.get('theme')) !== -1) out.theme = q.get('theme');
    return out;
  }

  /* -------------------------------------------------------------- Init */
  async function init() {
    ui.initSheet();
    const params = readUrlParams();
    applyTheme(params.theme || state.theme, false);
    if (darkMq && darkMq.addEventListener) darkMq.addEventListener('change', () => applyTheme(state.theme, false));
    $('btn-theme').addEventListener('click', cycleTheme);
    $('btn-settings').addEventListener('click', () => openSettings());
    if (params.fuel) { state.fuel = params.fuel; state.ev = false; }
    if (params.ev) state.ev = true;
    applyEvMode();
    if (params.loc) state.loc = validLoc(params.loc);

    buildFuelSegs();
    initEvFilters();
    document.querySelectorAll('.ev-source').forEach((n) => {
      n.append('EV: ', el('a', { text: 'AB „Via Lietuva“', attrs: { href: EV_SOURCE_URL, target: '_blank', rel: 'noopener noreferrer' } }), ' (CC BY 4.0) · Žemėlapis © OpenStreetMap');
    });
    segs.radius = ui.segmented($('radius-seg'), cfg.RADII.map((r) => ({ id: r, label: r + ' km' })), state.radius, setRadius);
    segs.sort = ui.segmented($('sort-seg'), cfg.SORTS, state.sort, (v) => {
      state.sort = v;
      store.set('sort', v);
      loadNearby();
    });
    segs.age = ui.segmented($('age-seg'), cfg.AGES, state.cheapAge, (v) => {
      state.cheapAge = v;
      store.set('cheapAge', v);
      loadCheapest();
    });
    $('city-select').addEventListener('change', (e) => {
      state.cheapCity = String(e.target.value || '').slice(0, 60);
      store.set('cheapCity', state.cheapCity);
      loadCheapest();
    });

    renderCityChips();
    renderLocLabel();
    initSearch();
    initStatusBanner();
    $('btn-gps').addEventListener('click', (e) => useGps(e.currentTarget));
    $('btn-map-locate').addEventListener('click', (e) => useGps(e.currentTarget));
    $('btn-map-search-here').addEventListener('click', () => {
      const c = KS.map.center();
      if (c) loadMap(false, c);
    });
    document.querySelectorAll('.nav-btn').forEach((b) => b.addEventListener('click', () => {
      if (ui.sheetOpen) ui.closeSheet(false);
      if (b.dataset.tab === state.tab && state.tab !== 'map') { $('main').scrollTo({ top: 0, behavior: 'smooth' }); return; }
      showTab(b.dataset.tab);
    }));
    document.addEventListener('ks:favs', () => {
      dirty.favorites = true;
      if (state.tab === 'favorites' && !ui.sheetOpen) loadFavorites();
    });
    document.addEventListener('ks:evfavs', () => {
      dirty.favorites = true;
      if (state.tab === 'favorites' && state.ev && !ui.sheetOpen) loadFavorites();
    });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) { hiddenAt = Date.now(); return; }
      if (hiddenAt && Date.now() - hiddenAt > 10 * 60 * 1000) reloadCurrent();
      hiddenAt = null;
    });
    // Uždarius lapą „Mano degalinės“ skirtuke – atnaujiname sąrašą (★ galėjo pasikeisti).
    document.addEventListener('ks:sheetclosed', () => {
      if (state.tab === 'favorites' && dirty.favorites) loadFavorites();
    });

    initNativeBackButton();

    // Režimo parinkimas (API / statinis HTTPS) – prieš pirmą duomenų užklausą.
    $('nearby-list').appendChild(ui.skeletonList(3));
    try {
      await cfg.resolveMode();
    } catch (e) { /* lieka 'none' */ }
    clear($('nearby-list'));
    renderDataStatus();
    loadCities();
    showTab(params.tab || state.tab, { initial: true });

    if (cfg.mode.kind === 'none') {
      openSettings('Nenurodytas duomenų šaltinis. Įveskite HTTPS duomenų adresą (pvz. GitHub Pages) arba savo serverio adresą.');
    }
  }

  /**
   * Android „Back“ Capacitor programėlėje (@capacitor/app – 4 etapas). Be Capacitor nieko nedaro.
   * Lapas atidarytas -> uždaryti; skirtukas ne „Artimiausios“ -> grįžti; kitaip – sumažinti programėlę.
   */
  function initNativeBackButton() {
    try {
      const App = window.Capacitor && window.Capacitor.Plugins && window.Capacitor.Plugins.App;
      if (!App || typeof App.addListener !== 'function') return;
      App.addListener('backButton', () => {
        if (ui.sheetOpen) ui.closeSheet(false);
        else if (state.tab !== 'nearby') showTab('nearby');
        else if (typeof App.minimizeApp === 'function') App.minimizeApp();
      });
    } catch (e) { /* ne Capacitor aplinka */ }
  }

  KS.app = { openSettings, showTab, state };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
