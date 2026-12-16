# Autonominis veiksmų planas CEO (1–4 etapai): „Kuro Sargas“ Android programėlė

Vartotojas išvykęs, todėl privalai savarankiškai ir nuosekliai įgyvendinti **visus 4 etapus iš eilės**, po kiekvieno etapo atlikdamas testavimą (`tester`), saugumo patikrą (`qa-security`) ir išsaugodamas tarpinį rezultatą per `git commit`.

## Privalomos darbo taisyklės (Direktoriaus kontrolė)
- **7.5 GB RAM riba:** Sub-agentus vykdyk **tik nuosekliai (po 1 vienu metu)**, niekada lygiagrečiai. Nenaudok sunkių JS bundler'ių (React/Webpack) ar *Android Studio* emuliatoriaus.
- **Draudimai:** Jokio `rm`, `mv` ar `git reset --hard` be vartotojo leidimo.
- **Švarus Git:** Prieš pirmą commit sukurk `.gitignore` (`node_modules/`, `__pycache__/`, `.pytest_cache/`, `android/app/build/`, `dist/`, `*.apk`, `*.db-wal`, `*.db-shm`, `.env`).

## 1 etapas: Duomenų bazė ir Waze/OSM surinkėjai
1. `backend/database.py`: SQLite schema (`stations`, `current_prices` su `prev_price` pokyčiui rodyti, `price_history`, `geocode_cache`) su indeksais koordinatėms ir kainoms.
2. `backend/scrapers/osm_stations.py`: Lietuvos degalinių koordinačių ir tinklų (normalizuojant Circle K, Neste, Viada, Orlen, Baltic Petroleum, EMSI, Skulas, Alauša, Jozita, Kvistija, Saurida ir kt.) parsisiuntimas iš OpenStreetMap Overpass API su aiškiu `User-Agent`, `timeout` ir bent vienu atsarginiu Overpass veidrodžiu (mirror).
3. `backend/scrapers/waze_prices.py`: mandagus (3–5 sek. pauzės) Waze žemėlapio duomenų surinkimas Lietuvos miestams/magistralėms su `updated_at_source`, susiejimu (< 150 m) ir kainų pokyčių archyvavimu į `price_history`.
   - **Atsarginis planas (Fallback):** sutrikus Waze/OSM (timeout, 429/5xx), naudoti ribotą pakartojimą (backoff), **neištrinti** esamų SQLite duomenų, o vieno regiono klaida neturi nutraukti kitų regionų surinkimo.
4. **Patikra ir Commit:** paleisk realų testą Vilniaus regionui, įsitikink, kad įrašomos degalinės ir kainos, atlik `qa-security` patikrą ir padaryk `git commit -m "1 etapas: DB ir Waze/OSM surinkejai"`.

## 2 etapas: FastAPI serveris ir kainų šviežumo logika
1. `backend/main.py`:
   - `GET /api/nearby?lat=...&lon=...&radius_km=5&fuel=D&sort=price` – Haversine atstumas (km), kaina, kainos pokytis (`price_diff`), lietuviškas šviežumo tekstas (pvz., „atnaujinta prieš 35 min.“, „atnaujinta prieš 8 d.“) ir statusas (`fresh` < 24 val., `aging` 1–3 d., `stale` > 3 d.). Palaikyti rūšiavimą: `price` (numatytasis), `distance`, `updated`.
   - `GET /api/cheapest-lt?fuel=D&limit=10&max_age_days=3&city=` – TOP mažiausios kainos visoje Lietuvoje (su neprivalomu miesto filtru `city`).
   - `GET /api/station/{id}` ir `GET /api/station/{id}/history?fuel=D&days=30` – visos degalinės kuro rūšys (`95`, `98`, `D`, `LPG`) bei 7/30 d. kainų istorijos archyvas grafikui.
   - `GET /api/stations/batch?ids=1,2,3` – patogus duomenų gavimas skirtukui „Mano degalinės“.
   - `GET /api/geocode?q=...` – adreso/miesto pavertimas į koordinates per Nominatim (`countrycodes=lt`, privalomas `User-Agent`, rate-limit ≤ 1 užkl./sek. ir talpykla).
   - `GET /api/status` – degalinių skaičius ir paskutinio sinchronizavimo laikas.
   - Integruotas fono planuoklis (APScheduler per FastAPI `lifespan`), atnaujinantis kainas kas 2 val., su galimybe išjungti testuose (`DISABLE_SCHEDULER=1`).
   - CORS palaikymas (įskaitant `capacitor://localhost`, `http://localhost`) ir statinių `frontend/` failų pateikimas.
2. **Patikra ir Commit:** `pytest` visiems API endpoint'ams (įskaitant šviežumo slenksčius ir fallback scenarijus), `qa-security` patikra ir `git commit -m "2 etapas: FastAPI ir sviezumo indikatoriai"`.

