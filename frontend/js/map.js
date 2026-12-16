/* Kuro Sargas – Leaflet žemėlapis (inicijuojamas tik atidarius skirtuką). */
(function () {
  'use strict';
  const KS = (window.KS = window.KS || {});
  const fmt = KS.fmt;

  let map = null;
  let stationsLayer = null;
  let meLayer = null;
  let loadedCenter = null;
  let loadedRadius = 5;
  let selectCb = null;
  let moveCb = null;
  let suppressMove = false;
  let items = []; // [{ll, el, cheapest, rank}] – persidengimo mažinimui
  let evList = null; // EV režime: [S] (null – degalų režimas)
  const EV_CELL = 58; // px – grid sutraukimo ląstelė
  const EV_MAX_MARKERS = 120; // maks. vienu metu piešiamų DOM žymeklių
  const EV_NO_CLUSTER_ZOOM = 17; // nuo šio zoom – pavienės stotelės (iki EV_MAX_MARKERS artimiausių centrui)

  const ZOOM_FOR_RADIUS = { 3: 13, 5: 12, 10: 11, 25: 10 };

  function available() {
    return typeof window.L !== 'undefined' && !!window.L.map;
  }

  function ensure() {
    if (map) return map;
    if (!available()) return null;
    const L = window.L;
    map = L.map('map', {
      zoomControl: true,
      attributionControl: true,
      minZoom: 6,
      maxZoom: 19,
      worldCopyJump: false,
    }).setView(KS.config.LT_CENTER, KS.config.LT_ZOOM);
    map.zoomControl.setPosition('bottomleft');
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      // OSM plytelių politika reikalauja Referer – siunčiame tik origin.
      referrerPolicy: 'strict-origin-when-cross-origin',
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>',
    }).addTo(map);
    map.attributionControl.setPrefix(false);
    map.attributionControl.addAttribution('Kainos: ENA');
    stationsLayer = L.layerGroup().addTo(map);
    meLayer = L.layerGroup().addTo(map);
    map.on('moveend', onMoveEnd);
    map.on('zoomend', declutter);
    map.on('moveend', drawEv);
    return map;
  }

  let attrEv = false;
  function setAttribution(ev) {
    if (!map || attrEv === ev) return;
    const a = map.attributionControl;
    a.removeAttribution(attrEv ? 'EV: AB „Via Lietuva“ (CC BY 4.0)' : 'Kainos: ENA');
    a.addAttribution(ev ? 'EV: AB „Via Lietuva“ (CC BY 4.0)' : 'Kainos: ENA');
    attrEv = ev;
  }

  function invalidate() {
    if (map) map.invalidateSize({ pan: false });
  }

  function onMoveEnd() {
    if (suppressMove || !moveCb || !map) return;
    const c = map.getCenter();
    const zoomOk = map.getZoom() >= 10;
    let far = true;
    if (loadedCenter) {
      const d = fmt.haversineKm(c.lat, c.lng, loadedCenter[0], loadedCenter[1]);
      far = d !== null && d > Math.max(1.5, loadedRadius * 0.4);
    }
    moveCb({ lat: c.lat, lon: c.lng, far, zoomOk });
  }

  /** Žymeklio DOM elementas (tekstas tik per textContent). */
  function markerEl(st, fuel, isCheapest) {
    const p = fmt.priceOf(st, fuel);
    const f = fmt.freshness(p);
    const box = document.createElement('div');
    if (!p) {
      box.className = 'pm-dot';
      return box;
    }
    box.className = 'pm ' + f.cls + (isCheapest ? ' cheapest' : '');
    if (isCheapest) {
      const crown = document.createElement('span');
      crown.className = 'pm-crown';
      crown.setAttribute('aria-hidden', 'true');
      crown.textContent = '👑';
      box.appendChild(crown);
    }
    const txt = document.createElement('span');
    txt.className = 'pm-price';
    txt.textContent = fmt.price(p.price, false);
    box.appendChild(txt);
    return box;
  }

  /**
   * Godus persidengimo mažinimas: pigiausios / šviežiausios kainos rodomos pilnai,
   * su jomis persidengiantys žymekliai sumažinami iki spalvoto taško.
   */
  function declutter() {
    if (!map) return;
    const kept = [];
    items.forEach((it) => {
      const pt = map.latLngToLayerPoint(it.ll);
      const w = it.cheapest ? 74 : 56;
      const box = { x1: pt.x - w / 2, x2: pt.x + w / 2, y1: pt.y - 34, y2: pt.y - 4 };
      const hit = kept.some((k) => !(box.x2 < k.x1 || box.x1 > k.x2 || box.y2 < k.y1 || box.y1 > k.y2));
      const mini = hit && !it.cheapest;
      it.el.classList.toggle('mini', mini);
      if (!mini) kept.push(box);
    });
  }

  /**
   * Atvaizduoja degalines. opts: {fuel, center:[lat,lon], radius, fit:boolean}
   */
  function render(stations, opts) {
    if (!ensure()) return;
    const L = window.L;
    stationsLayer.clearLayers();
    items = [];
    evList = null;
    setAttribution(false);
    const fuel = opts.fuel;
    const priced = stations.filter((s) => fmt.priceOf(s, fuel));
    const min = priced.length ? Math.min(...priced.map((s) => s.prices[fuel].price)) : null;
    // Pirma be kainų (apačioje), tada su kainomis; pigiausios – viršuje.
    const ordered = stations.slice().sort((a, b) => (fmt.priceOf(a, fuel) ? 1 : 0) - (fmt.priceOf(b, fuel) ? 1 : 0));
    ordered.forEach((s) => {
      const lat = Number(s.lat);
      const lon = Number(s.lon);
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) return;
      const p = fmt.priceOf(s, fuel);
      const cheapest = p && min !== null && priced.length > 1 && Math.abs(p.price - min) < 0.0005;
      const elBox = markerEl(s, fuel, cheapest);
      if (p) {
        const rank = (cheapest ? 0 : 1e6) + (p.freshness === 'fresh' ? 0 : p.freshness === 'aging' ? 1e4 : 2e4) + p.price;
        items.push({ ll: L.latLng(lat, lon), el: elBox, cheapest, rank });
      }
      const icon = L.divIcon({
        html: elBox,
        className: 'pm-wrap',
        iconSize: [0, 0],
        iconAnchor: [0, 0],
      });
      const title = fmt.stationTitle(s) + (p ? ' – ' + fmt.price(p.price) : ' – kainos nėra');
      const m = L.marker([lat, lon], {
        icon,
        title,
        alt: title,
        keyboard: true,
        riseOnHover: true,
        zIndexOffset: cheapest ? 1000 : p ? (p.freshness === 'fresh' ? 300 : 100) : -500,
      });
      m.on('click', () => { if (selectCb) selectCb(s); });
      stationsLayer.addLayer(m);
    });
    items.sort((a, b) => a.rank - b.rank);
    if (opts.center) {
      loadedCenter = opts.center;
      loadedRadius = opts.radius || 5;
      if (opts.fit) {
        suppressMove = true;
        map.setView(opts.center, ZOOM_FOR_RADIUS[opts.radius] || 12, { animate: false });
        setTimeout(() => { suppressMove = false; }, 300);
      }
    }
    declutter();
  }

  /* ------------------------------------------------------------------ EV */
  const EV_OCC_CLS = { available: 'fresh', busy: 'aging', down: 'stale', unknown: 'stale' };

  /** EV žymeklis: kaina (€/kWh be vieneto), spalva pagal užimtumą; be kainos – taškas. */
  function evMarkerEl(s) {
    const price = fmt.num(s.min_price);
    const cls = EV_OCC_CLS[s.occupancy] || 'stale';
    if (price === null) {
      const dot = document.createElement('div');
      dot.className = 'pm-dot ev-dot ' + cls;
      return dot;
    }
    const box = document.createElement('div');
    box.className = 'pm ev-pm ' + cls;
    const bolt = document.createElement('span');
    bolt.className = 'pm-bolt';
    bolt.setAttribute('aria-hidden', 'true');
    bolt.textContent = '⚡';
    const txt = document.createElement('span');
    txt.className = 'pm-price';
    txt.textContent = price === 0 ? '0' : fmt.evPriceShort(price);
    box.append(bolt, txt);
    return box;
  }

  function evClusterEl(members) {
    const prices = members.map((m) => fmt.num(m.s.min_price)).filter((p) => p !== null);
    const box = document.createElement('div');
    box.className = 'pm-cluster';
    const n = document.createElement('span');
    n.className = 'pm-cluster-n';
    n.textContent = String(members.length);
    box.appendChild(n);
    if (prices.length) {
      const sub = document.createElement('span');
      sub.className = 'pm-cluster-p';
      sub.textContent = 'nuo ' + fmt.evPriceShort(Math.min(...prices));
      box.appendChild(sub);
    }
    return box;
  }

  function addEvMarker(ll, node, title, extra, onClick) {
    const L = window.L;
    const icon = L.divIcon({ html: node, className: 'pm-wrap', iconSize: [0, 0], iconAnchor: [0, 0] });
    const m = L.marker(ll, { icon, title, alt: title, keyboard: true, riseOnHover: true, zIndexOffset: extra || 0 });
    m.on('click', onClick);
    stationsLayer.addLayer(m);
  }

  /**
   * Perpiešia TIK matomas stoteles: grid sutraukimas (ląstelė EV_CELL px) žemesniuose zoom lygiuose,
   * aukščiausiame – ne daugiau EV_MAX_MARKERS artimiausių centrui. Iš 500+ stotelių DOM'e
   * visada <= ~EV_MAX_MARKERS žymeklių; skaičiavimai – tik su bounds ribose esančiomis stotelėmis.
   */
  function drawEv() {
    if (!map || !evList || !stationsLayer) return;
    const L = window.L;
    stationsLayer.clearLayers();
    const bounds = map.getBounds().pad(0.15);
    const zoom = map.getZoom();
    const vis = [];
    evList.forEach((s) => {
      const lat = Number(s.lat);
      const lon = Number(s.lon);
      if (!Number.isFinite(lat) || !Number.isFinite(lon) || !bounds.contains([lat, lon])) return;
      vis.push({ s, ll: L.latLng(lat, lon), pt: map.latLngToLayerPoint([lat, lon]) });
    });
    const label = (s) => fmt.evTitle(s) + ' – ' + (s.min_price === null || s.min_price === undefined ? 'kaina nenurodyta' : fmt.evPrice(s.min_price));
    if (zoom >= EV_NO_CLUSTER_ZOOM) {
      const c = map.getCenter();
      vis.sort((a, b) => a.ll.distanceTo(c) - b.ll.distanceTo(c));
      vis.slice(0, EV_MAX_MARKERS).forEach((v) => {
        addEvMarker(v.ll, evMarkerEl(v.s), label(v.s), v.s.min_price === 0 ? 500 : 0, () => { if (selectCb) selectCb(v.s); });
      });
      return;
    }
    const cells = new Map();
    vis.forEach((v) => {
      const key = Math.floor(v.pt.x / EV_CELL) + ':' + Math.floor(v.pt.y / EV_CELL);
      const cell = cells.get(key);
      if (cell) cell.push(v); else cells.set(key, [v]);
    });
    const c0 = map.getCenter();
    const dist = (members) => {
      let la = 0;
      let lo = 0;
      members.forEach((v) => { la += v.ll.lat; lo += v.ll.lng; });
      return L.latLng(la / members.length, lo / members.length).distanceTo(c0);
    };
    const ordered = Array.from(cells.values());
    if (ordered.length > EV_MAX_MARKERS) {
      ordered.forEach((m) => { m.d = dist(m); });
      ordered.sort((a, b) => a.d - b.d);
    }
    ordered.slice(0, EV_MAX_MARKERS).forEach((members) => {
      if (members.length === 1) {
        const v = members[0];
        addEvMarker(v.ll, evMarkerEl(v.s), label(v.s), v.s.min_price === 0 ? 500 : 0, () => { if (selectCb) selectCb(v.s); });
        return;
      }
      // Sutrauktas: padėtis – narių centras; paspaudus – priartinama prie narių.
      let la = 0;
      let lo = 0;
      members.forEach((v) => { la += v.ll.lat; lo += v.ll.lng; });
      const ll = L.latLng(la / members.length, lo / members.length);
      const bb = L.latLngBounds(members.map((v) => v.ll));
      addEvMarker(ll, evClusterEl(members), members.length + ' įkrovimo stotelių – priartinti', 200, () => {
        map.fitBounds(bb, { padding: [48, 48], maxZoom: 17 });
      });
    });
  }

  /** EV žymekliai. stations: [S]; opts: {center:[lat,lon], radius, fit}. */
  function renderEv(stations, opts) {
    if (!ensure()) return;
    setAttribution(true);
    stationsLayer.clearLayers();
    items = [];
    evList = Array.isArray(stations) ? stations : [];
    if (opts && opts.center) {
      loadedCenter = opts.center;
      loadedRadius = opts.radius || 5;
      if (opts.fit) {
        suppressMove = true;
        map.setView(opts.center, ZOOM_FOR_RADIUS[opts.radius] || 12, { animate: false });
        setTimeout(() => { suppressMove = false; }, 300);
      }
    }
    drawEv();
  }

  function clearStations() {
    evList = null;
    items = [];
    if (stationsLayer) stationsLayer.clearLayers();
  }


  function setMe(lat, lon, accuracy) {
    if (!ensure()) return;
    const L = window.L;
    meLayer.clearLayers();
    if (fmt.num(accuracy) !== null && accuracy > 30 && accuracy < 5000) {
      meLayer.addLayer(L.circle([lat, lon], { radius: accuracy, className: 'me-acc', interactive: false }));
    }
    meLayer.addLayer(L.circleMarker([lat, lon], { radius: 8, className: 'me-dot', interactive: false }));
  }

  function clearMe() {
    if (meLayer) meLayer.clearLayers();
  }

  function setView(lat, lon, zoom) {
    if (!ensure()) return;
    suppressMove = true;
    map.setView([lat, lon], zoom || map.getZoom(), { animate: false });
    setTimeout(() => { suppressMove = false; }, 300);
  }

  function center() {
    if (!map) return null;
    const c = map.getCenter();
    return { lat: c.lat, lon: c.lng };
  }

  KS.map = {
    available,
    ensure,
    invalidate,
    render,
    renderEv,
    clearStations,
    setMe,
    clearMe,
    setView,
    center,
    get ready() { return !!map; },
    onSelect(cb) { selectCb = cb; },
    onMove(cb) { moveCb = cb; },
  };
})();
