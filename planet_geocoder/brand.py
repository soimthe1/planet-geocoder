"""Brand: name, tagline, colours, logo and favicon, read from one folder.

branding/brand.local/ (git-ignored) wins when it exists; otherwise branding/brand.example/,
the public brand. Every page, title and icon the service shows comes from here, so swapping
that one folder rebrands everything.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .config import ROOT

_BASE = ROOT / "branding"
# Local first, then public: a key or file the local brand leaves out falls back to the public one.
_LAYERS = (_BASE / "brand.example",) if os.environ.get("PLANET_GEOCODER_PUBLIC_ONLY") else     (_BASE / "brand.local", _BASE / "brand.example")
DIRS = [d for d in _LAYERS if d.is_dir()]
FILES = {"logo.svg", "favicon.svg"}


def load() -> dict:
    data: dict = {"name": "Geocoder", "tagline": "", "colors": {}}
    for d in reversed(DIRS):
        path = d / "brand.json"
        if path.is_file():
            layer = json.loads(path.read_text(encoding="utf-8"))
            data["colors"] = {**data["colors"], **layer.pop("colors", {})}
            data.update(layer)
    return data


def asset(name: str) -> Path | None:
    if name not in FILES:
        return None
    return next((d / name for d in DIRS if (d / name).is_file()), None)
