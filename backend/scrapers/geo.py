"""Lietuvos regionai (bbox), miestų koordinatės ir prekės ženklų normalizavimas.

Bendra visiems surinkėjams (OSM, Waze, ENA).
bbox formatas: (south, west, north, east) = (min_lat, min_lon, max_lat, max_lon).
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Iterator, Mapping, Optional

from backend.database import haversine_km

Bbox = tuple[float, float, float, float]

# Visa Lietuva (su nedidele parašte).
LT_BBOX: Bbox = (53.88, 20.90, 56.46, 26.86)

CITY_REGIONS: dict[str, Bbox] = {
    "vilnius": (54.57, 25.02, 54.83, 25.48),
    "kaunas": (54.83, 23.75, 55.00, 24.10),
    "klaipeda": (55.60, 21.05, 55.78, 21.30),
    "siauliai": (55.87, 23.20, 55.98, 23.42),
    "panevezys": (55.68, 24.25, 55.79, 24.45),
    "alytus": (54.35, 23.97, 54.44, 24.12),
    "marijampole": (54.52, 23.28, 54.60, 23.42),
    "utena": (55.46, 25.55, 55.53, 25.66),
}

# Magistralių koridoriai (apytiksliai, suskaidyti į mažesnius bbox'us).
HIGHWAY_REGIONS: dict[str, Bbox] = {
    "a1_vilnius_kaunas": (54.62, 24.00, 54.95, 25.05),
    "a1_kaunas_raseiniai": (55.00, 23.00, 55.40, 23.85),
    "a1_raseiniai_klaipeda": (55.30, 21.25, 55.75, 23.05),
    "a2_vilnius_ukmerge": (54.80, 24.70, 55.30, 25.30),
    "a2_ukmerge_panevezys": (55.25, 24.35, 55.70, 24.85),
    "a5_kaunas_marijampole": (54.55, 23.40, 54.85, 23.90),
    "a6_kaunas_utena": (55.00, 24.05, 55.50, 25.55),
    "a9_panevezys_siauliai": (55.73, 23.40, 55.95, 24.30),
    "a12_siauliai_taurage": (55.25, 22.30, 55.90, 23.25),
}

REGIONS: dict[str, Bbox] = {**CITY_REGIONS, **HIGHWAY_REGIONS}

# Didžiųjų ir vidutinių LT miestų centrai (apytiksliai) – miesto priskyrimui,
# kai OSM neturi addr:city. Grigiškės sąmoningai neįtrauktos (Vilniaus m. sav.).
LT_CITIES: tuple[tuple[str, float, float], ...] = (
    ("Vilnius", 54.6872, 25.2797), ("Kaunas", 54.8985, 23.9036),
    ("Klaipėda", 55.7033, 21.1443), ("Šiauliai", 55.9349, 23.3137),
    ("Panevėžys", 55.7348, 24.3575), ("Alytus", 54.3963, 24.0459),
    ("Marijampolė", 54.5599, 23.3541), ("Mažeikiai", 56.3092, 22.3414),
    ("Jonava", 55.0727, 24.2797), ("Utena", 55.4977, 25.5992),
    ("Kėdainiai", 55.2884, 23.9744), ("Telšiai", 55.9814, 22.2470),
    ("Tauragė", 55.2522, 22.2897), ("Ukmergė", 55.2490, 24.7616),
    ("Visaginas", 55.5980, 26.4380), ("Plungė", 55.9111, 21.8441),
    ("Kretinga", 55.8892, 21.2420), ("Palanga", 55.9175, 21.0686),
    ("Radviliškis", 55.8108, 23.5460), ("Druskininkai", 54.0151, 23.9858),
    ("Rokiškis", 55.9616, 25.5807), ("Biržai", 56.2003, 24.7560),
    ("Gargždai", 55.7128, 21.4012), ("Elektrėnai", 54.7853, 24.6614),
    ("Jurbarkas", 55.0773, 22.7653), ("Vilkaviškis", 54.6512, 23.0352),
    ("Raseiniai", 55.3814, 23.1167), ("Anykščiai", 55.5260, 25.1027),
    ("Lentvaris", 54.6436, 25.0517), ("Prienai", 54.6333, 23.9417),
    ("Kelmė", 55.6292, 22.9333), ("Varėna", 54.2117, 24.5700),
    ("Kaišiadorys", 54.8667, 24.4500), ("Pasvalys", 56.0603, 24.3964),
    ("Kupiškis", 55.8403, 24.9792), ("Zarasai", 55.7314, 26.2472),
    ("Šilutė", 55.3489, 21.4834), ("Trakai", 54.6378, 24.9342),
    ("Molėtai", 55.2264, 25.4181), ("Švenčionys", 55.1333, 26.1667),
    ("Pabradė", 54.9806, 25.7611), ("Šalčininkai", 54.3094, 25.3875),
    ("Ignalina", 55.3406, 26.1606), ("Joniškis", 56.2400, 23.6167),
    ("Kuršėnai", 56.0000, 22.9333), ("Garliava", 54.8167, 23.8667),
    ("Naujoji Akmenė", 56.3167, 22.9000), ("Šakiai", 54.9500, 23.0500),
    ("Skuodas", 56.2667, 21.5333), ("Širvintos", 55.0436, 24.9567),
    ("Lazdijai", 54.2333, 23.5167), ("Kalvarija", 54.4167, 23.2333),
    ("Kazlų Rūda", 54.7500, 23.5000), ("Pakruojis", 55.9667, 23.8667),
    ("Rietavas", 55.7250, 21.9333), ("Šilalė", 55.4917, 22.1833),
    ("Birštonas", 54.6056, 24.0264), ("Neringa", 55.3036, 21.0058),
    ("Vievis", 54.7667, 24.8000), ("Nemenčinė", 54.8500, 25.4833),
    ("Kybartai", 54.6333, 22.7667), ("Ariogala", 55.2620, 23.4770),
)
NEAREST_CITY_MAX_KM = 15.0


def resolve_regions(regions: Optional[Iterable[str]]) -> dict[str, Bbox]:
    """Regionų pavadinimai -> bbox. None -> visi; 'cities'/'highways' – grupės."""
    if regions is None:
        return dict(REGIONS)
    if isinstance(regions, str):
        regions = [regions]
    out: dict[str, Bbox] = {}
    for name in regions:
        key = strip_diacritics(name.strip().lower()).replace("-", "_")
        if key in ("all", "visi"):
            out.update(REGIONS)
        elif key in ("cities", "miestai"):
            out.update(CITY_REGIONS)
        elif key in ("highways", "magistrales"):
            out.update(HIGHWAY_REGIONS)
        elif key in REGIONS:
            out[key] = REGIONS[key]
        else:
            raise ValueError(f"Nežinomas regionas: {name!r}. Galimi: {', '.join(REGIONS)}")
    return out


def in_bbox(lat: float, lon: float, bbox: Bbox) -> bool:
    s, w, n, e = bbox
    return s <= lat <= n and w <= lon <= e


def split_bbox(bbox: Bbox, max_deg: float = 0.2) -> Iterator[Bbox]:
    """Suskaido bbox į plyteles ne didesnes nei max_deg x max_deg laipsnių."""
    s, w, n, e = bbox
    ny = max(1, int(-(-(n - s) // max_deg)))
    nx = max(1, int(-(-(e - w) // max_deg)))
    dy, dx = (n - s) / ny, (e - w) / nx
    for iy in range(ny):
        for ix in range(nx):
            yield (round(s + iy * dy, 5), round(w + ix * dx, 5),
                   round(s + (iy + 1) * dy, 5), round(w + (ix + 1) * dx, 5))


def nearest_city(lat: float, lon: float, max_km: float = NEAREST_CITY_MAX_KM) -> Optional[str]:
    best, best_d = None, max_km
    for name, clat, clon in LT_CITIES:
        d = haversine_km(lat, lon, clat, clon)
        if d <= best_d:
            best, best_d = name, d
    return best


# --------------------------------------------------------------------------
# Prekės ženklai
# --------------------------------------------------------------------------
def strip_diacritics(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def _key(s: Optional[str]) -> str:
    return " ".join(strip_diacritics(str(s or "")).lower().split())


# (regex ant mažųjų raidžių be diakritikos, kanoninis pavadinimas). Tvarka svarbi.
BRAND_PATTERNS: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(p), name) for p, name in (
        (r"circle\s*-?\s*k\b|statoil", "Circle K"),
        (r"\bneste\b", "Neste"),
        # Lukoil Baltija 2020 m. perimta Amic Energy ir pervadinta į Viada.
        (r"\bviada\b|lukoil|\bamic\b", "Viada"),
        (r"orlen|\bventus\b|\blotos\b", "Orlen"),
        (r"baltic\s*petroleum", "Baltic Petroleum"),
        (r"\bemsi\b", "EMSI"),
        (r"\bskulas\b", "Skulas"),
        (r"\balausa\b", "Alauša"),
        (r"\bjozita\b", "Jozita"),
        (r"\bkvistija\b", "Kvistija"),
        (r"\bsaurida\b", "Saurida"),
        (r"\bstateta\b", "Stateta"),
        (r"\bmilda\b", "Milda"),
        (r"\btakuras\b", "Takuras"),
        (r"\becoil\b", "Ecoil"),
        (r"\btrevena\b", "Trevena"),
        (r"\bgelvybe\b", "Gelvybė"),
        (r"\bapsaga\b", "Apsaga"),
        (r"boost\s*petrol", "Boost Petrol"),
        (r"\bmadalva\b", "Madalva"),
        (r"\bnaftrus\b", "Naftrus"),
        (r"\bnarjanta\b", "Narjanta"),
        (r"\bastra\b", "Astra"),
    )
)
_GENERIC_NAMES = re.compile(
    r"^(degaline|degalines|degalu kolonele|kuro kolonele|kuras|fuel|fuel station|"
    r"gas station|petrol station|azs|dujos|snd|lpg|autogas)$"
)


def _tidy(s: str) -> str:
    s = " ".join(s.split()).strip(" ,;-")
    if s and (s.islower()):
        s = s.title()
    return s[:80]


def normalize_brand(tags: Optional[Mapping[str, str]]) -> str:
    """Kanoninis tinklo pavadinimas iš `brand`, `name`, `operator` žymų.

    Žinomi tinklai -> kanoninis vardas; nežinomi -> tvarkingas brand/name;
    jei nieko tinkamo nėra -> "Kita".
    """
    tags = tags or {}
    fields = [tags.get(k) for k in ("brand", "name", "operator", "brand:lt", "name:lt")]
    for value in fields:
        k = _key(value)
        if not k:
            continue
        for rx, canonical in BRAND_PATTERNS:
            if rx.search(k):
                return canonical
    for value in (tags.get("brand"), tags.get("name")):
        if value and not _GENERIC_NAMES.match(_key(value)):
            tidy = _tidy(str(value))
            if tidy:
                return tidy
    return "Kita"


# --------------------------------------------------------------------------
# Susiejimas su esama degaline
# --------------------------------------------------------------------------
def match_station(conn, lat: float, lon: float, brand: Optional[str], max_m: float = 150):
    """Esama degalinė per max_m metrų, tinkanti pagal tinklą, arba None.

    Pirmenybė – to paties tinklo artimiausia degalinė. Jei artimiausia yra
    KITO žinomo tinklo (pvz. Circle K ir Viada kitapus gatvės) – nesiejama,
    kad kainos nebūtų priskirtos ne tai degalinei. Jei artimiausios tinklas
    nežinomas ("Kita"/NULL) – siejama su ja.
    """
    from backend.database import find_stations_within

    found = find_stations_within(conn, lat, lon, max_m / 1000.0)
    if not found:
        return None
    want = _key(brand)

    def brands_of(row) -> set[str]:
        # Ir DB brand, ir iš pavadinimo atpažintas tinklas (OSM žymos kartais prieštarauja).
        names = {_key(row["brand"]), _key(normalize_brand({"name": row["name"]}))}
        return {b for b in names if b and b != "kita"}

    if want and want != "kita":
        for row, _d in found:
            if want in brands_of(row):
                return row
    for row, _d in found:
        if not brands_of(row) or not want or want == "kita":
            return row
    return None
