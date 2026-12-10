#!/usr/bin/env python3
"""Regenerate docs/images/ from a running Planet Geocoder with the public brand.

    python scripts/screenshots.py                    # service at http://localhost:8080
    BASE=http://localhost:18080 python scripts/screenshots.py

Needs Chrome or Chromium (CHROME=path to override). The data should hold Egypt or another
region with Arabic names; the shots use the console's own deep links (/?q=..., /?lat=...).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "images"
BASE = os.environ.get("BASE", "http://localhost:8080").rstrip("/")

SHOTS = {
    "search.png": "/?q=" + urllib.parse.quote("cairo tower"),
    "arabic.png": "/?q=" + urllib.parse.quote("برج القاهرة"),
    "fuzzy.png": "/?q=" + urllib.parse.quote("caiiro towre"),
    "reverse.png": "/?lat=30.0444&lon=31.2357",
}
SETTINGS = ("settings.png", "/?settings=1", "1280,1240")   # the panel sits below the search forms


def chrome() -> str:
    candidates = [os.environ.get("CHROME", ""), "google-chrome", "chromium", "chromium-browser", "chrome",
                  r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    for c in candidates:
        if c and (shutil.which(c) or Path(c).is_file()):
            return shutil.which(c) or c
    sys.exit("Chrome or Chromium not found; set CHROME")


def shoot(url: str, dest: Path, size: str = "1280,860") -> None:
    dest.unlink(missing_ok=True)
    # ignore_cleanup_errors: on Windows Chrome holds its profile lock for a moment after exit.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        proc = subprocess.Popen([chrome(), "--headless=new", "--disable-gpu", "--hide-scrollbars",
                                 "--no-first-run", f"--user-data-dir={profile}", f"--window-size={size}",
                                 "--virtual-time-budget=4000", f"--screenshot={dest}", url],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Some Chrome builds keep running after writing the file; stop it once the file is there.
        for _ in range(120):
            if dest.exists() and dest.stat().st_size and proc.poll() is not None:
                break
            if dest.exists() and dest.stat().st_size:
                time.sleep(1)
                proc.kill()
                break
            time.sleep(0.5)
        proc.kill()
        proc.wait(timeout=30)
    if not dest.exists():
        sys.exit(f"no screenshot for {url}")
    print(f"wrote {dest.relative_to(ROOT)}")


def social_preview() -> None:
    logo = (ROOT / "branding" / "brand.example" / "logo.svg").read_text(encoding="utf-8")
    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
      body {{ margin:0; width:1280px; height:640px; background:#f2efe6; color:#10243a;
             font-family: system-ui, "Segoe UI", Roboto, sans-serif; display:flex; align-items:center;
             background-image: linear-gradient(to right, rgba(16,36,58,.05) 1px, transparent 1px),
               linear-gradient(to bottom, rgba(16,36,58,.05) 1px, transparent 1px); background-size: 64px 64px; }}
      .logo {{ width:300px; height:300px; margin:0 70px 0 110px; }}
      h1 {{ font-size:84px; margin:0 0 14px; letter-spacing:-.02em; font-weight:650; }}
      p {{ font-size:34px; margin:0 0 10px; color:#4a6076; max-width:700px; line-height:1.3; }}
      .tags {{ margin-top:26px; font-size:24px; color:#1d5b7e; font-family: ui-monospace, Menlo, Consolas, monospace; }}
    </style></head><body><div class="logo">{logo.replace("<svg ", '<svg width="300" height="300" ')}</div>
    <div><h1>Planet Geocoder</h1><p>Self-hosted geocoding for the whole planet, in one command.</p>
    <p dir="rtl" lang="ar">بحث جغرافي بالعربية والإنجليزية</p>
    <div class="tags">OpenStreetMap · SQLite · Nominatim API · Docker</div></div></body></html>"""
    with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8") as fh:
        fh.write(html)
    try:
        shoot(Path(fh.name).as_uri(), OUT / "social-preview.png", "1280,640")
    finally:
        os.unlink(fh.name)


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, path in SHOTS.items():
        shoot(BASE + path, OUT / name)
    name, path, size = SETTINGS
    shoot(BASE + path, OUT / name, size)
    social_preview()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
