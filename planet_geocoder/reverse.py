"""Reverse geocoding: coordinates in, address out."""

from __future__ import annotations

from .db import Database, deg_window, haversine, row_to_place
from .ranking import zoom_to_rank
from .search import SELECT_COLUMNS, apply_language

# (lowest rank in tier, highest rank in tier, search radius in metres).
# Tiers are tried in order and the first one with a hit wins. Banding by rank
# rather than using a single "rank <= n" filter is what keeps a city centroid
# 400 m away from outranking the street you are actually standing on.
TIERS: list[tuple[int, int, float]] = [
    (30, 30, 250),
    (30, 30, 800),
    (26, 27, 1_500),
    (26, 27, 4_000),
    (20, 25, 8_000),
    (16, 19, 30_000),
    (12, 15, 90_000),
    (8, 11, 300_000),
    (4, 7, 1_500_000),
]

# Below this rank a feature describes an area, so proximity alone is not
# enough: the point has to actually fall inside a known administrative area.
AREA_RANK_CEILING = 22

RANK_TO_FIELD = {
    4: "country", 6: "region", 8: "state", 10: "region", 12: "county",
    14: "municipality", 16: "city", 18: "town", 19: "village", 20: "suburb",
    21: "quarter", 22: "neighbourhood", 24: "block",
}


def _nearest_in_window(
    db: Database,
    lat: float,
    lon: float,
    radius_m: float,
    rank_lo: int,
    rank_hi: int,
    layer: list[str] | None,
) -> tuple[dict, float] | None:
    dlat, dlon = deg_window(lat, radius_m)
    where = [
        "r.min_lat <= ? AND r.max_lat >= ?",
        "r.min_lon <= ? AND r.max_lon >= ?",
        "p.rank_address BETWEEN ? AND ?",
    ]
    params: list = [lat + dlat, lat - dlat, lon + dlon, lon - dlon, rank_lo, rank_hi]

    if layer:
        cats = [c.strip().lower() for c in layer if c.strip()]
        where.append(f"p.category IN ({','.join('?' * len(cats))})")
        params.extend(cats)

    rows = db.query(
        f"""
        SELECT {SELECT_COLUMNS}
        FROM place_rtree r
        JOIN place p ON p.id = r.id
        WHERE {' AND '.join(where)}
        LIMIT 4000
        """,
        tuple(params),
    )
    if not rows:
        return None

    best = None
    best_cost = float("inf")
    for row in rows:
        distance = haversine(lat, lon, row["lat"], row["lon"])
        if distance > radius_m:
            continue
        # Within a tier, prefer the closer feature but let a more detailed one
        # win a near tie: a named shop at 60 m beats the street at 55 m.
        cost = distance * (1.0 - 0.15 * (row["rank_address"] >= 26))
        cost -= float(row["importance"]) * 40.0
        if cost < best_cost:
            best_cost = cost
            best = (row, distance)

    if best is None:
        return None
    row, distance = best
    return row_to_place(row), distance


def reverse(
    db: Database,
    lat: float,
    lon: float,
    zoom: int = 18,
    layer: list[str] | None = None,
    max_distance_m: float | None = None,
    lang: str | None = None,
) -> dict | None:
    """Find the feature that best describes a coordinate.

    The administrative part of the address always comes from a real
    point-in-polygon test on the query coordinate, not from the matched
    feature, so a point just across a district line gets the right district.
    """
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("lat must be in [-90, 90] and lon in [-180, 180]")

    max_rank = zoom_to_rank(zoom)
    boundaries = [
        b for b in db.containing_boundaries(lat, lon) if b["rank_address"] <= max_rank
    ]

    hit = None
    for rank_lo, rank_hi, radius in TIERS:
        if rank_lo > max_rank:
            continue
        # A coarse feature must be one the point genuinely sits inside, so a
        # coordinate 500 km out at sea does not come back named after the
        # nearest country in the extract.
        if rank_hi <= AREA_RANK_CEILING and not boundaries:
            continue
        if max_distance_m is not None and radius > max_distance_m:
            radius = max_distance_m
        found = _nearest_in_window(
            db, lat, lon, radius, rank_lo, min(rank_hi, max_rank), layer
        )
        if found:
            hit = found
            break
        if max_distance_m is not None and radius >= max_distance_m:
            break

    address: dict[str, str] = {}
    country_code = None
    arabic = bool(lang and lang.lower().startswith("ar"))
    for row in boundaries:                       # coarsest first
        label = (row["name_ar"] if arabic else None) or row["name"] or row["name_en"]
        if label:
            address.setdefault(RANK_TO_FIELD.get(row["rank_address"], "region"), label)
        if row["country_code"] and not country_code:
            country_code = row["country_code"]

    if hit is None:
        if not boundaries:
            return None
        deepest = boundaries[-1]
        rows = db.query(
            f"SELECT {SELECT_COLUMNS} FROM place p WHERE p.id=?", (deepest["place_id"],)
        )
        if not rows:
            return None
        place, distance = row_to_place(rows[0]), haversine(
            lat, lon, rows[0]["lat"], rows[0]["lon"]
        )
    else:
        place, distance = hit

    feature = place["address"]
    for key in ("house_number", "road", "postcode"):
        if feature.get(key):
            address[key] = feature[key]
    if place["rank_address"] >= 26 and place.get("name"):
        address.setdefault("road" if place["rank_address"] == 26 else "name", place["name"])
    if country_code or feature.get("country_code"):
        address["country_code"] = country_code or feature["country_code"]

    parts = []
    if place.get("name"):
        parts.append(place["name"])
    for key in ("road", "neighbourhood", "quarter", "suburb", "town", "village",
                "city", "municipality", "county", "state", "region", "country"):
        value = address.get(key)
        if value and value not in parts:
            parts.append(value)
    if address.get("postcode"):
        parts.append(address["postcode"])

    place["address"] = address
    separator = "\u060c " if arabic else ", "
    if arabic:
        names = place.get("names") or {}
        if names.get("name:ar"):
            place["name"] = names["name:ar"]
            parts[0] = names["name:ar"]
    place["display_name"] = separator.join(parts) or place["display_name"]
    place["distance_m"] = round(distance, 1)
    if arabic:
        apply_language([place], None)   # keep address_ar available, name already set
    return place
