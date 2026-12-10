# Reference

Operator manual: architecture, configuration, security, commands, API, layout and tests.

## Architecture

One image runs every job through `entrypoint.sh`:

| Job | Runs | Network |
|---|---|---|
| `serve` (default) | `python -m planet_geocoder`: Uvicorn with `planet_geocoder.api:app` on port 8080 | none |
| `planet` | `python -m builder.planet`: download regions from Geofabrik, filter, build shards | Geofabrik only |
| `build` | `python -m builder.build`: one `.osm.pbf` to one `.sqlite` | none |
| `selftest` | `python -m tests.selftest`: round-trips sampled features through the loaded data | none |
| `shell` | a shell in the container | none |

`docker-compose.yaml` runs two services from that image on one volume (`geodata`, mounted at `/data`):

```
/data/
  shards/<region>.sqlite        one database per region, served together
  shards/<region>.source-md5    MD5 of the extract it was built from (skips unchanged regions)
  downloads/                    extracts in flight, deleted after each region is built
  build-status.json             builder progress, shown in the console and /status
  admin-token                   generated admin token (mode 600)
  settings.json                 settings saved from the console (mode 600)
```

The service looks for data in this order: `server.database` from the config, `/shards`,
`/data/shards`, `/data/geocode.sqlite`, `/app/data/geocode.sqlite` (a database baked into the
image). Inside the container with nothing built yet, it serves `/data/shards` empty, answers
`503` on data endpoints, and rescans the folder every five seconds.

### Query pipeline

1. Normalise (`normalize.py`): Arabic letter variants unified, diacritics removed, abbreviations
   expanded (`St` → `street`), a leading house number split off.
2. Exact pass: FTS5 match per shard, ranked by BM25, importance, address rank and optional bias.
3. Fuzzy pass, when the exact pass finds little: unknown words corrected toward the vocabulary.
4. Cross-script pass: the consonant key bridges Arabic-only and Latin-only names.
5. Language-model pass, only with `llm=1`, an enabled `rewrite` profile, and nothing found so far.

## Configuration

Settings come in layers, later wins:

| Layer | Holds |
|---|---|
| `config/config.yaml` | Every non-secret setting, with neutral defaults |
| `config/local/*.yaml` | Your own values, merged in name order (git-ignored) |
| Console → Settings | The query-rewrite model; stored in `/data/settings.json`, applies at once |
| Environment / `.env` | Secrets only: `GEOCODER_RELOAD_TOKEN`, `LLM_API_KEY` |

The loader stops at startup on an unknown key or on a secret-looking key (`password`, `secret`,
`token`, `api_key`) in YAML.

`server:` keys: `database` (file, shard folder or comma list; empty = search the defaults),
`host`, `port`, `workers` (Uvicorn processes), `log_level`, `max_limit` (cap on `limit`).

`ai: rewrite:` keys: `provider` (`ollama` or `openai` for any OpenAI-compatible server; its
`base_url` ends in `/v1`), `enabled`, `base_url`, `model`, `suppress_thinking`, `timeout_seconds`,
and for `openai` `api_key_env` (the name of the environment variable that holds the key).

Quick-start variables (`docker-compose.yaml`, shell or `.env`): `REGIONS` (`planet` or Geofabrik
region ids), `JOBS` (regions built at once), `PORT`.

### Branding

Names, tagline, colours, logo and favicon come from `branding/brand.local/` when it exists
(git-ignored), otherwise `branding/brand.example/`. A key or file missing from the local brand
falls back to the public one. Files: `brand.json` (`name`, `tagline`, `colors`), `logo.svg`,
`favicon.svg`. Mount the folder at `/app/branding` to rebrand a running image.

## Security

- Non-root user, read-only root filesystem, `no-new-privileges`, data files opened read-only.
- Admin endpoints (`/admin/*`) need the admin token in `X-Admin-Token` (or `X-Reload-Token`),
  compared in constant time. The token is `GEOCODER_RELOAD_TOKEN`, or generated on first start into
  `/data/admin-token` (mode 600). Read it with `docker compose exec geocoder cat /data/admin-token`.
- A model API key entered in the console is stored in `/data/settings.json` (mode 600) and only
  reported back as `has_api_key`.
- No accounts and no query log. Put a reverse proxy with TLS and authentication in front if the
  service is reachable from an untrusted network.

## Commands

