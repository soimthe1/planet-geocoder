"""Forward geocoding: text in, ranked coordinates out."""

from __future__ import annotations

import re
from typing import Iterable

from .db import Database, haversine, row_to_place
from .normalize import has_arabic, normalize, skeleton, split_housenumber

SELECT_COLUMNS = """
    p.id, p.osm_type, p.osm_id, p.category, p.type, p.rank_address, p.importance,
    p.name, p.name_en, p.name_ar, p.names_json, p.housenumber, p.street,
    p.postcode, p.country_code, p.lat, p.lon, p.min_lat, p.max_lat,
    p.min_lon, p.max_lon, p.address_json, p.display_name, p.extra_json,
    p.address_ar_json, p.display_name_ar
"""

# How many rows to pull from FTS before re-ranking in Python.
OVERFETCH = 25
MAX_CANDIDATES = 600

_FTS_UNSAFE = re.compile(r'["*()^]')


def _has_importance_table(db: Database) -> bool:
    """Shards built before 2026-12-10 lack place_importance; they keep the plain join."""
    has = getattr(db, "_has_importance", None)
    if has is None:
        has = bool(db.query("SELECT 1 FROM sqlite_master WHERE name = 'place_importance'"))
        db._has_importance = has
    return has


def _match_expression(groups: Iterable[Iterable[str]]) -> str:
    """Build a safe FTS5 MATCH string from per-position alternatives.

    Each group is one query token plus any spelling alternatives, joined with
    OR. The final token is prefix-matched so a partially typed query
    ("cairo un") still matches, which is what an autocomplete box needs.
    """
    groups = [[t for t in group if t] for group in groups]
    groups = [g for g in groups if g]
    if not groups:
        return ""

    parts = []
    for i, group in enumerate(groups):
        last = i == len(groups) - 1
        alternatives = []
        for term in group:
            clean = _FTS_UNSAFE.sub("", term)
            if not clean:
                continue
            alternatives.append(f'"{clean}"*' if last and len(clean) >= 2 else f'"{clean}"')
        if not alternatives:
            continue
        parts.append(alternatives[0] if len(alternatives) == 1
                     else "(" + " OR ".join(alternatives) + ")")
    # Explicit AND: older SQLite builds reject implicit AND next to a parenthesised group.
    return " AND ".join(parts)


def _exact_names(row) -> set[str]:
    import json

    values = {row["name"], row["name_en"], row["name_ar"]}
    if row["names_json"]:
        values.update(json.loads(row["names_json"]).values())
    return {normalize(v) for v in values if v}


# Below this score the exact-match path is treated as having failed, and the
# spelling-corrected pass runs.
FUZZY_SCORE_FLOOR = 3.0

# How much a place's importance (0..1) counts against bm25. bm25 favours SHORT documents, and a
# famous place carries dozens of name:xx translations, so at 4.0 "Toronto" returned a town in Ohio
# and "New York" the state on planet data. 16 was chosen on a set of real planet queries: at 10,
# well-known cities still lost to same-named small places elsewhere.
IMPORTANCE_WEIGHT = 16.0

# A query that equals one of a place's names in full. It has to beat BM25's length penalty: a
# famous place carries dozens of translations, and at 6.0 "Cairo Tower" lost to a neighbourhood
# called "Cairo Towers" whose only names are short.
EXACT_NAME_BONUS = 12.0

# Corrected matches are demoted so an exact hit always outranks a guess.
FUZZY_PENALTY = 0.62

# Cross-script matches are demoted further still: the consonant key is lossy
# by design, so it is the last thing tried and the least trusted.
SKELETON_PENALTY = 0.45


def _skeleton_expression(keys: Iterable[str]) -> str:
    """MATCH expression restricted to the skeleton column."""
    clean = [_FTS_UNSAFE.sub("", k) for k in keys]
    clean = [k for k in clean if len(k) >= 2]
    if not clean:
        return ""
    return "skel : (" + " ".join(f'"{k}"' for k in clean) + ")"


