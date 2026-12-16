# Kuro Sargas – CEO ataskaita Direktoriui

## 1 etapas: DB ir Waze/OSM surinkėjai ✅

**Komanda:** `architect` → `waze-scraper` → (`tester` ‖ `qa-security`) → `waze-scraper` (QA pataisymai).

### Kas padaryta
- `backend/database.py` – SQLite (WAL): `stations`, `current_prices` (su `prev_price`, `updated_at_source`, `checked_at`), `price_history`, `geocode_cache`, `sync_log`; indeksai `(lat,lon)`, `city`, `brand`, `(fuel,price)`, `(station_id,fuel,recorded_at)`. `upsert_price` grąžina `new/changed/unchanged/stale` – istorija rašoma tik pasikeitus kainai.
- `backend/scrapers/osm_stations.py` – Overpass (3 veidrodžiai), tinklų normalizavimas (Circle K, Neste, Viada, Orlen, Baltic Petroleum, EMSI, Skulas, Alauša, Jozita, Kvistija, Saurida, Stateta ir kt.), miesto priskyrimas pagal ~65 LT miestų sąrašą.
- `backend/scrapers/waze_prices.py` – pilnas Waze adapteris (regionų/magistralių tinklelis, 3–5 s pauzės, susiejimas < 150 m, archyvavimas).
- `backend/scrapers/ena_prices.py` – **naujas pagrindinis kainų šaltinis** (žr. sprendimus).
- `backend/scrapers/http_util.py` – ribotas backoff (2/4/8 s + jitter) tik timeout/429/5xx, `Retry-After` gerbimas.
- `backend/scrapers/run_all.py` – `sync_all()` planuokliui: OSM kas 7 d., kainos kiekvieną kartą.

### Savarankiški sprendimai (Direktoriui įvertinti)
1. **Waze kainų API nepasiekiamas.** Iš šio PC visi Waze live-map API endpoint'ai (`georss`, `autocomplete`, `venues`, `SearchServer`) grąžina **HTTP 403** (botų apsauga); `rtserver` – 404. Apsaugos sąmoningai **neapeinama**. Adapteris paliktas (įjungiamas `KURO_PRICE_SOURCES=ena,waze`), po 2×403 iš eilės sustoja, kad netrukdytų serveriui.
2. **Pagrindinis kainų šaltinis – Lietuvos energetikos agentūra (ENA)**, viešas API `api-degalukainos.ena.lt/api/v1/public/prices/latest` (naudojamas oficialiame `degalukainos.ena.lt` žemėlapyje). Viena užklausa = ~760 LT degalinių su koordinatėmis, 95/D/LPG kainomis ir pateikimo laiku. Valstybinis, viešas, be slapukų, serveris pats leidžia 60 užkl./min – mes darome 1 per 2 val. **Apribojimai:** nėra 98 benzino; kainos be lojalumo nuolaidų; dalis įmonių teikia kartą per darbo dieną (todėl šviežumo ženkleliai ypač svarbūs).
3. `*.db` įtrauktas į `.gitignore` (duomenys negeneruojami į repo); Python priklausomybės – `.venv/` + `requirements.txt` (sistema nekeista).
4. Susiejimas su OSM teikia pirmenybę tam pačiam tinklui – kainos „neperšoka“ į kitos degalinės įrašą kitapus gatvės.

### Testai
- `pytest` (be tinklo): **116 passed**.
- Realus Vilniaus testas (`pytest -m network`): **4 passed** – OSM 119 degalinių (Neste 29, Circle K 24, Viada 20, EMSI 12, Baltic Petroleum 11…), ENA **309 kainos** (95: 116, D: 116, LPG: 77; D 1,969–2,199 €, 95 1,569–1,789 €), 116/119 ENA degalinių susieta su OSM. Waze – 403, užregistruota `sync_log`, kiti duomenys nepaliesti.

