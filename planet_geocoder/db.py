"""Read-only access to the geocoding database.

The API never writes. Connections are opened in read-only mode with an
immutable-friendly URI so several containers can share one file, and so a
refreshed file can be swapped in underneath a running process.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from pathlib import Path
from typing import Any

import shapely

EARTH_RADIUS_M = 6_371_008.8


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def deg_window(lat: float, metres: float) -> tuple[float, float]:
    """Half-width of a metre-sized window, in degrees of latitude and longitude."""
    dlat = metres / 110_574.0
    dlon = metres / max(1.0, 111_320.0 * math.cos(math.radians(lat)))
    return dlat, min(dlon, 180.0)


class Database:
    def __init__(self, path: str | Path, geom_cache_size: int = 4096):
        self.path = Path(path)
        self._local = threading.local()
        self._geom_cache: dict[int, Any] = {}
        self._geom_cache_size = geom_cache_size
        self._lock = threading.Lock()
        self.meta: dict[str, str] = {}
        self.reload()

    # -- connections ---------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        uri = f"file:{self.path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA cache_size=-32768")
        conn.execute("PRAGMA mmap_size=268435456")
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None or getattr(self._local, "epoch", -1) != self._epoch:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
            conn = self._connect()
            self._local.conn = conn
            self._local.epoch = self._epoch
        return conn

    @property
    def corrector(self):
        """Spelling corrector bound to this database's vocabulary."""
        existing = getattr(self, "_corrector", None)
        if existing is None:
            from .fuzzy import SpellCorrector

            existing = SpellCorrector(self)
            self._corrector = existing
        return existing

    def reload(self) -> dict[str, str]:
        """Re-open the file and drop caches. Call after swapping in new data."""
        with self._lock:
            self._epoch = getattr(self, "_epoch", -1) + 1
            self._geom_cache.clear()
            self._corrector = None
        self._local = threading.local()
        if not self.path.exists():
            raise FileNotFoundError(f"geocoding database not found: {self.path}")
        rows = self.conn.execute("SELECT key, value FROM meta").fetchall()
        self.meta = {r["key"]: r["value"] for r in rows}
        return self.meta

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    # -- boundaries ----------------------------------------------------------

    def _geometry(self, place_id: int):
        geom = self._geom_cache.get(place_id)
        if geom is not None:
            return geom
        row = self.conn.execute(
            "SELECT wkb FROM boundary WHERE place_id=?", (place_id,)
        ).fetchone()
        if row is None:
            return None
        geom = shapely.from_wkb(row["wkb"])
        with self._lock:
            if len(self._geom_cache) >= self._geom_cache_size:
                self._geom_cache.clear()
            self._geom_cache[place_id] = geom
        return geom

    def containing_boundaries(self, lat: float, lon: float) -> list[sqlite3.Row]:
        """Administrative areas that actually contain the point, coarsest first.

        Candidates come from the bounding-box index; each one is then confirmed
        with a real point-in-polygon test, so a point in the sea off a coastal city
        does not inherit a province just because it sits in its bounding box.
        """
        candidates = self.conn.execute(
            """
            SELECT b.place_id, b.admin_level, b.rank_address, b.name, b.name_en,
                   b.name_ar, b.country_code
            FROM place_rtree r
            JOIN boundary b ON b.place_id = r.id
            WHERE r.min_lat <= ? AND r.max_lat >= ?
              AND r.min_lon <= ? AND r.max_lon >= ?
            ORDER BY b.rank_address
            """,
            (lat, lat, lon, lon),
        ).fetchall()

        inside = []
        for row in candidates:
            geom = self._geometry(row["place_id"])
            if geom is not None and shapely.contains_xy(geom, lon, lat):
                inside.append(row)
        return inside


def row_to_place(row: sqlite3.Row) -> dict:
    """Turn a place row into the dict the API serialises."""
    keys = row.keys()
    address = json.loads(row["address_json"]) if "address_json" in keys and row["address_json"] else {}
    address_ar = (json.loads(row["address_ar_json"])
                  if "address_ar_json" in keys and row["address_ar_json"] else {})
    extra = json.loads(row["extra_json"]) if "extra_json" in keys and row["extra_json"] else {}
    names = json.loads(row["names_json"]) if "names_json" in keys and row["names_json"] else {}
    return {
        "place_id": row["id"],
        "osm_type": {"N": "node", "W": "way", "R": "relation"}.get(row["osm_type"], row["osm_type"]),
        "osm_id": row["osm_id"],
        "class": row["category"],
        "type": row["type"],
        "rank_address": row["rank_address"],
        "importance": row["importance"],
        "name": row["name"],
        "names": names,
        "display_name": row["display_name"],
        "display_name_ar": row["display_name_ar"] if "display_name_ar" in keys else None,
        "address": address,
        "address_ar": address_ar,
        "lat": row["lat"],
        "lon": row["lon"],
        "boundingbox": [row["min_lat"], row["max_lat"], row["min_lon"], row["max_lon"]],
        "extratags": extra,
    }
