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
    return map;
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
    setMe,
    clearMe,
    setView,
    center,
    get ready() { return !!map; },
    onSelect(cb) { selectCb = cb; },
    onMove(cb) { moveCb = cb; },
  };
})();
