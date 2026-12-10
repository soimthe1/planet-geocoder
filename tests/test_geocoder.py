"""End-to-end tests. Build the fixture, then exercise the API against it.

    pip install pytest
    python -m pytest tests/ -q
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session")
def database(tmp_path_factory) -> Path:
    workdir = tmp_path_factory.mktemp("geocoder")
    osm = workdir / "fixture.osm"
    db = workdir / "geocode.sqlite"
    subprocess.run([sys.executable, str(ROOT / "tests/make_fixture.py"), str(osm)],
                   check=True, cwd=ROOT, capture_output=True)
    subprocess.run([sys.executable, "-m", "builder.build", "-i", str(osm), "-o", str(db)],
                   check=True, cwd=ROOT, capture_output=True)
    assert db.exists()
    return db


@pytest.fixture(scope="session")
def client(database):
    from fastapi.testclient import TestClient

    import os

    # Sealed: settings and the admin token go to a temp folder, never the repo's data/.
    os.environ["PLANET_GEOCODER_DATA"] = str(database.parent)
    from planet_geocoder.config import settings

    settings.server.database = str(database)

    from planet_geocoder.api import app

    with TestClient(app) as c:
        yield c


# -- normalisation -------------------------------------------------------------

def test_abbreviations_and_arabic_fold():
    from planet_geocoder.normalize import normalize, split_housenumber

    assert normalize("Al Tahrir St") == normalize("Al Tahrir Street")
    assert normalize("Sheikh Rihan Rd.") == normalize("Shk Rihan Road")
    assert normalize("الإسكندرية") == normalize("الاسكندرية")
    assert split_housenumber("12 Corniche Road") == ("12", "Corniche Road")
    assert split_housenumber("Corniche Road")[0] is None


# -- builder -------------------------------------------------------------------

def test_street_segments_are_merged(database):
    import sqlite3

    conn = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    rows = conn.execute(
        "SELECT name FROM place WHERE category='highway' AND name LIKE 'Al Tahrir%'"
    ).fetchall()
    assert len(rows) == 1, "three OSM segments should collapse to one street"
    assert rows[0][0] == "Al Tahrir Street", "the majority spelling should win"


def test_hierarchy_is_resolved(database):
    import json
    import sqlite3

    conn = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    row = conn.execute(
        "SELECT address_json FROM place WHERE name='Corniche Cafe'"
    ).fetchone()
    address = json.loads(row[0])
    assert address["country"] == "Egypt"
    assert address["state"] == "Cairo"
    assert address["suburb"] == "Zamalek"
    assert address["house_number"] == "12"
    assert address["country_code"] == "eg"


def test_country_is_not_nested_under_its_own_children(database):
    import sqlite3

    conn = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    row = conn.execute(
        "SELECT display_name FROM place WHERE category='boundary' AND rank_address=4"
    ).fetchone()
    assert row[0] == "Egypt"


# -- forward -------------------------------------------------------------------

def test_search_ranks_the_city_first(client):
    hits = client.get("/search", params={"q": "cairo", "limit": 5}).json()
    assert hits[0]["class"] == "place" and hits[0]["type"] == "city"


def test_search_matches_arabic(client):
    hits = client.get("/search", params={"q": "القاهرة مول"}).json()
    assert hits and hits[0]["osm_id"] == 202
    # An Arabic query gets an Arabic answer without having to ask for one.
    assert hits[0]["name"] == "القاهرة مول"
    assert "مصر" in hits[0]["display_name"]


def test_latin_query_returns_latin_names(client):
    hits = client.get("/search", params={"q": "cairo mall"}).json()
    assert hits[0]["name"] == "Cairo Mall"


def test_language_override(client):
    hits = client.get("/search", params={"q": "cairo mall", "lang": "ar"}).json()
    assert hits[0]["name"] == "القاهرة مول"
    assert hits[0]["address"]["state"] == "القاهرة"


def test_reverse_in_arabic(client):
    body = client.get("/reverse", params={
        "lat": 30.0478, "lon": 31.2384, "zoom": 20, "lang": "ar"}).json()
    assert body["name"] == "القاهرة مول"
    assert body["address"]["country"] == "مصر"


# -- fuzzy and cross-script ----------------------------------------------------

@pytest.mark.parametrize("typo,expected", [
    ("cornishe rod", "Corniche Road"),
    ("shobra", "Shubra"),
    ("helwna univercity", "Helwan University"),
    ("internatonal airprot", "Cairo International Airport"),
    ("niel towesr", "Nile Towers"),
    ("al tahrir stret", "Al Tahrir Street"),
])
def test_misspellings_are_corrected(client, typo, expected):
    r = client.get("/search", params={"q": typo, "limit": 3})
    names = [h["display_name"].split(",")[0] for h in r.json()]
    assert expected in names, f"{typo!r} did not reach {expected!r}: {names}"
    assert r.headers.get("X-Corrections")


def test_correct_spelling_is_not_altered(client):
    r = client.get("/search", params={"q": "cairo"})
    assert "X-Corrections" not in r.headers
    assert r.json()[0]["type"] == "city"


def test_nonsense_is_not_forced_to_match(client):
    assert client.get("/search", params={"q": "qqqzzznothingatall"}).json() == []


def test_correction_only_reaches_names_that_exist(client):
    # "londen" is a plausible typo for a place absent from this extract; the
    # corrector must not invent a match from a nearby-looking local name.
    hits = client.get("/search", params={"q": "londen"}).json()
    assert all("london" not in h["display_name"].lower() for h in hits)


def test_latin_query_finds_arabic_only_feature(client):
    r = client.get("/search", params={"q": "qalaa salah el din", "limit": 3})
    assert any(h["osm_id"] == 207 for h in r.json())
    assert r.headers.get("X-Cross-Script") == "1"


def test_arabic_query_finds_latin_only_feature(client):
    r = client.get("/search", params={"q": "مارينا مول", "limit": 3})
    assert any(h["osm_id"] == 208 for h in r.json())


def test_skeleton_bridges_scripts():
    from planet_geocoder.normalize import skeleton

    for latin, arabic in [("Shubra", "شبرا"), ("Helwan", "حلوان"),
                          ("Zamalek", "الزمالك"), ("Corniche", "الكورنيش"),
                          ("Mokattam", "المقطم")]:
        assert set(skeleton(latin).split()) & set(skeleton(arabic).split()), latin


def test_arabic_orthographic_variants_unify():
    from planet_geocoder.normalize import normalize

    assert normalize("الإسكندرية") == normalize("الاسكندرية")
    assert normalize("القاهرة") == normalize("القاهره")
    assert normalize("مدينة") == normalize("مدينه")


def test_edit_distance_is_bounded():
    from planet_geocoder.fuzzy import damerau_levenshtein

    assert damerau_levenshtein("tahrri", "tahrir", 2) == 1      # transposition
    assert damerau_levenshtein("cornishe", "corniche", 2) == 1
    assert damerau_levenshtein("abc", "xyz", 1) == 2          # limit + 1


def test_search_handles_abbreviated_street(client):
    hits = client.get("/search", params={"q": "al tahrir st"}).json()
    assert hits[0]["name"] == "Al Tahrir Street"


def test_search_with_housenumber_prefers_the_address(client):
    hits = client.get("/search", params={"q": "12 Corniche Road"}).json()
    assert any(h["address"].get("house_number") == "12" for h in hits[:2])


def test_search_prefix_matching(client):
    hits = client.get("/search", params={"q": "helwan univ"}).json()
    assert hits and hits[0]["name"] == "Helwan University"


def test_country_filter_excludes(client):
    assert client.get("/search", params={"q": "cairo", "countrycodes": "fr"}).json() == []


def test_geojson_format(client):
    body = client.get("/search", params={"q": "alexandria", "format": "geojson"}).json()
    assert body["type"] == "FeatureCollection"
    assert body["features"][0]["geometry"]["type"] == "Point"


def test_empty_query_is_not_an_error(client):
    assert client.get("/search", params={"q": "   "}).json() == []


def test_fts_metacharacters_do_not_crash(client):
    for hostile in ['" OR 1=1 --', "*(", "^^^", "a" * 300]:
        assert client.get("/search", params={"q": hostile}).status_code == 200


# -- reverse -------------------------------------------------------------------

def test_reverse_building_zoom_finds_the_poi(client):
    body = client.get("/reverse", params={"lat": 30.0478, "lon": 31.2384, "zoom": 20}).json()
    assert body["name"] == "Cairo Mall"
    assert body["distance_m"] < 50


def test_reverse_street_zoom_returns_a_street(client):
    body = client.get("/reverse", params={"lat": 30.0465, "lon": 31.2284, "zoom": 18}).json()
    assert body["class"] == "highway"
    assert body["address"]["suburb"] == "Zamalek"


def test_reverse_country_zoom_trims_the_hierarchy(client):
    body = client.get("/reverse", params={"lat": 30.0478, "lon": 31.2384, "zoom": 4}).json()
    assert body["display_name"] == "Egypt"


def test_reverse_outside_coverage_is_404(client):
    r = client.get("/reverse", params={"lat": 20.0, "lon": 54.0, "zoom": 18})
    assert r.status_code == 404


def test_reverse_rejects_impossible_coordinates(client):
    assert client.get("/reverse", params={"lat": 200, "lon": 0}).status_code == 422


# -- service -------------------------------------------------------------------

def test_lookup_by_osm_id(client):
    body = client.get("/lookup", params={"osm_ids": "N100,N101"}).json()
    assert {p["name"] for p in body} == {"Cairo", "Alexandria"}


def test_status_reports_provenance(client):
    body = client.get("/status").json()
    assert body["status"] == "ok"
    assert int(body["data"]["place_count"]) > 0
    assert body["data"]["licence"].startswith("Data")


def test_health(client):
    assert client.get("/healthz").text == "ok"


def test_reload_requires_a_token(client):
    assert client.post("/admin/reload").status_code == 401


def test_admin_token_unlocks_settings(client):
    from planet_geocoder import runtime

    headers = {"X-Admin-Token": runtime.admin_token()}
    assert client.get("/admin/settings").status_code == 401
    assert client.get("/admin/settings", headers=headers).json()["has_api_key"] is False
    saved = client.put("/admin/settings", headers=headers, json={
        "provider": "openai", "enabled": False, "base_url": "http://127.0.0.1:9/v1", "model": "m",
        "api_key": "secret-value"}).json()
    assert saved["provider"] == "openai" and saved["has_api_key"] and saved["source"] == "console"
    assert "secret-value" not in client.get("/admin/settings", headers=headers).text
    # Nothing listens on port 9: Test reports failure instead of raising.
    assert client.post("/admin/settings/test", headers=headers, json={
        "provider": "openai", "base_url": "http://127.0.0.1:9/v1", "model": "m"}).json()["ok"] is False


def test_console_is_served(client):
    from planet_geocoder import brand

    r = client.get("/")
    assert r.status_code == 200 and brand.load()["name"] in r.text
    assert client.get("/brand/logo.svg").status_code == 200


def test_shards_are_compared_on_importance_not_raw_bm25(monkeypatch):
    # bm25 depends on each shard's own token statistics: "Lima" rare in Oceania scored a farm 26,
    # Lima, Peru (common token in South America) 17, so the capital vanished from planet search.
    from planet_geocoder import index as index_mod

    hits = {
        "oceania": [{"osm_type": "way", "osm_id": 1, "name": "farm", "score": 26.0, "_bm": 25.2}],
        "south-america": [{"osm_type": "node", "osm_id": 2, "name": "Lima, Peru", "score": 16.9, "_bm": 7.7}],
    }
    monkeypatch.setattr(index_mod, "search_one", lambda shard, q, **kw: ([dict(p) for p in hits[shard]], {}))
    ix = object.__new__(index_mod.Index)
    ix.shards, ix.names, ix._pool = list(hits), list(hits), None
    places, _ = ix._search_all("Lima")
    assert [p["name"] for p in places] == ["Lima, Peru", "farm"]
    assert places[0]["score"] == 16.9 and "_bm" not in places[0]


def test_empty_shard_dir_fills_without_restart(database, tmp_path):
    import shutil

    from planet_geocoder.index import Index

    ix = Index(str(tmp_path))
    assert ix.shards == [] and ix.meta["shards"] == "0" and ix.search("cairo")[0] == []
    shutil.copy(database, tmp_path / "africa.sqlite")
    ix._checked = 0.0
    ix.maybe_reload()
    assert ix.names == ["africa"] and ix.search("cairo")[0]


def test_browser_apps_may_read_but_not_administer(client):
    r = client.get("/search", params={"q": "cairo"}, headers={"Origin": "https://app.example.org"})
    assert r.headers.get("access-control-allow-origin") == "*"
    pre = client.options("/admin/settings", headers={"Origin": "https://app.example.org",
                                                      "Access-Control-Request-Method": "PUT"})
    assert pre.status_code == 400 or "PUT" not in pre.headers.get("access-control-allow-methods", "")


def test_exact_name_beats_a_longer_name_that_starts_with_it(client):
    hits = client.get("/search", params={"q": "al azhar park", "limit": 2}).json()
    assert hits[0]["osm_id"] == 209, [h["display_name"] for h in hits]


def test_arabic_correction_survives_http_headers(client):
    from urllib.parse import unquote
    r = client.get("/search", params={"q": "القاهره موول"})
    assert r.status_code == 200
    assert "->" in unquote(r.headers["X-Corrections"])


def test_planet_build_removes_earlier_test_regions(tmp_path):
    from builder.planet import drop_test_regions
    for name in ("europe", "monaco"):
        (tmp_path / f"{name}.sqlite").write_bytes(b"")
        (tmp_path / f"{name}.source-md5").write_text("x")
    drop_test_regions(tmp_path, {"europe", "asia"})
    assert sorted(p.name for p in tmp_path.iterdir()) == ["europe.source-md5", "europe.sqlite"]
