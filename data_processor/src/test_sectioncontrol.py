"""Simulated drives through made-up section controls. Run: python test_sectioncontrol.py"""
import math

from sectioncontrol import SectionControl, find_sections

LAT0, LON0 = -36.9, 174.7
M_PER_DEG = 111_320


def point(north_m, east_m=0.0):
    return LAT0 + north_m / M_PER_DEG, LON0 + east_m / (M_PER_DEG * math.cos(math.radians(LAT0)))


def camera(cam_id, description, north_m, east_m=0.0):
    lat, lon = point(north_m, east_m)
    return {"geometry": {"coordinates": [lon, lat]}, "properties": {"id": cam_id, "description": description}}


def exit_id(entry_id, n=1):
    return 1_000_000_000 + entry_id * 1000 + n


# Section 1 runs north from 0 m to 2000 m and section 2 runs back south, with the gates 2 m apart.
# Section 3 starts where section 1 ends.
cameras = [
    camera(1, "Section control entry 80 km/h", 0), camera(exit_id(1), "Section control exit 80 km/h", 2000),
    camera(2, "Section control entry 80 km/h", 2000, 2), camera(exit_id(2), "Section control exit 80 km/h", 0, 2),
    camera(3, "Section control entry 80 km/h", 2000), camera(exit_id(3), "Section control exit 80 km/h", 3000),
    camera(9, "Speed camera 50 km/h", 500),
]
lengths = {"1": {"length": 2000, "heading": 0}, "2": {"length": 2000, "heading": 180}, "3": {"length": 1000, "heading": 0}}


def drive(control, start_m, end_m, speed_kmh=72.0, no_gps=(), no_speed=(), t=0.0, turn_off_at=None):
    """Drives in a straight north/south line at 10 Hz. Returns [(position_m, result)] and the end time."""
    step = speed_kmh / 3.6 * 0.1 * (1 if end_m > start_m else -1)
    position, east, results = start_m, 0.0, []
    while (end_m - position) * step > 0:
        t += 0.1
        if turn_off_at is not None and (position - turn_off_at) * step >= 0:
            east += abs(step)
        else:
            position += step
        covered = any(low <= position <= high for low, high in no_gps)
        has_speed = not any(low <= position <= high for low, high in no_speed)
        fix = None if covered else point(position, east)
        results.append((position, control.update(t, fix, speed_kmh if has_speed else None)))
        if turn_off_at is not None and east > 2500:
            break
    return results, t


def at(results, position_m):
    return min(results, key=lambda item: abs(item[0] - position_m))[1]


def test_pairs_by_id():
    sections = find_sections(cameras)
    assert sorted(sections) == ["1", "2", "3"]
    assert sections["1"][-1] == cameras[1]["geometry"]["coordinates"]


def test_normal_run():
    results, _ = drive(SectionControl(cameras, lengths), -300, 2400)
    assert at(results, -100) is None
    middle = at(results, 1000)
    assert abs(middle["average"] - 72) < 2, middle
    assert abs(middle["remaining"] - 1000) < 30, middle
    assert middle["entry_id"] == "1"
    assert at(results, 2300)["entry_id"] == "3"  # Section 3 starts where section 1 ends


def test_reverse_direction_uses_the_other_section():
    results, _ = drive(SectionControl(cameras, lengths), 2300, -300)
    assert at(results, 1000)["entry_id"] == "2"
    assert at(results, -200) is None


def test_tunnel_counts_distance_from_speed():
    results, _ = drive(SectionControl(cameras, lengths), -300, 1900, no_gps=[(200, 1800)])
    deep = at(results, 1500)
    assert abs(deep["remaining"] - 500) < 30, deep
    assert abs(deep["average"] - 72) < 2, deep


def test_exit_inside_tunnel_ends_by_distance():
    results, _ = drive(SectionControl(cameras[:2], lengths), -300, 2800, no_gps=[(200, 2800)])
    assert at(results, 1900) is not None
    assert at(results, 2700) is None


def test_fix_lost_before_the_entry_gate():
    results, _ = drive(SectionControl(cameras, lengths), -600, 1900, no_gps=[(-150, 1900)])
    assert at(results, -50) is None
    deep = at(results, 1000)
    assert deep is not None and abs(deep["remaining"] - 1000) < 40, deep


def test_turning_off_ends_the_section():
    results, _ = drive(SectionControl(cameras, lengths), -300, 2000, turn_off_at=800)
    assert results[-1][1] is None


def test_no_speed_in_tunnel_makes_average_unknown():
    results, _ = drive(SectionControl(cameras, lengths), -300, 1900, no_gps=[(200, 1800)], no_speed=[(200, 1800)])
    deep = at(results, 1500)
    assert deep["average"] is None and deep["remaining"] is None, deep


def test_gps_back_past_the_exit_ends_the_section():
    # A receiver takes a while after a tunnel, and the exit camera can be close to the portal
    results, _ = drive(SectionControl(cameras[:2], lengths), -300, 2400, no_gps=[(200, 2200)])
    assert at(results, 1900) is not None
    assert at(results, 2230) is None
    remaining = [result["remaining"] for _, result in results if result]
    assert all(later <= earlier + 1 for earlier, later in zip(remaining, remaining[1:])), "distance left went up"


def test_long_speed_gap_is_not_filled():
    # Crawls through the tunnel without OBD, then leaves at normal speed
    control = SectionControl(cameras, lengths)
    gap = [(200, 1700)]
    first, t = drive(control, -300, 200)
    crawl, t = drive(control, 200, 1700, speed_kmh=30, no_gps=gap, no_speed=gap, t=t)
    after, _ = drive(control, 1700, 1900, t=t)
    result = at(after, 1850)
    assert result["average"] is None, result
    assert abs(result["remaining"] - 150) < 30, result


def test_short_speed_gap_is_filled():
    results, _ = drive(SectionControl(cameras, lengths), -300, 1900, no_speed=[(500, 540)])
    assert abs(at(results, 1000)["average"] - 72) < 2


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"ok {name}")
