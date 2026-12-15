"""What the stack can plan, routes and searches, with GraphHopper, OpenTripPlanner and Photon down
(as they are here)."""


def test_each_part_is_null_while_its_service_is_down(client):
    response = client().get("/api/capabilities")
    assert response.status == 200
    assert response.json() == {"routing": None, "transit": None}


def test_no_routes_while_routing_is_down(client):
    request = {"profile": "car", "from": {"lng": 1, "lat": 2}, "to": {"lng": 3, "lat": 4}}
    response = client().post("/api/route", request)
    assert response.status == 503
    assert response.json()["code"] == "routing_unavailable"


def test_graphhopper_only_answers_through_the_backend(client):
    assert client().post("/api/route", {"profile": "car", "points": [[1, 2], [3, 4]]}).status == 422
    assert client().get("/api/info").status == 404


def test_no_search_while_photon_is_down(client):
    response = client().get("/api/search?q=cafe&lat=-37.8&lon=144.9")
    assert response.status == 503
    assert response.json()["code"] == "search_unavailable"
    assert client().get("/api/reverse?lat=-37.8&lon=144.9").status == 503


def test_searches_are_checked(client):
    for query in ["q=cafe&limit=1000", "q=%20", "q=cafe&lat=1", "q=" + "x" * 201]:
        assert client().get(f"/api/search?{query}").status == 422, query
    assert client().get("/api/reverse?lat=91&lon=0").status == 422
