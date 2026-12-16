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
