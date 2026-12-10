#!/usr/bin/env python3
"""One command to publish: tests, generated docs, release check, commit, push.

    python scripts/publish.py "what changed"
    python scripts/publish.py "what changed" --no-screenshots   (skip regenerating docs/images)

Stops at the first failure. The pre-push hook runs the release check again on the way out.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(*cmd: str) -> None:
    print("+", " ".join(cmd), flush=True)
    if subprocess.run(cmd, cwd=ROOT).returncode != 0:
        sys.exit(f"publish stopped: {' '.join(cmd)} failed")


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    message = args[0]
    run("git", "config", "core.hooksPath", ".githooks")
    run(sys.executable, "-m", "pytest", "-q")
    if "--no-screenshots" not in sys.argv:
        run(sys.executable, "scripts/screenshots.py")
    run(sys.executable, "scripts/release_check.py")
    run("git", "add", "-A")
    staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout
    if not staged.strip():
        print("nothing to commit")
    else:
        check = subprocess.run([sys.executable, "scripts/release_check.py", "--paths"], cwd=ROOT,
                               input=staged, text=True)
        if check.returncode:
            sys.exit("publish stopped: a private path is staged")
        run("git", "commit", "-m", message)
    run("git", "push", "origin", "HEAD")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
