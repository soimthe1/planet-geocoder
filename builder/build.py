#!/usr/bin/env python3
"""Build a geocoding database from an OpenStreetMap extract.

    python -m builder.build --input monaco-latest.osm.pbf --output /data/geocode.sqlite

Runs in four passes:

  1. stream   read the PBF once, write raw features straight to SQLite
  2. enrich   resolve each feature's administrative hierarchy (vectorised
              point-in-polygon against every boundary in the extract)
  3. compact  merge street segments that share a name inside one area
  4. index    build the FTS5 and R-tree indexes, then VACUUM

The output is one self-contained .sqlite file. Nothing else is needed to serve
queries, which is the whole point: quarterly refresh is a single file copy.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path

import osmium
import shapely
from shapely import STRtree

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from planet_geocoder import ranking  # noqa: E402
from planet_geocoder.normalize import NORMALIZER_VERSION, normalize, skeleton  # noqa: E402

log = logging.getLogger("build")

SCHEMA = Path(__file__).with_name("schema.sql")
BATCH = 20_000
CHUNK = 50_000

INSERT_PLACE = """
INSERT INTO place (id, osm_type, osm_id, category, type, rank_address, importance,
                   name, name_en, name_ar, names_json, housenumber, street,
                   postcode, country_code, lat, lon,
                   min_lat, max_lat, min_lon, max_lon, length_m, extra_json)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

INSERT_BOUNDARY = """
INSERT INTO boundary (place_id, admin_level, rank_address, name, name_en,
                      name_ar, country_code, area_deg2, wkb)
VALUES (?,?,?,?,?,?,?,?,?)
"""

# Which hierarchy level lands in which address field.
RANK_TO_FIELD = [
    (4, "country"),
    (6, "region"),
    (8, "state"),
    (10, "region"),
    (12, "county"),
    (14, "municipality"),
    (16, "city"),
    (18, "town"),
    (19, "village"),
    (20, "suburb"),
    (21, "quarter"),
    (22, "neighbourhood"),
    (24, "block"),
]


def address_field(rank: int) -> str:
    field = "region"
    for r, f in RANK_TO_FIELD:
        if rank <= r:
            return f
        field = f
    return field


NAME_KEYS = ("int_name", "alt_name", "old_name", "official_name",
             "short_name", "loc_name", "nat_name", "reg_name")


def pick_names(tags: dict) -> tuple[str | None, str | None, str | None, str | None]:
    """Extract (name, name:en, name:ar, json of all variants). Takes a plain dict."""
    name = tags.get("name") or tags.get("name:en") or tags.get("official_name")
    variants = {}
    for key, value in tags.items():
        if key == "name" or key.startswith("name:") or key in NAME_KEYS:
            if value and len(value) < 200:
                variants[key] = value
    return (
        name,
        tags.get("name:en"),
        tags.get("name:ar"),
        json.dumps(variants, ensure_ascii=False) if variants else None,
    )


def tag_dict(tags) -> dict:
    return {k: v for k, v in tags}


