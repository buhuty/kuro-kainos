# Užduotis CEO (5 etapas): 0 € HTTPS sprendimas 24/7 (GitHub Pages / Vercel + GitHub Actions) ir paruošta Android APK

1–4 etapai jau atlikti ir priimti Direktoriaus. Vartotojas kol kas **nenori mokėti už VPS ar domeną**, todėl tikslas – sukurti visiškai nemokamą (0 €/mėn.), 24/7 veikiantį **HTTPS** sprendimą, kad programėlė (tiek Android APK, tiek PWA su GPS) veiktų iš bet kurios Lietuvos vietos net išjungus namų kompiuterį.

**Svarbu:** esamas FastAPI + SQLite backend'as (`backend/main.py`) **neištrinamas ir nesulaužomas** – jis lieka kaip pilnas variantas ateičiai (VPS / Tailscale / vietiniam tinklui).

## Privalomos darbo taisyklės
- Kūrimo sub-agentus leisk nuosekliai (po 1), skaitymo tipo (`qa-security`, `tester`) galima po 2.
- Jokio `rm`, `mv` ar `git reset --hard` be vartotojo leidimo.
- Užbaigus – `tester`, `qa-security`, atnaujinta `ATASKAITA.md` (pridėti 5 etapo skiltį) ir `git commit -m "5 etapas: 0 EUR HTTPS (statinis rezimas, GitHub Actions/Pages ir Vercel)"`.

---

## 5 etapo reikalavimai

### 1. Statinis duomenų eksportuotojas (`backend/export_static.py`)
Sukurti modulį, kuris iš esamos SQLite DB (arba po `run_all.sync_all()`) eksportuoja kompaktiškus JSON failus į nurodytą katalogą (numatyta `frontend/data/`):
1. **`latest.json`** (~200–350 KB nekompresuotas):
   - `schema_version`, `generated_at` (ISO UTC), `attribution` (OSM + ENA).
   - `cities`: ~65 LT miestų sąrašas su koordinatėmis (`name`, `lat`, `lon`, `station_count`) momentinei miestų paieškai ir filtrui.
   - `stations`: visos LT degalinės kompaktišku formatu (`id`, `name`, `brand`, `address`, `city`, `lat`, `lon`, `prices`: `{95, 98, D, LPG}` su `price`, `prev_price`, `price_diff`, `updated_at`).
   - Jokių `NaN`/`Infinity` reikšmių; `generated_at` ir `updated_at` griežtai ISO UTC.
2. **`history.json`** (30 dienų kainų pokyčių archyvas):
   - Sugrupuotas pagal `station_id` → `fuel` → `[[recorded_at, price], ...]` (kompaktiškas formatas, kad failas būtų kuo mažesnis).
3. **Istorijos išsaugojimas tarp paleidimų (be mokamos DB):**
   - `export_static.py` turi palaikyti parametrą `--seed-from <url_arba_katalogas>`, kuris prieš naują ENA surinkimą (kai GitHub Actions pradeda nuo tuščios DB) atkuria esamą 30 d. istoriją ir paskutines kainas (`prev_price`) iš ankstesnio `latest.json` ir `history.json` (jei pasiekiami; jei ne – startuoja švariai be klaidos).
   - `frontend/data/*.json` įtraukti į `.gitignore`, kad automatiniai duomenų atnaujinimai neterštų `master` šakos.

