"""HTTP API.

Response shapes follow the Nominatim conventions closely enough that most
existing clients work unchanged, which matters if anything already points at a
hosted geocoder today.
"""

from __future__ import annotations

import logging
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from html import escape

from . import brand, runtime
from . import llm as llm_mod
from .config import settings
from .index import Index

log = logging.getLogger("geocoder")

CONSOLE = Path(__file__).with_name("console.html")

state: dict = {"db": None, "db_path": None, "started": time.time()}


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=settings.server.log_level,
        format="%(asctime)s %(levelname)-5s %(name)s %(message)s",
    )
    db_path = settings.database()
    index = Index(db_path)
    state["db"], state["db_path"] = index, db_path
    meta = index.meta
    log.info(
        "loaded %d shard(s) from %s: %s places, %s boundaries, fuzzy %s (%s tokens)",
        len(index.shards), db_path, meta.get("place_count"),
        meta.get("boundary_count"), meta.get("fuzzy"), meta.get("vocab_count") or 0,
    )
    yield


BRAND = brand.load()

app = FastAPI(
    title=BRAND["name"],
    version="1.0",
    summary="Self-contained forward and reverse geocoding over OpenStreetMap data",
    lifespan=lifespan,
)
if settings.server.cors_origins:
    app.add_middleware(CORSMiddleware, allow_origins=settings.server.cors_origins, allow_methods=["GET"],
                       expose_headers=["X-Corrections", "X-Matched-Query", "X-Cross-Script", "X-Query-Source"])


def get_db() -> Index:
    db = state.get("db")
    if db is None:
        raise HTTPException(503, "index not loaded")
    db.maybe_reload()
    return db


def get_ready_db(db: Index = Depends(get_db)) -> Index:
    if not db.shards:
        raise HTTPException(503, "no map data loaded yet: the build is still running, see /status")
    return db


def require_admin(x_admin_token: str | None = Header(None), x_reload_token: str | None = Header(None)) -> None:
    token = runtime.admin_token()
    if not token:
        raise HTTPException(403, "admin disabled; set GEOCODER_RELOAD_TOKEN")
    given = x_admin_token or x_reload_token or ""
    if not secrets.compare_digest(given.encode(), token.encode()):
        raise HTTPException(401, "invalid admin token")


def parse_viewbox(value: str | None) -> tuple[float, float, float, float] | None:
    if not value:
        return None
    try:
        west, south, east, north = (float(x) for x in value.split(","))
    except ValueError:
        raise HTTPException(400, "viewbox must be 'west,south,east,north'")
    return (min(south, north), min(west, east), max(south, north), max(west, east))


def csv_list(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [item for item in (v.strip() for v in value.split(",")) if item]


def to_geojson(places: list[dict]) -> dict:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [p["lon"], p["lat"]]},
                "properties": {k: v for k, v in p.items() if k not in ("lat", "lon")},
            }
            for p in places
        ],
    }


def envelope(places: list[dict], fmt: str, db: Index, single: bool = False):
    licence = db.meta.get("licence", "")
    if fmt == "geojson":
        payload = to_geojson(places)
        payload["licence"] = licence
        return JSONResponse(payload)
    for place in places:
        place["licence"] = licence
    if single:
        return JSONResponse(places[0] if places else {})
    return JSONResponse(places)


# -- endpoints ----------------------------------------------------------------

@app.get("/search", summary="Forward geocode: text to coordinates")
def http_search(
    q: str | None = Query(None, description="Free-form query, e.g. '12 Corniche Road, Cairo'"),
    street: str | None = None,
    city: str | None = None,
    state_: str | None = Query(None, alias="state"),
    postalcode: str | None = None,
    country: str | None = None,
    limit: int = Query(10, ge=1, le=200),
    countrycodes: str | None = Query(None, description="Comma-separated ISO codes, e.g. 'eg,fr'"),
    viewbox: str | None = Query(None, description="west,south,east,north"),
    bounded: int = Query(0, ge=0, le=1),
    lat: float | None = Query(None, description="Bias results toward this point"),
    lon: float | None = None,
    layer: str | None = Query(None, description="Comma-separated classes, e.g. 'place,highway'"),
    min_rank: int | None = Query(None, ge=0, le=30),
    max_rank: int | None = Query(None, ge=0, le=30),
    fuzzy: int = Query(1, ge=0, le=1, description="Correct misspellings when the exact pass finds little"),
    lang: str | None = Query(None, description="'ar' for Arabic output; defaults to the script of the query"),
    llm: int = Query(0, ge=0, le=1, description="Ask the configured local model to restate a query that found nothing"),
    format: str = Query("json", pattern="^(json|geojson)$"),
    db: Index = Depends(get_ready_db),
):
    near = (lat, lon) if lat is not None and lon is not None else None
    places, info = db.search(
        q,
        use_llm=bool(llm),
        street=street,
        city=city,
        state=state_,
        postalcode=postalcode,
        country=country,
        limit=min(limit, settings.server.max_limit),
        countrycodes=csv_list(countrycodes),
        viewbox=parse_viewbox(viewbox),
        bounded=bool(bounded),
        near=near,
        layer=csv_list(layer),
        min_rank=min_rank,
        max_rank=max_rank,
        fuzzy=bool(fuzzy),
        lang=lang,
    )
    response = envelope(places, format, db)
    if info.get("llm_used"):
        response.headers["X-Query-Source"] = "llm"
    if info.get("cross_script_used"):
        response.headers["X-Cross-Script"] = "1"
    if info.get("fuzzy_used"):
        # Surfaced as a header so the JSON body stays a plain list for
        # Nominatim clients; corrected rows also carry "fuzzy": true.
        # Percent-encoded UTF-8: HTTP header values are latin-1, and Arabic corrections are not.
        response.headers["X-Matched-Query"] = quote(info.get("matched_query", ""), safe=" ")
        response.headers["X-Corrections"] = quote("; ".join(
            f"{k}->{v}" for k, v in info["corrections"].items()
        ), safe=" ;->")
    return response


