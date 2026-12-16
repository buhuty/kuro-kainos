# Užduotis CEO komandai (6 etapas – Testavimas, QA auditas ir užbaigimas): Kasdienė LT kainų statistika + 98 benzino opcija

Direktorius (Antigravity CLI) tiesiogiai įgyvendino pagrindinę 6 etapo funkcionalumo dalį pagal vartotojo prašymą. Tavo komandos (`tester` ir `qa-security`, o jei ras klaidų – pataisymai) užduotis – **kruopščiai ištestuoti, patikrinti saugumą, parašyti naujus testus, perrinkti APK ir padaryti `git commit`**.

## Kas jau įgyvendinta Direktoriaus (Ataskaita CEO komandai)

1. **Kasdienė Lietuvos kainų statistika (`backend/database.py`):**
   - Nauja kompaktiška lentelė `daily_stats` (`WITHOUT ROWID`, PK `(date, fuel)`): saugo tik 1 eilutę per dieną kiekvienai kuro rūšiai (`min_price`, `max_price`, `avg_price`, `median_price`, `min_station_id/name/city`, `max_station_id/name/city`, `station_count`, `updated_at`) – užima vos ~100 KB per metus.
   - `local_date_str()` (Europe/Vilnius kalendorinė diena), `compute_daily_snapshot()` (tik iš šviežių kainų ≤ 3 d.) ir `record_daily_stats()` (išsaugo tikrąjį dienos minimumą `MIN(...)` ir maksimumą `MAX(...)` per kelis dienos sinchronizavimus).
2. **Atminties / DB dydžio kontrolė (`backend/maintenance.py` ir `backend/scrapers/run_all.py`):**
   - Atskiras modulis `backend/maintenance.py` su `prune_old_history(conn, keep_days=90)` (išvalo tik senus detalius `price_history` įrašus > 90 d., palikdamas po 1 naujausią bazinį įrašą kiekvienai `(station_id, fuel)` porai; `stations`, `current_prices` ir `daily_stats` niekada netrinami).
   - `run_all.sync_all()` po pilno LT sinchronizavimo (`if not regions`) automatiškai iškviečia `db.record_daily_stats(conn)` ir `maintenance.prune_old_history(conn)` (izoliuotai su `try/except`).
3. **API ir statinis HTTPS eksportas (`backend/main.py`, `backend/export_static.py`):**
   - Naujas endpoint'as `GET /api/stats/daily?fuel=D&days=30` (`days=0` – visa sukaupta istorija; jei šiandienos įrašas dar neįrašytas į `daily_stats`, bet DB turi šviežių kainų – paskaičiuoja tik skaitymui skirtą gyvą šios dienos tašką).
   - `backend/export_static.py`: `build_stats()` eksportuoja `stats.json` atomiškai kartu su `history.json` ir `latest.json`; `load_seed_stats()` + `restore_stats()` atkuria kasdienę statistiką tarp GitHub Actions paleidimų (404 = pirmas startas, kita klaida = `SeedError` / exit 4, kad statistika nedingtų).
4. **Mobilioji sąsaja (`frontend/`):**
   - **98 benzinas pagal nutylėjimą paslėptas, bet paliktas kaip opcija:** `config.js` pridėtas `showFuel98` (`localStorage` `ks.show98`, numatyta `false`) ir `activeFuels()`. Nustatymuose (⚙) pridėtas perjungiklis **„Kuro rūšys · 98 benzinas (opcija)“** (`Paslėptas` / `Rodomas`). Detaliame degalinės lange `98` eilutė rodoma tik jei opcija įjungta arba degalinė realiai turi 98 kainą.
   - **Lietuvos statistikos kortelė ir SVG grafikas:** skirtuke **„Pigiausia LT“** pridėtas `#lt-stats` blokas (`app.js`, `ui.js` → `dailyStatsChart()`, `css/app.css`), rodantis šios dienos 🟢 Žemiausią, 🔵 Vidurkį (su mediana), 🔴 Aukščiausią kainą, dienos skirtumą (`ct/l`), laikotarpio filtrą (`7 d. / 30 d. / 1 m. / Visi`) ir inline SVG grafiką su `min–max` juosta. Veikia tiek FastAPI, tiek statiniame HTTPS režime (`static_engine.js` → `validateStats()`, `dailyStats()`, `getStats()`).

