# Security

## Reporting a vulnerability

Please report security problems privately through GitHub:
**Security → Report a vulnerability** on
<https://github.com/soimthe1/planet-geocoder/security/advisories/new>.

Do not open a public issue for a vulnerability. You will get an answer within a week; a fix and
an advisory follow once the problem is confirmed.

## What is in scope

- The HTTP service (`planet_geocoder/`) and its console
- The builder (`builder/`), including downloads and file handling
- The container image and `docker-compose.yaml`

## How the service protects itself

- The container runs as a non-root user with a read-only root filesystem and `no-new-privileges`.
- Database files are opened read-only (`mode=ro`, `query_only`).
- Settings and `/admin/reload` need the admin token (header `X-Admin-Token`), compared in constant
  time. The token is generated on first start into `/data/admin-token` (mode 600) unless you set
  `GEOCODER_RELOAD_TOKEN`. A model server's API key entered in the console is stored in
  `/data/settings.json` (mode 600) and is never sent back to the browser.
- The service has no user accounts and stores no queries. Put it behind your own reverse proxy
  with TLS and authentication if it is reachable from an untrusted network.
