"""One query interface over one or many database files.

A planet build produces a database large enough that treating it as a single
file hurts on every axis: the build cannot be parallelised, a refresh means
moving the whole thing across the air gap, and a corrupt transfer costs you
everything. Splitting by region fixes all three, and costs one extra SQLite
query per shard at run time.

`server.database` in config/config.yaml accepts any of:

    /data/geocode.sqlite                        one file
    /data/shards                                a directory of *.sqlite
    /data/europe.sqlite,/data/asia.sqlite       an explicit list

Shards are independent. Refreshing Europe means rebuilding and transferring
one file; the other continents keep serving throughout.
"""

from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import llm
from .db import Database
from .reverse import reverse as reverse_one
from .search import lookup as lookup_one
from .search import search_detailed as search_one

log = logging.getLogger("geocoder.index")


def resolve_paths(spec: str) -> list[Path]:
    if "," in spec:
        return [Path(p.strip()) for p in spec.split(",") if p.strip()]
    path = Path(spec)
    if path.is_dir():
        # May be empty: the service then waits for the builder to drop shards in.
        return sorted(path.glob("*.sqlite"))
    return [path]


LICENCE = "Data © OpenStreetMap contributors, ODbL 1.0"
RESCAN_SECONDS = 5


class Index:
    def __init__(self, spec: str):
        self.spec = spec
        self.paths = resolve_paths(spec)
        self.shards: list[Database] = []
        self.names: list[str] = []
        self._pool: ThreadPoolExecutor | None = None
        self._signature: tuple = ()
        self._checked = 0.0
        self.reload()

    def _scan(self) -> tuple:
        return tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in resolve_paths(self.spec) if p.exists())

    def maybe_reload(self) -> None:
        """Pick up shards a running build has finished, at most once every RESCAN_SECONDS.

        The builder writes each shard under a temporary name and renames it into place, so a
        file that appears here is always complete."""
        if not Path(self.spec).is_dir() or time.monotonic() - self._checked < RESCAN_SECONDS:
            return
        self._checked = time.monotonic()
        if self._scan() != self._signature:
            log.info("shard set changed, reloading")
            self.reload()

    @property
    def build_status(self) -> dict | None:
        """The builder's progress file, when the database is a shard directory it is filling."""
        if not Path(self.spec).is_dir():
            return None
        path = Path(self.spec).parent / "build-status.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def reload(self) -> dict:
        self._signature = self._scan()
        self.paths = resolve_paths(self.spec)
        shards, names = [], []
        for path in self.paths:
            shards.append(Database(path))
            names.append(path.stem)
        self.shards, self.names = shards, names
        if len(shards) > 1 and self._pool is None:
            self._pool = ThreadPoolExecutor(
                max_workers=min(8, len(shards)), thread_name_prefix="shard"
            )
        return self.meta

    # -- fan-out ------------------------------------------------------------

    def _map(self, fn):
        if not self.shards:
            return []
        if len(self.shards) == 1:
            return [fn(self.shards[0], self.names[0])]
        if self._pool is None:
            return [fn(s, n) for s, n in zip(self.shards, self.names)]
        return list(self._pool.map(lambda pair: fn(*pair),
                                   list(zip(self.shards, self.names))))

    @property
    def meta(self) -> dict:
        if not self.shards:
            return {"shards": "0", "place_count": "0", "boundary_count": "0", "licence": LICENCE,
                    "fuzzy": "disabled"}
        if len(self.shards) == 1:
            return dict(self.shards[0].meta)

        def total(key: str) -> int:
            return sum(int(s.meta.get(key, 0) or 0) for s in self.shards)

        stamps = [s.meta.get("osm_data_timestamp", "") for s in self.shards]
        return {
            "shards": str(len(self.shards)),
            "shard_names": ", ".join(self.names),
            "place_count": str(total("place_count")),
            "boundary_count": str(total("boundary_count")),
            "street_count": str(total("street_count")),
            "vocab_count": str(total("vocab_count")),
            "source_file": ", ".join(s.meta.get("source_file", "?") for s in self.shards),
            # The oldest shard is what the deployment's freshness actually is.
            "osm_data_timestamp": min((s for s in stamps if s), default=""),
            "built_at": min((s.meta.get("built_at", "") for s in self.shards), default=""),
            "licence": self.shards[0].meta.get("licence", ""),
            "schema_version": self.shards[0].meta.get("schema_version", ""),
            "normalizer_version": self.shards[0].meta.get("normalizer_version", ""),
            "fuzzy": "enabled" if total("vocab_count") else "disabled",
            "per_shard": {
                name: {
                    "places": s.meta.get("place_count"),
                    "source": s.meta.get("source_file"),
                    "osm_data_timestamp": s.meta.get("osm_data_timestamp"),
                    "built_at": s.meta.get("built_at"),
                }
                for name, s in zip(self.names, self.shards)
            },
        }

    # -- operations ---------------------------------------------------------

    def search(self, query, use_llm: bool = False, **kwargs) -> tuple[list[dict], dict]:
        limit = kwargs.get("limit", 10)
        places, info = self._search_all(query, **kwargs)

        # Last resort, and only when explicitly enabled: ask a local model to
        # restate the query, then look *that* up. Anything it suggests still
        # has to match a real feature to be returned.
        if not places and use_llm and llm.configured():
            for attempt in llm.candidate_queries(query):
                retry, retry_info = self._search_all(attempt, **kwargs)
                if retry:
                    info.update(retry_info)
                    info["llm_used"] = True
                    info["matched_query"] = attempt
                    return retry[:limit], info

        return places[:limit], info

    def _search_all(self, query, **kwargs) -> tuple[list[dict], dict]:
        def one(shard: Database, name: str):
            places, shard_info = search_one(shard, query, **kwargs)
            for place in places:
                place["shard"] = name
            return places, shard_info

        outcomes = self._map(one)

        merged: list[dict] = []
        info: dict = {"fuzzy_used": False, "cross_script_used": False, "corrections": {}}
        for places, shard_info in outcomes:
            merged.extend(places)
            if shard_info.get("cross_script_used"):
                info["cross_script_used"] = True
            if shard_info.get("fuzzy_used"):
                info["fuzzy_used"] = True
                info["corrections"].update(shard_info.get("corrections", {}))
                info.setdefault("matched_query", shard_info.get("matched_query", ""))

        # bm25 is relative to each shard's own token statistics, and it dwarfs the importance term:
        # "Lima" is rare in Oceania and common in South America, so a farm in Victoria scored 26 and
        # Lima, Peru 17 (2026-11-30). Across shards, rank on bm25 relative to the shard's best match,
        # so importance and the exact-name bonus decide. The reported score is left as it was.
        tops: dict = {}
        for place in merged:
            tops[place.get("shard")] = max(tops.get(place.get("shard"), float("-inf")), place.get("_bm", 0.0))
        merged.sort(key=lambda p: -(p["score"] - tops[p.get("shard")]))
        for place in merged:
            place.pop("_bm", None)

        # Shards are meant to be disjoint, but extracts overlap at their
        # edges, so the same OSM object can surface twice. Keep the best hit.
        seen: set[tuple] = set()
        unique = []
        for place in merged:
            key = (place["osm_type"], place["osm_id"])
            if key in seen:
                continue
            seen.add(key)
            unique.append(place)
        return unique, info

    def reverse(self, lat: float, lon: float, **kwargs) -> dict | None:
        def one(shard: Database, name: str):
            place = reverse_one(shard, lat, lon, **kwargs)
            if place is not None:
                place["shard"] = name
            return place

        found = [p for p in self._map(one) if p is not None]
        if not found:
            return None
        # Shards are geographic, so normally exactly one answers. When two do,
        # the closer feature is the right one.
        found.sort(key=lambda p: (p["distance_m"], -p["rank_address"]))
        return found[0]

    def lookup(self, osm_ids: list[str]) -> list[dict]:
        out: list[dict] = []
        for places in self._map(lambda s, n: lookup_one(s, osm_ids)):
            out.extend(places)
        return out

    def healthcheck(self) -> None:
        for shard in self.shards:
            shard.query("SELECT 1")
