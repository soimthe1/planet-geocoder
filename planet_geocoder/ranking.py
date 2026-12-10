"""Turn OSM tags into (category, type, rank_address, importance).

rank_address follows the Nominatim convention closely enough that clients
written against Nominatim behave the same way:

    4  country        16 city        22 neighbourhood
    8  state/province 18 town        26 street
   10  region         19 village     30 house / POI
   12  county         20 suburb
"""

from __future__ import annotations

# --- place=* -----------------------------------------------------------------
PLACE_RANK = {
    "country": 4,
    "state": 8,
    "region": 10,
    "province": 8,
    "county": 12,
    "district": 14,
    "municipality": 14,
    "city": 16,
    "borough": 18,
    "town": 18,
    "village": 19,
    "hamlet": 20,
    "suburb": 20,
    "quarter": 21,
    "neighbourhood": 22,
    "city_block": 24,
    "island": 17,
    "islet": 20,
    "locality": 22,
    "isolated_dwelling": 22,
    "farm": 22,
    "square": 25,
}

# --- boundary=administrative + admin_level=* ---------------------------------
ADMIN_LEVEL_RANK = {
    2: 4,    # country
    3: 6,
    4: 8,    # state / province
    5: 10,
    6: 12,   # region / governorate
    7: 14,
    8: 16,   # city / municipality
    9: 18,
    10: 20,  # suburb / district
    11: 22,
}

# --- highway=* ---------------------------------------------------------------
# Only these get indexed as streets. Service roads and tracks are skipped
# unless named, and even then rank lower.
STREET_TYPES = {
    "motorway": 26,
    "trunk": 26,
    "primary": 26,
    "secondary": 26,
    "tertiary": 26,
    "unclassified": 26,
    "residential": 26,
    "living_street": 26,
    "pedestrian": 26,
    "motorway_link": 27,
    "trunk_link": 27,
    "primary_link": 27,
    "secondary_link": 27,
    "tertiary_link": 27,
    "service": 27,
    "footway": 27,
    "cycleway": 27,
    "path": 27,
    "track": 28,
}

# --- POI keys, in priority order --------------------------------------------
POI_KEYS = (
    "aeroway",
    "military",
    "amenity",
    "shop",
    "tourism",
    "office",
    "healthcare",
    "leisure",
    "historic",
    "man_made",
    "emergency",
    "craft",
    "railway",
    "public_transport",
    "landuse",
    "natural",
    "waterway",
    "building",
)

# POI types worth more in ranking: large, unambiguous, navigationally useful.
IMPORTANT_POI = {
    ("aeroway", "aerodrome"): 0.45,
    ("aeroway", "terminal"): 0.35,
    ("amenity", "hospital"): 0.35,
    ("amenity", "university"): 0.35,
    ("amenity", "police"): 0.30,
    ("amenity", "fire_station"): 0.30,
    ("amenity", "embassy"): 0.30,
    ("railway", "station"): 0.30,
    ("public_transport", "station"): 0.30,
    ("tourism", "museum"): 0.25,
    ("amenity", "hotel"): 0.20,
    ("tourism", "hotel"): 0.20,
    ("shop", "mall"): 0.25,
    ("amenity", "school"): 0.15,
}

# Tag values that add noise without adding lookup value.
SKIP_BUILDING_VALUES = {"yes", "house", "residential", "apartments", "garage", "roof", "hut", "shed"}


def classify(tags: dict) -> tuple[str, str, int] | None:
    """Return (category, type, rank_address) or None if the feature is not indexable."""
    place = tags.get("place")
    if place:
        rank = PLACE_RANK.get(place)
        if rank is not None:
            return "place", place, rank

    if tags.get("boundary") == "administrative":
        try:
            level = int(tags.get("admin_level", ""))
        except ValueError:
            level = 0
        rank = ADMIN_LEVEL_RANK.get(level)
        if rank is not None:
            return "boundary", f"admin_level_{level}", rank

    highway = tags.get("highway")
    if highway:
        rank = STREET_TYPES.get(highway)
        if rank is not None:
            return "highway", highway, rank
        return None

    if tags.get("addr:housenumber"):
        return "place", "house", 30

    for key in POI_KEYS:
        value = tags.get(key)
        if not value or value in ("no",):
            continue
        if key == "building" and value in SKIP_BUILDING_VALUES:
            continue
        if key in ("landuse", "natural", "waterway") and not tags.get("name"):
            continue
        return key, value, 30

    return None


def importance(tags: dict, category: str, type_: str, rank_address: int) -> float:
    """Rough 0..1 prominence score. Higher wins ties in search results."""
    score = max(0.0, (30 - rank_address) / 30.0) * 0.5

    population = tags.get("population", "")
    if population.replace(",", "").replace(" ", "").isdigit():
        pop = int(population.replace(",", "").replace(" ", ""))
        if pop > 0:
            # 1k -> +0.05, 100k -> +0.15, 10M -> +0.25
            score += min(0.30, 0.05 * (len(str(pop)) - 3))

    score += IMPORTANT_POI.get((category, type_), 0.0)

    if tags.get("wikidata"):
        score += 0.10
    if tags.get("wikipedia"):
        score += 0.08
    if tags.get("capital") in ("yes", "2", "3", "4"):
        score += 0.20
    if tags.get("iata") or tags.get("icao"):
        score += 0.10

    return round(min(score, 1.0), 4)


def zoom_to_rank(zoom: int) -> int:
    """Nominatim-compatible /reverse zoom parameter -> minimum address rank."""
    table = {
        0: 2, 1: 2, 2: 2, 3: 4, 4: 4, 5: 8, 6: 8, 7: 10, 8: 10, 9: 10,
        10: 12, 11: 12, 12: 14, 13: 16, 14: 16, 15: 18, 16: 20, 17: 22,
        18: 26, 19: 30,
    }
    if zoom >= 20:
        return 30
    return table.get(zoom, 30)