def search_detailed(
    db: Database,
    query: str | None = None,
    *,
    street: str | None = None,
    city: str | None = None,
    state: str | None = None,
    postalcode: str | None = None,
    country: str | None = None,
    limit: int = 10,
    countrycodes: list[str] | None = None,
    viewbox: tuple[float, float, float, float] | None = None,
    bounded: bool = False,
    near: tuple[float, float] | None = None,
    layer: list[str] | None = None,
    min_rank: int | None = None,
    max_rank: int | None = None,
    fuzzy: bool = True,
    lang: str | None = None,
) -> tuple[list[dict], dict]:
    """Return (ranked matches, diagnostics). Free-form q or structured parts."""
    info: dict = {"fuzzy_used": False, "cross_script_used": False, "corrections": {}}

    structured = [p for p in (street, city, state, postalcode, country) if p]
    if not query and structured:
        query = ", ".join(structured)
    if not query or not query.strip():
        return [], info

    housenumber, remainder = split_housenumber(query)
    terms = normalize(remainder).split()
    if not terms and housenumber:
        terms = [housenumber]
    match = _match_expression([[t] for t in terms])
    if not match:
        return [], info

    where = ["place_fts MATCH ?"]
    params: list = [match]

    if countrycodes:
        codes = [c.strip().lower() for c in countrycodes if c.strip()]
        where.append(f"p.country_code IN ({','.join('?' * len(codes))})")
        params.extend(codes)

    if layer:
        cats = [c.strip().lower() for c in layer if c.strip()]
        where.append(f"p.category IN ({','.join('?' * len(cats))})")
        params.extend(cats)

    if min_rank is not None:
        where.append("p.rank_address >= ?")
        params.append(min_rank)
    if max_rank is not None:
        where.append("p.rank_address <= ?")
        params.append(max_rank)

    if viewbox and bounded:
        south, west, north, east = viewbox
        where.append("p.max_lat >= ? AND p.min_lat <= ? AND p.max_lon >= ? AND p.min_lon <= ?")
        params.extend([south, north, west, east])

    fetch = min(MAX_CANDIDATES, max(limit * OVERFETCH, 100))
    if len(where) == 1 and _has_importance_table(db):
        # Rank from the compact place_importance table and read wide place rows only for the
        # winners. Joining place for every match cost one random read per match: "paris" has
        # 257k matches on the Europe shard and took 37 s that way (2026-12-10).
        sql = f"""
            WITH m AS MATERIALIZED (
                -- bm25 once per match, before the join: inline, it cost 6 s on "rome" vs 0.6 s.
                SELECT rowid AS id, bm25(place_fts, 8.0, 1.5, 0.5) AS bm
                FROM place_fts WHERE place_fts MATCH ?
            ), top AS (
                SELECT m.id, m.bm, i.importance AS imp
                FROM m JOIN place_importance i ON i.id = m.id
                ORDER BY m.bm - i.importance * {IMPORTANCE_WEIGHT}
                LIMIT ?
            )
            SELECT {SELECT_COLUMNS}, top.bm AS bm
            FROM top JOIN place p ON p.id = top.id
            ORDER BY top.bm - top.imp * {IMPORTANCE_WEIGHT}
        """
    else:
        sql = None
    sql = sql or f"""
        SELECT {SELECT_COLUMNS},
               bm25(place_fts, 8.0, 1.5, 0.5) AS bm
        FROM place_fts
        JOIN place p ON p.id = place_fts.rowid
        WHERE {' AND '.join(where)}
        ORDER BY bm25(place_fts, 8.0, 1.5, 0.5) - p.importance * {IMPORTANCE_WEIGHT}
        LIMIT ?
    """

    def run(expression: str) -> list:
        try:
            return db.query(sql, tuple([expression, *params[1:], fetch]))
        except Exception:
            # A malformed MATCH expression should return nothing, not a 500.
            return []

    rows = run(match)

    normalized_query = normalize(remainder)
    results = _rank(rows, normalized_query, housenumber, near, viewbox, bounded)

    # Fall back to spelling correction only when the exact pass came up short.
    # Ordering matters: a correctly spelled query must never be re-ranked by a
    # guess, and the correction cost is only paid when it can actually help.
    top = results[0]["score"] if results else 0.0
    if fuzzy and (len(results) < limit or top < FUZZY_SCORE_FLOOR):
        corrector = db.corrector
        if corrector is not None and corrector.available:
            groups, corrections = corrector.expand(terms)
            if corrections or any(len(g) > 1 for g in groups):
                expanded = _match_expression(groups)
                if expanded and expanded != match:
                    exact_ids = {r["place_id"] for r in results}
                    extra = _rank(run(expanded), normalized_query, housenumber,
                                  near, viewbox, bounded)
                    for place in extra:
                        if place["place_id"] in exact_ids:
                            continue
                        place["score"] = round(place["score"] * FUZZY_PENALTY, 4)
                        place["fuzzy"] = True
                        results.append(place)
                    if extra:
                        info["fuzzy_used"] = True
                        info["corrections"] = corrections
                        info["matched_query"] = " ".join(
                            corrections.get(t, t) for t in terms
                        )

    # Last resort: match across scripts. This is what lets an Arabic query
    # reach a feature tagged only in Latin, and vice versa. Only when the earlier passes came up
    # weak: run merely to fill `limit`, it padded good answers with lossy consonant-key matches.
    best = max((r["score"] for r in results), default=0.0)
    if not results or best < FUZZY_SCORE_FLOOR:
        keys = skeleton(remainder).split()
        if keys:
            expression = _skeleton_expression(keys)
            if expression:
                have = {r["place_id"] for r in results}
                extra = _rank(run(expression), normalized_query, housenumber,
                              near, viewbox, bounded)
                added = 0
                for place in extra:
                    if place["place_id"] in have:
                        continue
                    place["score"] = round(place["score"] * SKELETON_PENALTY, 4)
                    place["cross_script"] = True
                    results.append(place)
                    added += 1
                if added:
                    info["cross_script_used"] = True

    results.sort(key=lambda p: -p["score"])

    # Collapse near-identical hits (same name, same containing area).
    seen: set[tuple] = set()
    deduped = []
    for place in results:
        key = (
            normalize(place["name"]),
            place["address"].get("suburb") or place["address"].get("city"),
            place["class"],
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(place)
        if len(deduped) >= limit:
            break

    apply_language(deduped, lang or ("ar" if has_arabic(query) else None))
    return deduped, info


def apply_language(places: list[dict], lang: str | None) -> None:
    """Promote the Arabic name and hierarchy into the primary fields.

    Defaults to Arabic output when the query itself was written in Arabic,
    which is almost always what the user wanted.
    """
    if not lang or not lang.lower().startswith("ar"):
        return
    for place in places:
        names = place.get("names") or {}
        arabic_name = names.get("name:ar")
        if arabic_name:
            place["name"] = arabic_name
        if place.get("display_name_ar"):
            place["display_name"] = place["display_name_ar"]
        if place.get("address_ar"):
            place["address"] = place["address_ar"]


def _rank(rows, normalized_query, housenumber, near, viewbox, bounded) -> list[dict]:
    results = []
    for row in rows:
        score = -float(row["bm"])
        score += float(row["importance"]) * IMPORTANCE_WEIGHT

        names = _exact_names(row)
        if normalized_query in names:
            score += EXACT_NAME_BONUS
        elif any(n.startswith(normalized_query) for n in names if n):
            score += 2.5

        if housenumber:
            if row["housenumber"] == housenumber:
                score += 8.0
            elif row["rank_address"] == 26:
                score += 1.0    # the street itself is a reasonable fallback

        if near:
            distance_km = haversine(near[0], near[1], row["lat"], row["lon"]) / 1000.0
            score += 3.0 / (1.0 + distance_km / 25.0)
        elif viewbox and not bounded:
            south, west, north, east = viewbox
            if south <= row["lat"] <= north and west <= row["lon"] <= east:
                score += 2.0

        place = row_to_place(row)
        place["score"] = round(score, 4)
        place["_bm"] = -float(row["bm"])   # Index._search_all needs it to compare shards
        results.append(place)
    results.sort(key=lambda p: -p["score"])
    return results


def search(db: Database, query: str | None = None, **kwargs) -> list[dict]:
    """Convenience wrapper returning just the matches."""
    return search_detailed(db, query, **kwargs)[0]


def lookup(db: Database, osm_ids: list[str]) -> list[dict]:
    """Fetch places by OSM identifier, e.g. R3000, N100, W2100."""
    out = []
    for token in osm_ids[:50]:
        token = token.strip().upper()
        if len(token) < 2 or token[0] not in "NWR" or not token[1:].isdigit():
            continue
        rows = db.query(
            f"SELECT {SELECT_COLUMNS} FROM place p WHERE p.osm_type=? AND p.osm_id=?",
            (token[0], int(token[1:])),
        )
        out.extend(row_to_place(r) for r in rows)
    return out
