"""Builds approach_paths.json: the roads leading to each speed camera, from OpenStreetMap.

Run from this folder after the camera data changes, after section_controls.py: python approach_paths.py [--refresh]
Needs internet: roads come from the public Overpass server, and only camera coordinates are sent. Roads are cached in
osm_cache/ by camera position, so only new or moved cameras are downloaded. --refresh downloads everything again.

Road data is (c) OpenStreetMap contributors, available under the ODbL.
"""
import json
import math
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../data_processor/src"))
from sectioncontrol import bearing, meters  # noqa: E402

camera_filename = "../data_processor/src/nz_speed_cameras_geojson.json"
section_filename = "../data_processor/src/section_controls.json"
output_filename = "../data_processor/src/approach_paths.json"
cache_folder = "osm_cache"

MAX_PATH = 1000  # meters walked back from a camera
FETCH_RADIUS = 1100
NAMED_REACH = 30  # meters from the camera to the road named like its street
CARRIAGEWAY_REACH = 40  # meters to the other carriageway of a divided road
UNNAMED_REACH = 10  # meters, when no road has the camera's street name
SHARP_TURN = 45  # degrees, a road joining at more than this at a junction does not lead to the camera
U_TURN = 135  # degrees, turning back along the other half of a road
MIN_PATH = 350  # meters, the shortest warning range. Sharp turns are followed rather than end a path before this
MAX_BRANCHES = 40  # per direction

ROAD_TYPES = ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
              "living_street", "service", "busway")
ABBREVIATIONS = {"rd": "road", "st": "street", "ave": "avenue", "dr": "drive", "hwy": "highway"}


def angle_between(a, b):
    return abs((a - b + 180) % 360 - 180)


# ----- Matching names -----

def plain(text):
    text = (text or "").replace("\u2013", " ").replace("-", " ")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(ABBREVIATIONS.get(word, word) for word in text.split()).replace("south western", "southwestern")


def matches(street, tags):
    """Whether a road's tags name the camera's street"""
    street = plain(street)
    if not street:
        return False
    highway = re.match(r"(?:state highway|sh) ?(\d+)", street)
    if highway:
        refs = [re.sub(r"\D", "", ref) for ref in tags.get("ref", "").split(";")]
        if highway.group(1) in refs:
            return True
    names = [plain(tags.get(key)) for key in ("name", "alt_name", "old_name", "official_name")]
    return any(name and f" {street} " in f" {name} " for name in names)


# ----- Road graph -----

def directions(tags):
    """(forwards allowed, backwards allowed) along the way's node order"""
    oneway = tags.get("oneway")
    if oneway in ("-1", "reverse"):
        return False, True
    implied = tags.get("junction") in ("roundabout", "circular") or tags["highway"] in ("motorway", "motorway_link")
    if oneway in ("yes", "true", "1") or (implied and oneway != "no"):
        return True, False
    return True, True


class Roads:
    def __init__(self, ways):
        self.position = {}  # node -> (lat, lon)
        self.neighbours = {}  # node -> nodes joined to it
        self.incoming = {}  # node -> [(node it is legally reached from, way)]
        self.edges = []  # Legal directed edges (from, to, way)
        for way in ways:
            if way["tags"].get("highway", "").split("_link")[0] not in ROAD_TYPES:
                continue
            forwards, backwards = directions(way["tags"])
            for node, place in zip(way["nodes"], way["geometry"]):
                self.position[node] = (place["lat"], place["lon"])
            for a, b in zip(way["nodes"], way["nodes"][1:]):
                self.neighbours.setdefault(a, set()).add(b)
                self.neighbours.setdefault(b, set()).add(a)
                for start, end, allowed in ((a, b, forwards), (b, a, backwards)):
                    if allowed:
                        self.edges.append((start, end, way))
                        self.incoming.setdefault(end, []).append((start, way))

    def project(self, place, start, end):
        """(distance, closest point) from a place to the segment between two nodes"""
        a, b = self.position[start], self.position[end]
        east = math.cos(math.radians(place[0])) * 111320
        ax, ay = (a[1] - place[1]) * east, (a[0] - place[0]) * 111320
        dx, dy = (b[1] - a[1]) * east, (b[0] - a[0]) * 111320
        t = max(0, min(1, -(ax * dx + ay * dy) / (dx * dx + dy * dy or 1)))
        return math.hypot(ax + t * dx, ay + t * dy), (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))


