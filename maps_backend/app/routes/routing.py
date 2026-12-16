import json

from fastapi import APIRouter
from fastapi.concurrency import run_in_threadpool
from pydantic import Field

from .. import upstream
from ..capabilities import AVOIDS, Rule, fetch_routing
from ..config import settings
from ..errors import ApiError
from ..models import ApiModel, Point
from ..pool import Busy, Pool

router = APIRouter(tags=["routing"])

# As long as nginx waited when it proxied to GraphHopper itself
TIMEOUT = 60
# Routes with options can't use CH and are slower, and the API is public
_routes = Pool(8)

# GraphHopper's reasons for a 400 that the request can cause
REJECTIONS = {
    "The requested profile '": (
        "There's no such travel mode; /api/capabilities lists them.",
        "unknown_mode",
    ),
    "Cannot find point": ("There's no road for that travel mode near a point.", "point_not_found"),
    "Point 0 is out of bounds": ("A point is outside the area routing covers.", "outside_area"),
    "Point 1 is out of bounds": ("A point is outside the area routing covers.", "outside_area"),
    "Point 1 is too far from Point 0": ("The points are too far apart.", "too_far"),
    "Connection between locations not found": ("No route connects the points.", "no_route"),
    "No path found due to maximum nodes exceeded": ("No route connects the points.", "no_route"),
}


class RouteRequest(ApiModel):
    profile: str = Field(max_length=40)
    """A travel mode from /api/capabilities"""
    from_: Point = Field(alias="from")
    to: Point
    avoid: list[str] = Field([], max_length=len(AVOIDS))
    """Ids of /api/capabilities' avoid options for the travel mode"""
    steep_hills: bool = False
    """Steer away from steep hills, when /api/capabilities offers it for the travel mode"""


async def route_rules(request: RouteRequest) -> list[Rule]:
    """The custom model rules for the request's options, once they're known to apply."""
    if not request.avoid and not request.steep_hills:
        return []
    try:
        routing = await run_in_threadpool(fetch_routing)
    except upstream.Unavailable:
        raise ApiError(503, "Routing isn't available right now.", "routing_unavailable")
    if request.profile not in routing.profiles:
        raise ApiError(
            422,
            f"There's no travel mode {request.profile!r}; /api/capabilities lists them.",
            "unknown_mode",
        )
    options = {o.id: o.priority for o in routing.avoid if request.profile in o.profiles}
    unknown = set(request.avoid) - set(options)
    if unknown:
        raise ApiError(
            422, f"The travel mode can't avoid {', '.join(sorted(unknown))}.", "unknown_avoid"
        )
    rules = [rule for option in dict.fromkeys(request.avoid) for rule in options[option]]
    if request.steep_hills:
        steep_hills = routing.steep_hills
        if not steep_hills or request.profile not in steep_hills.profiles:
            raise ApiError(422, "The travel mode can't avoid steep hills.", "unknown_avoid")
        rules += steep_hills.priority
    return rules


def route_body(request: RouteRequest, rules: list[Rule]) -> dict:
    body = {
        "profile": request.profile,
        "points": [[request.from_.lng, request.from_.lat], [request.to.lng, request.to.lat]],
        "points_encoded": False,
        "instructions": True,
        "elevation": True,
        "locale": "en",
        # Which OSM road each stretch is on, to look up turn lanes
        "details": ["osm_way_id"],
    }
    if rules:
        # A custom model can't use the fast (CH) car routing; GraphHopper falls back to LM
        body |= {"custom_model": {"priority": rules}, "ch.disable": True}
    return body


def _route(body: dict) -> bytes:
    return upstream.post_json(f"{settings.graphhopper_url}/route", body, timeout=TIMEOUT)


@router.post("/route")
async def route(request: RouteRequest) -> dict:
    """A walking, cycling or driving route between two points: GraphHopper's path, with
    instructions, elevation and the OSM way of each stretch."""
    body = route_body(request, await route_rules(request))
    try:
        answer = await _routes.run(_route, body)
    except Busy:
        raise ApiError(503, "Too many routes are being planned.", "busy")
    except upstream.Unavailable:
        raise ApiError(503, "Routing isn't available right now.", "routing_unavailable")
    except upstream.Rejected as err:
        for start, (detail, code) in REJECTIONS.items():
            if err.reason.startswith(start):
                raise ApiError(422, detail, code) from err
        raise
    return json.loads(answer)["paths"][0]
