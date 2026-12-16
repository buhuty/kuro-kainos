# ⛽ Kuro Sargas

Android programėlė Lietuvos vairuotojams: artimiausios ir pigiausios degalinės, kainų šviežumas („atnaujinta prieš 35 min.“), kainų istorija ir navigacija per Waze / Google Maps.

- **Backend:** Python FastAPI + SQLite (`backend/`)
- **Sąsaja:** HTML5 + CSS + Vanilla JS + Leaflet.js (`frontend/`)
- **Android:** Capacitor 7 (`android/`)
- **Duomenys:** degalinės – © OpenStreetMap bendraautoriai (Overpass API); kainos – [Lietuvos energetikos agentūra](https://degalukainos.ena.lt) (be lojalumo nuolaidų; 98 benzino šaltinis neteikia).

---

## 0. 0 € paleidimas per 5 minutes (HTTPS 24/7) ⭐

Nereikia nei VPS, nei domeno, nei įjungto kompiuterio. GitHub Actions kas 2 val. surenka kainas, o GitHub Pages jas nemokamai pateikia per `https://`. Programėlė visus skaičiavimus (atstumą, rūšiavimą, šviežumą) atlieka pačiame telefone.

1. **Sukurkite GitHub repo** (github.com → New repository, pvz. `kuro-sargas`). Repo turi būti **Public**: nemokamas GitHub Pages veikia tik su viešais repo.
2. **Įkelkite kodą** (iš šio katalogo):
   ```bash
   git remote add origin https://github.com/<VARDAS>/kuro-sargas.git
   git push -u origin master
   ```
3. **Įjunkite Pages:** repo → *Settings → Pages → Build and deployment → Source: **GitHub Actions***.
4. **Paleiskite pirmą kartą:** *Actions → Deploy Pages → Run workflow* (~1–2 min.). Toliau jis veiks pats kas 2 val.
5. **Jūsų nuoroda:** `https://<vardas>.github.io/kuro-sargas/`. Atidarykite ją telefono Chrome. GPS veikia, nes tai HTTPS. Per meniu ⋮ → „Pridėti prie pagrindinio ekrano“ programėlę galima įsidėti kaip PWA.
6. **APK su įkeptu adresu:** *Actions → Build APK → Run workflow* → atsisiųskite `kuro-sargas-debug-apk` iš „Artifacts“. Įdiegtas APK iškart rodo kainas, nustatymų ⚙ keisti nereikia. Adresas nustatomas automatiškai iš repo vardo. Kitam adresui nustatykite *Settings → Secrets and variables → Actions → Variables* → `KURO_DATA_URL`.

Vietinis APK su įkeptu adresu:
```bash
KURO_DEFAULT_DATA_URL=https://<vardas>.github.io/kuro-sargas/data python3 scripts/set_default_url.py
npx cap sync android && (cd android && ./gradlew assembleDebug --no-daemon)
python3 scripts/set_default_url.py --reset   # grąžinti repo numatytąjį
```

**Kaip tai veikia:** `backend/export_static.py --sync --seed-from <gyvas puslapis>/data` atkuria ankstesnę 30 d. istoriją iš gyvo puslapio, surenka naujas ENA kainas ir sugeneruoja `data/latest.json` (~340 KB, per gzip ~40 KB) bei `data/history.json`. Jei ENA nepasiekiamas, gyvas puslapis **neperrašomas** tuščiais duomenimis: rodomos paskutinės žinomos kainos ir įspėjimas.

**Žinotina:**
- GitHub cron gali vėluoti 5–30 min. Tai normalu.
- GitHub išjungia tvarkaraštinius workflow po 60 d. be veiklos repo. Workflow pats kartą per savaitę save „pažadina“ (keepalive job).
- ENA serveris gali riboti užklausas iš ne Lietuvos IP (GitHub serveriai yra JAV ir Europoje). Jei *Deploy Pages* nuolat rodo „ENA laikinai nepasiekiamas“, eksportą galima leisti savo kompiuteryje: `python -m backend.export_static --out frontend/data --sync --seed-from https://<vardas>.github.io/kuro-sargas/data`. Tada sugeneruotus failus reikia įkelti į Pages arba Vercel.

### Vercel alternatyva (`*.vercel.app`)
vercel.com → *Add New Project* → importuokite repo. `vercel.json` jau paruoštas (`outputDirectory: frontend`). *Settings → Environment Variables* nustatykite `KURO_DEFAULT_DATA_URL=https://<vardas>.github.io/kuro-sargas/data`. Vercel rodys sąsają, o duomenys bus imami iš GitHub Pages (CORS leidžiamas).

### Tailscale alternatyva (gyvas FastAPI savo kompiuteryje)
Įdiekite [Tailscale](https://tailscale.com) kompiuteryje ir telefone (tame pačiame tailnet). Paleiskite backend'ą (1 skyrius) ir `tailscale serve --bg 8000`. Gausite `https://<kompiuteris>.<tailnet>.ts.net`, kurį reikia įvesti programėlėje: ⚙ → „Nuosavas serveris (FastAPI)“. Veikia per HTTPS, bet tik kol kompiuteris įjungtas.

### Tinklo saugumas APK
Numatytasis APK jungiasi **tik per HTTPS** (išskyrus `localhost`), todėl jis saugus ir viešame Wi-Fi. Jei norite jungtis prie FastAPI vietiniame tinkle per `http://192.168.x.x:8000`, surinkite LAN variantą:
```bash
cd android && ./gradlew assembleDebug --no-daemon -PkuroLanHttp=true
```
LAN variantas leidžia nešifruotą HTTP visiems adresams, todėl jį naudokite tik namuose.

---

## 1. Backend paleidimas (kompiuteryje / serveryje)

Reikia Python 3.10+.

```bash
cd kuro-sargas
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Paleidimas visam vietiniam tinklui (kad telefonas pasiektų):
.venv/bin/uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

- Pirmą kartą (tuščia DB) serveris po ~30 s pats parsisiunčia visas LT degalines ir kainas (~40 s), vėliau atnaujina **kas 2 val.**
- Rankiniu būdu iškart užpildyti DB: `.venv/bin/python -m backend.scrapers.run_all`
- Patikra naršyklėje: `http://localhost:8000/` (sąsaja) ir `http://localhost:8000/api/status`.
- ⚠️ Leisti tik su **vienu** workeriu (be `--workers N`).
- Už reverse proxy (nginx, Cloudflare): `uvicorn ... --proxy-headers --forwarded-allow-ips=<proxy IP>`.

### Aplinkos kintamieji

| Kintamasis | Paskirtis | Numatyta |
|---|---|---|
| `KURO_DB_PATH` | SQLite failo kelias | `backend/data/kuro_sargas.db` |
| `KURO_SYNC_INTERVAL_H` | Atnaujinimo intervalas (val.) | `2` |
| `DISABLE_SCHEDULER=1` | Išjungia fono planuoklį (testams) | – |
| `KURO_PRICE_SOURCES` | Kainų šaltiniai (`ena`, `ena,waze`) | `ena` |
| `KURO_ADMIN_TOKEN` | Leidžia `POST /api/refresh` ne iš paties serverio (antraštė `X-Admin-Token`) | – |
| `KURO_CORS_ORIGINS` | Papildomi CORS origin'ai (kableliais) | – |
| `KURO_RATE_LIMIT` / `KURO_GEOCODE_RATE_LIMIT` | Užklausų/min vienam IP | `120` / `20` |
| `KURO_DEBUG=1` | Įjungia `/api/docs` | – |

### API

| Endpoint | Aprašymas |
|---|---|
| `GET /api/nearby?lat=&lon=&radius_km=5&fuel=D&sort=price` | Artimiausios (sort: `price`, `distance`, `updated`) |
| `GET /api/cheapest-lt?fuel=D&limit=10&max_age_days=3&city=` | TOP pigiausios Lietuvoje |
| `GET /api/cities` | Miestai su degalinių skaičiumi |
| `GET /api/station/{id}` | Degalinė su visomis kuro rūšimis |
| `GET /api/station/{id}/history?fuel=D&days=30` | Kainų istorija grafikui |
| `GET /api/stations/batch?ids=1,2,3` | „Mano degalinės“ |
| `GET /api/geocode?q=` | Adresas → koordinatės (Nominatim, su talpykla) |
| `GET /api/status` | Degalinių/kainų skaičius, paskutinis atnaujinimas |
| `POST /api/refresh` | Rankinis atnaujinimas (tik iš serverio arba su `KURO_ADMIN_TOKEN`) |

Šviežumas: 🟢 `fresh` < 24 val. · 🟡 `aging` 1–3 d. · 🔴 `stale` > 3 d. („Sena kaina“).

---

## 2. Serverio adreso nustatymas programėlėje

1. Sužinokite kompiuterio IP vietiniame tinkle: `hostname -I` (Linux) arba `ipconfig` (Windows), pvz. `192.168.1.10`.
2. Telefonas turi būti **tame pačiame Wi-Fi** (arba naudokite viešą domeną / VPS / Tailscale). ⚠️ Numatytasis APK leidžia tik HTTPS – LAN `http://` serveriui reikia APK su `-PkuroLanHttp=true` (žr. 0 skyrių) arba Tailscale HTTPS.
3. Programėlėje spauskite **⚙** (viršuje dešinėje) → laukas „Nuosavas serveris (FastAPI)“ → įveskite `http://192.168.1.10:8000` → **„Tikrinti ryšį“** → **„Išsaugoti“**.
4. Jei nepavyksta: patikrinkite, ar kompiuterio ugniasienė leidžia 8000 prievadą (`sudo ufw allow 8000/tcp`, jei naudojamas ufw).

Atidarius sąsają tiesiai iš serverio (`http://IP:8000/` naršyklėje), adresas nustatomas automatiškai.

---

## 3. Įdiegimas Android telefone

### A variantas – APK

1. Nusikopijuokite `dist/kuro-sargas-debug.apk` į telefoną (USB, Google Drive, Telegram ir pan.).
2. Atidarykite failą → leiskite „Diegti iš nežinomų šaltinių“ tai programėlei (failų tvarkyklei/naršyklei) → **Įdiegti**.
3. Per USB: `adb install -r dist/kuro-sargas-debug.apk`.
4. Pirmą kartą atidarius – nustatykite serverio adresą (žr. 2 skyrių) ir leiskite naudoti vietą.

Tai *debug* APK (pasirašytas debug raktu) – tinka asmeniniam naudojimui, ne Google Play.

### B variantas – PWA („Pridėti prie pagrindinio ekrano“)

1. Telefono Chrome atidarykite `http://192.168.1.10:8000/`.
2. Meniu ⋮ → **„Pridėti prie pagrindinio ekrano“**.
3. Pastaba: GPS naršyklėje veikia tik per `https://` arba `localhost`; per `http://IP` naudokite adreso paiešką ar miestų mygtukus, arba naudokite APK.

---

## 4. APK surinkimas pačiam

Reikia Node.js 20+, JDK 21, Android SDK (platform 35, build-tools 35). Android Studio **nereikia**.

```bash
npm install
npx cap sync android
cd android && ./gradlew assembleDebug --no-daemon
# rezultatas: android/app/build/outputs/apk/debug/app-debug.apk
```

Debesyje: GitHub Actions workflow `.github/workflows/build-apk.yml` – įkėlus į GitHub, APK atsiranda „Actions → Artifacts“.

---

## 5. Testai

```bash
.venv/bin/python -m pytest -q              # visi testai be tinklo
.venv/bin/python -m pytest -q -m network   # realios OSM / ENA / Waze / Nominatim užklausos
TMPDIR=/tmp .venv/bin/python tests/e2e_ui.py --db backend/data/kuro_sargas.db   # UI E2E (reikia Chrome)
```
