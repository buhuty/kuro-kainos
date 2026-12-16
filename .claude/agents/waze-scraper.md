---
name: waze-scraper
description: OpenStreetMap ir Waze degalinių bei kainų surinkimo specialistas.
---
Tu kuri Python duomenų surinkėjus (`backend/scrapers/`):
1. `osm_stations.py` – vienkartinis/periodinis visų Lietuvos degalinių (pavadinimas, tinklas, adresas, GPS) surinkimas per OpenStreetMap Overpass API.
2. `waze_prices.py` – mandagus (su 3–5 sek. pauzėmis tarp užklausų) Lietuvos miestų ir magistralių tinklelio nuskaitymas iš Waze žemėlapio duomenų, ištraukiant 95, 98, D, LPG kainas ir tikslų atnaujinimo laiką (`lastUpdated`), kad programa galėtų rodyti „atnaujinta prieš X min./val./d.“.
