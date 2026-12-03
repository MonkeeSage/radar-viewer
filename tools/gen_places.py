"""Generate src/radar_viewer/places.py: state and city label data.

Run from the project root with shapely and Pillow installed (the "tools"
dependency group) and GDAL's ogr2ogr on the PATH:

    python tools/gen_places.py --src DIR

Sources (all U.S. government works, public domain) are downloaded into DIR
unless already there:

- Census cartographic boundary file of states and territories: the label
  point of each is the pole of inaccessibility of its largest part (the
  point farthest inside it), worked out in Web Mercator like the maps.
- Census Vintage 2025 population estimates of incorporated places, and the
  2025 Gazetteer for a rough location of each.
- USGS GNIS populated places, for each city's location (downtown, where the
  Gazetteer's point is just somewhere inside the city's limits).

Hawaii (whose only place in the estimates is Honolulu), Puerto Rico and the
island areas have no city estimates; their cities are listed by hand below.

Major cities are each state's capital, its five most populous places, and
every place of 250,000 or more.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import subprocess
import sys
import unicodedata
import urllib.request
import zipfile
from pathlib import Path

import shapely
from PIL import ImageFont
from shapely.geometry import box, shape
from shapely.ops import polylabel

SOURCES = {
    "states": "https://www2.census.gov/geo/tiger/GENZ2025/shp/cb_2025_us_state_500k.zip",
    "estimates": "https://www2.census.gov/programs-surveys/popest/datasets/"
    "2020-2025/cities/totals/sub-est2025.csv",
    "gazetteer": "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/"
    "2025_Gazetteer/2025_Gaz_place_national.zip",
    "gnis": "https://prd-tnm.s3.amazonaws.com/StagedProducts/GeographicNames/"
    "DomesticNames/DomesticNames_National_Text.zip",
}

OUT = Path(__file__).resolve().parent.parent / "src" / "radar_viewer" / "places.py"

# Names to show where the boundary file's are too long.
STATE_NAMES = {
    "MP": "Northern Mariana Islands",
    "VI": "U.S. Virgin Islands",
}

CAPITALS = {
    "AL": "Montgomery", "AK": "Juneau", "AZ": "Phoenix", "AR": "Little Rock",
    "CA": "Sacramento", "CO": "Denver", "CT": "Hartford", "DE": "Dover",
    "FL": "Tallahassee", "GA": "Atlanta", "HI": "Honolulu", "ID": "Boise",
    "IL": "Springfield", "IN": "Indianapolis", "IA": "Des Moines", "KS": "Topeka",
    "KY": "Frankfort", "LA": "Baton Rouge", "ME": "Augusta", "MD": "Annapolis",
    "MA": "Boston", "MI": "Lansing", "MN": "St. Paul", "MS": "Jackson",
    "MO": "Jefferson City", "MT": "Helena", "NE": "Lincoln", "NV": "Carson City",
    "NH": "Concord", "NJ": "Trenton", "NM": "Santa Fe", "NY": "Albany",
    "NC": "Raleigh", "ND": "Bismarck", "OH": "Columbus", "OK": "Oklahoma City",
    "OR": "Salem", "PA": "Harrisburg", "RI": "Providence", "SC": "Columbia",
    "SD": "Pierre", "TN": "Nashville", "TX": "Austin", "UT": "Salt Lake City",
    "VT": "Montpelier", "VA": "Richmond", "WA": "Olympia", "WV": "Charleston",
    "WI": "Madison", "WY": "Cheyenne", "DC": "Washington", "PR": "San Juan",
    "GU": "Hagåtña", "VI": "Charlotte Amalie", "AS": "Pago Pago", "MP": "Saipan",
}  # fmt: skip

# Cities missing from the estimates: (state, name, GNIS name, population,
# lat, lon). Populations are approximate 2020 Census counts (municipios in
# Puerto Rico, the island in the case of Saipan), only used for ranking; the
# location picks the nearest GNIS place of that name, and is used as is if
# there is none.
EXTRA_CITIES = [
    ("HI", "Hilo", "Hilo", 44_186, 19.7071, -155.0816),
    ("HI", "Kahului", "Kahului", 28_219, 20.8893, -156.4729),
    ("HI", "Kailua-Kona", "Kailua", 19_713, 19.6400, -155.9969),
    ("HI", "Lihue", "Lihue", 8_004, 21.9811, -159.3711),
    ("PR", "San Juan", "San Juan", 342_259, 18.4655, -66.1057),
    ("PR", "Bayamón", "Bayamón", 185_187, 18.3988, -66.1557),
    ("PR", "Carolina", "Carolina", 154_815, 18.3808, -65.9574),
    ("PR", "Ponce", "Ponce", 137_491, 18.0111, -66.6141),
    ("PR", "Caguas", "Caguas", 127_244, 18.2341, -66.0485),
    ("GU", "Dededo", "Dededo", 44_908, 13.5178, 144.8391),
    ("GU", "Yigo", "Yigo", 19_339, 13.5360, 144.8886),
    ("GU", "Tamuning", "Tamuning", 18_489, 13.4877, 144.7814),
    ("GU", "Mangilao", "Mangilao", 13_476, 13.4476, 144.8015),
    ("GU", "Hagåtña", "Hagåtña", 943, 13.4757, 144.7489),
    ("VI", "Charlotte Amalie", "Charlotte Amalie", 14_477, 18.3419, -64.9307),
    ("VI", "Christiansted", "Christiansted", 2_433, 17.7466, -64.7032),
    ("VI", "Frederiksted", "Frederiksted", 859, 17.7128, -64.8828),
    ("AS", "Tafuna", "Tafuna", 7_988, -14.3358, -170.7200),
    ("AS", "Pago Pago", "Pago Pago", 3_000, -14.2781, -170.7025),
    ("MP", "Saipan", "Garapan", 43_385, 15.2069, 145.7197),
    ("MP", "Tinian", "San Jose", 2_044, 14.9667, 145.6333),
    ("MP", "Rota", "Songsong", 1_893, 14.1333, 145.1500),
]

# Census place names, without their "city", "town", etc., to the names shown.
RENAMES = {
    "Urban Honolulu": "Honolulu",
    "Nashville-Davidson": "Nashville",
    "Louisville/Jefferson County": "Louisville",
    "Lexington-Fayette": "Lexington",
    "Athens-Clarke County": "Athens",
    "Augusta-Richmond County": "Augusta",
    "Macon-Bibb County": "Macon",
    "Boise City": "Boise",
    "San Buenaventura (Ventura)": "Ventura",
    "Butte-Silver Bow": "Butte",
}

SUFFIX_RE = re.compile(
    r" (city and borough|city|town|village|borough|municipality|CDP|urban county"
    r"|metropolitan government|metro government|consolidated government"
    r"|unified government|plantation|township|corporation)$"
)

TOP_PER_STATE = 5
BIG_CITY = 250_000
HUGE_CITY = 1_000_000
# How far a GNIS place may be from the Gazetteer's (or the hand-listed)
# point and still be taken for the same city, and past which it is reported.
MATCH_KM = 60
REPORT_KM = 12

R = 6378137.0  # Web Mercator's earth radius


def mercator(lon: float, lat: float) -> tuple[float, float]:
    return (
        math.radians(lon) * R,
        math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)) * R,
    )


def lonlat(x: float, y: float) -> tuple[float, float]:
    return math.degrees(x / R), math.degrees(2 * math.atan(math.exp(y / R)) - math.pi / 2)


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance between two (lat, lon) points."""
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dl = math.radians(b[1] - a[1])
    c = math.sin(p1) * math.sin(p2) + math.cos(p1) * math.cos(p2) * math.cos(dl)
    return 6371.0 * math.acos(max(-1.0, min(1.0, c)))


