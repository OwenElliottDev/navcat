"""Downloads every SRTM elevation file in some areas that's missing or damaged.

Usage: elevation.py FOLDER AREA [AREA ...]

Each AREA is an extract's outline as an Osmosis .poly file (Geofabrik publishes one for each), or
a WEST,SOUTH,EAST,NORTH box. The names of the files the areas need go in FOLDER/area.txt, so the
terrain is built from those and not whatever else is in the folder.

GraphHopper only downloads the files its roads pass through, and the terrain is built from the
same folder, so an area without roads (e.g. the outback) would be a square pit at sea level. Files get
GraphHopper's names and source, so it uses them too. srtm-names/ is GraphHopper's list of the
files that exist: cells not in it are all sea.
"""

import math
import sys
import threading
import time
import zipfile
from multiprocessing.pool import ThreadPool
from pathlib import Path

import pycurl
from tqdm import tqdm

BASE_URL = "https://srtm.kurviger.de/SRTM3"  # refuses requests without a user agent it knows
NAMES = Path("/srtm-names")
HGT_SIZE = 1201 * 1201 * 2
# Set once a file fails every retry: the server is likely down, and retrying each of the
# remaining files would take about an hour for a whole country
gave_up = threading.Event()


def cell_name(lng: int, lat: int) -> str:
    return f"{'S' if lat < 0 else 'N'}{abs(lat):02d}{'W' if lng < 0 else 'E'}{abs(lng):03d}"


def available() -> dict[str, str]:
    """The cells (e.g. S38E145) that have a file, and its path on the server.

    Some North American files are named without the dot, e.g. North_America/N58W128hgt.zip.
    """
    files = {}
    for listing in NAMES.glob("*.txt"):
        for line in listing.read_text().split():
            files[line[:7]] = f"{listing.stem}/{line}"
    if not files:
        sys.exit(f"No SRTM file lists in {NAMES}")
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


def poly_cells(rings: list[list[tuple[float, float]]]) -> set[tuple[int, int]]:
    """The 1x1 degree cells that overlap a polygon: those along its edges, and those inside it.

    Longitudes aren't wrapped, as an outline that crosses the 180th meridian (e.g. Alaska's
    Aleutians) may carry on past it; cell_name wraps them.
    """
    edges = [(a, b) for ring in rings for a, b in zip(ring, ring[1:] + ring[:1])]
    cells = set()
    # Along the edges, in steps shorter than a cell
    for (x1, y1), (x2, y2) in edges:
        steps = math.ceil(max(abs(x2 - x1), abs(y2 - y1)) / 0.25) + 1
        for i in range(steps + 1):
            t = i / steps
            cells.add((math.floor(x1 + (x2 - x1) * t), math.floor(y1 + (y2 - y1) * t)))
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
    """Catches a download that was cut short, or an error page saved in place of the file."""
    try:
        with zipfile.ZipFile(path) as z:
            return [entry.file_size for entry in z.infolist()] == [HGT_SIZE]
    except (OSError, zipfile.BadZipFile):
        return False


def download(job: tuple[str, Path]) -> str | None:
    url, path = job
    if gave_up.is_set():
        return None
    partial = path.with_suffix(".tmp")
    curl = pycurl.Curl()
    curl.setopt(pycurl.URL, url)
    curl.setopt(pycurl.USERAGENT, "GraphHopper SRTMReader")
    curl.setopt(pycurl.FOLLOWLOCATION, True)
    curl.setopt(pycurl.FAILONERROR, True)
    curl.setopt(pycurl.LOW_SPEED_TIME, 60)
    curl.setopt(pycurl.LOW_SPEED_LIMIT, 1000)
    try:
        for attempt in range(5):
            time.sleep(2**attempt - 1)
            with open(partial, "wb") as f:
                curl.setopt(pycurl.WRITEDATA, f)
                try:
                    curl.perform()
                except pycurl.error as error:
                    problem = f"{url}: {error.args[-1]}"
                    continue
            if not is_valid(partial):
                problem = f"{url}: not an SRTM file"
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
        path = folder / f"{name}.hgt.zip"
        if not is_valid(path):
            jobs.append((f"{BASE_URL}/{areas[name]}", path))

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
