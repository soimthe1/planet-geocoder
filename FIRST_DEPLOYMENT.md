# First deployment

One-time setup of Planet Geocoder on a server. For a laptop trial, the
[quick start](README.md#quick-start) is enough.

## 1. Size the server

| Data | Download | Disk for the databases | RAM to build | RAM to serve |
|---|---|---|---|---|
| One country | 1 MB to 2 GB | 2 to 10 times the download | 2 to 4 GB | 1 GB |
| One continent | 1 to 36 GB (Europe is the largest) | 2 to 10 times the download | 8 to 16 GB | 2 to 4 GB |
| Planet | 91 GB | about 330 GB to 1.3 TB | 16 GB or more (`JOBS=1`) | 4 to 8 GB |

A database is about twice its download where addresses are sparse, and up to ten times where a
country has millions of imported house numbers (Egypt: 180 MB became 1.9 GB). While a region
builds, its download, a filtered copy and a temporary copy of its database need room too. Use SSD
storage: build and query speed both depend on random reads. The builder prints the estimate for
your regions without downloading anything:

```bash
docker compose run --rm builder planet --check
```

## 2. Accounts and access (least privilege)

Planet Geocoder connects to very little. Give each connection only what it needs.

| System | What it needs | How to set it up |
|---|---|---|
| The server | Docker and a user allowed to run it | Create a service user (for example `geocoder`) in the `docker` group; no sudo. Members of the `docker` group are root-equivalent, so keep the group to this user and admins |
| Geofabrik (`download.geofabrik.de`) | Outbound HTTPS while building | No account. Allow outbound 443 to that host for the builder; the service itself needs no outbound access |
| Model server (optional) | One HTTP endpoint for query rewriting | Ollama: no account; bind it to an internal address only. OpenAI-compatible: a dedicated API key for this service with the smallest quota and only inference scope; enter it in the console or `.env` |
| Users and apps | HTTP to port 8080 | Put a reverse proxy (nginx, Caddy, Traefik) with TLS in front; add authentication if the network is not trusted. Keep `/admin/*` reachable only from admin addresses |

The container itself runs as an unprivileged user (uid 10001) with a read-only root filesystem.

## 3. Install

```bash
sudo -iu geocoder
git clone https://github.com/soimthe1/planet-geocoder.git
cd planet-geocoder
cp .env.example .env              # optional: set GEOCODER_RELOAD_TOKEN, REGIONS, JOBS, PORT
docker compose up -d
docker compose logs -f builder    # Ctrl+C stops following, not the build
```

Your own settings go in `config/local/*.yaml`, your own name and logo in `branding/brand.local/`
(mount it with a `docker-compose.override.yaml`); both stay out of git, so `git pull` never
overwrites them.

## 4. Verify

```bash
curl -s localhost:8080/healthz                                  # ok
curl -s localhost:8080/status | python3 -m json.tool | head -30 # ready, build progress
curl -s "localhost:8080/search?q=Monaco&limit=1"                # once that region is built
docker compose exec geocoder /app/entrypoint.sh selftest        # all checks passed
```

Then open the console, read the admin token with
`docker compose exec geocoder cat /data/admin-token`, and set up the optional language model under
**Settings** with **Test connection**.

## 5. Keep it current

Geofabrik refreshes extracts daily. Rebuild on a schedule, for example monthly:

```bash
# crontab -e (as the geocoder user)
0 3 1 * * cd ~/planet-geocoder && docker compose run --rm builder >> builder.log 2>&1
```

Only regions whose source changed are rebuilt; the service keeps answering throughout and
switches to each new file when it is ready.

## 6. Air-gapped servers

Build where there is internet, carry the result across, serve without any network.

On the connected machine:

```bash
docker compose up -d && docker compose logs -f builder   # wait for "all regions built"
docker save planet-geocoder:local | gzip > planet-geocoder-image.tar.gz
docker run --rm -v planet-geocoder_geodata:/data -v "$PWD":/out alpine \
  tar -C /data -czf /out/planet-geocoder-shards.tar.gz shards
sha256sum planet-geocoder-*.tar.gz > SHA256SUMS
```

On the air-gapped server, with `docker-compose.yaml` copied next to the files:

```bash
sha256sum -c SHA256SUMS
gunzip -c planet-geocoder-image.tar.gz | docker load
docker volume create planet-geocoder_geodata
docker run --rm -v planet-geocoder_geodata:/data -v "$PWD":/in alpine \
  tar -C /data -xzf /in/planet-geocoder-shards.tar.gz
docker compose up -d geocoder                            # the service only; no builder
```

Windows build hosts can use the PowerShell tooling in `scripts/` instead: `Refresh.ps1` (one
region, baked into the image with `Dockerfile.bundled`, bundled with `Install.ps1` and
checksums) and `Build-Planet.ps1` (continent shards); start them through `scripts\dev.ps1`.
`docker-compose.prod.yaml` serves an image with the database baked in.

## 7. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Console says "Some regions failed" | The builder log names the region and the reason. Run `docker compose run --rm builder` again; finished regions are kept and downloads resume |
| `not enough disk` at the start | Free space on the Docker data disk, or build fewer regions with `REGIONS` |
| Builder killed during "building" | Not enough RAM for that region: lower `JOBS`, or give Docker Desktop more memory (Settings → Resources) |
| Search answers `503` | No region finished yet; `/status` shows progress |
| Settings say `invalid admin token` | Read the current token with `docker compose exec geocoder cat /data/admin-token` |
| Test connection fails from the console | The address is resolved inside the container: use `host.docker.internal` (Docker Desktop) or the host's network address, not `localhost` |
| Port 8080 is taken | Set `PORT=8081` in `.env` and run `docker compose up -d` again |