### qa-security
Kritinių nerasta (SQL visur parametrizuotas, jokių DELETE, timeout'ai visur). Rasta 6 vidutinės + 11 smulkių – **visos pataisytos**: senesnė kaina nebeperrašo naujesnės (`stale`), viena bloga ENA eilutė/DB klaida nebesustabdo viso rinkimo, ateities laikai nukerpami (šviežumas negali „įšalti“), plačiau gaudomos httpx klaidos, saugus `log_sync`, Waze sustoja po 5 klaidų iš eilės, `tzdata` priklausomybė, neutralus `User-Agent`.

---

## 2 etapas: FastAPI ir šviežumo indikatoriai ✅

**Komanda:** `backend-api` → (`qa-security` ‖ `tester`) → `backend-api` (pataisymai).

### Kas padaryta
- `backend/main.py` (`create_app()`), `backend/freshness.py`, `backend/geocode.py`.
- Endpoint'ai: `/api/nearby` (sort `price|distance|updated`), `/api/cheapest-lt` (`city` nejautrus diakritikai: „Siauliai“ = „Šiauliai“, `max_age_days`, 0 = be ribos), `/api/cities` (papildomas – miestų filtrui UI), `/api/station/{id}`, `/api/station/{id}/history` (taškai + min/max/current, „Kaupiama istorija“), `/api/stations/batch`, `/api/geocode` (Nominatim, `countrycodes=lt`, ≤1 užkl./s globaliai, talpykla 30 d., neigiama talpykla 1 d.), `/api/status`, `POST /api/refresh`.
- Kiekviena kaina: `price, prev_price, price_diff, updated_at, age_minutes, freshness (fresh/aging/stale), freshness_text` („atnaujinta prieš 35 min.“, „prieš 8 d.“, „atnaujinimo laikas nežinomas“). Visos 4 rūšys visada grąžinamos (`98: null`, nes ENA 98 neteikia).
- APScheduler per `lifespan`: kas 2 val. (`KURO_SYNC_INTERVAL_H`), pirmas paleidimas po 30 s jei DB tuščia/pasenusi, `DISABLE_SCHEDULER=1` testams; bendras lock'as neleidžia rankiniam ir planuoklio sync vykti kartu.
- CORS (`capacitor://localhost`, `http(s)://localhost`, + `KURO_CORS_ORIGINS`), rate-limit (120/min API, 20/min geocode per IP, LRU, IPv6 /64), JSON klaidos lietuviškai, saugumo antraštės, statiniai `frontend/` failai.

### Savarankiški sprendimai
1. **Šviežumas niekada „nemeluoja“:** jei šaltinis nepateikė laiko, naudojamas kainos atsiradimo laikas iš `price_history`, o ne `checked_at` (kuris atsinaujina kas sync ir rodytų „ką tik“). Nežinoma → `stale` + „atnaujinimo laikas nežinomas“. Slenksčiai: fresh < 24 val., aging 24–72 val., stale > 72 val.
2. Degalinės be pasirinkto kuro kainos `nearby` rodomos sąrašo gale (`only_priced=true` – paslepia).
3. `/api/refresh`: be `KURO_ADMIN_TOKEN` leidžiamas tik iš paties serverio (loopback), ne dažniau kas 10 min. ir ne anksčiau kaip 15 min. po sėkmingo sync – apsauga, kad ENA/Overpass nebūtų apkraunami.
4. `/api/docs` tik su `KURO_DEBUG=1`. Serveris turi veikti su **1 uvicorn workeriu** (planuoklis ir Nominatim ribojimas – proceso lygio).
5. CSP per serverį nededamas, nes APK atveju HTML kraunamas iš APK, o ne iš serverio; Leaflet bus laikomas lokaliai.

### Testai
- `pytest`: **293 passed** (be tinklo), realus Nominatim testas – passed.
- E2E su realia visos LT DB (876 degalinės, 2042 ENA kainos): `/api/nearby` mediana **~10 ms** (reikalavimas < 200 ms), `cheapest-lt` ~4 ms; CORS preflight `capacitor://localhost` OK; NaN/Infinity nerasta 33 endpoint'ų variantuose.
- Realūs pavyzdžiai: pigiausias dyzelinas LT – Bonsa Rietavas 1,94 €; pigiausias 95 Kaune – Jozita 1,57 €.

### qa-security
Kritinių nerasta (SQL parametrizuotas, CORS be `*`, path traversal neįmanomas, stack trace nenuteka). 5 vidutinės + 11 smulkių; pataisytos visos aktualios (šviežumo „ką tik“ klaida, rate-limiter apėjimas, geocode gijų užėmimas, neapsaugotas refresh, 500 be CORS, vidinių klaidų nutekėjimas per `/api/status`). Palikta sąmoningai: UA kontaktas (konfigūruojamas vėliau), reverse-proxy pastaba (README), XSS – perduota `mobile-ui` (tik `textContent`).

---

## 3 etapas: Mobilioji sąsaja ir žemėlapis ✅

**Komanda:** `mobile-ui` → (`qa-security` ‖ `tester`) → `mobile-ui` (pataisymai) → CEO patikra.

### Kas padaryta
- `frontend/index.html`, `css/app.css`, `js/{config,api,format,ui,map,app}.js` – Vanilla JS be build žingsnio (paprasti `<script>`, globalus `window.KS`), Leaflet 1.9.4 **lokaliai** (`frontend/vendor/leaflet/`) – APK veikia be CDN.
- 4 skirtukai apačioje (≥48×48 px): **Artimiausios** (GPS + adreso paieška + Vilnius/Kaunas/Klaipėda/Šiauliai/Panevėžys), **Žemėlapis** (kaina žymeklyje, spalva pagal šviežumą, pigiausia 👑, bottom sheet, „Mano vieta“, „Ieškoti šioje vietoje“), **Pigiausia LT** (TOP 10, miestų ir šviežumo filtrai), **Mano degalinės** (★, `localStorage`, tuščia būsena).
- Detalus langas: 4 kuro rūšys su šviežumu/pokyčiu, 7/30 d. inline SVG grafikas („Kaupiama istorija“ jei trūksta duomenų), ★, dideli **Waze** / **Google Maps** mygtukai; uždaromas ✕, braukimu, Back mygtuku.
- Tamsus/šviesus/auto režimas, nustatymai (⚙) su `API_BASE_URL` ir „Tikrinti ryšį“, offline talpykla su juosta „Rodomi išsaugoti duomenys (prieš X min.)“, CSP `<meta>`.

### Savarankiški sprendimai
1. **Kainos visada su 3 skaitmenimis** (`1,990 €`) – kaip LT degalinių švieslentėse; mišrus formatas (`1,99` šalia `1,999`) klaidino. Pokytis – 2 skaitmenys (`▼ -0,02 €`).
2. **98 benzinas:** šaltinis (ENA) jo neteikia – rodoma „nėra duomenų“ + paaiškinimas ir greiti mygtukai „Rodyti 95 / D / LPG“, o ne tušti sąrašai.
3. **Persidengiantys žymekliai** sutraukiami į spalvotą tašką (pilna kaina – pigiausioms/šviežiausioms), kitaip Vilniaus centre kainos neįskaitomos.
4. **Adreso paieška tik per Enter/„Ieškoti“** – autocomplete pašalintas, nes Nominatim politika jį draudžia.
5. Demo URL parametrai testams: `?lat=&lon=&label=`, `?city=Vilnius`, `?tab=`, `?fuel=`, `?theme=` (serverio adreso per URL keisti negalima – saugumas).
6. Paruoštas apsaugotas Capacitor Back mygtuko klausytojas (lapas → skirtukas „Artimiausios“ → minimizuoti).

### Testai
- `pytest`: **336 passed** (įsk. 42 frontend statinius: `node --check`, jokių CDN, jokio `innerHTML`, URL šablonai; 26 JS formatavimo testai per Node).
- UI E2E (headless Chrome per DevTools protokolą, be Playwright; 360×800 ir 412×915): **126/126 PASS** – visi skirtukai be JS klaidų, be horizontalaus scroll'o, jokių `null/undefined/NaN`, ★ išlieka, nustatymai išlieka perkrovus, offline režimas rodo talpyklą. Pirmas paleidimas rado realią klaidą (360 px nukerpami mygtukai) – pataisyta.

### qa-security
Kritinių nerasta: XSS neįmanomas (tik `textContent`/`createElement`, Leaflet gauna DOM elementus – patikrinta su `<img onerror>` pavadinimu), Waze/Maps URL tik iš skaičių, `javascript:` API adresas atmetamas, sugadintas `localStorage` nelaužia programos. Pataisyta: `dvh` fallback senesniam WebView, paspaudimo zonos iki 48 px, GPS pakartojimas su mažesniu tikslumu, klaidingas atstumas po „Ieškoti šioje vietoje“, ★ kontrastas, techninių klaidų tekstai. Perkelta į 4 etapą: mixed content (`https://localhost` → `http://LAN-IP`).
