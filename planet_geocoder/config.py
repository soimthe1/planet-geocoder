"""All configuration. Nothing else in the service reads os.environ for settings.

Layers, later wins:

  config/config.yaml        every setting that is not a secret (`server:` and the
                            AI profiles under `ai:`), with neutral public defaults
  config/local/*.yaml       a deployment's own values (git-ignored), merged in name order
  environment               secrets only: GEOCODER_RELOAD_TOKEN, and LLM_API_KEY when an
                            ai: profile names it with api_key_env. Compose passes them from
                            .env (or .env.prod for the air-gapped compose file).

The image carries a copy of config/ at /app/config; compose mounts the deployment's own
config/ over it read-only.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from . import ai_providers

ROOT = Path(__file__).resolve().parents[1]          # repo root, /app in the image
CONFIG_DIR = ROOT / "config"


def _load_dotenv(path: Path = ROOT / ".env") -> None:
    """Local runs (python -m planet_geocoder, pytest): expose the repo-root .env to os.environ.

    Never overrides a variable that is already set. The image has no .env (compose env_file
    supplies the secrets), so this is a no-op there.
    """
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


_load_dotenv()

# Searched in this order when server.database is empty. A directory counts when it
# holds at least one .sqlite shard.
# The last one is ROOT/data/geocode.sqlite: /app/data/geocode.sqlite in the image (the baked-in
# copy), <repo>\data\geocode.sqlite for a local run from .venv.
DATABASE_CANDIDATES = ("/shards", "/data/shards", "/data/geocode.sqlite", str(ROOT / "data" / "geocode.sqlite"))

_SECRET_WORDS = ("password", "secret", "token", "api_key")


class ConfigError(RuntimeError):
    pass


class ServerSettings(BaseModel):
    """The `server:` section of config.yaml. Unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid")

    database: str = ""          # file, shard directory or comma list; empty = search DATABASE_CANDIDATES
    host: str = "0.0.0.0"
    port: int = 8080
    workers: int = 4
    log_level: str = "INFO"
    max_limit: int = 50         # upper bound on `limit` for /search
    cors_origins: list[str] = ["*"]   # web pages allowed to call the read-only API; [] = same origin only


def _merge(base: dict, overlay: dict) -> dict:
    out = dict(base)
    for key, value in overlay.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def _reject_secrets(node, path: str = "") -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            lowered = str(key).lower()
            if any(word in lowered for word in _SECRET_WORDS) and not lowered.endswith("_env"):
                raise ConfigError(f"{path}{key}: secrets belong in .env, not in config YAML")
            _reject_secrets(value, f"{path}{key}.")


def _load_yaml(path: Path) -> dict:
    if not path.is_file():
        raise ConfigError(f"{path} not found")
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _load() -> tuple[dict, list[str]]:
    base = CONFIG_DIR / "config.yaml"
    data, loaded = _load_yaml(base), [str(base)]
    # PLANET_GEOCODER_PUBLIC_ONLY=1 (set by the tests) ignores local layers: results must not
    # depend on whose machine runs them.
    locals_ = [] if os.environ.get("PLANET_GEOCODER_PUBLIC_ONLY") else sorted((CONFIG_DIR / "local").glob("*.yaml"))
    for local in locals_:
        data = _merge(data, _load_yaml(local))
        loaded.append(str(local))
    unknown = set(data) - {"server", "ai"}
    if unknown:
        raise ConfigError(f"config.yaml: unknown top-level keys {sorted(unknown)}; allowed: server, ai")
    _reject_secrets(data)
    return data, loaded


class Settings:
    def __init__(self) -> None:
        data, self.config_files_loaded = _load()
        self.server = ServerSettings(**(data.get("server") or {}))
        self.ai = data.get("ai") or {}
        ai_providers.configure(self.ai, base_dir=ROOT)
        self.reload_token = os.environ.get("GEOCODER_RELOAD_TOKEN", "")

    def database(self) -> str:
        """The database spec to serve. Raises ConfigError when nothing is found."""
        if self.server.database:
            return self.server.database
        for candidate in DATABASE_CANDIDATES:
            path = Path(candidate)
            if (path.is_dir() and any(path.glob("*.sqlite"))) or path.is_file():
                return candidate
        # Inside the container with a data volume but nothing built yet: serve the shard
        # directory empty and let the builder fill it (the console shows its progress).
        try:
            if Path("/data").is_dir():
                Path("/data/shards").mkdir(exist_ok=True)
                return "/data/shards"
        except OSError:
            pass                                    # read-only /data: fall through to the error
        raise ConfigError(
            "No geocoding database found.\n\n"
            f"Looked in: server.database in config.yaml, {', '.join(DATABASE_CANDIDATES)}\n\n"
            "Either bake one into the image (.\\scripts\\dev.ps1 build, or .\\scripts\\Refresh.ps1 for a "
            "fresh OSM import) or build one into a mounted volume:\n"
            "  docker compose run --rm builder -i /data/<extract>.osm.pbf -o /data/geocode.sqlite"
        )


settings = Settings()