@app.get("/reverse", summary="Reverse geocode: coordinates to address")
def http_reverse(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    zoom: int = Query(18, ge=0, le=21, description="0=country .. 18=street, 20=building"),
    layer: str | None = None,
    max_distance: float | None = Query(None, gt=0, description="Cap the search radius, metres"),
    lang: str | None = Query(None, description="'ar' for an Arabic address"),
    format: str = Query("json", pattern="^(json|geojson)$"),
    db: Index = Depends(get_ready_db),
):
    place = db.reverse(
        lat, lon, zoom=zoom, layer=csv_list(layer),
        max_distance_m=max_distance, lang=lang,
    )
    if place is None:
        return JSONResponse({"error": "no feature found near this coordinate"}, status_code=404)
    return envelope([place], format, db, single=True)


@app.get("/lookup", summary="Fetch places by OSM id")
def http_lookup(
    osm_ids: str = Query(..., description="Comma-separated, e.g. 'R3000,N100,W2100'"),
    format: str = Query("json", pattern="^(json|geojson)$"),
    db: Index = Depends(get_ready_db),
):
    places = db.lookup(csv_list(osm_ids) or [])
    return envelope(places, format, db)


@app.get("/status", summary="What data is loaded")
def http_status(db: Index = Depends(get_db)):
    return {
        "status": "ok",
        "database": state["db_path"],
        "shards": [str(p) for p in db.paths],
        "uptime_seconds": round(time.time() - state["started"], 1),
        "llm": {"configured": llm_mod.configured(), "model": llm_mod.model()},
        "ready": bool(db.shards),
        "build": db.build_status,
        "data": db.meta,
    }


@app.get("/healthz", response_class=PlainTextResponse)
def http_health(db: Index = Depends(get_db)):
    db.healthcheck()
    return "ok"


@app.post("/admin/reload", summary="Re-open the database files after a data swap",
          dependencies=[Depends(require_admin)])
def http_reload(db: Index = Depends(get_db)):
    meta = db.reload()
    log.info("reloaded database, source %s", meta.get("source_file"))
    return {"status": "reloaded", "data": meta}


@app.get("/admin/settings", summary="Query-rewrite model settings", dependencies=[Depends(require_admin)])
def http_settings_get():
    return runtime.view()


@app.put("/admin/settings", summary="Save query-rewrite model settings (applies at once)",
         dependencies=[Depends(require_admin)])
def http_settings_put(body: dict):
    try:
        runtime.save(body)
    except Exception as exc:  # noqa: BLE001 - a bad profile is the caller's error, reported as such
        raise HTTPException(400, str(exc))
    return runtime.view()


@app.post("/admin/settings/test", summary="Check a model server without saving", dependencies=[Depends(require_admin)])
def http_settings_test(body: dict):
    return runtime.test(body)


@app.get("/brand/{name}", include_in_schema=False)
def brand_asset(name: str):
    path = brand.asset(name)
    if path is None:
        raise HTTPException(404, "not found")
    return FileResponse(path, media_type="image/svg+xml")


def render_console() -> str:
    css = "".join(f"--{k.replace('_', '-')}: {escape(v)}; " for k, v in BRAND["colors"].items())
    return (CONSOLE.read_text(encoding="utf-8")
            .replace("{{name}}", escape(BRAND["name"]))
            .replace("{{tagline}}", escape(BRAND["tagline"]))
            .replace("{{css_vars}}", css))


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def console(request: Request):
    return HTMLResponse(render_console())
