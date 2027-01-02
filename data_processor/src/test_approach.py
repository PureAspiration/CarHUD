"""Simulated drives past made-up cameras with approach paths. Run: python test_approach.py"""
import math

from approach import CameraAlerts, track_heading
from sectioncontrol import meters

LAT0, LON0 = -36.9, 174.7


def point(x, y):
    """(lat, lon) of a point x meters east and y meters north"""
    return LAT0 + y / 111_320, LON0 + x / (111_320 * math.cos(math.radians(LAT0)))


def camera(cam_id, x, y, street="Test Road"):
    lat, lon = point(x, y)
    return {"geometry": {"coordinates": [lon, lat]},
            "properties": {"id": cam_id, "description": "Speed camera", "street": street, "suburb": None, "location": None}}


def paths_for(*entries):
    """entries: (camera, [path in meters, ...]). A camera with no paths is left out"""
    return {"cameras": {str(cam["properties"]["id"]): {
        "camera": [cam["geometry"]["coordinates"][1], cam["geometry"]["coordinates"][0]],
        "paths": [[point(*p) for p in path] for path in paths]} for cam, paths in entries if paths}}


def alerts(*entries):
    features = [cam for cam, _ in entries]
    return CameraAlerts(features, paths_for(*entries)), features


def densify(route, step):
    """Points every step meters along a route given in meters"""
    carry = 0.0
    for (ax, ay), (bx, by) in zip(route, route[1:]):
        length = math.hypot(bx - ax, by - ay)
        at = step - carry
        while at <= length:
            yield ax + (bx - ax) * at / length, ay + (by - ay) * at / length
            at += step
        carry = (carry + length) % step


def no_straight(cameras):
    return None


def keep_nothing(shown, found):
    return found


def drive(system, features, route, speed=54.0, no_gps=lambda x, y: False, no_speed=lambda x, y: False,
          cam_range=350, stop_at=None, stop_for=0.0, find=no_straight):
    """Drives a route at 2 updates a second. Returns [(position, shown)]"""
    step = speed / 3.6 * 0.5
    trail, shown, log, now, stopped = [], None, [], 0.0, False
    for x, y in densify(route, step):
        waits = [(x, y, speed)]
        if stop_at and not stopped and stop_at(x, y):
            stopped = True
            waits += [(x, y, 0.0)] * int(stop_for * 2)
        for px, py, current in waits:
            now += 0.5
            position = point(px, py)
            hidden = no_gps(px, py)
            if not hidden and (not trail or meters(trail[-1], position) >= 2):
                trail.append(position)
            heading = track_heading(trail)
            nearby = [dict(cam, distance=meters(position, (cam["geometry"]["coordinates"][1], cam["geometry"]["coordinates"][0])))
                      for cam in features]
            shown = system.update(now, None if hidden else position, None if hidden else heading,
                                  None if no_speed(px, py) else current, [c for c in nearby if c["distance"] < cam_range],
                                  cam_range, shown, find, keep_nothing)
            log.append(((px, py), shown))
    return log


def popups(log):
    """[(camera id, passed, x, y, distance)] for every update with a popup"""
    return [(s["properties"]["id"], s["passed"], x, y, s["distance"]) for (x, y), s in log if s]


def first(log, cam_id=1):
    return next((item for item in popups(log) if item[0] == cam_id), None)


# A right-angle bend with a 200 m radius: north, then turning east to the camera
BEND = [(0, -400), (0, 0)] + [(200 - 200 * math.cos(a), 200 * math.sin(a)) for a in [i * math.pi / 20 for i in range(1, 11)]] + [(500, 200)]
STRAIGHT = [(0, 0), (0, 1000)]


def bend_system():
    cam = camera(1, 400, 200)
    return alerts((cam, [BEND[:-1] + [(400, 200)]]))


def straight_system(*positions):
    positions = positions or [600]
    return alerts(*((camera(i + 1, 0, y), [[(0, max(y - 1000, 0)), (0, y)]]) for i, y in enumerate(positions)))


def test_bend_warns_at_road_distance():
    log = drive(*bend_system(), BEND)
    _, passed, _, _, distance = first(log)
    assert not passed and 340 <= distance <= 350, distance


def test_s_bend_stays_shown():
    route = [(0, 0), (0, 100), (60, 200), (60, 300), (0, 400), (0, 600)]
    system = alerts((camera(1, 0, 500), [route[:-1] + [(0, 500)]]))
    log = drive(*system, route)
    ahead = [distance for _, passed, _, _, distance in popups(log) if not passed]
    assert len(ahead) > 10 and all(a >= b for a, b in zip(ahead, ahead[1:])), ahead
    first_index = next(i for i, (_, s) in enumerate(log) if s)
    assert all(s for _, s in log[first_index:first_index + len(ahead)]), "popup flickered"


def test_parallel_road_is_ignored():
    assert not popups(drive(*straight_system(), [(40, 0), (40, 900)]))


