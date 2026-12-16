"""Public transport journeys, with OpenTripPlanner down (as it is here)."""

FROM_TO = {"from": {"lng": 144.96, "lat": -37.81}, "to": {"lng": 144.97, "lat": -37.8}}


def test_no_journeys_while_transit_is_down(client):
    response = client().post("/api/transit", FROM_TO)
    assert response.status == 503
    assert response.json()["code"] == "transit_unavailable"


def test_only_journeys_can_be_asked_for(client):
    assert client().post("/api/transit", {"query": "{ agencies { name } }"}).status == 422


def test_otps_own_failures_are_explained(otp_failing):
    response = otp_failing.post("/api/transit", FROM_TO)
    assert response.status == 502
    assert response.json()["code"] == "transit_failed"
