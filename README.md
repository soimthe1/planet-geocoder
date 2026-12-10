<p align="center">
  <img src="branding/brand.example/logo.svg" width="120" alt="Planet Geocoder logo">
</p>

<h1 align="center">Planet Geocoder</h1>

<p align="center"><b>Self-hosted geocoding for the whole planet, in one command.</b><br>
Type an address, get coordinates. Pick a point, get its address. In English and Arabic, offline, on your own machine.</p>

<p align="center">
  <a href="LICENSE"><img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-1d5b7e"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-1d5b7e">
  <img alt="Docker Compose" src="https://img.shields.io/badge/docker-compose-1d5b7e">
  <img alt="SQLite FTS5 and R*Tree" src="https://img.shields.io/badge/SQLite-FTS5%20%2B%20R*Tree-1d5b7e">
  <a href="https://github.com/soimthe1/planet-geocoder/actions/workflows/ci.yml"><img alt="Tests" src="https://github.com/soimthe1/planet-geocoder/actions/workflows/ci.yml/badge.svg"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#what-sets-it-apart">Comparison</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#features">Features</a> ·
  <a href="docs/REFERENCE.md">Reference</a>
</p>

Planet Geocoder is an **open-source, self-hosted geocoder** for OpenStreetMap data: forward geocoding
(address to coordinates), reverse geocoding (coordinates to address) and place lookup behind a
**Nominatim-compatible HTTP API**, with a built-in web console. One `docker compose up` downloads the
OpenStreetMap planet from Geofabrik, builds a **SQLite** database per region (FTS5 full-text search,
R\*Tree spatial index) and serves each region as soon as it is ready. No PostgreSQL, no PostGIS,
no Elasticsearch, no cloud API key, no per-request fees. It handles **Arabic and English** natively,
and once the data is built it runs fully offline, including on air-gapped networks.

![The console answering a search](docs/images/search.png)

## Why it exists

Almost every map, logistics or analytics app needs geocoding, and the usual answers are a paid
cloud API (your queries leave the building, the bill grows with traffic) or self-hosting
Nominatim (PostgreSQL with PostGIS, 64 GB of RAM or more and days of import for the planet).
Planet Geocoder is the middle road: a small Python service over plain SQLite files that one person
can run, refresh one region at a time, copy to another machine, and plug into anything that
already speaks Nominatim.

## What sets it apart

The well-known open-source options each do things this one does not: Nominatim is the reference
implementation with the richest address handling, Photon has fast typo-tolerant autocomplete and
ready-made planet dumps, Pelias combines many data sources. Pick by what you need.

