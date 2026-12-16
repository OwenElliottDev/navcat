"""Reading what GraphHopper and OpenTripPlanner can do into /api/capabilities."""

from unittest.mock import Mock

import anyio
import pytest

from app import capabilities, upstream
from app.capabilities import AVOIDS, routing_from_info, transit_from_data
from app.errors import ApiError
from app.routes import routing as routes_routing
from app.routes.routing import REJECTIONS, RouteRequest, route_body

INFO = {
    "bbox": [112, -44, 154, -10],
    "profiles": [{"name": "foot"}, {"name": "bike"}, {"name": "car"}],
    "encoded_values": {
        "road_class": ["MOTORWAY", "RESIDENTIAL"],
        "road_environment": ["ROAD", "FERRY"],
        "toll": ["NO", "ALL"],
        "crossing": ["MISSING", "TRAFFIC_SIGNALS"],
        "max_slope": [],
    },
}


def test_offers_what_the_routing_graph_supports():
    routing = routing_from_info(INFO)
    assert routing.area == [112, -44, 154, -10]
    assert routing.profiles == ["foot", "bike", "car"]
    assert [option.id for option in routing.avoid] == list(AVOIDS)
    tolls = next(option for option in routing.avoid if option.id == "tolls")
    assert tolls.priority == [{"if": "toll == ALL", "multiply_by": "0.1"}]
    assert tolls.profiles == ["car"]
    assert routing.steep_hills is not None
    assert len(routing.steep_hills.priority) == 3
    assert routing.steep_hills.profiles == ["foot", "bike"]


def test_hides_options_the_routing_graph_cant_use():
    routing = routing_from_info({"profiles": [{"name": "car"}], "encoded_values": {"toll": []}})
    assert [option.id for option in routing.avoid] == ["tolls"]
    assert routing.steep_hills is None
    assert routing.area is None


def test_options_need_a_mode_theyre_for():
    walking_only = routing_from_info({**INFO, "profiles": [{"name": "foot"}]})
    assert walking_only.avoid == []
    assert walking_only.steep_hills is not None
    driving_only = routing_from_info({**INFO, "profiles": [{"name": "car"}]})
    assert driving_only.steep_hills is None


def test_rules_are_sent_as_graphhopper_spells_them():
    body = routing_from_info(INFO).model_dump(by_alias=True)
    assert body["steepHills"]["priority"][1] == {
        "else_if": "max_slope >= 8 || max_slope <= -8",
        "multiply_by": "0.2",
    }


def test_reads_timetables():
    transit = transit_from_data(
        {
            "routes": [{"mode": "TRAM"}, {"mode": "BUS"}, {"mode": "TRAM"}],
            "agencies": [{"timezone": "Pacific/Auckland"}],
            "serviceTimeRange": {"start": 1777032000, "end": 1832583600},
        }
    )
    assert transit.modes == ["BUS", "TRAM"]
    assert transit.timetables_from == "2026-04-25"
    assert transit.timetables_until == "2028-01-27"


def test_timetables_without_dates():
    transit = transit_from_data({"routes": [], "agencies": [], "serviceTimeRange": None})
    assert transit.modes == []
    assert transit.timetables_from is None


def test_answers_are_kept_for_a_minute_but_failures_are_not(monkeypatch):
    now = 1000.0
    asked = 0

    def fetch() -> int:
        nonlocal asked
        asked += 1
        if asked == 1:
            raise upstream.Unavailable("still starting")
        return asked

    monkeypatch.setattr(capabilities.time, "monotonic", lambda: now)
    cached = capabilities._cached(fetch)
    with pytest.raises(upstream.Unavailable):
        cached()
    assert cached() == 2
    now += capabilities.CACHE_SECONDS
    assert cached() == 2
    now += 1
    assert cached() == 3


def _rules(monkeypatch, **request):
    """The custom model rules /api/route sends for a request, with GraphHopper offering INFO."""
    monkeypatch.setattr(routes_routing, "fetch_routing", lambda: routing_from_info(INFO))
    points = {"from": {"lng": 144.96, "lat": -37.81}, "to": {"lng": 144.97, "lat": -37.8}}
    parsed = RouteRequest.model_validate({**points, **request})
    return anyio.run(routes_routing.route_rules, parsed)


def test_routes_are_steered_only_by_the_options_offered(monkeypatch):
    assert _rules(monkeypatch, profile="car") == []
    # Without options, GraphHopper's /info isn't needed
    monkeypatch.setattr(routes_routing, "fetch_routing", Mock(side_effect=AssertionError))
    assert (
        anyio.run(
            routes_routing.route_rules,
            RouteRequest.model_validate(
                {"profile": "car", "from": {"lng": 1, "lat": 2}, "to": {"lng": 3, "lat": 4}}
            ),
        )
        == []
    )
    assert _rules(monkeypatch, profile="car", avoid=["tolls", "tolls"]) == [
        {"if": "toll == ALL", "multiply_by": "0.1"}
    ]
    assert len(_rules(monkeypatch, profile="foot", steepHills=True)) == 3


@pytest.mark.parametrize(
    ("request_", "code"),
    [
        ({"profile": "plane", "avoid": ["tolls"]}, "unknown_mode"),
        ({"profile": "foot", "avoid": ["tolls"]}, "unknown_avoid"),
        ({"profile": "car", "avoid": ["potholes"]}, "unknown_avoid"),
        ({"profile": "car", "steepHills": True}, "unknown_avoid"),
    ],
)
def test_routes_cant_ask_for_options_not_offered(monkeypatch, request_, code):
    with pytest.raises(ApiError) as err:
        _rules(monkeypatch, **request_)
    assert err.value.code == code


def test_route_options_turn_off_ch():
    request = RouteRequest.model_validate(
        {"profile": "car", "from": {"lng": 1, "lat": 2}, "to": {"lng": 3, "lat": 4}}
    )
    assert route_body(request, [])["points"] == [[1, 2], [3, 4]]
    assert "ch.disable" not in route_body(request, [])
    rules = [{"if": "toll == ALL", "multiply_by": "0.1"}]
    assert route_body(request, rules)["custom_model"] == {"priority": rules}
    assert route_body(request, rules)["ch.disable"] is True


@pytest.mark.parametrize(
    ("reason", "code"),
    [
        # As GraphHopper 12 words them
        ("The requested profile 'plane' does not exist.", "unknown_mode"),
        ("Cannot find point 0: -35.0,150.5", "point_not_found"),
        ("Point 0 is out of bounds: 0.0,0.0", "outside_area"),
        ("Point 1 is too far from Point 0: -33.87,151.21", "too_far"),
        ("Connection between locations not found", "no_route"),
    ],
)
def test_graphhoppers_rejections_are_explained(reason, code):
    assert next(c for start, (_, c) in REJECTIONS.items() if reason.startswith(start)) == code
