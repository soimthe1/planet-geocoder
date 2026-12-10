"""The release check must catch what it promises to catch (no real word list needed)."""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("release_check", Path(__file__).parents[1] / "scripts/release_check.py")
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)


def hits(blob: bytes) -> list[str]:
    return [k for k, p in rc.PATTERNS.items() for m in p.finditer(blob) if not rc.allowed(k, m.group(0))]


def test_private_paths():
    for path in ["config/local/x.yaml", "branding/brand.local/logo.svg", "docs/local/a.md", ".env",
                 ".env.prod", "data/geocode.sqlite", "x.osm.pbf", "CLAUDE.md", "docker-compose.override.yaml"]:
        assert rc.PRIVATE_PATHS.search(path), path
    for path in [".env.example", ".env.prod.example", "config/config.yaml", "README.md"]:
        assert not rc.PRIVATE_PATHS.search(path), path


def test_patterns():
    # Samples are assembled at run time so this file does not itself trip the release check.
    assert hits(b"mail me: someone" + b"@company.test") == ["e-mail address"]
    assert hits(b"x 15723371+u@users.noreply.github.com y@example.com") == []
    assert hits(b"host 10." + b"1.2.3") == ["IP address"]
    assert hits(b"bind 0.0.0.0 and 127.0.0.1, version 1.2.3.999") == []
    assert hits(b"-----BEGIN OPENSSH " + b"PRIVATE KEY-----") == ["private key"]
    assert hits(b"token ghp_" + b"a" * 36) == ["token"]
    assert hits(b"postgres://user:" + b"hunter2@db/x") == ["connection string with password"]