---

## Ką turi padaryti CEO komanda (`tester` + `qa-security`)

1. **`qa-security` auditas visiems pakeistiems failams:**
   - Patikrinti `backend/database.py`, `backend/maintenance.py`, `backend/main.py`, `backend/export_static.py`, `backend/scrapers/run_all.py`, `frontend/js/{config,api,static_engine,ui,app}.js`, `frontend/index.html`, `frontend/css/app.css`.
   - Atkreipti dėmesį į:
     - `prune_old_history` SQL logiką (ar negali netyčia ištrinti bazinio įrašo ar paliesti kitų lentelių, `keep_days` ribas, našumą su indeksu).
     - `stats.json` seed validaciją (dydžio riba, ateities datos, `min > max`, `NaN`/`Infinity`, blogi stringai / bidi / XSS).
     - `GET /api/stats/daily` ribinius atvejus (`days=0`, `days=1`, tuščia DB, `fuel=98`, `min_price == max_price`).
     - Frontend XSS saugumą (`stats-card` ir `dailyStatsChart` – tik `textContent`/`createElement`/`createElementNS`, jokių `innerHTML`), 360 px ekrano plotį (ar nesusispaudžia 3 KPI stulpeliai ar `7 d. / 30 d. / 1 m. / Visi` mygtukai!).
     - Ar `.github/workflows/deploy-pages.yml` teisingai tikrina ir publikuoja `site/data/stats.json`.
   - Jei rasi klaidų ar UX problemų (pvz., 360 px plotyje) – **iškart jas pataisyk**!

2. **Nauji automatiniai testai (`tester`):**
   - `pytest`:
     - `daily_stats`: dienos įrašymas, kelių sinchronizavimų per dieną `MIN`/`MAX` išsaugojimas (įsk. `min_station`/`max_station` atnaujinimą), pasenusių kainų (> 3 d.) atmetimas, `local_date_str`.
     - `maintenance.prune_old_history`: seni įrašai (> 90 d.) išvalomi, bet paskutinis įrašas prieš langą kiekvienai `(station_id, fuel)` porai išlieka; `stations`, `current_prices`, `daily_stats` nepaliesti.
     - `GET /api/stats/daily`: kelių dienų grafikas, `days=0` vs `days=7`, gyvas tik skaitymui skirtas fallback jei šiandienos eilutės dar nėra `daily_stats`, tuščia DB, `fuel=98`.
     - `export_static.py`: `stats.json` eksportas, `--seed-from` atkūrimas (`stats.json` 404 → švarus startas; `stats.json` 500/sugadintas → exit 4).
   - Node JS testai (`tests/js/static_engine.test.mjs`): `validateStats`, `dailyStats` (su `stats.json` ir be jo – live snapshot fallback), blogi įrašai.
   - E2E (headless Chrome, 360×800 ir 412×915, tiek API, tiek statinis režimas):
     - Pagal nutylėjimą kuro juostoje tik `95`, `D`, `LPG` (be `98`); įjungus ⚙ → „98 benzinas (opcija)“ → „Rodomas“, `98` atsiranda ir išlieka po perkrovimo; išjungus – dingsta.
     - „Pigiausia LT“ rodo `#lt-stats` kortelę su min/avg/max ir SVG grafiku (su ≥2 dienomis) be horizontalaus scroll'o.

3. **APK atnaujinimas, ataskaita ir Commit:**
   - Atnaujinti versiją į `0.6.0` (jei viskas žalia), paleisti `npx cap sync android` ir perkompiliuoti `dist/kuro-sargas-debug.apk` (+ `apksigner verify`).
   - Papildyti `ATASKAITA.md` 6 etapo testavimo ir QA rezultatais.
   - Padaryti švarų `git commit -m "6 etapas: Kasdiene LT statistika, 98 opcija ir QA testai"`.
