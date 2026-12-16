# Užduotis CEO: Sukurti „Kuro Sargas“ (1 etapas – Backend, Waze/OSM surinkėjas ir Archyvas)

## Tikslas
Sukurti veikiantį Python (FastAPI + SQLite) pagrindą ir mobiliajai Android sąsajai paruoštą frontend'ą degalinių kainų sekimui Lietuvoje.

## Reikalavimai 1 etapui

1. **Duomenų bazė (`backend/database.py`):**
   - SQLite bazė `kuro_sargas.db` su lentelėmis:
     - `stations` (id, name, brand, address, city, lat, lon, osm_id, waze_id)
     - `current_prices` (station_id, fuel_type [95, 98, D, LPG], price, updated_at_source, fetched_at)
     - `price_history` (id, station_id, fuel_type, price, recorded_at) – kiekvienas realus kainos pokytis archyvuojamas istorijai.

2. **Duomenų surinkėjai (`backend/scrapers/`):**
   - `osm_stations.py`: parsisiunčia Lietuvos degalines iš OpenStreetMap Overpass API ir išsaugo į `stations`.
   - `waze_prices.py`: surenka kainas ir tikslų šaltinio atnaujinimo laiką (`updated_at_source`) Lietuvos miestams/regionams iš Waze žemėlapio duomenų su pauzėmis tarp užklausų (3–5 sek.), susieja jas su artimiausiomis degalinėmis (< 150 m) ir įrašo į `current_prices` bei `price_history`.

3. **FastAPI serveris (`backend/main.py`):**
   - `GET /api/nearby?lat=...&lon=...&radius_km=5&fuel=D` – grąžina artimiausias degalines su atstumu, kaina ir tiksliu tekstu lietuviškai, prieš kiek laiko kaina buvo atnaujinta (pvz., „prieš 35 min.“, „prieš 8 d.“) bei šviežumo lygiu (`fresh`, `aging`, `stale`).
   - `GET /api/cheapest-lt?fuel=D&limit=10&max_age_days=3` – grąžina pigiausias degalines visoje Lietuvoje.
   - `GET /api/station/{id}/history?fuel=D` – grąžina kainos archyvą grafikui.
   - `GET /api/geocode?q=...` – paverčia vartotojo įvestą adresą ar miestą į koordinates per Nominatim.

4. **Mobilioji sąsaja (`frontend/`):**
   - Švarus, telefono ekranui pritaikytas dizainas su 4 skirtukais: **Artimiausios** (pagal GPS arba įvestą adresą), **Žemėlapis** (Leaflet.js), **Pigiausia LT**, **Mano degalinės** (saugomos `localStorage`).
   - Spalvoti šviežumo indikatoriai prie kiekvienos kainos ir paspaudus degalinę – kainų istorijos grafikas bei mygtukas „Naviguoti (Waze / Maps)“.
   - Paruoštas `package.json` ir `capacitor.config.json` Android APK generavimui.

5. **Testavimas:**
   - Paleisti realų testą Vilniaus regionui, įsitikinti, kad degalinės ir kainos nuskaitomos, archyvuojamos ir rodomos sąsajoje.
