<div align="center">

<img src="branding/brand.example/logo.svg" width="112" alt="Planet Geocoder logo">

# Planet Geocoder

### The whole planet, geocoded on your own machine. One command.

Type an address, get coordinates. Drop a pin, get its address.<br>
In English and Arabic. Offline. No PostgreSQL, no API keys, no per-request bill.

<a href="LICENSE"><img alt="Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-10243a?style=flat-square"></a>
<a href="https://github.com/soimthe1/planet-geocoder/actions/workflows/ci.yml"><img alt="Tests" src="https://img.shields.io/github/actions/workflow/status/soimthe1/planet-geocoder/ci.yml?branch=main&label=tests&style=flat-square&color=1d5b7e"></a>
<img alt="Nominatim-compatible API" src="https://img.shields.io/badge/API-Nominatim--compatible-1d5b7e?style=flat-square">
<img alt="SQLite" src="https://img.shields.io/badge/storage-SQLite-1d5b7e?style=flat-square">
<img alt="Docker" src="https://img.shields.io/badge/run-docker%20compose-b4601a?style=flat-square">

[**Quick start**](#-quick-start) · [**Features**](#-what-you-get) · [**Compare**](#-how-it-compares) · [**API**](#-use-it-from-your-app) · [**Docs**](docs/REFERENCE.md)

<br>

<img src="docs/images/search.png" width="860" alt="The Planet Geocoder console answering a search">

</div>

<br>

## ⚡ Quick start

```bash
git clone https://github.com/soimthe1/planet-geocoder.git
cd planet-geocoder
docker compose up -d
```

That's it. Open **<http://localhost:8080>**.

The builder downloads OpenStreetMap for the **entire planet** from Geofabrik, region by region, and
the console answers searches as soon as the first region is ready, while the rest keep building.
Run the same command again later and only the regions that changed are rebuilt.

> [!TIP]
> Want to see it work in a minute first? Build one small country:
> `REGIONS=monaco docker compose up -d` (PowerShell: `$env:REGIONS="monaco"; docker compose up -d`).

> [!IMPORTANT]
> **The planet is big.** A 91 GB download and roughly 330 GB to 1.3 TB of disk once built (address-dense
> countries take more), 16 GB of RAM, and a day or more of build time.
> `docker compose run --rm builder planet --check` prints the estimate for your machine before
> anything is downloaded.

<br>

## ✨ What you get

<table>
<tr>
<td width="50%" valign="top">

### 🌍 The planet, one file per region
Every Geofabrik top-level region becomes its own SQLite file. Refresh Europe without touching Asia,
copy one file to another server, or build only the countries you need.

</td>
<td width="50%" valign="top">

### 🔌 Drop-in Nominatim API
`/search`, `/reverse`, `/lookup`, structured queries, viewbox, GeoJSON. Point an existing
Nominatim client at it and it keeps working.

</td>
</tr>
<tr>
<td valign="top">

### 🔤 Arabic and English, properly
Arabic spelling variants are unified (أ إ آ ا · ة ه · ى ي · diacritics), and a Latin query finds a
place tagged only in Arabic, and the other way round.

</td>
<td valign="top">

### 🎯 Typos fixed, never invented
A misspelled word is corrected only toward words that exist in your data, and the response says
exactly what was changed.

</td>
</tr>
<tr>
<td valign="top">

### 🖥️ A console included
Search, reverse geocoding, live build progress and settings in the browser. No separate front-end
to deploy.

</td>
<td valign="top">

### 🔒 Private by design
Your queries never leave your machine. Once built it runs fully offline, even on air-gapped
networks. Hardened, read-only, non-root container.

</td>
</tr>
</table>

<br>

## 📸 See it

<table>
<tr>
<td align="center"><img src="docs/images/arabic.png" alt="An Arabic query and its answers"><br><sub><b>Ask in Arabic</b>, get Arabic answers</sub></td>
<td align="center"><img src="docs/images/fuzzy.png" alt="A misspelled query, corrected"><br><sub><b>“caiiro towre”</b> read as “cairo tower”</sub></td>
</tr>
<tr>
<td align="center"><img src="docs/images/reverse.png" alt="Reverse geocoding a coordinate"><br><sub><b>Reverse</b>: coordinates to an address</sub></td>
<td align="center"><img src="docs/images/settings.png" alt="Optional language-model settings"><br><sub><b>Optional</b> local language model, off by default</sub></td>
</tr>
</table>

<br>

## 🧩 Use it from your app

```bash
# Address → coordinates
curl "http://localhost:8080/search?q=Cairo+Tower&limit=1"

# Same place, asked in Arabic
curl "http://localhost:8080/search?q=برج+القاهرة&limit=1"

# Coordinates → address, in Arabic
curl "http://localhost:8080/reverse?lat=30.0459&lon=31.2243&lang=ar"
```

```python
import requests
hit = requests.get("http://localhost:8080/search", params={"q": "Eiffel Tower", "limit": 1}).json()[0]
print(hit["lat"], hit["lon"], hit["display_name"])
```

Ready-to-run clients in [`examples/`](examples/): curl, a CSV geocoder in plain Python, and a
Leaflet map you can open in a browser. Interactive API docs live at `/docs`.

<br>

## 🧭 How it works

```mermaid
flowchart LR
  G[(Geofabrik<br>OSM extracts)] -->|resumable download<br>MD5 check| B[builder]
  B -->|filter + index| V[(one .sqlite<br>per region)]
  V --> S[service<br>FastAPI]
  S --> C[web console]
  S --> A[Nominatim-compatible API]
  A --> Y[your apps]
```

1. **Build.** The builder downloads each region, keeps only what a gazetteer needs, and writes a
   SQLite file with a full-text index (FTS5), a spatial index (R\*Tree), simplified boundaries and
   a spelling vocabulary. Finished files are swapped in atomically.
2. **Serve.** The service is up from the first second, picks up each finished region within five
   seconds, and searches all regions in parallel.
3. **Use.** Your apps call it exactly like Nominatim.

Curious about the ranking, the cross-script matching or the trade-offs? Read
[UNDER_THE_HOOD.md](UNDER_THE_HOOD.md).

<br>

## ⚖️ How it compares

Every option here is good at something. Pick by what you need.

| | **Planet Geocoder** | [Nominatim](https://nominatim.org) | [Photon](https://github.com/komoot/photon) | [Pelias](https://github.com/pelias/pelias) |
|---|---|---|---|---|
| Storage | SQLite file per region | PostgreSQL + PostGIS | OpenSearch | Elasticsearch + services |
| Getting the planet | `docker compose up` | Import into PostgreSQL | Download a prebuilt dump | Import per source |
| API | Nominatim-compatible | Nominatim | Its own | Its own |
| Typo correction | Yes, toward real data only | No | Yes | Partial |
| Arabic ↔ Latin matching | Yes | Name tags only | Name tags only | Name tags only |
| Built-in UI | Yes | Separate project | Demo page | Separate project |
| Licence | Apache-2.0 | GPL-2.0 | Apache-2.0 | MIT |

Nominatim remains the reference for the richest address handling; Photon has excellent
autocomplete; Pelias blends many data sources. Planet Geocoder aims at the simplest thing one
person can run, update and move around. ([Mailwoman](https://wiki.openstreetmap.org/wiki/Mailwoman)
is another SQLite-based option worth a look.)

<br>

## ⚙️ Settings

| Variable | Default | Meaning |
|---|---|---|
| `REGIONS` | `planet` | `planet`, or [Geofabrik](https://download.geofabrik.de/) region ids such as `egypt,france` |
| `JOBS` | `1` | Regions built in parallel; each continent wants 8 to 16 GB of RAM |
| `PORT` | `8080` | Port on your machine |

Put them in `.env` (see [`.env.example`](.env.example)). Everything else is in
[`config/config.yaml`](config/config.yaml); your own overrides go in `config/local/`, your own name
and logo in `branding/brand.local/`, both kept out of git.

<details>
<summary><b>Measured build times</b></summary>

<br>

On a 3-core machine with 16 GB of RAM:

| Region | Download | Places | Database | Build time |
|---|---|---|---|---|
| Monaco | 0.7 MB | 1,732 | 1.4 MB | 3 seconds |
| Egypt | 180 MB | 2.8 million | 1.9 GB | 25 minutes |

A database is about 2× its download where addresses are sparse and up to 10× where a country has
millions of imported house numbers.

</details>

<br>

## 📚 Documentation

| | |
|---|---|
| [**REFERENCE.md**](docs/REFERENCE.md) | Configuration, every endpoint, commands, security, tests |
| [**FIRST_DEPLOYMENT.md**](FIRST_DEPLOYMENT.md) | Server setup, least-privilege access, air-gapped installs |
| [**UNDER_THE_HOOD.md**](UNDER_THE_HOOD.md) | The techniques, why they were chosen, the alternatives |
| [**examples/**](examples/) | curl, Python and JavaScript clients |
| [**SECURITY.md**](SECURITY.md) | Reporting a vulnerability |

<br>

## 📜 Licence

Code under [Apache-2.0](LICENSE). Map data © [OpenStreetMap](https://www.openstreetmap.org/copyright)
contributors, under the [Open Database Licence](https://opendatacommons.org/licenses/odbl/); keep the
attribution visible wherever you show results. See [NOTICE](NOTICE).

<div align="center">
<br>
<sub>If Planet Geocoder saves you a geocoding bill, a ⭐ helps others find it.</sub>
</div>