## 3 etapas: Mobilioji sąsaja (Mobile-First UI + Žemėlapis)
1. `frontend/`: tikro Lietuvos vairuotojo (Android) ekranui (360–412 px) pritaikytas dizainas:
   - Automatinis tamsus/šviesus režimas (`prefers-color-scheme`) + rankinis perjungiklis viršuje (svarbu naktiniam važiavimui).
   - **Valdymas nykščiu:** 4 skirtukai **ekrano apačioje** (*bottom navigation bar*, paspaudimo sritys ≥ `48×48 px`).
   - Kuro rūšies (`95`, `98`, `D`, `LPG`), spindulio (`3 / 5 / 10 / 25 km`) ir rūšiavimo (**Pigiausios** / **Artimiausios** / **Naujausios**) pasirinkimai išsaugomi `localStorage`.
   - Lietuviškas kainų formatas (`1,479 €` / `1,48 €`), pokyčio indikatorius (`▼ -0,02 €` / `▲ +0,03 €`), spalva + ikonėlė + tekstas šviežumui (🟢 < 24 val., 🟡 1–3 d., 🔴 > 3 d. „Sena kaina“); niekada nerodyti `null`/`NaN`.
2. 4 skirtukai:
   - **Artimiausios:** pagal GPS arba suvestą adresą, su greitaisiais Lietuvos miestų mygtukais (**Vilnius**, **Kaunas**, **Klaipėda**, **Šiauliai**, **Panevėžys**), jei GPS išjungtas.
   - **Žemėlapis:** Leaflet.js su spalvotais žymekliais, rodančiais **pačią kainą tiesiogiai žymeklyje** (pigiausia išskirta), paspaudus – kompaktiška apatinė kortelė (*bottom sheet*), bei „Mano vieta“ mygtukas apačioje dešinėje.
   - **Pigiausia LT:** TOP 10 Lietuvoje su miesto filtru („Visa Lietuva“ + didieji miestai) ir šviežumo filtru (numatyta ≤ 3 d.).
   - **Mano degalinės:** saugomos `localStorage` (žvaigždutė ★ bet kurioje kortelėje), su tuščios būsenos užuomina.
3. Degalinės detalus langas (*bottom sheet* / modalas): visos degalinės kuro rūšys su kainomis ir šviežumu, lengvas 7/30 d. kainų istorijos grafikas (inline SVG arba Canvas be sunkių CDN bibliotekų; jei < 2 įrašai – aiški žinutė „Kaupiama istorija“), ★ mygtukas ir du dideli mygtukai nykščiui: **„Waze“** (`https://waze.com/ul?ll={lat},{lon}&navigate=yes`) bei **„Google Maps“** (`https://www.google.com/maps/dir/?api=1&destination={lat},{lon}`).
4. **Android ir ryšio atsparumas:** konfigūruojamas `API_BASE_URL` (saugomas `localStorage`, su paprastu nustatymų mygtuku, kad Android APK galėtų jungtis prie backend IP/domeno) ir paskutinių duomenų talpykla `localStorage` praradus ryšį kelyje.
5. **Patikra ir Commit:** JS sintaksės, API sąveikos ir UI patikra (mobilus plotis), `qa-security` patikra ir `git commit -m "3 etapas: Mobilioji sasaja ir zemelapis"`.

## 4 etapas: Android APK pakavimas (Capacitor) ir galutinė ataskaita
1. Paruošti `package.json`, `capacitor.config.json` (su `webDir`, Android HTTP/cleartext palaikymu vietiniam backend'ui) bei `frontend/manifest.json` (PWA „Pridėti prie pagrindinio ekrano“ atsarginiam variantui), sukonfigūruoti Android platformą (`npx cap add android` ir `npx cap sync android`).
2. **Tikro `.apk` sugeneravimas (A planas + atsarginis B planas):**
   - **A planas (vietinis build be `sudo` ir be *Android Studio*):** kadangi sistemoje jau yra `node`/`npm`, bet dar nėra `java` ir `Android SDK`, pamėgink į vartotojo katalogą (pvz., `~/tools/jdk` ir `~/android-sdk`) parsisiųsti oficialius lengvus paketus: portable **OpenJDK 21** (Adoptium Temurin) ir **Android Command-Line Tools** (`sdkmanager`: `platform-tools`, reikalinga `platforms;android-*` ir `build-tools;*`). Tada paleisk `cd android && ./gradlew assembleDebug` ir sugeneruotą `.apk` nukopijuok į `dist/kuro-sargas-debug.apk`.
   - **B planas (jei A planas nepavyktų dėl tinklo, licencijų ar Gradle klaidų):** neužstrigti – palikti tvarkingai sukonfigūruotą `android/` projektą ir sukurti paruoštą `.github/workflows/build-apk.yml` (automatinis `.apk` surinkimas debesyje per GitHub Actions), o tikslią priežastį aprašyti `ATASKAITA.md`.
3. Sukurti aiškią paleidimo instrukciją `README.md` (kaip paleisti backend'ą, kaip nustatyti serverio adresą programėlėje ir kaip įsidiegti `.apk` arba naudoti kaip PWA Android telefone).
4. Surašyti išsamią visų 4 etapų ataskaitą į `ATASKAITA.md` (kas padaryta, savarankiški sprendimai, testų ir `qa-security` rezultatai, ar pavyko A ar B planas dėl `.apk`) ir padaryti galutinį `git commit`.
