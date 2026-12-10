#!/usr/bin/env python3
"""Download OpenStreetMap data and build one shard per region, end to end.

    python -m builder.planet                     # the whole planet (every Geofabrik top-level region)
    python -m builder.planet --regions monaco    # any Geofabrik region id(s), comma-separated
    python -m builder.planet --check             # preflight only: sizes, disk, memory

For each region: fetch the .osm.pbf from Geofabrik (resumable, MD5-verified), keep only the
tags a gazetteer uses (osmium tags-filter), build `<shards>/<region>.sqlite` with builder.build,
then delete the downloads. A shard whose source MD5 is unchanged is skipped, so running this
again is the update. Progress goes to `<data>/build-status.json`, which the service shows in
its console and in /status; it picks up each finished shard without a restart.

Everything is configured by flags or the matching environment variables (REGIONS, JOBS, MIRROR,
DATA_DIR), so docker-compose can set them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

log = logging.getLogger("planet")

# Tags a gazetteer looks at. Dropping everything else before the builder sees it removes most of
# the work (a continent shrinks to roughly a third).
KEEP_TAGS = [
    "place", "boundary=administrative", "admin_level", "highway", "name", "name:*", "addr:*",
    "amenity", "shop", "tourism", "office", "aeroway", "military", "healthcare", "leisure",
    "historic", "man_made", "emergency", "craft", "railway", "public_transport", "building",
]
# A database is 2x its .osm.pbf where addresses are sparse and 10x where a country has millions
# of imported house numbers (measured: a Gulf extract 2x, Egypt 10x). While a region builds,
# its download and filtered copy sit beside the database and SQLite's VACUUM copy of it.
DB_RATIO_LOW, DB_RATIO_HIGH = 2.0, 10.0
USER_AGENT = "planet-geocoder (+https://github.com/soimthe1/planet-geocoder)"


class Status:
    """build-status.json, rewritten atomically on every change."""

    def __init__(self, path: Path, regions: list[str]):
        self.path = path
        self.lock = threading.Lock()
        self.data = {"started": _now(), "finished": None, "state": "running",
                     "regions": {r: {"state": "queued"} for r in regions}}
        self.write()

    def set(self, region: str, **fields) -> None:
        with self.lock:
            self.data["regions"][region].update(fields, updated=_now())
            self.write()

    def finish(self) -> None:
        states = {r["state"] for r in self.data["regions"].values()}
        self.data.update(finished=_now(), state="failed" if "failed" in states else "done")
        self.write()

    def write(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _get(url: str, headers: dict | None = None, timeout: float = 60):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    return urllib.request.urlopen(req, timeout=timeout)


def region_urls(mirror: str, wanted: list[str]) -> dict[str, str]:
    """Region id -> .osm.pbf URL, from Geofabrik's index. 'planet' means every top-level region."""
    with _get(f"{mirror}/index-v1-nogeom.json") as resp:
        features = [f["properties"] for f in json.load(resp)["features"]]
    by_id = {f["id"]: f for f in features}
    if wanted == ["planet"]:
        wanted = sorted(f["id"] for f in features if not f.get("parent"))
    unknown = [w for w in wanted if w not in by_id]
    if unknown:
        raise SystemExit(f"unknown region(s) {unknown}; see {mirror}/index-v1-nogeom.json for ids")
    # Geofabrik's index points at its own host; a mirror serves the same paths.
    return {w: by_id[w]["urls"]["pbf"].replace("https://download.geofabrik.de", mirror) for w in wanted}


def remote_size(url: str) -> int:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return int(resp.headers.get("Content-Length", 0))


def remote_md5(url: str) -> str:
    with _get(url + ".md5") as resp:
        return resp.read().decode().split()[0].lower()


