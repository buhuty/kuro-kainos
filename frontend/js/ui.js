/* Kuro Sargas – UI komponentai. SAUGUMAS: API duomenys į DOM patenka TIK per
 * textContent / createElement / setAttribute (niekada per innerHTML). */
(function () {
  'use strict';
  const KS = (window.KS = window.KS || {});
  const fmt = KS.fmt;
  const SVG_NS = 'http://www.w3.org/2000/svg';

  /* ------------------------------------------------------------------ DOM */
  /**
   * el('div', {class: 'a', text: 'tekstas', attrs: {...}, on: {click: fn}}, ...vaikai)
   * Vaikai: Node arba string (string -> teksto mazgas, ne HTML).
   */
  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    applyProps(node, props);
    append(node, children);
    return node;
  }

  function svg(tag, attrs, ...children) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) Object.keys(attrs).forEach((k) => {
      if (attrs[k] !== undefined && attrs[k] !== null) node.setAttribute(k, String(attrs[k]));
    });
    append(node, children);
    return node;
  }

  function applyProps(node, p) {
    if (!p) return;
    if (p.class) node.className = p.class;
    if (p.text !== undefined && p.text !== null) node.textContent = String(p.text);
    if (p.attrs) Object.keys(p.attrs).forEach((k) => {
      const v = p.attrs[k];
      if (v === false || v === undefined || v === null) return;
      node.setAttribute(k, v === true ? '' : String(v));
    });
    if (p.dataset) Object.keys(p.dataset).forEach((k) => { node.dataset[k] = String(p.dataset[k]); });
    if (p.on) Object.keys(p.on).forEach((k) => node.addEventListener(k, p.on[k]));
  }

  function append(node, children) {
    children.flat().forEach((c) => {
      if (c === null || c === undefined || c === false) return;
      node.appendChild(typeof c === 'string' || typeof c === 'number' ? document.createTextNode(String(c)) : c);
    });
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function $(id) {
    return document.getElementById(id);
  }

  /** Statinės (ne API) ikonėlės – sukuriamos per createElementNS. */
  const ICON_PATHS = {
    star: 'm12 17.3 6.2 3.7-1.6-7 5.4-4.7-7.1-.6L12 2 9.1 8.7 2 9.3l5.4 4.7-1.6 7z',
    starOutline: 'm22 9.2-7.2-.6L12 2 9.2 8.6 2 9.2l5.5 4.7L5.8 21 12 17.3l6.2 3.7-1.6-7.1L22 9.2zM12 15.4l-3.8 2.3 1-4.3-3.3-2.9 4.4-.4L12 6.1l1.7 4 4.4.4-3.3 2.9 1 4.3-3.8-2.3z',
    pin: 'M12 2a7 7 0 0 0-7 7c0 5.2 7 13 7 13s7-7.8 7-13a7 7 0 0 0-7-7zm0 9.5a2.5 2.5 0 1 1 0-5 2.5 2.5 0 0 1 0 5z',
    nav: 'M12 2 4.5 20.3l.7.7L12 18l6.8 3 .7-.7z',
    sun: 'M12 7a5 5 0 1 0 0 10 5 5 0 0 0 0-10zM11 1h2v3h-2zm0 19h2v3h-2zM1 11h3v2H1zm19 0h3v2h-3zM4.2 5.6l1.4-1.4 2.1 2.1-1.4 1.4zm12.1 12.1 1.4-1.4 2.1 2.1-1.4 1.4zM4.2 18.4l2.1-2.1 1.4 1.4-2.1 2.1zM16.3 6.3l2.1-2.1 1.4 1.4-2.1 2.1z',
    moon: 'M12.3 2a9 9 0 1 0 9.7 11.6A7.5 7.5 0 0 1 12.3 2z',
    auto: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm0 18V4a8 8 0 0 1 0 16z',
    info: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z',
    alert: 'M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z',
  };

  function icon(name, cls) {
    return svg('svg', { viewBox: '0 0 24 24', class: 'icon ' + (cls || ''), 'aria-hidden': 'true', focusable: 'false' },
      svg('path', { fill: 'currentColor', d: ICON_PATHS[name] || ICON_PATHS.info }));
  }

  /* ------------------------------------------------------------ Mėgstamos */
  /* ks.favorites: [{id, key}] (senas formatas [id] – suderinamas). key – stabilus OSM
   * raktas (pvz. „node/123“), nes statiniame režime DB id po naujo eksporto gali pasikeisti. */
  const favs = {
    MAX: 50,
    entries() {
      const v = KS.store.get('favorites', []);
      if (!Array.isArray(v)) return [];
      const out = [];
      const seen = new Set();
      v.forEach((x) => {
        const id = typeof x === 'object' && x ? x.id : x;
        if (!Number.isSafeInteger(id) || id < 1 || seen.has(id)) return;
        seen.add(id);
        const key = typeof x === 'object' && x && typeof x.key === 'string' && x.key.length <= 80 ? x.key : null;
        out.push({ id, key });
      });
      return out;
    },
    list() {
      return this.entries().map((e) => e.id);
    },
    has(id) {
      return this.list().indexOf(id) !== -1;
    },
    save(entries) {
      KS.store.set('favorites', entries.slice(0, this.MAX));
    },
    /** Grąžina true (įtraukta), false (pašalinta) arba null (pasiektas limitas). */
    toggle(station) {
      const id = station.id;
      const l = this.entries();
      const i = l.findIndex((e) => e.id === id);
      if (i === -1) {
        if (l.length >= this.MAX) return null;
        l.unshift({ id, key: typeof station.key === 'string' ? station.key : null });
      } else {
        l.splice(i, 1);
      }
      this.save(l);
      document.dispatchEvent(new CustomEvent('ks:favs', { detail: { id, on: i === -1 } }));
      return i === -1;
    },
    /** Statiniame režime rastos pagal key degalinės – atnaujinami id. */
    remap(list) {
      if (!Array.isArray(list) || !list.length) return;
      const l = this.entries();
      list.forEach((r) => {
        const e = l.find((x) => x.id === r.from);
        if (e && Number.isSafeInteger(r.to)) { e.id = r.to; if (r.key) e.key = r.key; }
      });
      const seen = new Set();
      this.save(l.filter((e) => (seen.has(e.id) ? false : seen.add(e.id))));
    },
  };

  function favButton(station, extraCls) {
    const id = station.id;
    const btn = el('button', {
      class: 'fav-btn ' + (extraCls || ''),
      attrs: { type: 'button' },
      dataset: { favId: id },
    });
    const render = () => {
      const on = favs.has(id);
      clear(btn);
      btn.appendChild(icon(on ? 'star' : 'starOutline'));
      btn.classList.toggle('on', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
      btn.setAttribute('aria-label', 'Mano degalinės');
      btn.title = on ? 'Pašalinti iš „Mano degalinės“' : 'Įtraukti į „Mano degalinės“';
    };
    render();
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const on = favs.toggle(station);
      if (on === null) toast('Daugiausia ' + favs.MAX + ' degalinių. Pašalinkite kurią nors iš „Mano degalinės“.');
      else toast(on ? '★ Įtraukta į „Mano degalinės“' : 'Pašalinta iš „Mano degalinės“');
    });
    btn._render = render;
    return btn;
  }

  document.addEventListener('ks:favs', (e) => {
    document.querySelectorAll('.fav-btn').forEach((b) => {
      if (Number(b.dataset.favId) === e.detail.id && typeof b._render === 'function') b._render();
    });
  });


  /* ---------------------------------------------------- EV mėgstamos (ks.evFavorites) */
  /* Saugomi tik ev_key eilutės („IBG:258“), nes DB id GitHub Actions eksporte nestabilus. */
  const EV_KEY_RX = /^[A-Za-z0-9]{1,8}:\d{1,9}$/;
  const evFavs = {
    MAX: 50,
    list() {
      const v = KS.store.get('evFavorites', []);
      if (!Array.isArray(v)) return [];
      const seen = new Set();
      return v.filter((k) => typeof k === 'string' && EV_KEY_RX.test(k) && !seen.has(k) && seen.add(k)).slice(0, this.MAX);
    },
    has(key) {
      return this.list().indexOf(key) !== -1;
    },
    /** true (įtraukta), false (pašalinta) arba null (limitas / netinkamas raktas). */
    toggle(key) {
      if (typeof key !== 'string' || !EV_KEY_RX.test(key)) return null;
      const l = this.list();
      const i = l.indexOf(key);
      if (i === -1) {
        if (l.length >= this.MAX) return null;
        l.unshift(key);
      } else {
        l.splice(i, 1);
      }
      KS.store.set('evFavorites', l);
      document.dispatchEvent(new CustomEvent('ks:evfavs', { detail: { key, on: i === -1 } }));
      return i === -1;
    },
  };

  function evFavButton(station, extraCls) {
    const key = station.id;
    const btn = el('button', {
      class: 'fav-btn ev-fav-btn ' + (extraCls || ''),
      attrs: { type: 'button' },
      dataset: { evKey: key },
    });
    const render = () => {
      const on = evFavs.has(key);
      clear(btn);
      btn.appendChild(icon(on ? 'star' : 'starOutline'));
      btn.classList.toggle('on', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
      btn.setAttribute('aria-label', 'Mano degalinės');
      btn.title = on ? 'Pašalinti iš „Mano degalinės“' : 'Įtraukti į „Mano degalinės“';
    };
    render();
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const on = evFavs.toggle(key);
      if (on === null) toast('Daugiausia ' + evFavs.MAX + ' stotelių. Pašalinkite kurią nors iš „Mano degalinės“.');
      else toast(on ? '★ Įtraukta į „Mano degalinės“' : 'Pašalinta iš „Mano degalinės“');
    });
    btn._render = render;
    return btn;
  }

  document.addEventListener('ks:evfavs', (e) => {
    document.querySelectorAll('.ev-fav-btn').forEach((b) => {
      if (b.dataset.evKey === e.detail.key && typeof b._render === 'function') b._render();
    });
  });

  /* -------------------------------------------------------- Segmentai */
  /** Radio tipo „chip'ų“ grupė. options: [{id, label, aria?}] */
  function segmented(container, options, current, onChange) {
    clear(container);
    const btns = options.map((o) => {
      const b = el('button', {
        class: 'seg-btn',
        text: o.label,
        attrs: { type: 'button', role: 'radio', 'aria-checked': String(o.id) === String(current) ? 'true' : 'false', 'aria-label': o.aria || null },
        dataset: { value: o.id },
      });
      b.addEventListener('click', () => {
        if (b.getAttribute('aria-checked') === 'true') return;
        btns.forEach((x) => x.setAttribute('aria-checked', x === b ? 'true' : 'false'));
        onChange(o.id);
      });
      container.appendChild(b);
      return b;
    });
    return {
      set(value) {
        btns.forEach((x) => x.setAttribute('aria-checked', x.dataset.value === String(value) ? 'true' : 'false'));
      },
    };
  }

  /* ----------------------------------------------------- Kainų elementai */
  function freshBadge(p, small) {
    const f = fmt.freshness(p);
    const node = el('span', { class: 'fresh-badge ' + f.cls + (small ? ' small' : ''), attrs: { title: f.label } },
      el('span', { class: 'fresh-dot', text: f.icon, attrs: { 'aria-hidden': 'true' } }),
      el('span', { text: f.text }));
    if (f.old) node.appendChild(el('span', { class: 'old-tag', text: 'Sena kaina' }));
    return node;
  }

  function diffBadge(p) {
    const d = p ? fmt.diff(p.price_diff) : null;
    if (!d) return null;
    return el('span', { class: 'diff ' + d.cls, text: d.text, attrs: { title: d.label, 'aria-label': d.label } });
  }

  /**
   * Degalinės kortelė sąraše.
   * opts: {fuel, distanceKm, rank, cheapest, onOpen}
   */
  function stationCard(s, opts) {
    const fuel = opts.fuel;
    const p = fmt.priceOf(s, fuel);
    const title = fmt.stationTitle(s);
    const addr = fmt.stationAddress(s);
    const brand = typeof s.brand === 'string' && s.brand && s.brand.toLowerCase() !== title.toLowerCase() ? s.brand : '';
    const dist = fmt.num(opts.distanceKm);
    const f = fmt.freshness(p);

    const card = el('article', { class: 'card' + (opts.cheapest ? ' is-cheapest' : '') + (p ? '' : ' no-price') + (f.old ? ' is-old' : '') });
    const main = el('button', { class: 'card-main', attrs: { type: 'button' } });
    const aria = [title, p ? fmt.fuelName(fuel) + ' ' + fmt.price(p.price) : fmt.fuelName(fuel) + ' – nėra duomenų',
      p ? f.text : '', dist !== null ? 'atstumas ' + fmt.distance(dist) : ''].filter(Boolean).join(', ');
    main.setAttribute('aria-label', aria + '. Atidaryti detaliai');

    const head = el('div', { class: 'card-head' },
      opts.rank ? el('span', { class: 'rank', text: '#' + opts.rank }) : null,
      el('div', { class: 'card-titles' },
        el('span', { class: 'card-title', text: title }),
        (brand || addr) ? el('span', { class: 'card-sub', text: [brand, addr].filter(Boolean).join(' · ') }) : null));

    let priceRow;
    if (p) {
      priceRow = el('div', { class: 'card-price-row' },
        el('div', { class: 'price-wrap' },
          el('span', { class: 'fuel-tag', text: fmt.fuelShort(fuel), attrs: { title: fmt.fuelName(fuel) } }),
          el('span', { class: 'price-big', text: fmt.price(p.price) })),
        diffBadge(p),
        opts.cheapest ? el('span', { class: 'cheap-tag', text: '👑 Pigiausia' }) : null);
    } else {
      priceRow = el('div', { class: 'card-price-row' },
        el('span', { class: 'fuel-tag', text: fmt.fuelShort(fuel) }),
        el('span', { class: 'price-none', text: fuel + ' – nėra duomenų' }));
    }

    const meta = el('div', { class: 'card-meta' },
      p ? freshBadge(p) : el('span', { class: 'muted small', text: 'Šios rūšies kainos šaltinis nepateikia' }),
      dist !== null ? el('span', { class: 'dist' }, icon('pin', 'icon-sm'), fmt.distance(dist)) : null);

    main.append(head, priceRow, meta);
    main.addEventListener('click', () => opts.onOpen && opts.onOpen(s));
    card.append(main, favButton(s));
    return card;
  }

  /* ------------------------------------------------------------ EV kortelė */
  function occBadge(s, small) {
    const o = fmt.evOccupancy(s);
    return el('span', { class: 'fresh-badge occ-badge ' + o.cls + (small ? ' small' : ''), dataset: { occ: o.kind } },
      el('span', { class: 'fresh-dot', text: o.icon, attrs: { 'aria-hidden': 'true' } }),
      el('span', { text: o.text }));
  }

  /** Mažos žymos: dinaminė kaina („dabar“) ir papildomi mokesčiai. */
  function evTags(connectors, fee, feeNote) {
    const tags = [];
    if ((connectors || []).some((c) => c && c.time_of_day)) {
      tags.push(el('span', { class: 'ev-chip tod', text: 'dabar*', attrs: { title: 'Kaina keičiasi pagal paros laiką – rodoma dabartinė' } }));
    }
    if (fee) tags.push(el('span', { class: 'ev-chip fee', text: '+ mokestis', attrs: { title: feeNote || 'Yra papildomų mokesčių' } }));
    return tags;
  }

  function evPriceNode(price, cls) {
    return el('span', { class: (price === null || price === undefined ? 'price-none ev-price none' : cls + ' ev-price') + (price === 0 ? ' free' : ''), text: fmt.evPrice(price) });
  }

  /**
   * EV stotelės kortelė (S forma, §8). opts: {distanceKm, rank, cheapest, onOpen}
   */
  function evCard(s, opts) {
    const title = fmt.evTitle(s);
    const price = fmt.num(s.min_price);
    const dist = fmt.num(opts.distanceKm);
    const addr = [s.operator, fmt.evAddress(s)].filter(Boolean).join(' · ');
    const occ = fmt.evOccupancy(s);
    const conns = (Array.isArray(s.connectors) ? s.connectors : []);

    const card = el('article', { class: 'card ev-card' + (opts.cheapest ? ' is-cheapest' : '') + (price === null ? ' no-price' : ''), dataset: { evKey: s.id } });
    const main = el('button', { class: 'card-main', attrs: { type: 'button' } });
    main.setAttribute('aria-label', [title, price !== null ? fmt.evPrice(price) : 'kaina nenurodyta',
      fmt.num(s.max_kw) ? fmt.evKw(s.max_kw) : '', occ.text, dist !== null ? 'atstumas ' + fmt.distance(dist) : ''].filter(Boolean).join(', ') + '. Atidaryti detaliai');

    const head = el('div', { class: 'card-head' },
      opts.rank ? el('span', { class: 'rank', text: '#' + opts.rank }) : null,
      el('div', { class: 'card-titles' },
        el('span', { class: 'card-title', text: title }),
        addr ? el('span', { class: 'card-sub', text: addr }) : null));

    const priceRow = el('div', { class: 'card-price-row' },
      el('div', { class: 'price-wrap' },
        el('span', { class: 'fuel-tag ev-tag', text: fmt.num(s.max_kw) ? '⚡ ' + fmt.evKw(s.max_kw) : '⚡ galia nežinoma', attrs: { title: 'Didžiausia galia' } }),
        evPriceNode(price, 'price-big')),
      evTags(conns, s.has_extra_fee, s.fee_note),
      opts.cheapest ? el('span', { class: 'cheap-tag', text: '👑 Pigiausia' }) : null);

    const chips = conns.slice(0, 4).map((c) => el('span', { class: 'conn-chip pc-' + String(c.power_class || '').toLowerCase(),
      text: fmt.connName(c.type) + (fmt.num(c.max_kw) ? ' · ' + fmt.evKw(c.max_kw) : '') }));
    if (conns.length > 4) chips.push(el('span', { class: 'conn-chip more', text: '+' + (conns.length - 4) }));

    const meta = el('div', { class: 'card-meta' },
      occBadge(s),
      dist !== null ? el('span', { class: 'dist' }, icon('pin', 'icon-sm'), fmt.distance(dist)) : null);

    main.append(head, priceRow, chips.length ? el('div', { class: 'conn-chips' }, chips) : null, meta);
    main.addEventListener('click', () => opts.onOpen && opts.onOpen(s));
    card.append(main, evFavButton(s));
    return card;
  }

  function skeletonList(n) {
    const frag = document.createDocumentFragment();
    for (let i = 0; i < n; i++) {
      frag.appendChild(el('div', { class: 'card skeleton', attrs: { 'aria-hidden': 'true' } },
        el('div', { class: 'sk sk-title' }), el('div', { class: 'sk sk-sub' }),
        el('div', { class: 'sk sk-price' }), el('div', { class: 'sk sk-meta' })));
    }
    const wrap = el('div', { class: 'skeleton-wrap', attrs: { role: 'status' } },
      el('span', { class: 'visually-hidden', text: 'Kraunama…' }));
    wrap.appendChild(frag);
    return wrap;
  }

  function stateBox(kind, title, text, actions) {
    return el('div', { class: 'state-box ' + kind, attrs: { role: kind === 'error' ? 'alert' : null } },
      el('div', { class: 'state-icon', text: kind === 'error' ? '⚠️' : kind === 'info' ? 'ℹ️' : '⭐', attrs: { 'aria-hidden': 'true' } }),
      el('p', { class: 'state-title', text: title }),
      text ? el('p', { class: 'state-text', text }) : null,
      actions && actions.length ? el('div', { class: 'state-actions' }, actions) : null);
  }

  function errorState(err, onRetry) {
    const isApi = err instanceof KS.ApiError;
    const msg = isApi && err.message ? err.message : 'Nenumatyta klaida. Bandykite dar kartą.';
    const title = isApi && err.kind === 'config' ? 'Duomenys nepasiekiami' : 'Nepavyko įkelti duomenų';
    const actions = [];
    const isCfg = isApi && err.kind === 'config';
    const retry = isCfg && KS.app && KS.app.retryConnect ? KS.app.retryConnect : onRetry;
    if (retry) actions.push(el('button', { class: 'btn btn-primary', text: 'Bandyti dar kartą', attrs: { type: 'button' }, on: { click: (ev) => {
      const b = ev.currentTarget;
      b.disabled = true;
      let p;
      try { p = retry(); } catch (e) { p = null; }
      Promise.resolve(p).catch(() => {}).finally(() => { b.disabled = false; });
    } } }));
    return stateBox('error', title, msg, actions);
  }

  function emptyState(title, text, actions, kind) {
    return stateBox(kind || 'empty', title, text, actions);
  }

  /** Paaiškinimas apie 98 benziną (ENA jo neteikia). */
  function no98Note() {
    return el('div', { class: 'note-98', attrs: { role: 'note' } },
      el('strong', { text: '98 benzino kainų šiuo metu nėra. ' }),
      'Kainų šaltinis – Lietuvos energetikos agentūra – 98 benzino kainų neteikia. Pasirinkite 95, D arba LPG.');
  }

  /* ------------------------------------------------------------- Toast */
  let toastTimer = null;
  let toastHideTimer = null;
  function toast(msg) {
    const t = $('toast');
    clearTimeout(toastTimer);
    clearTimeout(toastHideTimer);
    t.textContent = msg;
    t.hidden = false;
    requestAnimationFrame(() => t.classList.add('show'));
    toastTimer = setTimeout(() => {
      t.classList.remove('show');
      toastHideTimer = setTimeout(() => { t.hidden = true; }, 250);
    }, 2200);
  }

  /* ------------------------------------------------------- Apatinis lapas */
  const sheet = { open: false, pushed: false, onClose: null, lastFocus: null };

  function openSheet(content, opts = {}) {
    const node = $('sheet');
    const body = $('sheet-body');
    clear(body);
    body.appendChild(content);
    body.scrollTop = 0;
    node.classList.toggle('compact', !!opts.compact);
    node.setAttribute('aria-label', opts.label || 'Informacija');
    sheet.onClose = opts.onClose || null;
    if (!sheet.open) {
      sheet.open = true;
      sheet.lastFocus = document.activeElement;
      node.hidden = false;
      $('sheet-backdrop').hidden = false;
      node.style.transform = '';
      requestAnimationFrame(() => {
        node.classList.add('open');
        $('sheet-backdrop').classList.add('open');
      });
      try {
        history.pushState({ ksSheet: true }, '');
        sheet.pushed = true;
      } catch (e) {
        sheet.pushed = false;
      }
      document.body.classList.add('sheet-open');
      setTimeout(() => { $('sheet-close').focus({ preventScroll: true }); }, 50);
    }
  }

  function closeSheet(fromPopState) {
    if (!sheet.open) return;
    sheet.open = false;
    const node = $('sheet');
    node.classList.remove('open');
    node.style.transform = '';
    $('sheet-backdrop').classList.remove('open');
    document.body.classList.remove('sheet-open');
    setTimeout(() => {
      if (!sheet.open) {
        node.hidden = true;
        $('sheet-backdrop').hidden = true;
        clear($('sheet-body'));
      }
    }, 260);
    if (sheet.pushed && !fromPopState) {
      sheet.pushed = false;
      history.back();
    }
    sheet.pushed = false;
    const cb = sheet.onClose;
    sheet.onClose = null;
    if (cb) cb();
    document.dispatchEvent(new CustomEvent('ks:sheetclosed'));
    if (sheet.lastFocus && typeof sheet.lastFocus.focus === 'function' && document.contains(sheet.lastFocus)) {
      sheet.lastFocus.focus({ preventScroll: true });
    }
  }

  function initSheet() {
    $('sheet-close').addEventListener('click', () => closeSheet(false));
    $('sheet-backdrop').addEventListener('click', () => closeSheet(false));
    window.addEventListener('popstate', () => { if (sheet.open) closeSheet(true); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && sheet.open) closeSheet(false); });

    // Uždarymas braukiant žemyn (kai turinys užslinktas į viršų).
    const node = $('sheet');
    const body = $('sheet-body');
    let startY = null;
    let dy = 0;
    let startT = 0;
    node.addEventListener('touchstart', (e) => {
      if (e.touches.length !== 1) return;
      const onGrip = e.target.closest('#sheet-grip');
      if (!onGrip && body.scrollTop > 0) { startY = null; return; }
      if (e.target.closest('.chart, input, select, textarea')) { startY = null; return; }
      startY = e.touches[0].clientY;
      startT = Date.now();
      dy = 0;
    }, { passive: true });
    node.addEventListener('touchmove', (e) => {
      if (startY === null) return;
      dy = e.touches[0].clientY - startY;
      if (dy > 0) {
        node.classList.add('dragging');
        node.style.transform = 'translateY(' + dy + 'px)';
        if (e.cancelable) e.preventDefault();
      } else {
        node.style.transform = '';
      }
    }, { passive: false });
    const end = () => {
      if (startY === null) return;
      node.classList.remove('dragging');
      const fast = dy > 40 && Date.now() - startT < 250;
      if (dy > 110 || fast) closeSheet(false);
      else node.style.transform = '';
      startY = null;
      dy = 0;
    };
    node.addEventListener('touchend', end);
    node.addEventListener('touchcancel', end);
  }

  /* -------------------------------------------------- Kainų grafikas (SVG) */
  /** Laiptuotas kainų grafikas; carried segmentai – punktyru, taškai tik realiems įrašams. */
  function priceChart(h) {
    const pts = (Array.isArray(h.points) ? h.points : [])
      .map((p) => ({ t: Date.parse(p.t), price: fmt.num(p.price), carried: !!p.carried }))
      .filter((p) => Number.isFinite(p.t) && p.price !== null && p.price > 0)
      .sort((a, b) => a.t - b.t);
    if (pts.length === 0) return null;

    const W = 340;
    const H = 180;
    const L = 8;
    const R = 8;
    const T = 22;
    const B = 26;
    let t0 = Date.parse(h.from);
    let t1 = Date.parse(h.to);
    if (!Number.isFinite(t0)) t0 = pts[0].t;
    if (!Number.isFinite(t1)) t1 = pts[pts.length - 1].t;
    if (t1 <= t0) t1 = t0 + 3600 * 1000;
    const prices = pts.map((p) => p.price);
    const minP = Math.min(...prices); // iš pačių taškų – žymos visada atitinka liniją
    const maxP = Math.max(...prices);
    const span = maxP - minP;
    const pad = span < 0.01 ? 0.01 : span * 0.15;
    const lo = minP - pad;
    const hi = maxP + pad;
    const x = (t) => L + ((Math.min(Math.max(t, t0), t1) - t0) / (t1 - t0)) * (W - L - R);
    const y = (p) => T + (1 - (p - lo) / (hi - lo)) * (H - T - B);
    const r = (v) => Math.round(v * 10) / 10;

    let solid = '';
    let dashed = '';
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i];
      const b = pts[i + 1];
      const seg = 'M' + r(x(a.t)) + ' ' + r(y(a.price)) + 'H' + r(x(b.t)) + 'V' + r(y(b.price));
      if (b.carried) dashed += seg; else solid += seg;
    }
    if (pts.length === 1) solid = 'M' + r(x(pts[0].t)) + ' ' + r(y(pts[0].price)) + 'H' + r(x(t1));

    const label = 'Kainų istorija: mažiausia ' + fmt.price(minP) + ', didžiausia ' + fmt.price(maxP) +
      ', pokyčių ' + (fmt.num(h.changes) !== null ? h.changes : 0);
    const root = svg('svg', { viewBox: '0 0 ' + W + ' ' + H, class: 'chart', role: 'img', 'aria-label': label });
    root.appendChild(svg('title', null, label));

    // Min / max pagalbinės linijos ir žymos.
    const yMax = y(maxP);
    const yMin = y(minP);
    root.appendChild(svg('line', { x1: L, x2: W - R, y1: r(yMax), y2: r(yMax), class: 'chart-grid' }));
    if (Math.abs(yMin - yMax) > 2) root.appendChild(svg('line', { x1: L, x2: W - R, y1: r(yMin), y2: r(yMin), class: 'chart-grid' }));
    root.appendChild(svg('text', { x: W - R, y: r(yMax - 6), 'text-anchor': 'end', class: 'chart-label' }, 'maks. ' + fmt.price(maxP)));
    if (Math.abs(yMin - yMax) > 2) {
      root.appendChild(svg('text', { x: W - R, y: r(Math.min(yMin + 14, H - B + 12)), 'text-anchor': 'end', class: 'chart-label' }, 'min. ' + fmt.price(minP)));
    }
    if (solid) root.appendChild(svg('path', { d: solid, class: 'chart-line' }));
    if (dashed) root.appendChild(svg('path', { d: dashed, class: 'chart-line dashed' }));
    pts.forEach((p) => {
      if (!p.carried) root.appendChild(svg('circle', { cx: r(x(p.t)), cy: r(y(p.price)), r: 3.5, class: 'chart-dot' }));
    });
    // Laiko ašis.
    root.appendChild(svg('line', { x1: L, x2: W - R, y1: H - B + 4, y2: H - B + 4, class: 'chart-axis' }));
    root.appendChild(svg('text', { x: L, y: H - 6, class: 'chart-label' }, fmt.shortDate(new Date(t0).toISOString())));
    root.appendChild(svg('text', { x: W - R, y: H - 6, 'text-anchor': 'end', class: 'chart-label' }, 'šiandien'));
    return root;
  }

  /** Kasdienės LT statistikos grafikas (žemiausia / vidurkis / aukščiausia kaina). */
  function dailyStatsChart(data) {
    const pts = (Array.isArray(data && data.points) ? data.points : [])
      .map((p) => ({
        date: typeof p.date === 'string' ? p.date : '',
        min: fmt.num(p.min_price),
        avg: fmt.num(p.avg_price),
        max: fmt.num(p.max_price),
      }))
      .filter((p) => p.date && p.min !== null && p.avg !== null && p.max !== null);
    if (pts.length < 2) return null;

    const W = 340;
    const H = 176;
    const L = 8;
    const R = 8;
    const T = 22;
    const B = 26;
    const allMin = Math.min(...pts.map((p) => p.min));
    const allMax = Math.max(...pts.map((p) => p.max));
    const span = allMax - allMin;
    const pad = span < 0.02 ? 0.02 : span * 0.14;
    const lo = allMin - pad;
    const hi = allMax + pad;
    const x = (i) => L + (i / (pts.length - 1)) * (W - L - R);
    const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    const r = (v) => Math.round(v * 10) / 10;

    const pathOf = (key) => pts.map((p, i) => (i === 0 ? 'M' : 'L') + r(x(i)) + ' ' + r(y(p[key]))).join(' ');
    const bandTop = pts.map((p, i) => (i === 0 ? 'M' : 'L') + r(x(i)) + ' ' + r(y(p.max))).join(' ');
    const bandBot = pts.slice().reverse().map((p, i) => 'L' + r(x(pts.length - 1 - i)) + ' ' + r(y(p.min))).join(' ');
    const bandD = bandTop + ' ' + bandBot + ' Z';

    const label = 'Lietuvos dienos kainų statistika (' + pts.length + ' d.): žemiausia ' +
      fmt.price(allMin) + ', aukščiausia ' + fmt.price(allMax);
    const root = svg('svg', { viewBox: '0 0 ' + W + ' ' + H, class: 'chart stats-chart', role: 'img', 'aria-label': label });
    root.appendChild(svg('title', null, label));

    const yMax = y(allMax);
    const yMin = y(allMin);
    root.appendChild(svg('line', { x1: L, x2: W - R, y1: r(yMax), y2: r(yMax), class: 'chart-grid' }));
    if (Math.abs(yMin - yMax) > 2) root.appendChild(svg('line', { x1: L, x2: W - R, y1: r(yMin), y2: r(yMin), class: 'chart-grid' }));
    root.appendChild(svg('text', { x: W - R, y: r(yMax - 6), 'text-anchor': 'end', class: 'chart-label' }, 'maks. ' + fmt.price(allMax)));
    if (Math.abs(yMin - yMax) > 2) {
      root.appendChild(svg('text', { x: W - R, y: r(Math.min(yMin + 14, H - B + 12)), 'text-anchor': 'end', class: 'chart-label' }, 'min. ' + fmt.price(allMin)));
    }
    root.appendChild(svg('path', { d: bandD, class: 'stats-band' }));
    root.appendChild(svg('path', { d: pathOf('max'), class: 'chart-line stats-max' }));
    root.appendChild(svg('path', { d: pathOf('avg'), class: 'chart-line stats-avg' }));
    root.appendChild(svg('path', { d: pathOf('min'), class: 'chart-line stats-min' }));

    if (pts.length <= 31) {
      const last = pts.length - 1;
      [0, last].forEach((idx) => {
        root.appendChild(svg('circle', { cx: r(x(idx)), cy: r(y(pts[idx].min)), r: 3, class: 'stats-dot-min' }));
        root.appendChild(svg('circle', { cx: r(x(idx)), cy: r(y(pts[idx].avg)), r: 3, class: 'stats-dot-avg' }));
        root.appendChild(svg('circle', { cx: r(x(idx)), cy: r(y(pts[idx].max)), r: 3, class: 'stats-dot-max' }));
      });
    }
    root.appendChild(svg('line', { x1: L, x2: W - R, y1: H - B + 4, y2: H - B + 4, class: 'chart-axis' }));
    root.appendChild(svg('text', { x: L, y: H - 6, class: 'chart-label' }, pts[0].date));
    root.appendChild(svg('text', { x: W - R, y: H - 6, 'text-anchor': 'end', class: 'chart-label' }, pts[pts.length - 1].date));
    return root;
  }

  KS.ui = {
    el, svg, clear, $, icon, favs, favButton, evFavs, evFavButton, evCard, evTags, evPriceNode, occBadge, segmented, freshBadge, diffBadge, stationCard,
    skeletonList, errorState, emptyState, no98Note, toast, openSheet, closeSheet, initSheet,
    priceChart, dailyStatsChart, get sheetOpen() { return sheet.open; },
  };
})();
