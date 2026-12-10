"""`python -m planet_geocoder [extra uvicorn options]`: serve with the settings from config.yaml."""

import sys

import uvicorn

from .config import ConfigError, settings

try:
    database = settings.database()
except ConfigError as exc:
    sys.exit(str(exc))
print(f"Serving {database}", flush=True)

from . import runtime  # noqa: E402

if runtime.admin_token() and not settings.reload_token:   # generated once, before the workers start
    print(f"Admin token (console Settings): stored in {runtime.TOKEN_FILE}", flush=True)

s = settings.server
uvicorn.main([
    "planet_geocoder.api:app", "--host", s.host, "--port", str(s.port), "--workers", str(s.workers),
    "--no-server-header", *sys.argv[1:],
])
