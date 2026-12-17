import logging
import re
from urllib.parse import urlencode

from fastapi import APIRouter, Header, Query, Response

from .. import upstream
from ..config import settings
from ..errors import ApiError
from ..pool import Busy, Pool

router = APIRouter(tags=["search"])
log = logging.getLogger(__name__)

# As long as nginx waited when it proxied to Photon itself
TIMEOUT = 60
# Searches run as people type, so more at once than the other services get
_searches = Pool(8)

MAX_RESULTS = 20
# Language ranges and weights, e.g. "en-AU,en;q=0.9"
LANGUAGES = re.compile(r"[A-Za-z0-9*,;=.\- ]{1,200}")


def _photon(path: str, params: dict, languages: str | None) -> bytes:
    # Photon picks the language of names from it, as it did when nginx passed the header on
    headers = [f"Accept-Language: {languages}"] if languages else None
    return upstream.get(f"{settings.photon_url}{path}?{urlencode(params)}", TIMEOUT, headers)


async def _ask(path: str, params: dict, accept_language: str | None) -> Response:
    languages = (
        accept_language if accept_language and LANGUAGES.fullmatch(accept_language) else None
    )
    try:
        body = await _searches.run(_photon, path, params, languages)
    except Busy:
        raise ApiError(503, "Too many searches are running.", "busy")
    except upstream.Unavailable:
        raise ApiError(503, "Search isn't available right now.", "search_unavailable")
    except upstream.Rejected as err:
        log.warning("%s", err)
        raise ApiError(422, "Search couldn't use that query.", "bad_query") from err
    return Response(body, media_type="application/json")


@router.get("/search")
async def search(
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(6, ge=1, le=MAX_RESULTS),
    lat: float | None = Query(
        None, ge=-90, le=90, description="With lon: rank places near here higher"
    ),
    lon: float | None = Query(None, ge=-180, le=180),
    accept_language: str | None = Header(None, include_in_schema=False),
) -> Response:
    """Places matching the words: Photon's GeoJSON FeatureCollection."""
    if not q.strip():
        raise ApiError(422, "Give something to search for.", "bad_query")
    if (lat is None) != (lon is None):
        raise ApiError(422, "Give both lat and lon, or neither.", "bad_query")
    params: dict = {"q": q, "limit": limit}
    if lat is not None and lon is not None:
        params |= {"lat": lat, "lon": lon}
    return await _ask("/api", params, accept_language)


@router.get("/reverse")
async def reverse(
    lat: float = Query(ge=-90, le=90),
    lon: float = Query(ge=-180, le=180),
    accept_language: str | None = Header(None, include_in_schema=False),
) -> Response:
    """The place at a point: Photon's GeoJSON FeatureCollection, empty if there's nothing."""
    return await _ask("/reverse", {"lat": lat, "lon": lon}, accept_language)
