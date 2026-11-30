"""Downloads the Copernicus GLO-90 elevation for some areas, for the topo map's terrain.

Usage: elevation.py FOLDER AREA [AREA ...]

Each AREA is an extract's outline as an Osmosis .poly file (Geofabrik publishes one for each), or
a WEST,SOUTH,EAST,NORTH box. Files go in FOLDER named by their 1x1 degree cell (e.g.
N58W128.tif), and the names the areas need in FOLDER/area.txt, so the terrain is built from those
and not whatever else is in the folder. Files already there are kept.

GLO-90 covers the whole world at about 90 m (SRTM stops at 60°N). Its tile list names every file
that exists, so a cell not in it is all sea, and one that won't download is a real failure.
Licensed for reuse with a credit, which the frontend shows with the terrain.
"""

import io
import itertools
import math
import re
import sys
import threading
import time
from multiprocessing.pool import ThreadPool
from pathlib import Path

import pycurl
from tqdm import tqdm

BASE_URL = "https://copernicus-dem-90m.s3.amazonaws.com"
# Set once a file fails every retry: the server is likely down, and retrying each of the
# remaining files would take about an hour for a whole country
gave_up = threading.Event()


def cell_name(lng: int, lat: int) -> str:
    return f"{'S' if lat < 0 else 'N'}{abs(lat):02d}{'W' if lng < 0 else 'E'}{abs(lng):03d}"


def fetch(curl: pycurl.Curl, url: str, out) -> None:
    curl.setopt(pycurl.URL, url)
    curl.setopt(pycurl.WRITEDATA, out)
    curl.setopt(pycurl.FOLLOWLOCATION, True)
    curl.setopt(pycurl.FAILONERROR, True)
    curl.setopt(pycurl.LOW_SPEED_TIME, 60)
    curl.setopt(pycurl.LOW_SPEED_LIMIT, 1000)
    curl.perform()


def available() -> dict[str, str]:
    """The cells (e.g. N58W128) that have a file, and the file's name on the server
    (e.g. Copernicus_DSM_COG_30_N58_00_W128_00_DEM)."""
    listing = io.BytesIO()
    curl = pycurl.Curl()
    try:
        fetch(curl, f"{BASE_URL}/tileList.txt", listing)
    except pycurl.error as error:
        sys.exit(f"Couldn't get the list of elevation files: {error.args[-1]}")
    finally:
        curl.close()
    files = {}
    for line in listing.getvalue().decode().split():
        match = re.search(r"_([NS]\d\d)_00_([EW]\d{3})_00_", line)
        if match:
            files[match[1] + match[2]] = line
    if not files:
        sys.exit("The list of elevation files is empty")
    return files


def box_cells(bbox: str) -> set[tuple[int, int]]:
    """The 1x1 degree cells (west edge, south edge) a WEST,SOUTH,EAST,NORTH box covers."""
    west, south, east, north = (float(n) for n in bbox.split(","))
    if east < west:  # the box crosses the 180th meridian
        east += 360
    return {
        (lng, lat)
        for lat in range(math.floor(south), math.ceil(north))
        for lng in range(math.floor(west), math.ceil(east))
    }


def read_poly(path: Path) -> list[list[tuple[float, float]]]:
    """The rings (outlines and holes) of an Osmosis .poly file, as (lng, lat) points."""
    rings, ring = [], None
    for line in path.read_text().splitlines()[1:]:  # the first line is the polygon's name
        words = line.split()
        if not words:
            continue
        if words[0] == "END":
            if ring is not None:
                rings.append(ring)
            ring = None
        elif ring is None:
            ring = []  # a section's name; one starting with ! is a hole
        else:
            ring.append((float(words[0]), float(words[1])))
    return rings


