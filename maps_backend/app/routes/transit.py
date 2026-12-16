import json
import logging
from typing import Literal, Self

from fastapi import APIRouter
from pydantic import AwareDatetime, Field, model_validator

from .. import upstream
from ..config import settings
from ..errors import ApiError
from ..models import ApiModel
from ..pool import Busy, Pool

router = APIRouter(tags=["transit"])
log = logging.getLogger(__name__)

# As long as nginx waited when it proxied to OTP itself
TIMEOUT = 60
# Journey planning is slow and the API is public, so only a few run at once
_plans = Pool(4)

PLAN_QUERY = """
  query Plan(
    $from: PlanCoordinateInput!
    $to: PlanCoordinateInput!
    $dateTime: PlanDateTimeInput
    $modes: PlanModesInput
  ) {
    planConnection(
      origin: { location: { coordinate: $from } }
      destination: { location: { coordinate: $to } }
      dateTime: $dateTime
      modes: $modes
      first: 5
    ) {
      routingErrors { code }
      edges {
        node {
          start
          end
          duration
          legs {
            mode
            transitLeg
            headsign
            distance
            duration
            start { scheduledTime estimated { time } }
            end { scheduledTime estimated { time } }
            from { name }
            to { name }
            route { shortName longName color textColor }
            legGeometry { points }
            steps { distance relativeDirection absoluteDirection streetName bogusName lat lon exit }
          }
        }
      }
    }
  }
"""

# OpenTripPlanner's TransitMode
TransitMode = Literal[
    "AIRPLANE",
    "BUS",
    "CABLE_CAR",
    "CARPOOL",
    "COACH",
    "FERRY",
    "FUNICULAR",
    "GONDOLA",
    "MONORAIL",
    "RAIL",
    "SUBWAY",
    "TAXI",
    "TRAM",
    "TROLLEYBUS",
]


class Point(ApiModel):
    lng: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)


class PlanRequest(ApiModel):
    from_: Point = Field(alias="from")
    to: Point
    depart_at: AwareDatetime | None = None
    arrive_by: AwareDatetime | None = None
    modes: list[TransitMode] | None = Field(None, min_length=1, max_length=14)
    """The kinds of public transport it may use; any if left out."""

    @model_validator(mode="after")
    def one_time(self) -> Self:
        if self.depart_at and self.arrive_by:
            raise ValueError("Give departAt or arriveBy, not both.")
        return self


def plan_variables(request: PlanRequest) -> dict:
    variables: dict = {
        "from": {"latitude": request.from_.lat, "longitude": request.from_.lng},
        "to": {"latitude": request.to.lat, "longitude": request.to.lng},
    }
    if request.depart_at:
        variables["dateTime"] = {"earliestDeparture": request.depart_at.isoformat()}
    elif request.arrive_by:
        variables["dateTime"] = {"latestArrival": request.arrive_by.isoformat()}
    if request.modes:
        variables["modes"] = {
            "transit": {"transit": [{"mode": m} for m in dict.fromkeys(request.modes)]}
        }
    return variables


def _plan(variables: dict) -> bytes:
    url = f"{settings.otp_url}/otp/gtfs/v1"
    return upstream.post_json(url, {"query": PLAN_QUERY, "variables": variables}, timeout=TIMEOUT)


@router.post("/transit")
async def plan(request: PlanRequest) -> dict:
    """Public transport journeys (OpenTripPlanner's planConnection): `edges` holds up to five,
    and `routingErrors` says why when there are none."""
    try:
        body = await _plans.run(_plan, plan_variables(request))
    except Busy:
        raise ApiError(503, "Too many journeys are being planned.", "busy")
    except upstream.Unavailable:
        raise ApiError(503, "Public transport isn't available right now.", "transit_unavailable")
    answer = json.loads(body)
    # OTP's own failures come back as errors, with planConnection null
    connection = (answer.get("data") or {}).get("planConnection")
    if connection is None:
        log.error("OpenTripPlanner couldn't plan: %s", answer.get("errors"))
        raise ApiError(502, "Public transport planning failed.", "transit_failed")
    return connection