def fetch(src: Path) -> dict[str, Path]:
    src.mkdir(parents=True, exist_ok=True)
    paths = {}
    for key, url in SOURCES.items():
        path = src / url.rsplit("/", 1)[1]
        if not path.exists():
            print(f"downloading {url}", file=sys.stderr)
            with urllib.request.urlopen(url) as resp, open(path, "wb") as f:
                while chunk := resp.read(1 << 20):
                    f.write(chunk)
        paths[key] = path
    return paths


def key(name: str) -> str:
    """A name normalized for matching: no accents, case, punctuation or abbreviations."""
    name = unicodedata.normalize("NFKD", name)
    name = "".join(c for c in name if not unicodedata.combining(c)).lower()
    name = re.sub(r"['ʻ’]", "", name)
    name = re.sub(r"\bst\.?\s", "saint ", name)
    name = re.sub(r"\bste\.?\s", "sainte ", name)
    name = re.sub(r"\bft\.?\s", "fort ", name)
    name = re.sub(r"\bmt\.?\s", "mount ", name)
    name = re.sub(r"[^a-z0-9 ]", " ", name)
    return " ".join(name.split())


# --- States ------------------------------------------------------------------


def text_extent(text: str) -> tuple[float, float]:
    """Width and height of text drawn with the default font, per unit of font size."""
    font = ImageFont.load_default(100)
    left, top, right, bottom = font.getbbox(text)
    return (right - left) / 100, (bottom - top) / 100


