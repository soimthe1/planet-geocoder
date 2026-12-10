# Under the hood

Each technique below: where it lives, why it was chosen, and what the alternative would have been.

## SQLite FTS5 with BM25 for text search

**Where**: `builder/schema.sql` (`place_fts`), `planet_geocoder/search.py`.
**Why**: a full-text index with relevance ranking that ships inside one file, needs no server, and
answers in milliseconds. Name, alternative names and address fields are weighted separately
(`bm25(place_fts, 8.0, 1.5, 0.5)`), so a match on the name counts most. Prefix queries make
autocomplete work ("cairo un" finds Cairo University).
**Alternative**: Elasticsearch or OpenSearch (Pelias, Photon): better typo handling out of the box,
but a JVM service to run, tune and keep in memory.

## R\*Tree for reverse geocoding

**Where**: `place_rtree` in `builder/schema.sql`, `planet_geocoder/reverse.py`.
**Why**: SQLite's built-in spatial index finds the features in a box around a point in a few
index lookups. Reverse geocoding widens the box step by step and filters by the requested detail
(street, city, country) instead of one "rank <= n" filter, so a city centroid never wins over the
street under your finger.
**Alternative**: PostGIS (Nominatim): exact geometry operators, but a database server.

## Simplified boundary polygons and point-in-polygon

**Where**: `enrich()` in `builder/build.py`, boundary lookups in `planet_geocoder/db.py`.
**Why**: the address hierarchy (district, city, province, country) comes from administrative
boundaries. They are simplified at build time (`--simplify`, about 50 m for the planet) and
stored as WKB; at query time the bounding box narrows the candidates and Shapely does a real
point-in-polygon test, so a point in the sea off a coastal city does not inherit it.
**Alternative**: storing full-resolution polygons (exact but many times larger), or bounding boxes
only (small but wrong near borders).

## Spelling correction constrained to the data

**Where**: `planet_geocoder/fuzzy.py`, vocabulary tables in `builder/schema.sql`.
**Why**: the builder records every token that appears in a name, with how often it appears. A
query word that is not in that vocabulary is matched through a trigram index to candidate words,
then checked with a bounded Damerau-Levenshtein distance (a transposition counts as one edit) and
weighted by frequency. A correction can only ever produce a word that exists in the data, so it
cannot invent a place. Corrected answers are marked.
**Alternative**: a general spell checker or a language model, both of which happily "correct"
toward places that are not in your data.

## Arabic normalisation and the cross-script key

**Where**: `planet_geocoder/normalize.py`.
**Why**: Arabic names in OpenStreetMap are written inconsistently (hamza forms, ta marbuta,
alif maqsura, diacritics, tatweel). The same normalisation runs at build and at query time, so
variants meet. For places tagged in only one script, both Arabic and Latin are mapped to a small
shared consonant alphabet with vowels dropped (Arabic does not write short vowels), so "Shubra"
and "شبرا" both become `cbr`. The key is deliberately lossy and used only when the exact pass
finds nothing; such answers are marked `cross_script`.
**Alternative**: full transliteration, which fails exactly where it matters because the Latin
spelling of an Arabic name is a convention, not a rule.

## One file per region, ranked fairly together

**Where**: `planet_geocoder/index.py`.
**Why**: a planet in one file cannot be built in parallel, refreshed in part, or copied safely.
Regions are independent files queried in parallel threads. BM25 scores depend on each file's own
statistics (a name rare in one region scores high there), so results are compared on their score
relative to their own region's best match, and importance decides between regions.
**Alternative**: one big database: simpler ranking, but all-or-nothing builds and transfers.

## Street segments merged at build time

**Where**: `compact_streets()` in `builder/build.py`.
**Why**: OpenStreetMap splits one street into many ways. Segments with the same name in the same
area are merged into one result, keeping the majority spelling.
**Alternative**: returning every segment, which floods the first page of results.

## Tag filtering before the build

**Where**: `KEEP_TAGS` in `builder/planet.py` (osmium-tool `tags-filter`).
**Why**: a gazetteer needs names, addresses, places, boundaries and points of interest. Dropping
everything else first cuts a continent to roughly a third before the Python builder reads it.
**Alternative**: filtering inside the Python handler, which still pays to decode every object.

## Resumable, verified downloads and atomic swaps

**Where**: `download()` and `build_region()` in `builder/planet.py`; `maybe_reload()` in
`planet_geocoder/index.py`.
**Why**: continent extracts are tens of gigabytes. Downloads resume with HTTP range requests and
are checked against Geofabrik's MD5. A shard is written under a temporary name and renamed into
place, so the service, which rescans the folder every five seconds, only ever sees complete files.
An unchanged source MD5 skips the region, which makes "run the builder again" the update.
**Alternative**: a single planet file download and a stop-the-world reload.

## A language model as a last resort, never as the answer

**Where**: `planet_geocoder/llm.py`, `planet_geocoder/ai_providers.py`.
**Why**: loose phrasing ("the big hospital near the river") is a parsing problem, not a spelling
one. When the exact, fuzzy and cross-script passes find nothing and the profile is enabled, a
model you run restates the query; the restated query goes through normal search and must match
real data. Every failure or timeout (4 seconds by default) falls back silently.
**Alternative**: letting the model answer directly, which produces confident, plausible, made-up places.

## Settings that apply without a restart

**Where**: `planet_geocoder/runtime.py`.
**Why**: the console writes `/data/settings.json`; each worker process checks its modification
time before using the model and re-applies it when it changed, so a change takes effect at once,
in every worker, and survives restarts. YAML configuration still works underneath.
**Alternative**: environment variables only, which need a restart and shell access.