# ----- Paths -----

def snap(cam, roads):
    """The road segment the camera watches in each direction of travel.

    Returns ([(from, to, way, point on the road)], None) or (None, why not).
    """
    lon, lat = cam["geometry"]["coordinates"]
    near = []
    for start, end, way in roads.edges:
        distance, point = roads.project((lat, lon), start, end)
        if distance <= CARRIAGEWAY_REACH:
            near.append((distance, start, end, way, point))
    near.sort(key=lambda edge: edge[0])

    street = cam["properties"].get("street")
    named = [edge for edge in near if matches(street, edge[3]["tags"])]
    if not named or named[0][0] > NAMED_REACH:
        close = [edge for edge in near if edge[0] <= UNNAMED_REACH]
        if not close:
            return None, "no road close to the camera"
        labels = {edge[3]["tags"].get("name") or edge[3]["tags"].get("ref") or edge[3]["id"] for edge in close}
        if len(labels) > 1:
            return None, f"several roads and none named {street}: {', '.join(sorted(map(str, labels)))}"
        named = [edge for edge in near if (edge[3]["tags"].get("name") or edge[3]["tags"].get("ref") or edge[3]["id"]) in labels]

    first = named[0]
    heading = bearing(*roads.position[first[1]], *roads.position[first[2]])
    chosen = [first]
    for edge in named[1:]:
        if angle_between(heading, bearing(*roads.position[edge[1]], *roads.position[edge[2]])) > 120:
            chosen.append(edge)
            break
    return [edge[1:] for edge in chosen], None


def point_along(points, reach):
    """The point reach meters along a line of points, or its end"""
    for a, b in zip(points, points[1:]):
        length = meters(a, b)
        if length >= reach and length > 0:
            return a[0] + (b[0] - a[0]) * reach / length, a[1] + (b[1] - a[1]) * reach / length
        reach -= length
    return points[-1]


def upstream_line(roads, node, previous, way):
    """Points from a node back through the previous one and on along the same way, to measure its heading"""
    nodes = way["nodes"]
    line = [roads.position[node], roads.position[previous]]
    i = nodes.index(previous)
    step = i - nodes.index(node) if node in nodes else 0
    step = 1 if step > 0 else -1
    while 0 <= i + step < len(nodes) and len(line) < 20:
        i += step
        line.append(roads.position[nodes[i]])
    return line


def is_roundabout(way):
    return way["tags"].get("junction") in ("roundabout", "circular")


def incoming_heading(roads, node, previous, way):
    return bearing(*point_along(upstream_line(roads, node, previous, way), 20), *roads.position[node])


def goes_through(way, turn, name):
    """Whether an arm into a roundabout carries on to the road left on the far side"""
    return turn < SHARP_TURN or (turn < U_TURN and name is not None and way["tags"].get("name") == name)


def arms(roads, node):
    """(ring node, previous, way) for every road leading onto the roundabout at this node"""
    ring, queue, found = {node}, [node], []
    while queue:
        here = queue.pop()
        for previous, way in roads.incoming.get(here, []):
            if not is_roundabout(way):
                found.append((here, previous, way))
        for other in roads.neighbours[here]:
            joined = any(w for n, w in roads.incoming.get(here, []) if n == other and is_roundabout(w)) or \
                any(w for n, w in roads.incoming.get(other, []) if n == here and is_roundabout(w))
            if joined and other not in ring:
                ring.add(other)
                queue.append(other)
    return found