def fit(polygon, x: float, y: float, text: str) -> float:
    """The largest font size, in Web Mercator meters, at which text centered
    on (x, y) stays inside polygon."""
    w, h = text_extent(text)
    lo, hi = 0.0, 4e6
    for _ in range(40):
        mid = (lo + hi) / 2
        if polygon.contains(box(x - mid * w / 2, y - mid * h / 2, x + mid * w / 2, y + mid * h / 2)):
            lo = mid
        else:
            hi = mid
    return lo


def states(path: Path) -> tuple[list[tuple], dict[str, str]]:
    """Label rows of the states, and state FIPS codes to postal abbreviations."""
    out = subprocess.run(
        ["ogr2ogr", "-f", "GeoJSON", "-t_srs", "EPSG:3857", "/vsistdout/", f"/vsizip/{path}"],
        check=True,
        capture_output=True,
    ).stdout
    rows, fips = [], {}
    for feature in json.loads(out)["features"]:
        props = feature["properties"]
        abbr = props["STUSPS"]
        fips[props["STATEFP"]] = abbr
        geom = shape(feature["geometry"])
        parts = list(geom.geoms) if geom.geom_type == "MultiPolygon" else [geom]
        largest = max(parts, key=lambda p: p.area)
        shapely.prepare(largest)
        point = polylabel(largest, tolerance=200)
        name = STATE_NAMES.get(abbr, props["NAME"]).upper()
        lon, lat = lonlat(point.x, point.y)
        rows.append(
            (
                abbr,
                name,
                round(lat, 4),
                round(lon, 4),
                round(fit(largest, point.x, point.y, name)),
                round(fit(largest, point.x, point.y, abbr)),
            )
        )
    rows.sort()
    return rows, fips


# --- Cities ------------------------------------------------------------------


def clean(name: str) -> str:
    name = name.removesuffix(" (balance)")
    name = SUFFIX_RE.sub("", name)
    return RENAMES.get(name, name)


def estimates(path: Path) -> list[tuple[str, str, int]]:
    """(state FIPS, place FIPS, Census name, 2025 population) of incorporated places.

    Consolidated cities (Nashville, Indianapolis, ...) get their whole
    population, not just that of their "balance".
    """
    with open(path, encoding="latin-1", newline="") as f:
        rows = list(csv.DictReader(f))
    concit_of = {
        (r["STATE"], r["PLACE"]): r["CONCIT"] for r in rows if r["SUMLEV"] == "172"
    }
    concit_pop = {
        (r["STATE"], r["CONCIT"]): int(r["POPESTIMATE2025"]) for r in rows if r["SUMLEV"] == "170"
    }
    places = []
    for r in rows:
        if r["SUMLEV"] != "162":
            continue
        pop = int(r["POPESTIMATE2025"])
        concit = concit_of.get((r["STATE"], r["PLACE"]))
        if concit and "(balance)" in r["NAME"]:
            pop = concit_pop[(r["STATE"], concit)]
        places.append((r["STATE"], r["PLACE"], r["NAME"], pop))
    return places


def gazetteer(path: Path) -> dict[str, tuple[float, float]]:
    """Place GEOIDs to the (lat, lon) of a point inside each."""
    with zipfile.ZipFile(path) as z, z.open(z.namelist()[0]) as f:
        reader = csv.DictReader(io.TextIOWrapper(f, "utf-8-sig"), delimiter="|")
        return {
            r["GEOID"]: (float(r["INTPTLAT"]), float(r["INTPTLONG"].strip())) for r in reader
        }


def gnis(path: Path) -> dict[tuple[str, str], list[tuple[float, float]]]:
    """(state FIPS, name key) to the (lat, lon) of each GNIS populated place."""
    places: dict[tuple[str, str], list[tuple[float, float]]] = {}
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.endswith(".txt"))
        with z.open(name) as f:
            reader = csv.DictReader(
                io.TextIOWrapper(f, "utf-8-sig"), delimiter="|", quoting=csv.QUOTE_NONE
            )
            for r in reader:
                if r["feature_class"] != "Populated Place":
                    continue
                try:
                    lat, lon = float(r["prim_lat_dec"]), float(r["prim_long_dec"])
                except ValueError:
                    continue
                if lat == 0 and lon == 0:
                    continue
                places.setdefault((r["state_numeric"], key(r["feature_name"])), []).append(
                    (lat, lon)
                )
    return places