def edge_cells(a: tuple[float, float], b: tuple[float, float]) -> set[tuple[int, int]]:
    """The 1x1 degree cells a straight edge passes through, even just across a corner."""
    (x1, y1), (x2, y2) = a, b
    # Where the edge crosses a whole degree of either; between two of those it's in one cell
    ts = {0.0, 1.0}
    for p1, p2 in ((x1, x2), (y1, y2)):
        if p1 != p2:
            low, high = sorted((p1, p2))
            ts.update((n - p1) / (p2 - p1) for n in range(math.ceil(low), math.floor(high) + 1))
    ts = sorted(ts)
    return {
        (math.floor(x1 + (x2 - x1) * t), math.floor(y1 + (y2 - y1) * t))
        for t in ((start + end) / 2 for start, end in itertools.pairwise(ts))
    }


def poly_cells(rings: list[list[tuple[float, float]]]) -> set[tuple[int, int]]:
    """The 1x1 degree cells that overlap a polygon: those along its edges, and those inside it.

    Longitudes aren't wrapped, as an outline that crosses the 180th meridian (e.g. Alaska's
    Aleutians) may carry on past it; cell_name wraps them.
    """
    edges = [(a, b) for ring in rings for a, b in zip(ring, ring[1:] + ring[:1])]
    cells = set()
    for a, b in edges:
        cells |= edge_cells(a, b)
    # Inside: a cell whose centre is inside, found a row at a time (even-odd, so holes count)
    lats = [y for ring in rings for _, y in ring]
    for lat in range(math.floor(min(lats)), math.ceil(max(lats))):
        y = lat + 0.5
        crossings = sorted(
            x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            for (x1, y1), (x2, y2) in edges
            if (y1 <= y < y2) or (y2 <= y < y1)
        )
        for start, end in zip(crossings[::2], crossings[1::2]):
            for lng in range(math.ceil(start - 0.5), math.floor(end - 0.5) + 1):
                cells.add((lng, lat))
    return cells


def area_cells(area: str) -> set[tuple[int, int]]:
    return poly_cells(read_poly(Path(area))) if area.endswith(".poly") else box_cells(area)


def is_valid(path: Path) -> bool:
    """Catches an error page saved in place of the file. Downloads are only moved into place once
    complete, so a file cut short never is."""
    try:
        with open(path, "rb") as f:
            return f.read(4) in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")  # TIFF, BigTIFF
    except OSError:
        return False


def download(job: tuple[str, Path]) -> str | None:
    url, path = job
    if gave_up.is_set():
        return None
    partial = path.with_suffix(".tmp")
    curl = pycurl.Curl()
    try:
        for attempt in range(5):
            time.sleep(2**attempt - 1)
            with open(partial, "wb") as f:
                try:
                    fetch(curl, url, f)
                except pycurl.error as error:
                    problem = f"{url}: {error.args[-1]}"
                    continue
            if not is_valid(partial):
                problem = f"{url}: not a GeoTIFF"
                continue
            partial.rename(path)
            return None
    finally:
        curl.close()
    partial.unlink(missing_ok=True)
    gave_up.set()
    return problem


def main() -> None:
    folder, *areas_wanted = sys.argv[1:]
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    areas = available()

    names = {
        cell_name((lng + 180) % 360 - 180, lat)
        for area in areas_wanted
        for lng, lat in area_cells(area)
    } & areas.keys()
    listing = folder / "area.txt"
    listing.with_suffix(".tmp").write_text("".join(f"{name}\n" for name in sorted(names)))
    listing.with_suffix(".tmp").rename(listing)

    jobs = []
    for name in sorted(names):
        path = folder / f"{name}.tif"
        if not is_valid(path):
            jobs.append((f"{BASE_URL}/{areas[name]}/{areas[name]}.tif", path))

    if not jobs:
        print(f"All {len(names)} elevation files for the area are here")
        return
    with ThreadPool(8) as pool:
        results = pool.imap_unordered(download, jobs)
        bar = tqdm(results, total=len(jobs), desc="Elevation files", unit="file")
        problems = [p for p in bar if p]
    if problems:
        missing = sum(not is_valid(path) for _, path in jobs)
        sys.exit("\n".join(["Couldn't download:", *problems, f"Gave up with {missing} missing"]))
    print("Done")


if __name__ == "__main__":
    main()