def file_md5(path: Path) -> str:
    h = hashlib.md5()  # noqa: S324 - integrity check against Geofabrik's published MD5, not security
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: Path, expected_md5: str, report) -> None:
    """Resumable download: a .part file continues where it stopped."""
    if dest.exists() and file_md5(dest) == expected_md5:
        return
    part = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(1, 6):
        have = part.stat().st_size if part.exists() else 0
        try:
            with _get(url, {"Range": f"bytes={have}-"} if have else None, timeout=120) as resp:
                if have and resp.status != 206:          # server ignored the range: start over
                    have = 0
                total = have + int(resp.headers.get("Content-Length", 0))
                with part.open("ab" if have else "wb") as out:
                    done, last = have, 0.0
                    for chunk in iter(lambda: resp.read(1 << 20), b""):
                        out.write(chunk)
                        done += len(chunk)
                        if time.monotonic() - last > 5:
                            report(done, total)
                            last = time.monotonic()
            break
        except OSError as exc:
            log.warning("download interrupted (%s), retry %d/5", exc, attempt)
            time.sleep(min(60, 5 * attempt))
    else:
        raise RuntimeError(f"download failed after 5 attempts: {url}")
    if file_md5(part) != expected_md5:
        part.unlink()
        raise RuntimeError(f"MD5 mismatch for {url}; the partial file was removed, run again")
    os.replace(part, dest)


def run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(f"{cmd[0]} failed: {(proc.stderr or proc.stdout).strip()[-600:]}")


def build_region(region: str, url: str, args, status: Status) -> None:
    shards, downloads = args.data / "shards", args.data / "downloads"
    shard = shards / f"{region}.sqlite"
    stamp = shards / f"{region}.source-md5"
    md5 = remote_md5(url)
    if shard.exists() and stamp.exists() and stamp.read_text().strip() == md5:
        status.set(region, state="done", note="up to date")
        log.info("[%s] up to date", region)
        return

    raw, filtered = downloads / f"{region}.osm.pbf", downloads / f"{region}-geocode.osm.pbf"
    status.set(region, state="downloading", bytes=0, total=0)
    log.info("[%s] downloading %s", region, url)
    download(url, raw, md5, lambda d, t: status.set(region, state="downloading", bytes=d, total=t))

    status.set(region, state="filtering")
    log.info("[%s] filtering to geocodable objects", region)
    run(["osmium", "tags-filter", "--overwrite", "--no-progress", "-o", str(filtered), str(raw), *KEEP_TAGS])

    status.set(region, state="building")
    log.info("[%s] building shard", region)
    big = raw.stat().st_size > 2 * 1024**3
    run([sys.executable, "-m", "builder.build", "-i", str(filtered), "-o", str(shard),
         "--simplify", str(args.simplify), "--vocab-min-df", "2" if big else "1",
         "--index", "sparse_file_array" if big else "flex_mem"])
    stamp.write_text(md5)
    if not args.keep_downloads:
        raw.unlink(missing_ok=True)
        filtered.unlink(missing_ok=True)
    status.set(region, state="done", size=shard.stat().st_size)
    log.info("[%s] done: %.1f MB", region, shard.stat().st_size / 1e6)