```bash
docker compose up -d                       # start; builds the image and the data on first run
docker compose run --rm builder            # update: rebuilds only regions whose source changed
docker compose run --rm builder planet --check   # preflight: download size, disk and RAM, then stop
docker compose logs -f builder             # follow the build
docker compose exec geocoder /app/entrypoint.sh selftest   # validate the loaded data
docker compose down                        # stop (data stays in the geodata volume)
docker compose down -v                     # stop and delete the data
```

`builder.planet` flags (or the environment variable in brackets): `--regions` (`REGIONS`),
`--jobs` (`JOBS`), `--mirror` (`MIRROR`, default `https://download.geofabrik.de`), `--data`
(`DATA_DIR`), `--simplify`, `--keep-downloads`, `--check`, `--force`.

`builder.build` flags: `-i/--input`, `-o/--output`, `--simplify`, `--index`
(`flex_mem`, `sparse_file_array`, `dense_mmap_array`), `--vocab-min-df`, `--no-fuzzy`, `-v`.

Windows build-host tooling for air-gapped bundles lives in `scripts/` (`dev.ps1`, `Refresh.ps1`,
`Build-Planet.ps1`, `Preflight.ps1`, `Install.ps1`, `Fetch-Wheels.ps1`); see FIRST_DEPLOYMENT.md.

Maintainers: `python scripts/release_check.py` (is every committable file safe to publish?) and
`python scripts/publish.py "message"` (tests, screenshots, release check, commit, push).

## API

All endpoints are `GET` unless noted. Every place carries `licence` (the OpenStreetMap
attribution). Interactive documentation is at `/docs`.

| Endpoint | Purpose |
|---|---|
| `/search` | Forward geocode |
| `/reverse` | Reverse geocode; `404` when nothing is near |
| `/lookup?osm_ids=N100,W2100,R3000` | Places by OSM id |
| `/status` | Loaded shards, data provenance, `ready`, `build` progress, model status |
| `/healthz` | Liveness; `ok` also while the data is still building |
| `POST /admin/reload` | Reopen the data files (admin token) |
| `GET/PUT /admin/settings` | Read or save the query-rewrite model settings (admin token) |
| `POST /admin/settings/test` | Check a model server without saving (admin token) |
| `/` | Console; `/?q=...` or `/?lat=...&lon=...` runs a query on open |

`/search` parameters: `q`, or structured `street`, `city`, `state`, `postalcode`, `country`;
`limit`; `countrycodes` (comma list, e.g. `eg,fr`); `viewbox=west,south,east,north` with
`bounded=1`; `lat` and `lon` to bias toward a point; `layer` (comma list of classes such as
`place,highway`); `min_rank`, `max_rank`; `fuzzy=0` to switch correction off; `lang` (`ar` or
`en`); `llm=1`; `format` (`json` or `geojson`).

`/reverse` parameters: `lat`, `lon`, `zoom` (3 country … 18 street, 20 building), `layer`,
`max_distance` (metres), `lang`, `format`.

Response headers: `X-Corrections` and `X-Matched-Query` when a spelling was corrected
(percent-encoded UTF-8, so Arabic survives HTTP; decode with `decodeURIComponent` or
`urllib.parse.unquote`),
`X-Cross-Script: 1` when the cross-script pass matched, `X-Query-Source: llm` when the model's
restatement matched. While no data is loaded, `/search`, `/reverse` and `/lookup` answer `503`.

## Layout

| Path | Purpose |
|---|---|
| `planet_geocoder/` | Service: API, search, reverse, fuzzy, normalisation, ranking, shard index, console, settings |
| `builder/` | `planet.py` (download and build the planet), `build.py` (one extract to SQLite), `schema.sql` |
| `tests/` | Fixture generator, pytest suites, in-container self-test |
| `config/` | `config.yaml`; your `local/` overlay |
| `branding/` | `brand.example/` (public), your `brand.local/` |
| `scripts/` | Release check, publish, screenshots, Windows build-host tooling |
| `examples/` | Calling the API from curl, Python and JavaScript |
| `docker-compose.yaml` | Quick start: service and builder on one volume |
| `docker-compose.prod.yaml` | Air-gapped service from a prebuilt image |
| `Dockerfile`, `Dockerfile.bundled` | Image; image with a database baked in |

## Tests

```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python -m pytest -q
```

The suite builds a synthetic bilingual extract (a made-up Cairo with Arabic and Latin names) and
runs the builder, search, reverse, correction, cross-script matching, the API, settings and the
release check against it. It uses no network and no real data; settings and the admin token go
to a temporary folder. `selftest` checks a real build from inside the container.
