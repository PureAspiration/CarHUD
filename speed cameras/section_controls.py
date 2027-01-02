"""Builds section_controls.json: the road length and travel headings of every section control in the camera data.

Run from this folder after the camera data changes. Needs internet: road routes come from the public OSRM server
(OpenStreetMap data), and only camera coordinates are sent.
"""
import json
import sys
import time
import urllib.request

sys.path.insert(0, "../data_processor/src")
from haversine import haversine  # noqa: E402
from sectioncontrol import bearing, find_sections  # noqa: E402

camera_filename = "../data_processor/src/nz_speed_cameras_geojson.json"
output_filename = "../data_processor/src/section_controls.json"


def route(points):
    """Returns the driving route through (lon, lat) points as (length in meters, list of (lon, lat))"""
    coordinates = ";".join(f"{lon},{lat}" for lon, lat in points)
    url = f"https://router.project-osrm.org/route/v1/driving/{coordinates}?overview=full&geometries=geojson"
    request = urllib.request.Request(url, headers={"User-Agent": "section-length-script"})
    with urllib.request.urlopen(request, timeout=30) as response:
        best = json.load(response)["routes"][0]
    return best["distance"], best["geometry"]["coordinates"]


def start_heading(path, reach_m=60):
    """Heading of the first reach_m of a route"""
    lon0, lat0 = path[0]
    for lon, lat in path[1:]:
        if haversine(lat0, lon0, lat, lon) * 1000 >= reach_m:
            break
    return bearing(lat0, lon0, lat, lon)


def gate_headings(path, points, ids):
    """Returns {camera id: heading of travel there}, for the entry, intermediate points and exit along the route"""
    headings = {str(ids[0]): round(start_heading(path))}
    index = 0
    for cam_id, (lon, lat) in zip(ids[1:], points[1:]):
        index = min(range(index, len(path)), key=lambda i: haversine(lat, lon, path[i][1], path[i][0]))
        # The heading arriving at the gate is the reverse of the heading leaving it backwards
        headings[str(cam_id)] = round(start_heading(path[index::-1]) + 180) % 360
    return headings


if __name__ == "__main__":
    with open(camera_filename, encoding="utf-8") as f:
        features = json.load(f)["features"]
    sections = find_sections(features)
    gate_ids = sorted(int(c["properties"]["id"]) for c in features if int(c["properties"]["id"]) >= 1_000_000_000)

    table = {}
    for entry_id, points in sorted(sections.items()):
        length, path = route(points)
        straight = sum(haversine(a[1], a[0], b[1], b[0]) * 1000 for a, b in zip(points, points[1:]))
        ids = [int(entry_id)] + [i for i in gate_ids if (i - 1_000_000_000) // 1000 == int(entry_id)]
        table[entry_id] = {"length": round(length), "heading": round(start_heading(path)),
                           "gates": gate_headings(path, points, ids)}
        # A route far longer than the straight line has probably snapped to the wrong carriageway
        print(f"{entry_id}: road {length:.0f} m, straight {straight:.0f} m, ratio {length / straight:.2f}, heading {table[entry_id]['heading']}")
        time.sleep(1.1)  # The public server allows one request a second

    with open(output_filename, "w", encoding="utf-8") as f:
        json.dump(table, f, indent=2)
    print(f"Wrote {len(table)} section controls to {output_filename}")