def preflight(urls: dict[str, str], args) -> dict:
    sizes = {r: remote_size(u) for r, u in urls.items()}
    total = sum(sizes.values())
    # Shards stay; downloads are removed per region, so the peak is all shards plus the biggest
    # regions in flight (download + filtered copy + VACUUM copy).
    in_flight = sum(sorted(sizes.values(), reverse=True)[: args.jobs])
    need_low = int(total * DB_RATIO_LOW + in_flight * (2 + DB_RATIO_LOW))
    need = int(total * DB_RATIO_HIGH + in_flight * (2 + DB_RATIO_HIGH))
    free = shutil.disk_usage(args.data).free
    mem = 0
    try:
        mem = int(next(ln for ln in Path("/proc/meminfo").read_text().splitlines()
                       if ln.startswith("MemTotal")).split()[1]) * 1024
    except (OSError, StopIteration):
        pass
    return {"regions": len(sizes), "sizes": sizes, "download_bytes": total, "disk_needed_bytes": need,
            "disk_needed_low_bytes": need_low, "disk_free_bytes": free, "memory_bytes": mem,
            "ok": free >= need_low, "comfortable": free >= need}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--regions", default=os.environ.get("REGIONS", "planet"),
                    help="'planet' or comma-separated Geofabrik region ids (default: planet)")
    ap.add_argument("--jobs", type=int, default=int(os.environ.get("JOBS", "1")),
                    help="regions built at the same time; each continent wants 8-16 GB RAM")
    ap.add_argument("--mirror", default=os.environ.get("MIRROR", "https://download.geofabrik.de").rstrip("/"))
    ap.add_argument("--data", type=Path, default=Path(os.environ.get("DATA_DIR", "/data")))
    ap.add_argument("--simplify", type=float, default=0.0005)
    ap.add_argument("--keep-downloads", action="store_true")
    ap.add_argument("--check", action="store_true", help="print the preflight and stop")
    ap.add_argument("--force", action="store_true", help="start even if the disk looks too small")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-5s %(message)s", datefmt="%H:%M:%S")

    (args.data / "shards").mkdir(parents=True, exist_ok=True)
    (args.data / "downloads").mkdir(parents=True, exist_ok=True)
    urls = region_urls(args.mirror, [r.strip() for r in args.regions.split(",") if r.strip()])
    pf = preflight(urls, args)
    gb = lambda b: f"{b / 1e9:.1f} GB"  # noqa: E731
    log.info("%d region(s): %s to download, %s to %s of disk needed, %s free%s",
             pf["regions"], gb(pf["download_bytes"]), gb(pf["disk_needed_low_bytes"]), gb(pf["disk_needed_bytes"]),
             gb(pf["disk_free_bytes"]), f", {gb(pf['memory_bytes'])} RAM" if pf["memory_bytes"] else "")
    if pf["ok"] and not pf["comfortable"]:
        log.warning("disk may run out in regions with many imported house addresses; "
                    "the build stops cleanly if it does, and finished regions are kept")
    if args.check:
        return 0 if pf["ok"] else 1
    if not pf["ok"] and not args.force:
        log.error("not enough disk: free space in %s or choose fewer regions (--regions / REGIONS); "
                  "--force to try anyway", args.data)
        Status(args.data / "build-status.json", list(urls)).set(
            next(iter(urls)), state="failed", error="not enough disk space; see the builder log")
        return 1

    status = Status(args.data / "build-status.json", list(urls))
    status.data["preflight"] = {k: v for k, v in pf.items() if k != "sizes"}
    status.write()

    def one(region: str) -> None:
        try:
            build_region(region, urls[region], args, status)
        except Exception as exc:  # noqa: BLE001 - one region failing must not stop the others
            log.error("[%s] failed: %s", region, exc)
            status.set(region, state="failed", error=str(exc)[:600])

    # Smallest first: something becomes searchable early, and the big ones get the machine last.
    order = sorted(urls, key=lambda r: pf["sizes"][r])
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        list(pool.map(one, order))
    status.finish()
    failed = [r for r, s in status.data["regions"].items() if s["state"] == "failed"]
    if failed:
        log.error("failed: %s. Run again to retry them; finished shards are kept.", ", ".join(failed))
        return 1
    if args.regions.strip() == "planet":
        drop_test_regions(args.data / "shards", set(urls))
    log.info("all regions built")
    return 0


def drop_test_regions(shards: Path, planet: set[str]) -> None:
    """After a complete planet build, remove shards of smaller regions built earlier as a test:
    their continent now covers them, and left in place they would answer every query twice."""
    for shard in shards.glob("*.sqlite"):
        if shard.stem not in planet:
            log.info("[%s] covered by the planet build; removing the earlier test shard", shard.stem)
            shard.unlink()
            shard.with_suffix(".source-md5").unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