class ExtractHandler(osmium.SimpleHandler):
    """Single pass over the PBF, writing rows as it goes."""

    def __init__(self, conn: sqlite3.Connection, simplify_tolerance: float):
        super().__init__()
        self.conn = conn
        self.tolerance = simplify_tolerance
        self.wkbfab = osmium.geom.WKBFactory()
        self.places: list[tuple] = []
        self.boundaries: list[tuple] = []
        self.counts = {"node": 0, "way": 0, "area": 0, "boundary": 0, "skipped_geom": 0}
        self.next_id = 1
        self.started = time.time()

    # -- persistence ---------------------------------------------------------

    def _flush(self, force: bool = False) -> None:
        if force or len(self.places) >= BATCH:
            if self.places:
                self.conn.executemany(INSERT_PLACE, self.places)
                self.places.clear()
            if self.boundaries:
                self.conn.executemany(INSERT_BOUNDARY, self.boundaries)
                self.boundaries.clear()
            self.conn.commit()

    def _emit(self, osm_type, osm_id, td, cat, typ, rank, lat, lon,
              bbox, length_m=0.0) -> int:
        name, name_en, name_ar, names_json = pick_names(td)
        if not name and not td.get("addr:housenumber"):
            return 0
        imp = ranking.importance(td, cat, typ, rank)
        extra = {k: td[k] for k in ("wikidata", "ref", "iata", "icao", "population",
                                    "opening_hours", "phone", "website")
                 if td.get(k)}
        cc = (td.get("ISO3166-1") or td.get("ISO3166-1:alpha2")
              or td.get("addr:country") or "")
        pid = self.next_id
        self.next_id += 1
        self.places.append((
            pid, osm_type, osm_id, cat, typ, rank, imp,
            name, name_en, name_ar, names_json,
            td.get("addr:housenumber"), td.get("addr:street"),
            td.get("addr:postcode"), cc.lower() or None,
            lat, lon, bbox[0], bbox[1], bbox[2], bbox[3], length_m,
            json.dumps(extra, ensure_ascii=False) if extra else None,
        ))
        self._flush()
        return pid

    # -- callbacks -----------------------------------------------------------

    def node(self, n):
        td = tag_dict(n.tags)
        if not td:
            return
        result = ranking.classify(td)
        if result is None:
            return
        cat, typ, rank = result
        if cat == "highway":          # a highway node is a junction, not a street
            return
        if not n.location.valid():
            self.counts["skipped_geom"] += 1
            return
        lat, lon = n.location.lat, n.location.lon
        self._emit("N", n.id, td, cat, typ, rank, lat, lon,
                   (lat, lat, lon, lon))
        self.counts["node"] += 1

    def way(self, w):
        """Only named streets. Everything polygonal arrives via area()."""
        td = tag_dict(w.tags)
        if "highway" not in td or not td.get("name"):
            return
        result = ranking.classify(td)
        if result is None or result[0] != "highway":
            return
        cat, typ, rank = result
        try:
            coords = [(nd.lat, nd.lon) for nd in w.nodes if nd.location.valid()]
        except osmium.InvalidLocationError:
            coords = []
        if len(coords) < 2:
            self.counts["skipped_geom"] += 1
            return
        lats = [c[0] for c in coords]
        lons = [c[1] for c in coords]
        mid = coords[len(coords) // 2]
        try:
            length = osmium.geom.haversine_distance(w.nodes)
        except Exception:
            length = 0.0
        self._emit("W", w.id, td, cat, typ, rank, mid[0], mid[1],
                   (min(lats), max(lats), min(lons), max(lons)), length)
        self.counts["way"] += 1

    def area(self, a):
        td = tag_dict(a.tags)
        if not td:
            return
        result = ranking.classify(td)
        if result is None:
            return
        cat, typ, rank = result
        if cat == "highway":          # already handled in way()
            return
        try:
            geom = shapely.from_wkb(bytes.fromhex(self.wkbfab.create_multipolygon(a)))
        except Exception:
            self.counts["skipped_geom"] += 1
            return
        if geom.is_empty:
            return
        if not geom.is_valid:
            geom = shapely.make_valid(geom)
            if geom.is_empty:
                return
        point = geom.representative_point()
        minx, miny, maxx, maxy = geom.bounds
        osm_type = "W" if a.from_way() else "R"
        pid = self._emit(osm_type, a.orig_id(), td, cat, typ, rank,
                         point.y, point.x, (miny, maxy, minx, maxx))
        self.counts["area"] += 1

        if cat == "boundary" and pid:
            simple = geom.simplify(self.tolerance, preserve_topology=True)
            if simple.is_empty or not simple.is_valid:
                simple = geom
            name, name_en, name_ar, _ = pick_names(td)
            cc = (td.get("ISO3166-1") or td.get("ISO3166-1:alpha2") or "").lower()
            self.boundaries.append((
                pid, int(typ.rsplit("_", 1)[-1]), rank, name, name_en, name_ar,
                cc or None, float(geom.area), shapely.to_wkb(simple),
            ))
            self.counts["boundary"] += 1


# -- pass 2: hierarchy resolution --------------------------------------------

def enrich(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT place_id, rank_address, admin_level, name, name_en, name_ar, "
        "country_code, wkb FROM boundary ORDER BY rank_address"
    ).fetchall()
    if not rows:
        log.warning("no administrative boundaries found - addresses will be sparse")

    geoms = [shapely.from_wkb(r[7]) for r in rows]
    meta = [
        {
            "place_id": r[0],
            "rank": r[1],
            "admin_level": r[2],
            "name": r[3],
            "name_en": r[4],
            "name_ar": r[5],
            "cc": r[6],
        }
        for r in rows
    ]
    tree = STRtree(geoms) if geoms else None
    log.info("loaded %d boundary polygons", len(geoms))

    total = conn.execute("SELECT COUNT(*) FROM place").fetchone()[0]
    read = conn.cursor()
    read.execute(
        "SELECT id, lat, lon, name, name_en, housenumber, street, postcode, "
        "rank_address, country_code, name_ar FROM place ORDER BY id"
    )

    done = 0
    while True:
        batch = read.fetchmany(CHUNK)
        if not batch:
            break

        hits: dict[int, list[int]] = {}
        if tree is not None:
            points = shapely.points([(r[2], r[1]) for r in batch])
            pairs = tree.query(points, predicate="intersects")
            for input_idx, tree_idx in zip(pairs[0].tolist(), pairs[1].tolist()):
                hits.setdefault(input_idx, []).append(tree_idx)

        updates = []
        for i, row in enumerate(batch):
            (pid, lat, lon, name, name_en, housenumber, street,
             postcode, rank, cc, name_ar) = row

            # Only coarser areas can contain a feature. This keeps a country
            # from listing the city its label point happens to sit in.
            containing = sorted(
                (meta[t] for t in hits.get(i, [])
                 if meta[t]["place_id"] != pid and meta[t]["rank"] < rank),
                key=lambda m: m["rank"],
            )

            address: dict[str, str] = {}
            address_ar: dict[str, str] = {}
            country_code = cc
            for m in containing:
                field = address_field(m["rank"])
                label = m["name"] or m["name_en"]
                if label:
                    address.setdefault(field, label)
                # Fall back to the Latin label so an Arabic address is never
                # left with a hole in the middle of the hierarchy.
                address_ar.setdefault(field, m["name_ar"] or label or "")
                if m["cc"] and not country_code:
                    country_code = m["cc"]
            address_ar = {k: v for k, v in address_ar.items() if v}

            if housenumber:
                address["house_number"] = housenumber
            if street:
                address["road"] = street
            elif rank == 26 and name:
                address["road"] = name
            if postcode:
                address["postcode"] = postcode
            if country_code:
                address["country_code"] = country_code
                address_ar["country_code"] = country_code
            if housenumber:
                address_ar["house_number"] = housenumber

            parent_id = containing[-1]["place_id"] if containing else None

            parts = []
            if name:
                parts.append(name)
            road = street or (name if rank == 26 else None)
            if housenumber:
                parts.append(f"{housenumber} {road}" if road else housenumber)
            elif street and street != name:
                parts.append(street)
            seen = set(parts)
            for m in containing[::-1]:
                label = m["name"] or m["name_en"]
                if label and label not in seen:
                    parts.append(label)
                    seen.add(label)
            if postcode:
                parts.append(postcode)
            display = ", ".join(parts)

            ar_parts = []
            if name_ar or name:
                ar_parts.append(name_ar or name)
            if housenumber:
                ar_parts.append(housenumber)
            ar_seen = set(ar_parts)
            for m in containing[::-1]:
                label = m["name_ar"] or m["name"] or m["name_en"]
                if label and label not in ar_seen:
                    ar_parts.append(label)
                    ar_seen.add(label)
            display_ar = "\u060c ".join(ar_parts)      # Arabic comma

            updates.append((
                parent_id,
                json.dumps(address, ensure_ascii=False),
                display,
                json.dumps(address_ar, ensure_ascii=False) if address_ar else None,
                display_ar or None,
                country_code,
                pid,
            ))

        conn.executemany(
            "UPDATE place SET parent_id=?, address_json=?, display_name=?, "
            "address_ar_json=?, display_name_ar=?, country_code=? WHERE id=?",
            updates,
        )
        conn.commit()
        done += len(batch)
        log.info("  enriched %d/%d", done, total)


# -- pass 3: street compaction -----------------------------------------------

def compact_streets(conn: sqlite3.Connection) -> int:
    """Collapse the many OSM segments of one street into a single result.

    Without this, "Al Tahrir Street" returns forty near-identical hits.
    Segments are grouped by normalised name inside the same containing area.
    """
    rows = conn.execute(
        "SELECT id, name, parent_id, length_m, min_lat, max_lat, min_lon, max_lon, lat, lon "
        "FROM place WHERE category='highway' AND name IS NOT NULL "
        "ORDER BY parent_id, name, length_m DESC"
    ).fetchall()

    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault((r[2], normalize(r[1])), []).append(r)

    doomed: list[tuple[int]] = []
    merged: list[tuple] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        # Keep the spelling that most segments agree on; "Al Tahrir Street"
        # should win over the single segment tagged "Al Tahrir St".
        votes: dict[str, float] = {}
        for m in members:
            votes[m[1]] = votes.get(m[1], 0) + 1_000_000 + (m[3] or 0)
        winner = max(votes, key=votes.get)
        members.sort(key=lambda m: (m[1] != winner, -(m[3] or 0)))
        keep = members[0]
        total_len = sum(m[3] or 0 for m in members)
        merged.append((
            min(m[4] for m in members), max(m[5] for m in members),
            min(m[6] for m in members), max(m[7] for m in members),
            total_len, keep[0],
        ))
        doomed.extend((m[0],) for m in members[1:])

    conn.executemany(
        "UPDATE place SET min_lat=?, max_lat=?, min_lon=?, max_lon=?, length_m=? WHERE id=?",
        merged,
    )
    conn.executemany("DELETE FROM place WHERE id=?", doomed)
    conn.commit()
    return len(doomed)


# -- pass 4: indexes ----------------------------------------------------------

VOCAB_FLUSH = 1_500_000


def _flush_vocab(conn: sqlite3.Connection, counts: dict[str, int]) -> None:
    if not counts:
        return
    conn.executemany(
        "INSERT INTO vocab (token, df) VALUES (?,?) "
        "ON CONFLICT(token) DO UPDATE SET df = df + excluded.df",
        counts.items(),
    )
    conn.commit()
    counts.clear()


def build_indexes(conn: sqlite3.Connection, min_df: int = 1, vocab: bool = True) -> None:
    conn.execute("DELETE FROM place_rtree")
    conn.execute(
        "INSERT INTO place_rtree (id, min_lat, max_lat, min_lon, max_lon) "
        "SELECT id, min_lat, max_lat, min_lon, max_lon FROM place"
    )
    conn.commit()
    log.info("  r-tree built")

    conn.execute("DELETE FROM place_fts")
    conn.execute("DELETE FROM vocab")
    token_counts: dict[str, int] = {}
    read = conn.cursor()
    read.execute(
        "SELECT id, name, name_en, name_ar, names_json, housenumber, street, "
        "postcode, address_json FROM place ORDER BY id"
    )
    while True:
        batch = read.fetchmany(CHUNK)
        if not batch:
            break
        rows = []
        for (pid, name, name_en, name_ar, names_json, housenumber, street,
             postcode, address_json) in batch:
            variants = {name, name_en, name_ar}
            if names_json:
                variants.update(json.loads(names_json).values())
            name_norm = " ".join(sorted({normalize(v) for v in variants if v}))

            addr_bits = [housenumber, street, postcode]
            if address_json:
                addr = json.loads(address_json)
                addr_bits.extend(
                    v for k, v in addr.items() if k != "country_code"
                )
            addr_norm = " ".join(sorted({normalize(v) for v in addr_bits if v}))
            # One skeleton key per name variant, deduplicated. This is what
            # lets an Arabic query reach a feature tagged only in Latin.
            skel = " ".join(sorted({
                k for v in variants if v for k in skeleton(v).split()
            }))
            rows.append((pid, name_norm, addr_norm, skel))

            if vocab:
                # Only name tokens feed the vocabulary. Address tokens are the
                # same few thousand admin names repeated millions of times and
                # would swamp the frequency signal.
                for token in set(name_norm.split()):
                    if len(token) >= 3:
                        token_counts[token] = token_counts.get(token, 0) + 1
                if len(token_counts) >= VOCAB_FLUSH:
                    _flush_vocab(conn, token_counts)
        conn.executemany(
            "INSERT INTO place_fts (rowid, name_norm, addr_norm, skel) "
            "VALUES (?,?,?,?)", rows
        )
        conn.commit()
    log.info("  full-text index built")

    if not vocab:
        log.info("  vocabulary skipped; fuzzy matching will be unavailable")
        return

    _flush_vocab(conn, token_counts)
    if min_df > 1:
        removed = conn.execute("DELETE FROM vocab WHERE df < ?", (min_df,)).rowcount
        conn.commit()
        log.info("  pruned %d tokens below df=%d", removed, min_df)

    total = conn.execute("SELECT COUNT(*) FROM vocab").fetchone()[0]
    log.info("  vocabulary: %d distinct tokens", total)
    conn.execute("INSERT INTO vocab_trg(vocab_trg) VALUES('rebuild')")
    conn.commit()
    log.info("  trigram index built")

    # Ranking reads importance for every FTS match; from the wide place row that was one random
    # read per match (37 s for "paris" on Europe). search.py uses this compact copy when present.
    conn.execute("DROP TABLE IF EXISTS place_importance")
    conn.execute("CREATE TABLE place_importance (id INTEGER PRIMARY KEY, importance REAL NOT NULL)")
    conn.execute("INSERT INTO place_importance SELECT id, importance FROM place ORDER BY id")
    conn.commit()
    log.info("  importance table built")


def write_meta(conn: sqlite3.Connection, source: Path, elapsed: float, counts: dict) -> None:
    header_ts = ""
    try:
        header = osmium.io.Reader(str(source)).header()
        header_ts = header.get("osmosis_replication_timestamp", "")
    except Exception:
        pass

    values = {
        "schema_version": "1",
        "normalizer_version": NORMALIZER_VERSION,
        "source_file": source.name,
        "source_bytes": str(source.stat().st_size),
        "osm_data_timestamp": header_ts,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "build_seconds": f"{elapsed:.1f}",
        "place_count": str(conn.execute("SELECT COUNT(*) FROM place").fetchone()[0]),
        "boundary_count": str(conn.execute("SELECT COUNT(*) FROM boundary").fetchone()[0]),
        "street_count": str(conn.execute(
            "SELECT COUNT(*) FROM place WHERE category='highway'").fetchone()[0]),
        "vocab_count": str(conn.execute("SELECT COUNT(*) FROM vocab").fetchone()[0]),
        "fuzzy": "enabled" if conn.execute(
            "SELECT COUNT(*) FROM vocab").fetchone()[0] else "disabled",
        "licence": "Data \u00a9 OpenStreetMap contributors, ODbL 1.0",
        "counts_json": json.dumps(counts),
    }
    conn.executemany("INSERT OR REPLACE INTO meta (key, value) VALUES (?,?)",
                     list(values.items()))
    conn.commit()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", "-i", required=True, type=Path,
                    help="OSM extract (.osm.pbf, .osm.bz2 or .osm)")
    ap.add_argument("--output", "-o", required=True, type=Path,
                    help="destination .sqlite file")
    ap.add_argument("--simplify", type=float, default=0.0002,
                    help="boundary simplification in degrees (default 0.0002, ~22 m)")
    ap.add_argument("--index", choices=["flex_mem", "sparse_file_array", "dense_mmap_array"],
                    default="flex_mem",
                    help="node location index; use sparse_file_array on low-memory hosts")
    ap.add_argument("--vocab-min-df", type=int, default=1,
                    help="drop vocabulary tokens seen in fewer than N features; "
                         "raise to 2 or 3 on a planet build to shrink the index")
    ap.add_argument("--no-fuzzy", action="store_true",
                    help="skip the vocabulary and trigram index entirely")
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-5s %(message)s",
        datefmt="%H:%M:%S",
    )

    if not args.input.exists():
        log.error("input not found: %s", args.input)
        return 2

    tmp = args.output.with_suffix(args.output.suffix + ".partial")
    for stale in (tmp, Path(str(tmp) + "-journal")):
        if stale.exists():
            stale.unlink()
    tmp.parent.mkdir(parents=True, exist_ok=True)

    started = time.time()
    conn = sqlite3.connect(tmp)
    conn.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; "
                       "PRAGMA cache_size=-262144; PRAGMA temp_store=MEMORY;")
    conn.executescript(SCHEMA.read_text())

    log.info("pass 1/4  reading %s", args.input)
    handler = ExtractHandler(conn, args.simplify)
    handler.apply_file(str(args.input), locations=True, idx=args.index)
    handler._flush(force=True)
    log.info("  %s", handler.counts)

    log.info("pass 2/4  resolving administrative hierarchy")
    enrich(conn)

    log.info("pass 3/4  compacting street segments")
    removed = compact_streets(conn)
    log.info("  merged away %d duplicate segments", removed)

    log.info("pass 4/4  building indexes")
    build_indexes(conn, min_df=args.vocab_min_df, vocab=not args.no_fuzzy)

    elapsed = time.time() - started
    write_meta(conn, args.input, elapsed, handler.counts)

    log.info("vacuuming")
    conn.execute("PRAGMA journal_mode=DELETE")
    # VACUUM builds a full copy of the database in temp storage: with temp_store=MEMORY that is
    # 40 GB of RAM for Asia, and a 20 GB build was killed for lack of memory here after a day of
    # work. On disk instead - SQLITE_TMPDIR, else /tmp.
    conn.execute("PRAGMA temp_store=FILE")
    conn.execute("VACUUM")
    conn.execute("PRAGMA optimize")
    conn.close()

    os.replace(tmp, args.output)
    size_mb = args.output.stat().st_size / 1e6
    log.info("done in %.0fs -> %s (%.1f MB)", elapsed, args.output, size_mb)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