def leads_in(roads, node, previous, way, downstream_way, ahead, options, beyond):
    """Whether traffic on the way from previous continues into the road towards the camera.

    beyond is (name, heading, every arm counts) of the road left after a roundabout, while walking round one.
    """
    if way["tags"]["highway"] == "service" and downstream_way["tags"]["highway"] != "service":
        return False
    if beyond:  # On a roundabout an arm counts if going through it would lead to the camera
        if is_roundabout(way):
            return True
        name, heading, every_arm = beyond
        turn = angle_between(incoming_heading(roads, node, previous, way), heading)
        if every_arm:
            return turn < U_TURN
        return goes_through(way, turn, name)
    if len(roads.neighbours[node]) < 3:  # Not a junction, so a bend is just the road
        return True
    turn = angle_between(incoming_heading(roads, node, previous, way), ahead)
    if turn > U_TURN:  # Back along the other half of the same road
        return False
    if way["id"] == downstream_way["id"] and node not in (way["nodes"][0], way["nodes"][-1]):
        return True
    name = way["tags"].get("name")
    if name and name == downstream_way["tags"].get("name") and sum(w["tags"].get("name") == name for _, w in options) == 1:
        return True  # The same road turning a corner
    return turn < SHARP_TURN


def walk_back(roads, start, end, way, point):
    """Every path of up to MAX_PATH meters leading to the point on the edge from start to end"""
    paths, visited = [], {start, end}
    # (points from the camera backwards, length, node at the last point, node after it, way used, road past a roundabout)
    stack = [([point, roads.position[start]], meters(point, roads.position[start]), start, end, way, None)]
    while stack and len(paths) < MAX_BRANCHES:
        points, length, node, after, downstream_way, beyond = stack.pop()
        if length >= MAX_PATH:
            over = length - MAX_PATH
            cut = point_along([points[-1], points[-2]], over)
            paths.append((points[:-1] + [cut])[::-1])
            continue
        ahead = bearing(*roads.position[node], *point_along(points[::-1], 20))
        options = [(previous, w) for previous, w in roads.incoming.get(node, []) if previous != after]
        if not is_roundabout(downstream_way) and any(is_roundabout(w) for _, w in options):
            name = downstream_way["tags"].get("name")  # About to walk onto a roundabout
            # If no arm carries through, the road starts at the roundabout
            every_arm = length < MIN_PATH and not any(
                goes_through(w, angle_between(incoming_heading(roads, n, previous, w), ahead), name)
                for n, previous, w in arms(roads, node))
            beyond = (name, ahead, every_arm)
        kept = [(previous, w) for previous, w in options
                if leads_in(roads, node, previous, w, downstream_way, ahead, options, beyond)]
        if not kept and length < MIN_PATH:  # The road starts at this junction, so everyone turns into it
            kept = [(previous, w) for previous, w in options if w["tags"]["highway"] != "service"
                    and angle_between(incoming_heading(roads, node, previous, w), ahead) < U_TURN]
        for previous, w in kept:
            extended = points + [roads.position[previous]]
            if previous in visited:  # Joins a branch already walked
                paths.append(extended[::-1])
                continue
            visited.add(previous)
            stack.append((extended, length + meters(roads.position[node], roads.position[previous]), previous, node, w,
                          beyond if is_roundabout(w) else None))
        if not kept:
            paths.append(points[::-1])
    return paths


def build_paths(cam, ways, heading=None):
    """
    :param cam: camera GeoJSON feature
    :param ways: OpenStreetMap ways around it, from Overpass "out body geom"
    :param heading: for section control gates, the only direction of travel to keep
    :return: (paths as lists of (lat, lon) ending at the camera, None) or (None, why not)
    """
    roads = Roads(ways)
    edges, reason = snap(cam, roads)
    if edges is None:
        return None, reason
    if heading is not None:
        edges = [e for e in edges if angle_between(bearing(*roads.position[e[0]], *roads.position[e[1]]), heading) < 60]
        if len(edges) != 1:
            return None, f"cannot tell which road direction is the section's ({heading} degrees)"
    return [path for edge in edges for path in walk_back(roads, *edge)], None


