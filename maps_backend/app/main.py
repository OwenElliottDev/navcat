from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse

from . import photo_safety
from .config import settings
from .db import Db, pool
from .errors import ApiError
from .migrations import migrate
from .models import Features
from .photos import UnsafePhoto
from .routes import (
    auth,
    browse,
    capabilities,
    lanes,
    links,
    me,
    places,
    road_data,
    routing,
    search,
    transit,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await pool.open(wait=True)
    await migrate(pool)
    if settings.features.allow_photos and settings.check_photos:
        photo_safety.load()
    yield
    await pool.close()


# No redirects for a trailing slash: behind nginx they'd point at the backend's internal address
app = FastAPI(title="Nav Cat backend", lifespan=lifespan, redirect_slashes=False)


# Cross-site HTML forms can only send form or plain-text bodies, so accepting nothing but
# JSON and raw images for writes blocks CSRF (alongside SameSite cookies)
WRITE_CONTENT_TYPES = ("application/json", "image/jpeg", "image/png", "image/webp")


@app.middleware("http")
async def require_safe_writes(request: Request, call_next):
    is_write = request.method in {"POST", "PUT", "PATCH"}
    content_type = request.headers.get("content-type", "")
    if is_write and not content_type.startswith(WRITE_CONTENT_TYPES):
        return JSONResponse({"detail": "Send JSON (or an image)."}, status_code=415)
    return await call_next(request)


@app.exception_handler(Exception)
async def unhandled(_request: Request, _err: Exception) -> JSONResponse:
    """Anything the routes didn't expect, answered in the usual shape (the server still logs it
    in full, as Starlette raises it again after this)."""
    return JSONResponse(
        {"detail": "Something went wrong on the server.", "code": "internal_error"},
        status_code=500,
    )


@app.exception_handler(ApiError)
async def api_error(_request: Request, err: ApiError) -> JSONResponse:
    return JSONResponse({"detail": err.detail, "code": err.code}, status_code=err.status)


@app.exception_handler(UnsafePhoto)
async def unsafe_photo(_request: Request, _err: UnsafePhoto) -> JSONResponse:
    return JSONResponse(
        {"detail": "The photo was rejected by the safety check.", "code": "unsafe_photo"},
        status_code=422,
    )


api = APIRouter(prefix="/api")


@api.get("/health")
async def health(db: Db) -> dict:
    # Fails without PostGIS; versions aren't returned, as they'd only help an attacker
    cursor = await db.execute(
        "SELECT postgis_lib_version(), to_regclass('poi_import') IS NOT NULL AS has_pois"
    )
    row = await cursor.fetchone()
    assert row is not None
    pois = None
    if row["has_pois"]:
        cursor = await db.execute("SELECT poi_count, imported_at FROM poi_import")
        pois = await cursor.fetchone()
    return {"ok": True, "pois": pois}


@api.get("/features")
async def features() -> Features:
    return settings.features


api.include_router(auth.router)
api.include_router(me.router)
api.include_router(browse.router)
api.include_router(capabilities.router)
api.include_router(places.router)
api.include_router(road_data.router)
api.include_router(lanes.router)
api.include_router(links.router)
api.include_router(routing.router)
api.include_router(search.router)
api.include_router(transit.router)
app.include_router(api)