| | Planet Geocoder | [Nominatim](https://nominatim.org) | [Photon](https://github.com/komoot/photon) | [Pelias](https://github.com/pelias/pelias) | [Mailwoman](https://wiki.openstreetmap.org/wiki/Mailwoman) |
|---|---|---|---|---|---|
| Storage | SQLite file per region | PostgreSQL + PostGIS ([SQLite export](https://nominatim.org/release-docs/latest/customize/SQLite/) after import) | OpenSearch | Elasticsearch + several services | SQLite |
| Getting the planet | `docker compose up` downloads and builds it | Import into PostgreSQL | Prebuilt dump to download | Import per data source | Build from extracts |
| API | Nominatim-compatible | Nominatim | Its own | Its own | Nominatim- and Photon-compatible |
| Arabic | Spelling unification; Arabic↔Latin matching of untranslated names | Indexes all name tags | Indexes name tags | Indexes name tags | Not documented |
| Typo correction | Toward words in your data only | No | Yes | Partial | Not documented |
| Built-in UI | Search, reverse, build progress, settings | Separate project | Demo page | Separate project | Browser demo |
| Licence | Apache-2.0 | GPL-2.0 | Apache-2.0 | MIT | AGPL-3.0 or commercial |

## How it works

```mermaid
flowchart LR
  G[(Geofabrik<br>OSM extracts)] -->|resumable download<br>MD5 check| B[builder]
  B -->|tag filter, index| V[(data volume<br>one .sqlite per region)]
  V --> S[service<br>FastAPI + Uvicorn]
  S --> C[console<br>localhost:8080]
  S --> A[Nominatim-compatible API<br>/search /reverse /lookup]
  A --> Y[your apps]
```

1. The **builder** reads Geofabrik's region index (the planet is every top-level region), downloads
   each extract, keeps only the tags a gazetteer needs, and builds a SQLite file with a full-text
   index, a spatial index, simplified boundary polygons and a spelling vocabulary.
2. The **service** is up from the first second, shows build progress, and loads each finished
   region by itself. A query runs against every region in parallel; answers are merged by score.
3. Your **apps** call `/search` and `/reverse` exactly as they would call Nominatim.

## Features

**Forward and reverse geocoding, Nominatim style.** Free-form or structured queries, country
filter, viewbox, location bias, GeoJSON output; reverse at any detail from country to building,
with the full administrative hierarchy.

**Arabic and English.** Arabic spelling variants (أ إ آ ا, ة ه, ى ي, diacritics) are unified at
build and query time. A Latin query finds a place tagged only in Arabic and the other way round,
through a consonant key both scripts share; such answers are marked `"cross_script": true`.

![An Arabic query and its answer](docs/images/arabic.png)

**Spelling correction you can trust.** A misspelled word is corrected only toward a word that
exists in your data, so a typo can never invent a place. Corrected answers carry `"fuzzy": true`,
and the `X-Corrections` header says what was changed.

![A misspelled query, corrected](docs/images/fuzzy.png)

**The planet, one region at a time.** Each region is its own file: refresh Europe without touching
Asia, copy one file to another machine, or build only the countries you need.

![Reverse geocoding in the console](docs/images/reverse.png)

**Optional language-model help.** When nothing matches, a model you run (Ollama, vLLM or any
OpenAI-compatible server) can restate the query; its suggestion is searched again and must match
real data to be returned. Off by default; set it up in the console with a **Test connection** button.

![The optional model settings, unlocked with the admin token](docs/images/settings.png)

## You stay in charge

- Your queries never leave your machine. After the build, nothing goes to the network.
- The language model is off unless you switch it on, and then talks only to the server you name.
- The admin token for settings is generated on your machine, stored with mode 600 and never logged.
- Map data is OpenStreetMap under the ODbL; every answer carries the attribution.

## A short tour

```bash
# Forward: text to coordinates
curl "http://localhost:8080/search?q=Cairo+Tower&limit=1"
# Same place, asked in Arabic, answered in Arabic
curl "http://localhost:8080/search?q=برج+القاهرة&limit=1"
# Reverse: coordinates to an address, in Arabic
curl "http://localhost:8080/reverse?lat=30.0459&lon=31.2243&lang=ar"
# What is loaded, and how far the build is
curl "http://localhost:8080/status"
```

Point an existing Nominatim client at `http://localhost:8080` and it should work unchanged. More in
[examples/](examples/).

## Engineering highlights

- **SQLite all the way down**: FTS5 with BM25 ranking for text, R\*Tree for space, simplified
  polygons with a real point-in-polygon test for the address hierarchy. Files are opened read-only.
  See [UNDER_THE_HOOD.md](UNDER_THE_HOOD.md).
- **Fair ranking across regions**: BM25 depends on each file's own statistics, so regions are
  compared on match quality relative to their own best hit, then importance decides.
- **Atomic updates**: a region is built under a temporary name and renamed into place; the service
  notices within five seconds. A failed region never takes the others down.
- **Resumable, verified downloads**: HTTP range requests and Geofabrik's MD5 sums; an unchanged
  region is skipped, so running the builder again is the update.
- **Hardened container**: read-only root filesystem, non-root user, `no-new-privileges`.
- **Sealed tests**: every run builds a synthetic bilingual extract; no network, no real data.

## Quick start

You need [Docker](https://docs.docker.com/get-docker/) with Compose v2 (Docker Desktop on Windows
and macOS).

```bash
git clone https://github.com/soimthe1/planet-geocoder.git
cd planet-geocoder
docker compose up -d                   # the whole planet
```

To try one country first (minutes instead of a day):

```bash
REGIONS=monaco docker compose up -d                  # macOS, Linux
$env:REGIONS="monaco"; docker compose up -d          # Windows PowerShell
```

Open <http://localhost:8080>. The console shows the build; search works as soon as the first
region is done. To update later: `docker compose run --rm builder`.

| Setting | Default | Meaning |
|---|---|---|
| `REGIONS` | `planet` | `planet`, or [Geofabrik](https://download.geofabrik.de/) region ids such as `egypt,france` |
| `JOBS` | `1` | Regions built at the same time; each continent wants 8 to 16 GB of RAM |
| `PORT` | `8080` | Port on your machine |

**What the planet takes.** A 91 GB download from Geofabrik, and between about 330 GB and 1.3 TB
of free disk: a region's database is 2 times its download where addresses are sparse and up to 10
times where a country has millions of imported house numbers. Downloads are deleted region by
region, and `docker compose run --rm builder planet --check` prints the estimate for your
`REGIONS` before anything is downloaded. Plan on 16 GB of RAM and from a day to several days of
build time for the planet. Measured on a 3-core machine with 16 GB of RAM: Monaco (0.7 MB) builds
in under a minute; Egypt (180 MB, 2.8 million places, most of them house addresses) in 25 minutes
into a 1.9 GB database.

## Documents

- [docs/REFERENCE.md](docs/REFERENCE.md): architecture, configuration, API, commands, security, tests
- [UNDER_THE_HOOD.md](UNDER_THE_HOOD.md): the techniques, why they were chosen, the alternatives
- [FIRST_DEPLOYMENT.md](FIRST_DEPLOYMENT.md): one-time server setup, including an air-gapped install
- [SECURITY.md](SECURITY.md): reporting a vulnerability
- [examples/](examples/): calling the API from curl, Python and JavaScript

## Licence

Code: [Apache-2.0](LICENSE). Map data: © OpenStreetMap contributors, under the
[Open Database Licence](https://opendatacommons.org/licenses/odbl/); keep the attribution visible
wherever you show results. See [NOTICE](NOTICE).