def locate(
    points: dict[tuple[str, str], list[tuple[float, float]]],
    state: str,
    names: list[str],
    near: tuple[float, float],
    label: str,
) -> tuple[float, float]:
    """The GNIS place by one of names in state nearest to near, else near."""
    candidates = [p for n in names for p in points.get((state, key(n)), [])]
    best = min(candidates, key=lambda p: km(p, near), default=None)
    if best is None or km(best, near) > MATCH_KM:
        print(f"  no GNIS match for {label}; using {near}", file=sys.stderr)
        return near
    if km(best, near) > REPORT_KM:
        print(f"  {label}: GNIS point is {km(best, near):.0f} km from the hint", file=sys.stderr)
    return best


def cities(paths: dict[str, Path], fips: dict[str, str]) -> list[tuple]:
    abbr_fips = {v: k for k, v in fips.items()}
    gaz = gazetteer(paths["gazetteer"])
    points = gnis(paths["gnis"])

    # state -> [(name, population, (lat, lon))]
    pool: dict[str, list[tuple[str, int, tuple[float, float]]]] = {}
    for state, place, census_name, pop in estimates(paths["estimates"]):
        abbr = fips.get(state)
        hint = gaz.get(state + place)
        if abbr is None or hint is None:
            continue
        pool.setdefault(abbr, []).append((clean(census_name), pop, hint, census_name))
    for abbr, name, gnis_name, pop, lat, lon in EXTRA_CITIES:
        pool.setdefault(abbr, []).append((name, pop, (lat, lon), gnis_name))

    rows = []
    for abbr, places in sorted(pool.items()):
        places.sort(key=lambda p: -p[1])
        capital = CAPITALS[abbr]
        chosen = []
        for rank, (name, pop, hint, source_name) in enumerate(places):
            is_capital = name == capital
            if not (rank < TOP_PER_STATE or is_capital or pop >= BIG_CITY):
                continue
            if rank == 0 or pop >= HUGE_CITY:
                tier = 1
            elif is_capital or pop >= BIG_CITY:
                tier = 2
            else:
                tier = 3
            names = [name, clean(source_name), SUFFIX_RE.sub("", source_name)]
            lat, lon = locate(points, abbr_fips[abbr], names, hint, f"{name}, {abbr}")
            chosen.append((name, abbr, round(lat, 4), round(lon, 4), pop, tier))
        if not any(c[0] == capital for c in chosen):
            sys.exit(f"capital {capital}, {abbr} not found")
        rows += chosen
    missing = set(CAPITALS) - set(pool)
    if missing:
        sys.exit(f"no cities for {sorted(missing)}")
    rows.sort(key=lambda r: (r[5], -r[4], r[0]))
    return rows


# --- Output ------------------------------------------------------------------

HEADER = '''\
"""State and city label data for --state-labels and --city-labels.

Generated by tools/gen_places.py; do not edit by hand. Sources: Census 2025
cartographic boundaries, Vintage 2025 population estimates and Gazetteer,
and USGS GNIS (see the generator for details).
"""

# State label points (the point farthest inside each state's largest part).
# The fits are the largest font sizes, in Web Mercator meters, at which the
# name or abbreviation centered on the point stays inside the state.
# (abbr, name, lat, lon, name_fit, abbr_fit)
STATES: tuple[tuple[str, str, float, float, int, int], ...] = (
'''

CITIES_HEADER = '''\
)

# Major cities: each state's capital, its five most populous places, and any
# of 250,000 or more. Tier 1 is each state's largest and any of 1,000,000 or
# more, tier 2 the capitals and those of 250,000 or more, tier 3 the rest.
# Sorted by tier, then population, so the first to claim a spot is the most
# important.
# (name, state, lat, lon, population, tier)
CITIES: tuple[tuple[str, str, float, float, int, int], ...] = (
'''


def write(path: Path, state_rows: list[tuple], city_rows: list[tuple]) -> None:
    lines = [HEADER]
    lines += [f"    {row!r},\n" for row in state_rows]
    lines.append(CITIES_HEADER)
    lines += [f"    {row!r},\n" for row in city_rows]
    lines.append(")\n")
    path.write_text("".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--src", type=Path, required=True, help="where to keep the sources")
    parser.add_argument("--out", type=Path, default=OUT, help="default: %(default)s")
    args = parser.parse_args()
    paths = fetch(args.src)
    state_rows, fips = states(paths["states"])
    city_rows = cities(paths, fips)
    write(args.out, state_rows, city_rows)
    print(f"wrote {len(state_rows)} states and {len(city_rows)} cities to {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
