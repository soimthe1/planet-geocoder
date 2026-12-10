"""Settings changed from the console, and the admin token that guards them.

The console's Settings panel writes `<data>/settings.json` (mode 600, it can hold an API key).
Its values are laid over the `ai:` section of the YAML config, so config files still work and
the console wins where it has set something. Every worker process re-reads the file when it
changes, so a change takes effect at once and survives restarts.

The admin token is GEOCODER_RELOAD_TOKEN when set; otherwise one is generated on first start
into `<data>/admin-token` (mode 600). The console asks for it before showing settings.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
from pathlib import Path

from . import ai_providers
from .config import ROOT, settings

log = logging.getLogger("geocoder.runtime")

DATA_DIR = Path(os.environ.get("PLANET_GEOCODER_DATA") or ("/data" if Path("/data").is_dir() else ROOT / "data"))
SETTINGS_FILE = DATA_DIR / "settings.json"
TOKEN_FILE = DATA_DIR / "admin-token"
KEY_ENV = "PLANET_GEOCODER_CONSOLE_LLM_KEY"      # where a console-set API key is handed to ai_providers

# What the console may change on the rewrite profile.
EDITABLE = {"provider", "enabled", "base_url", "model", "timeout_seconds", "suppress_thinking"}

_lock = threading.Lock()
_applied_mtime: float | None = None


def _write_private(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def admin_token() -> str:
    if settings.reload_token:
        return settings.reload_token
    with _lock:
        if TOKEN_FILE.is_file():
            return TOKEN_FILE.read_text(encoding="utf-8").strip()
        token = secrets.token_urlsafe(24)
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            _write_private(TOKEN_FILE, token)
            log.info("generated an admin token in %s (read it with: docker compose exec geocoder cat %s)",
                     TOKEN_FILE, TOKEN_FILE)
        except OSError:
            log.warning("cannot write %s; set GEOCODER_RELOAD_TOKEN to use the console settings", TOKEN_FILE)
            return ""
        return token


def stored() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def merged_ai(overlay: dict | None = None) -> dict:
    """The `ai:` section with the console's rewrite settings laid over the YAML ones."""
    ai = {k: dict(v or {}) for k, v in (settings.ai or {}).items()}
    rewrite = (overlay if overlay is not None else stored()).get("rewrite") or {}
    if rewrite:
        profile = ai.setdefault("rewrite", {})
        profile.update({k: v for k, v in rewrite.items() if k in EDITABLE})
        if str(profile.get("provider", "")).lower() != "openai":
            profile.pop("api_key_env", None)         # only OpenAI-compatible servers take a key
        elif rewrite.get("api_key"):
            os.environ[KEY_ENV] = rewrite["api_key"]
            profile["api_key_env"] = KEY_ENV
    return ai


def refresh() -> None:
    """Apply settings.json if it changed since this process last looked (one stat call)."""
    global _applied_mtime
    try:
        mtime = SETTINGS_FILE.stat().st_mtime
    except OSError:
        mtime = None
    if mtime == _applied_mtime:
        return
    with _lock:
        try:
            ai_providers.configure(merged_ai(), base_dir=ROOT)
        except ai_providers.AIError as exc:
            log.warning("console settings not applied: %s", exc)
        _applied_mtime = mtime


def save(rewrite: dict) -> None:
    current = stored().get("rewrite") or {}
    clean = {k: v for k, v in rewrite.items() if k in EDITABLE}
    # An empty api_key field in the form means "keep the stored key"; "-" removes it.
    key = rewrite.get("api_key")
    if key == "-":
        pass
    elif key:
        clean["api_key"] = key
    elif current.get("api_key"):
        clean["api_key"] = current["api_key"]
    ai_providers.configure(merged_ai({"rewrite": clean}), base_dir=ROOT)   # raises on a bad profile
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    _write_private(SETTINGS_FILE, json.dumps({"rewrite": clean}, indent=2))
    refresh()


def test(rewrite: dict) -> dict:
    """Reachability of a candidate rewrite profile, without saving it."""
    candidate = dict(rewrite, enabled=True)
    if not candidate.get("api_key"):
        candidate["api_key"] = (stored().get("rewrite") or {}).get("api_key", "")
    with _lock:
        try:
            ai_providers.configure(merged_ai({"rewrite": candidate}), base_dir=ROOT)
            return ai_providers.check("rewrite")
        except ai_providers.AIError as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            global _applied_mtime
            _applied_mtime = -1.0          # force the saved settings back in on the next refresh()


def view() -> dict:
    """The rewrite profile as the console shows it: the key is never sent back, only whether one is set."""
    refresh()
    try:
        cfg = ai_providers.profile("rewrite")
    except ai_providers.AIError:
        cfg = {"provider": "ollama", "enabled": False, "base_url": "", "model": "", "timeout": 4,
               "suppress_thinking": True, "api_key": ""}
    return {"provider": cfg["provider"], "enabled": cfg["enabled"], "base_url": cfg["base_url"],
            "model": cfg["model"], "timeout_seconds": cfg["timeout"],
            "suppress_thinking": cfg["suppress_thinking"], "has_api_key": bool(cfg["api_key"]),
            "source": "console" if stored().get("rewrite") else "config"}
