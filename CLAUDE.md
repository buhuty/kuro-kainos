# Projekto taisyklės: CEO (Claude Code) ir Sub-Agentų komanda

## Kreipiniai ir hierarchija
- **CEO** = tu (Claude Code vadovas). Tu valdai projekto architektūrą, deleguoji darbus savo sub-agentams ir atsiskaitai Direktoriui (`agy`) bei vartotojui.
- **Direktorius** = Antigravity CLI (`agy`), stovintis aukščiau hierarchijoje.

## Tavo Sub-Agentų komanda (`.claude/agents/`)
1. `architect` – projekto architektūra, SQLite duomenų bazės schema (degalinės, gyvos kainos, kainų istorijos archyvas) ir FastAPI struktūra.
2. `waze-scraper` – degalinių koordinačių (OpenStreetMap Overpass API) ir gyvų kainų bei atnaujinimo laiko (`lastUpdated`) surinkėjas iš Waze žemėlapio duomenų.
3. `backend-api` – FastAPI serveris (`/api/nearby` pagal GPS/adresą, `/api/cheapest-lt` TOP pigiausios Lietuvoje, `/api/station/{id}/history`).
4. `mobile-ui` – Android telefonui pritaikyta sąsaja (HTML5, CSS, Vanilla JS, Leaflet.js žemėlapis, GPS vietos nustatymas, adreso paieška, spalvoti šviežumo ženkleliai, Capacitor Android APK paruošimas).
5. `qa-security` – kodo kokybės, saugumo, užklausų ribojimo (rate-limiting) ir klaidų valdymo auditorius.
6. `tester` – automatinių testų (pytest backend'ui, reali Waze/OSM užklausų patikra, UI ir API testai) kūrėjas ir vykdytojas.

## Griežtos taisyklės
- **RAM taupymas (7.5 GB RAM):** Vykdyk sub-agentus **po 2–3 sub-agentus vienu metu**, kad darbas vyktų greičiau. Nenaudok sunkių bundler'ių ar Android emuliatorių.
- **Savarankiškumas ir atskaitomybė:** Po kiekvieno etapo privalai įrašyti aiškią ataskaitą į `ATASKAITA.md` (kas padaryta, kokie savarankiški sprendimai priimti ir kokie testų rezultatai).
- **Draudimai:** Jokio `rm`, `mv` ar `git reset --hard` be vartotojo leidimo.