def test_crossing_side_road_is_ignored():
    assert not popups(drive(*straight_system(), [(-300, 400), (300, 400)]))


def test_each_direction_uses_its_own_path():
    system = alerts((camera(1, 0, 500), [[(0, 0), (0, 500)], [(0, 1000), (0, 500)]]))
    assert first(drive(*system, STRAIGHT))
    assert first(drive(*system, STRAIGHT[::-1]))


def test_behind_closes_after_125_m():
    log = drive(*straight_system(), STRAIGHT)
    behind = [distance for _, passed, _, _, distance in popups(log) if passed]
    assert behind and 110 <= max(behind) < 125, behind
    assert popups(log)[-1][3] < 600 + 140
    assert all(a <= b for a, b in zip(behind, behind[1:]))


def test_stopping_after_the_camera_does_not_add_distance():
    log = drive(*straight_system(), STRAIGHT, stop_at=lambda x, y: y >= 630, stop_for=60)
    stopped = [s for (x, y), s in log if 628 <= y <= 640]
    assert len(stopped) > 100 and all(s and s["passed"] and s["distance"] < 60 for s in stopped)


def test_turning_off_before_the_camera_closes_the_popup():
    log = drive(*straight_system(), [(0, 0), (0, 550), (300, 550)])
    assert popups(log) and not any(passed for _, passed, *_ in popups(log))
    assert popups(log)[-1][2] < 60


def test_next_camera_ahead_replaces_the_one_behind():
    log = drive(*straight_system(600, 700), STRAIGHT)
    order = [(cam_id, passed) for cam_id, passed, *_ in popups(log)]
    changes = [item for i, item in enumerate(order) if i == 0 or order[i - 1] != item]
    assert changes == [(1, False), (1, True), (2, False), (2, True)], changes


def test_camera_at_the_same_spot_does_not_pop_up_after_passing():
    log = drive(*straight_system(600, 610), STRAIGHT)
    shown_after = {(cam_id, passed) for cam_id, passed, x, y, _ in popups(log) if y > 615}
    assert len(shown_after) == 1 and all(passed for _, passed in shown_after), shown_after


def test_gps_lost_before_the_camera_counts_down_with_speed():
    log = drive(*straight_system(), STRAIGHT, no_gps=lambda x, y: 500 < y < 800)
    assert any(passed and y < 800 for _, passed, x, y, _ in popups(log))
    assert popups(log)[-1][3] < 760


def test_gps_lost_after_the_camera_still_closes():
    log = drive(*straight_system(), STRAIGHT, no_gps=lambda x, y: y > 620)
    assert popups(log)[-1][3] < 760


def test_gps_and_speed_lost_closes_the_popup():
    gone = lambda x, y: y > 400
    log = drive(*straight_system(), STRAIGHT, no_gps=gone, no_speed=gone)
    assert popups(log)[-1][3] < 400 + 15 * 7


def test_braking_does_not_drop_the_popup():
    system, features = straight_system()
    shown = system.update(1.0, point(0, 260), 0, 100, [dict(features[0], distance=340)], 350, None, no_straight, keep_nothing)
    assert shown and abs(shown["distance"] - 340) < 2
    shown = system.update(1.5, point(0, 261), 0, 20, [dict(features[0], distance=339)], 365, shown, no_straight, keep_nothing)
    assert shown and abs(shown["distance"] - 339) < 2


def test_gps_jitter_does_not_drop_the_popup():
    system, features = straight_system()
    nearby = [dict(features[0], distance=300)]
    shown = system.update(1.0, point(0, 300), 0, 50, nearby, 350, None, no_straight, keep_nothing)
    shown = system.update(1.5, point(35, 307), 60, 50, nearby, 350, shown, no_straight, keep_nothing)
    assert shown


def test_hairpin_matches_only_the_leg_being_driven():
    route = [(0, 0), (0, 500), (30, 500), (30, 100)]
    system = alerts((camera(1, 30, 200), [[(0, 0), (0, 500), (30, 500), (30, 200)]]))
    log = drive(*system, route)
    assert first(log)[4] <= 350
    assert all(not passed or y <= 200 for _, passed, x, y, _ in popups(log))


def test_camera_without_paths_uses_the_straight_line_method():
    cam = camera(1, 0, 600)
    system, features = alerts((cam, []))
    assert not system.has_path(cam)
    find = lambda cameras: min((c for c in cameras if c["distance"] < 350), key=lambda c: c["distance"], default=None)
    log = drive(system, features, STRAIGHT, find=find)
    assert first(log) and any(passed for _, passed, *_ in popups(log))


def test_moved_camera_ignores_its_old_path():
    cam = camera(1, 0, 600)
    data = paths_for()
    data["cameras"]["1"] = {"camera": list(point(0, 900)), "paths": [[point(0, 0), point(0, 900)]]}
    assert not CameraAlerts([cam], data).has_path(cam)
    assert not CameraAlerts([cam], {}).has_path(cam)


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"ok {name}")
