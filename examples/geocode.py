"""Geocode a CSV of addresses with a local Planet Geocoder. Standard library only.

    python examples/geocode.py examples/addresses.csv > geocoded.csv
"""

import csv
import json
import os
import sys
import urllib.parse
import urllib.request

BASE = os.environ.get("BASE", "http://localhost:8080")


def geocode(address: str) -> dict | None:
    url = f"{BASE}/search?" + urllib.parse.urlencode({"q": address, "limit": 1})
    with urllib.request.urlopen(url, timeout=10) as resp:
        hits = json.load(resp)
    return hits[0] if hits else None


def main(path: str) -> None:
    out = csv.writer(sys.stdout)
    out.writerow(["id", "address", "lat", "lon", "matched", "corrected"])
    with open(path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            hit = geocode(row["address"])
            if hit:
                out.writerow([row["id"], row["address"], hit["lat"], hit["lon"],
                              hit["display_name"], hit.get("fuzzy", False)])
            else:
                out.writerow([row["id"], row["address"], "", "", "", ""])


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "examples/addresses.csv")
