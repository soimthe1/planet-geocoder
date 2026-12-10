#!/usr/bin/env python3
"""Release check: is every file that would be committed safe to publish?

    python scripts/release_check.py            scan every committable file; prints Ready or the hits
    python scripts/release_check.py --paths    read file paths on stdin, fail on any private path
                                               (used by .githooks/pre-push on the pushed commits)

Committable = `git ls-files -co --exclude-standard`. Each file, text or binary, is scanned for
private paths, e-mail addresses, IP addresses, private-key headers, token formats, connection
strings with passwords, and every regex in config/local/release-words.txt (git-ignored, so this
script carries no private name itself). Exit 0 = Ready, 1 = not ready.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORDS = ROOT / "config" / "local" / "release-words.txt"

PRIVATE_PATHS = re.compile(
    r"(^|/)(config/local|branding/brand\.local|docs/local|\.claude)(/|$)"
    r"|(^|/)\.env(\.[^/]*)?$(?<!\.example)"
    r"|(^|/)(CLAUDE|AGENTS)\.md$|(^|/)handover[^/]*$|(^|/)HANDOVER[^/]*$"
    r"|\.(sqlite|osm\.pbf|pem|key|pfx|tar|log)$|(^|/)docker-compose\.override\.yaml$",
    re.IGNORECASE,
)

# Addresses that are fine to publish: placeholders and the GitHub noreply form.
ALLOWED_EMAIL = re.compile(r"@(users\.noreply\.github\.com|example\.(com|org|net))$", re.IGNORECASE)
ALLOWED_IP = {"0.0.0.0", "127.0.0.1", "255.255.255.255"}

PATTERNS = {
    "e-mail address": re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "IP address": re.compile(rb"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"),
    "private key": re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "token": re.compile(
        rb"\b(ghp_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|gh[ousr]_[A-Za-z0-9]{30,}"
        rb"|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35})"
    ),
    "connection string with password": re.compile(rb"[a-z][a-z0-9+.-]*://[^\s:/@'\"]+:[^\s@'\"]{3,}@", re.IGNORECASE),
}


def committable() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"],
                         cwd=ROOT, capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8").split("\0") if p]


def load_words() -> list[re.Pattern]:
    if not WORDS.is_file():
        sys.exit(f"missing {WORDS.relative_to(ROOT)}: the private word list must exist before a release")
    lines = [ln.strip() for ln in WORDS.read_text(encoding="utf-8").splitlines()]
    return [re.compile(ln.encode("utf-8"), re.IGNORECASE) for ln in lines if ln and not ln.startswith("#")]


def allowed(kind: str, match: bytes) -> bool:
    text = match.decode("latin-1")
    if kind == "e-mail address":
        return bool(ALLOWED_EMAIL.search(text))
    if kind == "IP address":
        parts = text.split(".")
        # Dotted version strings are not addresses: any part above 255 rules an address out.
        return text in ALLOWED_IP or any(int(p) > 255 for p in parts)
    return False


def scan(paths: list[str], words: list[re.Pattern]) -> list[str]:
    hits = []
    for rel in paths:
        if PRIVATE_PATHS.search(rel):
            hits.append(f"{rel}: private path")
            continue
        path = ROOT / rel
        if not path.is_file():
            continue
        data = path.read_bytes()
        # Text inside UTF-16 files (some Office and Windows formats) is scanned too.
        variants = [data]
        if b"\x00" in data:
            variants.append(data.replace(b"\x00", b""))
        for blob in variants:
            for kind, pattern in PATTERNS.items():
                for m in pattern.finditer(blob):
                    if not allowed(kind, m.group(0)):
                        hits.append(f"{rel}: {kind} at byte {m.start()}")
            for word in words:
                m = word.search(blob)
                if m:
                    hits.append(f"{rel}: forbidden word /{word.pattern.decode()}/ at byte {m.start()}")
    return sorted(set(hits))


def main() -> int:
    if "--paths" in sys.argv:
        bad = [p for p in (ln.strip() for ln in sys.stdin) if p and PRIVATE_PATHS.search(p)]
        for p in bad:
            print(f"private path: {p}")
        return 1 if bad else 0
    hits = scan(committable(), load_words())
    for hit in hits:
        print(hit)
    print("Not ready" if hits else "Ready")
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