# ----- Download -----

def cache_file(cam):
    lon, lat = cam["geometry"]["coordinates"]
    return os.path.join(cache_folder, f"{lat:.5f}_{lon:.5f}.json")


def overpass(query):
    data = urllib.parse.urlencode({"data": query}).encode()
    request = urllib.request.Request("https://overpass-api.de/api/interpreter", data=data,
                                     headers={"User-Agent": "approach-path-script"})
    for attempt in range(6):
        try:
            with urllib.request.urlopen(request, timeout=240) as response:
                result = json.load(response)
            if "runtime error" in result.get("remark", ""):  # A partial answer
                raise ValueError(result["remark"])
            return result["elements"]
        except (OSError, ValueError) as e:
            wait = 15 * (attempt + 1)
            print(f"Overpass request failed ({e}), retrying in {wait} s", flush=True)
            time.sleep(wait)
    raise SystemExit("Overpass is not answering. Downloads so far are cached, run the script again later.")


def download(cameras, refresh, batch_size=8):
    os.makedirs(cache_folder, exist_ok=True)
    missing = {cache_file(c): c for c in cameras if refresh or not os.path.exists(cache_file(c))}
    missing = list(missing.items())
    road_filter = f'[highway~"^({"|".join(ROAD_TYPES)})(_link)?$"]'
    for i in range(0, len(missing), batch_size):
        batch = missing[i:i + batch_size]
        parts = "".join(f"way(around:{FETCH_RADIUS},{c['geometry']['coordinates'][1]},{c['geometry']['coordinates'][0]}){road_filter};"
                        for _, c in batch)
        ways = overpass(f"[out:json][timeout:200];({parts});out body geom;")
        for filename, cam in batch:
            lon, lat = cam["geometry"]["coordinates"]
            roads = Roads(ways)
            near = [w for w in ways if any(roads.project((lat, lon), a, b)[0] <= FETCH_RADIUS
                                           for a, b in zip(w["nodes"], w["nodes"][1:]))]
            with open(filename, "w", encoding="utf-8") as f:
                json.dump(near, f)
        print(f"Downloaded roads for {min(i + batch_size, len(missing))} of {len(missing)} cameras", flush=True)
        time.sleep(5)


def main():
    with open(camera_filename, encoding="utf-8") as f:
        cameras = json.load(f)["features"]
    with open(section_filename, encoding="utf-8") as f:
        gates = {cam_id: heading for section in json.load(f).values() for cam_id, heading in section["gates"].items()}

    download(cameras, "--refresh" in sys.argv)

    output, unmatched = {}, []
    for cam in cameras:
        cam_id = str(cam["properties"]["id"])
        description = cam["properties"].get("description") or ""
        with open(cache_file(cam), encoding="utf-8") as f:
            ways = json.load(f)
        if description.startswith("Section control") and cam_id not in gates:
            paths, reason = None, "section control without a known direction"
        else:
            paths, reason = build_paths(cam, ways, gates.get(cam_id))
        if paths is None:
            unmatched.append(f"{cam_id} {description or 'unknown type'} on {cam['properties'].get('street')}: {reason}")
            continue
        lon, lat = cam["geometry"]["coordinates"]
        output[cam_id] = {"camera": [lat, lon],
                          "paths": [[[round(a, 5), round(b, 5)] for a, b in path] for path in paths]}

    with open(output_filename + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"attribution": "(c) OpenStreetMap contributors, ODbL", "cameras": output}, f, separators=(",", ":"))
    os.replace(output_filename + ".tmp", output_filename)

    print(f"\nWrote paths for {len(output)} of {len(cameras)} cameras to {output_filename}")
    if unmatched:
        print(f"{len(unmatched)} not matched, these use the straight line method:")
        for line in unmatched:
            print(f"  {line}")


if __name__ == "__main__":
    main()
