"""The real app, run with uvicorn against a fresh database, and pycurl clients to call it.

Needs TEST_DATABASE_URL: a Postgres server with PostGIS where these tests may create and drop
a database (`maps_api_test`). tests/api/run.sh starts one in Docker and sets it.
"""

import contextlib
import itertools
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
import pycurl
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from tests.client import Client

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", "")
TEST_DB = "maps_api_test"
BACKEND_DIR = Path(__file__).resolve().parents[2]

if not ADMIN_URL:
    pytest.skip(
        "API tests need TEST_DATABASE_URL (run `sh tests/api/run.sh` to use a Docker database)",
        allow_module_level=True,
    )


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def database_url() -> str:
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(TEST_DB))
        )
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEST_DB)))
    return make_conninfo(ADMIN_URL, dbname=TEST_DB)


@pytest.fixture(scope="session")
def photos_dir(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("photos")


@pytest.fixture(scope="session")
def base_url(database_url, photos_dir, safety_model):
    """Starts the backend. Migrations run on startup, so this also checks they apply to an
    empty database. Uploads go through the real photo safety check."""
    with _serve(
        database_url, photos_dir, SAFETY_CHECK_PHOTOS="true", PHOTO_SAFETY_MODEL=str(safety_model)
    ) as url:
        yield url


@pytest.fixture(scope="session")
def reviews_off_url(base_url, database_url, photos_dir):
    """Another backend on the same database, with reviews turned off."""
    with _serve(database_url, photos_dir, ALLOW_REVIEWS="false") as url:
        yield url


@pytest.fixture(scope="session")
def photos_and_place_edits_off_url(base_url, database_url, photos_dir):
    """Another backend on the same database, with photos and place edits turned off."""
    with _serve(database_url, photos_dir, ALLOW_PHOTOS="false", ALLOW_PLACE_EDITS="false") as url:
        yield url


@contextlib.contextmanager
def _fake_service(handler: type[BaseHTTPRequestHandler]):
    """A stand-in for one of the stack's services, answered by `handler`; yields its URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()


class _TurnsEverythingDown(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        self.send_response(400)
        self.end_headers()
        self.wfile.write(b'{"message": "A request only a bug here could make"}')


@pytest.fixture(scope="session")
def rejecting(base_url, database_url, photos_dir):
    """Another backend whose Photon, TileServer and GraphHopper answer everything with a 400."""
    with _fake_service(_TurnsEverythingDown) as url:
        services = {"PHOTON_URL": url, "TILESERVER_URL": url, "GRAPHHOPPER_URL": url}
        with _serve(database_url, photos_dir, **services) as backend:
            yield Client(backend)


class _OtpFails(BaseHTTPRequestHandler):
    """OTP's answer when planning throws, e.g. for a few metres' walk in OTP 2.10."""

    def log_message(self, format, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        body = {
            "errors": [{"message": "Exception while fetching data (/planConnection)"}],
            "data": {"planConnection": None},
        }
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())


@pytest.fixture(scope="session")
def otp_failing(base_url, database_url, photos_dir):
    """Another backend whose OTP fails every plan."""
    with (
        _fake_service(_OtpFails) as url,
        _serve(database_url, photos_dir, OTP_URL=url) as backend,
    ):
        yield Client(backend)


class _Echoes(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        body = json.dumps({"path": self.path, "language": self.headers["Accept-Language"]})
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())


@pytest.fixture(scope="session")
def echoing(base_url, database_url, photos_dir):
    """Another backend whose Photon answers with what it was asked: the path with its query,
    and the Accept-Language header."""
    with (
        _fake_service(_Echoes) as url,
        _serve(database_url, photos_dir, PHOTON_URL=url) as backend,
    ):
        yield Client(backend)


@contextlib.contextmanager
def _serve(database_url: str, photos_dir: Path, **settings: str):
    port = _free_port()
    env = {
        **os.environ,
        "DATABASE_URL": database_url,
        "PHOTOS_DIR": str(photos_dir),
        # Nothing listens here, so road data finds GraphHopper down
        "GRAPHHOPPER_URL": f"http://127.0.0.1:{_free_port()}",
        "OTP_URL": f"http://127.0.0.1:{_free_port()}",
        # and link previews find Photon and TileServer down
        "PHOTON_URL": f"http://127.0.0.1:{_free_port()}",
        "TILESERVER_URL": f"http://127.0.0.1:{_free_port()}",
        "ALLOW_SIGNUP": "true",
        "ALLOW_PLACE_EDITS": "true",
        "ALLOW_REVIEWS": "true",
        "ALLOW_PHOTOS": "true",
        "SAFETY_CHECK_PHOTOS": "false",
        **settings,
    }
    log_path = photos_dir.parent / f"uvicorn-{port}.log"
    with open(log_path, "w") as log:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
            cwd=BACKEND_DIR,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    url = f"http://127.0.0.1:{port}"
    try:
        _wait_until_up(server, url, log_path)
        yield url
    finally:
        server.terminate()
        server.wait(10)


def logged(backend: Client, photos_dir: Path, text: str) -> bool:
    """Whether the backend's log has `text` within a few seconds (it can log after answering)."""
    log = photos_dir.parent / f"uvicorn-{backend.base_url.rsplit(':', 1)[1]}.log"
    deadline = time.monotonic() + 5
    while text not in log.read_text() and time.monotonic() < deadline:
        time.sleep(0.1)
    return text in log.read_text()


def _wait_until_up(server: subprocess.Popen, url: str, log_path: Path) -> None:
    deadline = time.monotonic() + 30
    while server.poll() is None and time.monotonic() < deadline:
        with contextlib.suppress(pycurl.error):
            if Client(url).get("/api/health").status == 200:
                return
        time.sleep(0.2)
    pytest.fail(f"The backend didn't start:\n{log_path.read_text()}")


@pytest.fixture(scope="session")
def db(base_url, database_url):
    """A direct connection, for setting up data and checking what the API stored."""
    with psycopg.Connection[DictRow].connect(
        database_url, autocommit=True, row_factory=dict_row
    ) as conn:
        yield conn


# Places around a spot in Melbourne. pois and turn_lanes are made by the POI import, not by
# migrations, so they're created here in the same shape (see docker_maps/db/pois.lua).
CENTRE = (145.0, -37.8)

POIS = [
    # osm_type, osm_id, name, category, extra tags, lng, lat
    ("N", 1, "Cafe One", "cafe", {"amenity": "cafe", "phone": "+61 3 0000 0001"}, 145.000, -37.800),
    ("N", 2, "Cafe Two", "cafe", {"amenity": "cafe"}, 145.002, -37.800),
    ("N", 3, "Cafe Far", "cafe", {"amenity": "cafe"}, 145.010, -37.800),
    ("W", 4, "The Pub", "pub", {"amenity": "pub"}, 145.001, -37.801),
    ("N", 5, "Bread Shop", "bakery", {"shop": "bakery"}, 145.001, -37.799),
    ("N", 6, "Outside Cafe", "cafe", {"amenity": "cafe"}, 146.0, -38.0),
    ("O", 1, "Overture Coffee", "cafe", {"phone": "+61 3 0000 0009"}, 145.003, -37.800),
    ("O", 2, "Juice 100% Bar", "cafe", {}, 145.004, -37.800),
    ("O", 3, "Juice 1000 Bar", "cafe", {}, 145.004, -37.801),
    ("O", 4, "Snack_Shack", "fast_food", {}, 145.005, -37.800),
    ("O", 5, "SnackXShack", "fast_food", {}, 145.005, -37.801),
]

# way_id, lanes, forward, backward, oneway, line drawn west to east
TURN_LANES = [
    (10, None, "left|through", "through|right", None),
    (11, "left|left;through", None, None, "yes"),
    (12, "through|right", None, None, "-1"),
    (13, "left|through", None, None, None),  # says nothing about direction
]
WAY_WEST = (145.0, -37.8)
WAY_EAST = (145.01, -37.8)


@pytest.fixture(scope="session")
def places(db):
    db.execute(
        "CREATE TABLE pois (osm_type char(1) NOT NULL, osm_id bigint NOT NULL, name text,"
        " category text NOT NULL, tags jsonb NOT NULL, geom geometry(Point, 4326) NOT NULL)"
    )
    for osm_type, osm_id, name, category, tags, lng, lat in POIS:
        db.execute(
            "INSERT INTO pois VALUES (%s, %s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326))",
            (
                osm_type,
                osm_id,
                name,
                category,
                Jsonb({"name": name, **tags}),
                lng,
                lat,
            ),
        )
    db.execute(
        "CREATE TABLE turn_lanes (way_id bigint NOT NULL, lanes text, forward text, backward text,"
        " oneway text, geom geometry(LineString, 4326) NOT NULL)"
    )
    for way_id, lanes, forward, backward, oneway in TURN_LANES:
        db.execute(
            "INSERT INTO turn_lanes VALUES (%s, %s, %s, %s, %s,"
            " ST_SetSRID(ST_MakeLine(ST_MakePoint(%s, %s), ST_MakePoint(%s, %s)), 4326))",
            (way_id, lanes, forward, backward, oneway, *WAY_WEST, *WAY_EAST),
        )
    return POIS


@pytest.fixture
def no_places(db, places):
    """As before the POI import has run."""
    db.execute("ALTER TABLE pois RENAME TO pois_hidden")
    db.execute("ALTER TABLE turn_lanes RENAME TO turn_lanes_hidden")
    yield
    db.execute("ALTER TABLE pois_hidden RENAME TO pois")
    db.execute("ALTER TABLE turn_lanes_hidden RENAME TO turn_lanes")


_ids = itertools.count(1)


@pytest.fixture
def client(base_url):
    """Someone with no account yet. Each gets its own address, so login throttling for one
    test doesn't block another."""

    def make() -> Client:
        n = next(_ids)
        return Client(base_url, headers={"x-real-ip": f"10.0.{n // 250}.{n % 250}"})

    return make


@pytest.fixture
def user(client):
    """Signs up someone new and returns their client (with the session cookie)."""

    def make(password: str = "correct horse") -> Client:
        c = client()
        c.username = f"user{next(_ids)}"
        response = c.post("/api/auth/signup", {"username": c.username, "password": password})
        assert response.status == 201, response.body
        return c

    return make