### 2. Dvigubo režimo Frontend (`frontend/js/`)
Atnaujinti `config.js` ir `api.js` (be jokių JS bundler'ių, išlaikant 100% Vanilla JS):
1. **Automatinis režimo pasirinkimas:**
   - **API režimas:** jei vartotojas nustatymuose (⚙) įvedė FastAPI serverio adresą (`apiBase` su `/api`) ARBA puslapis atidarytas tiesiai iš FastAPI serverio.
   - **Statinis HTTPS režimas:** jei nurodytas statinis duomenų šaltinis (`dataBase` / numatytasis `DEFAULT_DATA_URL` arba atidaryta iš GitHub Pages / Vercel, kur `/api/status` nėra, bet yra `./data/latest.json`).
2. **Klientinis skaičiavimas statiniame režime (`frontend/js/static_engine.js`):**
   - Vieną kartą parsisiunčia `latest.json` (ir išsaugo `localStorage` – kelyje dingus ryšiui veikia **visos Lietuvos** degalinės!).
   - Vietoje naršyklėje/telefone tiksliai atlieka viską, ką daro FastAPI:
     - `nearby`: Haversine atstumas, spindulys, kuro filtras, rūšiavimas (`price` / `distance` / `updated`), `only_priced`.
     - `cheapest-lt`: TOP 10 Lietuvoje su diakritikai nejautriu miesto filtru ir `max_age_days`.
     - `station/{id}` ir `stations/batch` (Mano degalinės).
     - **Realaus laiko šviežumas:** `fresh` (< 24 val.), `aging` (1–3 d.), `stale` (> 3 d.) ir lietuviškas tekstas („atnaujinta prieš 35 min.“) skaičiuojamas pagal `updated_at` ir dabartinį laiką `Date.now()` – niekada „neįšąla“.
     - `history`: `history.json` užkraunamas tik pirmą kartą atidarius degalinės detalių langą (*lazy load*) ir kešuojamas atmintyje.
3. **Adreso paieška statiniame režime:**
   - 1 lygis: momentinė paieška per `latest.json` esančius ~65 LT miestus (veikia net offline!).
   - 2 lygis (gatvės/tikslūs adresai, tik paspaudus „Ieškoti“/Enter): užklausa į nemokamą OSM geokoderį **Photon** (`https://photon.komoot.io/api/?q=...&bbox=20.9,53.8,26.9,56.5&limit=5`), griežtai validuojant atsakymą (tik skaitinės koordinatės Lietuvos ribose, apsauga nuo XSS – tik `textContent`).
   - Atnaujinti CSP `<meta>` faile `frontend/index.html`, kad aiškiai leistų `https://photon.komoot.io`.
4. **Nustatymai (⚙):**
   - Aiškus pasirinkimas / indikatorius, kokiu režimu dabar veikia programėlė (pvz., „Automatinis (HTTPS duomenys)“ arba „Nuosavas serveris“), su galimybe bet kada įvesti savo FastAPI adresą (pvz., Tailscale ar LAN) arba grįžti prie numatytojo HTTPS.

### 3. 0 € automatizacija: GitHub Actions + GitHub Pages + Vercel paruošimas
1. **`.github/workflows/deploy-pages.yml`:**
   - Paleidžiamas pagal tvarkaraštį **kas 2 val.** (`cron: '15 */2 * * *'`), rankiniu būdu (`workflow_dispatch`) ir po push į `master` (kai keičiasi `frontend/`).
   - Atkuria ankstesnius `latest.json` ir `history.json` iš gyvo GitHub Pages URL (arba `gh-pages` šakos), paleidžia OSM (jei reikia/kas 7 d. arba kai trūksta) + ENA surinkėją, sugeneruoja naujus `data/latest.json` ir `data/history.json`, sujungia su `frontend/` ir publikuoja į **GitHub Pages** (`actions/deploy-pages`, minimalios teisės, visi Actions prisegti prie commit SHA).
   - Jei ENA laikinai nepasiekiamas – neperrašo gyvo puslapio tuščiais duomenimis (išsaugo ankstesnį snapshot'ą ir pažymi klaidos įspėjimą).
2. **Vercel paruošimas (`vercel.json`):**
   - Minimali statinė konfigūracija (`outputDirectory: "frontend"`, saugumo antraštės), kad vartotojas, jei norės `.vercel.app` domeno, galėtų prijungti repozitoriją prie Vercel vienu paspaudimu (nurodant GitHub Pages `data/` URL arba publikuojant iš `gh-pages`).

### 4. Android APK paruošimas HTTPS režimui ir saugumo sustiprinimas
1. **Konfigūruojamas numatytasis HTTPS URL surinkimo metu:**
   - Pridėti paprastą skriptą (pvz., `scripts/set_default_url.py` arba build žingsnį), kuris prieš `npx cap sync android` gali įrašyti numatytąjį HTTPS duomenų URL (iš env kintamojo `KURO_DEFAULT_DATA_URL` / GitHub Actions kintamojo `vars.KURO_DATA_URL`), kad įdiegus APK į telefoną **viskas veiktų iškart be jokių nustatymų per ⚙**.
2. **Tinklo saugumas (`network_security_config.xml`):**
   - Vietoj globalaus `usesCleartextTraffic="true"` visam internetui sukonfigūruoti Android `res/xml/network_security_config.xml`, kuris:
     - **Visiems viešiems domenams reikalauja HTTPS** (`cleartextTrafficPermitted="false"`).
     - `cleartext` leidžia tik `localhost` ir vietiniam LAN (arba tik debug build'e), kad perėjus prie HTTPS srautas būtų saugus ir viešame Wi-Fi.
3. Atnaujinti `.github/workflows/build-apk.yml`, kad palaikytų `vars.KURO_DATA_URL` ir surinktų APK su jau įkeptu HTTPS adresu.
4. Perkompiliuoti vietinį `dist/kuro-sargas-debug.apk` ir patikrinti su `apksigner verify`.

### 5. Testavimas, QA ir aiški 5 min. instrukcija
1. **`pytest`:** testai `backend/export_static.py` (eksportas, `--seed-from` istorijos atkūrimas, 30 d. nukirpimas, jokių `NaN`, JSON dydžio kontrolė) + esami 336 testai turi toliau praeiti 100%.
2. **UI E2E (statinis režimas BE FastAPI):** paleisti headless Chrome E2E testus prieš paprastą statinį serverį (`python3 -m http.server` su eksportuotais realiais/testiniais `data/latest.json` ir `data/history.json`), įsitikinti, kad veikia visi 4 skirtukai, šviežumo ženkleliai, žemėlapis, istorijos grafikas, miestų paieška ir offline talpykla.
3. **`qa-security`:** patikrinti CSP, Photon validaciją, `network_security_config.xml`, GitHub Actions teises ir SHA prisegimus, duomenų nepraradimą sutrikus ENA.
4. **`README.md` ir `ATASKAITA.md`:**
   - `README.md` pridėti aiškią **„0 € paleidimas per 5 minutes (HTTPS 24/7)“** instrukciją (kaip sukurti GitHub repo, įjungti GitHub Pages, gauti savo `https://...` nuorodą ir sugeneruoti APK su įkeptu adresu; taip pat trumpą Tailscale alternatyvą, jei norisi gyvo FastAPI savo kompiuteryje).
   - `ATASKAITA.md` papildyti 5 etapo ataskaita.
