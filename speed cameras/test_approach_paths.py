"""Path building on made-up OpenStreetMap roads. Run: python test_approach_paths.py"""
import math

from approach_paths import MAX_PATH, build_paths, matches, meters

LAT0, LON0 = -36.9, 174.7
NODES = {}


def point(x, y):
    return LAT0 + y / 111_320, LON0 + x / (111_320 * math.cos(math.radians(LAT0)))


def way(way_id, coords, highway="residential", **tags):
    """A way through points in meters. Points with the same coordinates are the same node"""
    nodes = [NODES.setdefault(c, len(NODES) + 1) for c in coords]
    return {"id": way_id, "tags": dict(tags, highway=highway),
            "nodes": nodes, "geometry": [dict(zip(("lat", "lon"), point(*c))) for c in coords]}


def camera(x, y, street="Test Road"):
    lat, lon = point(x, y)
    return {"geometry": {"coordinates": [lon, lat]}, "properties": {"id": 1, "street": street}}


def offsets(path):
    """A path back in meters"""
    return [(round((lon - LON0) * 111_320 * math.cos(math.radians(LAT0))), round((lat - LAT0) * 111_320)) for lat, lon in path]


def built(cam, ways, heading=None):
    paths, reason = build_paths(cam, ways, heading)
    assert paths is not None, reason
    return [offsets(path) for path in paths]


def starts(paths):
    return sorted(path[0] for path in paths)


ROAD = [(0, -1500), (0, -500), (0, 0), (0, 500), (0, 1500)]


def test_two_way_road_gives_a_path_each_way():
    paths = built(camera(5, 100), [way(1, ROAD, name="Test Road")])
    assert starts(paths) == [(0, -900), (0, 1100)], paths
    assert all(path[-1] == (0, 100) for path in paths)
    assert all(abs(sum(math.dist(a, b) for a, b in zip(p, p[1:])) - MAX_PATH) < 2 for p in paths)


def test_one_way_road_gives_one_path():
    assert starts(built(camera(5, 100), [way(1, ROAD, name="Test Road", oneway="yes")])) == [(0, -900)]
    assert starts(built(camera(5, 100), [way(1, ROAD, name="Test Road", oneway="-1")])) == [(0, 1100)]
    assert starts(built(camera(5, 100), [way(1, ROAD, name="Test Road", junction="roundabout")])) == [(0, -900)]


def test_divided_road_gives_a_path_each_carriageway():
    ways = [way(1, ROAD, "primary", name="Test Road", oneway="yes"),
            way(2, [(20, y) for _, y in reversed(ROAD)], "primary", name="Test Road", oneway="yes")]
    assert starts(built(camera(-5, 100), ways)) == [(0, -900), (20, 1100)]


def test_sharp_side_road_is_left_out_and_gentle_merge_kept():
    ways = [way(1, ROAD, name="Test Road", oneway="yes"),
            way(2, [(-600, -500), (0, -500)], name="Side Street"),
            way(3, [(-100, -900), (-40, -680), (0, -500)], name="Merge Lane", oneway="yes")]
    paths = built(camera(5, 100), ways)
    assert len(paths) == 2, paths
    assert not any(x < -150 for path in paths for x, _ in path), "side road followed"
    assert any(x < -50 for path in paths for x, _ in path), "merge dropped"


def test_road_turning_a_corner_is_followed():
    ways = [way(1, [(0, 0), (0, 200)], name="Test Road"), way(2, [(-800, 0), (0, 0)], name="Test Road")]
    assert (-800, 0) in [p for path in built(camera(3, 150), ways) for p in path]


def test_road_starting_at_a_junction_is_approached_from_both_arms():
    # Everyone turns into this road, so leaving out the sharp turns would leave almost no warning
    ways = [way(1, [(0, 0), (0, 600)], name="Test Road"), way(2, [(-800, 0), (0, 0), (800, 0)], name="Cross Road")]
    ends = [path[0] for path in built(camera(3, 50), ways)]
    assert (-800, 0) in ends and (800, 0) in ends, ends


def test_roundabout_is_followed_straight_through():
    # Clockwise ring. Every arm meets it at a sharp angle
    ring = [(0, 20), (14, 14), (20, 0), (14, -14), (0, -20), (-14, -14), (-20, 0), (-14, 14), (0, 20)]
    ways = [way(1, [(0, 20), (0, 600)], name="Test Road"), way(2, [(0, -800), (0, -20)], name="Test Road"),
            way(3, [(20, 0), (800, 0)], name="Cross Road"), way(4, [(-800, 0), (-20, 0)], name="Cross Road"),
            way(5, ring, junction="roundabout", name="Circle")]
    paths = built(camera(3, 120), ways)
    assert (0, -800) in [path[0] for path in paths], starts(paths)
    assert not any(abs(x) > 100 for path in paths for x, _ in path), "side arm followed"


def test_split_road_end_does_not_turn_back_on_itself():
    ways = [way(1, [(0, 100), (0, 600)], name="Test Road"),
            way(2, [(0, 0), (-8, 40), (0, 100)], name="Test Road", oneway="yes"),
            way(3, [(0, 100), (8, 40), (0, 0)], name="Test Road", oneway="yes"),
            way(4, [(-800, 0), (0, 0), (800, 0)], name="Cross Road")]
    ends = [path[0] for path in built(camera(3, 150), ways)]
    assert (-800, 0) in ends and (800, 0) in ends, ends


def test_road_starting_at_a_roundabout_is_approached_from_every_arm():
    ring = [(0, 20), (14, 14), (20, 0), (14, -14), (0, -20), (-14, -14), (-20, 0), (-14, 14), (0, 20)]
    ways = [way(1, [(0, 20), (0, 600)], name="Test Road"),
            way(3, [(20, 0), (800, 0)], name="Cross Road"), way(4, [(-800, 0), (-20, 0)], name="Cross Road"),
            way(5, ring, junction="roundabout")]
    ends = [path[0] for path in built(camera(3, 120), ways)]
    assert (800, 0) in ends and (-800, 0) in ends, ends


def test_named_road_beats_a_closer_one():
    ways = [way(1, ROAD, name="Test Road"), way(2, [(9, 50), (9, 150)], "service")]
    assert starts(built(camera(8, 100), ways)) == [(0, -900), (0, 1100)]


def test_ambiguous_road_is_not_matched():
    ways = [way(1, ROAD, name="One"), way(2, [(-500, 100), (0, 100), (500, 100)], name="Two")]
    assert build_paths(camera(3, 103, "Somewhere Else"), ways)[0] is None
    assert build_paths(camera(3, 103, "One"), ways)[0] is not None
    assert build_paths(camera(300, 300), ways)[0] is None


def test_section_gate_keeps_its_direction_only():
    assert starts(built(camera(5, 100), [way(1, ROAD, name="Test Road")], heading=5)) == [(0, -900)]
    assert build_paths(camera(5, 100), [way(1, ROAD, name="Test Road")], 90)[0] is None


def test_street_names():
    assert matches("Great South Rd", {"name": "Great South Road"})
    assert matches("South Western Motorway", {"name": "Southwestern Motorway"})
    assert matches("Papakura-Clevedon Road", {"name": "Papakura\u2013Clevedon Road"})
    assert matches("SH 1 North", {"ref": "SH 1"})
    assert matches("State Highway 2", {"ref": "2;27"})
    assert not matches("State Highway 2", {"ref": "22"})
    assert not matches("Queen Street", {"name": "King Street"})


def test_meters():
    assert abs(meters(point(0, 0), point(0, 100)) - 100) < 1


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"ok {name}")
