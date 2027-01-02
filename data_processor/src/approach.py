"""Which speed camera to show, using the roads that lead to each camera (approach_paths.json).

A camera with paths is shown only while the car is on one of them, heading towards it. Cameras without paths use the
straight line method passed in by the caller. A passed camera stays shown, counting the meters behind.

The shown camera is a dict that carries all the state, as the lookups run in a process pool:
    distance    meters to go, or meters past once passed
    passed      True once the car has gone past it
    nearest     closest the car has been, in a straight line
    updated     time of the last update
    speed_time  last time the speed was known
    skip        {camera id: (lat, lon)} already passed, so they are not shown again as ahead
"""
import json
import logging
import math

from sectioncontrol import bearing, meters

MATCH_DISTANCE = 25  # meters from a path for a camera to be picked up
MATCH_HEADING = 45  # degrees between the car and the path
KEEP_DISTANCE = 40  # looser limits for the shown camera, so GPS jitter does not close the popup
KEEP_HEADING = 70
PASS_RADIUS = 30  # meters: the car has to come this close to a camera to pass it
PASSED_DISTANCE = 125  # meters past a camera at which the popup closes
SPEED_GAP = 5  # seconds without a speed after which a popup relying on it closes


def load_paths(filename):
    try:
        with open(filename, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError) as e:
        logging.warning(f"{filename} not usable ({e}), speed cameras will use the straight line method")
        return {}


def angle_between(a, b):
    return abs((a - b + 180) % 360 - 180)


def track_heading(history, reach=12):
    """Heading over the last reach meters of a (lat, lon, ...) history, or None if it has not moved that far"""
    if not history:
        return None
    latest = tuple(history[-1][:2])
    for entry in reversed(history):
        if meters(tuple(entry[:2]), latest) >= reach:
            return bearing(*entry[:2], *latest)
    return None


def camera_point(camera):
    lon, lat = camera['geometry']['coordinates']
    return lat, lon


class CameraAlerts:
    def __init__(self, features, data):
        """
        :param features: camera GeoJSON features
        :param data: contents of approach_paths.json
        """
        cameras = {str(f['properties'].get('id')): f for f in features}
        self.paths = {}
        for cam_id, entry in data.get("cameras", {}).items():
            # A camera that has moved since the paths were built must not use them
            if cam_id not in cameras or meters(tuple(entry["camera"]), camera_point(cameras[cam_id])) > 5:
                continue
            origin = tuple(entry["camera"])
            segments, ends = [], []
            for path in entry["paths"]:
                after = 0  # Path length from the end of the segment to the camera
                for a, b in zip(path[-2::-1], path[:0:-1]):
                    ax, ay = self._local(origin, a)
                    bx, by = self._local(origin, b)
                    length = math.hypot(bx - ax, by - ay)
                    if length > 0:
                        segments.append((ax, ay, bx - ax, by - ay, length, math.degrees(math.atan2(bx - ax, by - ay)) % 360, after))
                        after += length
                ends.append(tuple(path[-1]))
            if segments:
                self.paths[cam_id] = (origin, segments, ends)

    @staticmethod
    def _local(origin, position):
        """(east, north) meters from origin"""
        return ((position[1] - origin[1]) * 111320 * math.cos(math.radians(origin[0])),
                (position[0] - origin[0]) * 111320)

    @staticmethod
    def _id(camera):
        return str(camera['properties'].get('id'))

    def has_path(self, camera):
        return self._id(camera) in self.paths

    def along(self, camera, position, heading, max_offset, max_heading):
        """Road distance to the camera, or None if the car is not on one of its paths heading towards it"""
        origin, segments, _ = self.paths[self._id(camera)]
        x, y = self._local(origin, position)
        best = None  # (offset, distance) of the closest segment, as segments further along can be in reach too
        for ax, ay, dx, dy, length, direction, after in segments:
            if angle_between(heading, direction) > max_heading:
                continue
            t = max(0, min(1, ((x - ax) * dx + (y - ay) * dy) / (length * length)))
            offset = math.hypot(x - ax - t * dx, y - ay - t * dy)
            candidate = (round(offset), after + (1 - t) * length)
            if offset <= max_offset and (best is None or candidate < best):
                best = candidate
        return best[1] if best else None

    def _point(self, camera, position):
        """Where the camera is on the road: the nearest path end, as the camera itself may be off to the side"""
        if not self.has_path(camera):
            return camera_point(camera)
        return min(self.paths[self._id(camera)][2], key=lambda end: meters(position, end))

    def update(self, now, position, heading, speed_kmh, cameras, cam_range, shown, find_straight, hold_straight):
        """
        :param now: time in seconds
        :param position: (lat, lon) from GPS, or None without a current fix
        :param heading: degrees, or None if unknown
        :param speed_kmh: current speed, or None if unknown
        :param cameras: cameras within cam_range in a straight line, each with its straight 'distance'
        :param shown: what the last update returned
        :param find_straight: (cameras without paths) -> the relevant one or None
        :param hold_straight: (shown, found) -> the one to show, keeping it through bends
        :return: the camera to show, or None
        """
        step, skip = 0, {}
        if shown is not None:
            skip = shown['skip']
            speed_time = shown['speed_time']
            if speed_kmh is not None:
                step = speed_kmh / 3.6 * (now - shown['updated'])
                speed_time = now
            shown = dict(shown, updated=now, speed_time=speed_time)
            # Counting by speed needs a speed
            if (position is None or shown['passed']) and now - speed_time > SPEED_GAP:
                return None
            if shown['passed']:
                shown['distance'] += step
                if shown['distance'] >= PASSED_DISTANCE:
                    shown = None

        if position is None:  # In a tunnel, carry on with the speed. Nothing new is picked up
            if shown is not None and not shown['passed']:
                shown['distance'] -= step
                if shown['distance'] <= 0:
                    return self._pass(shown, -shown['distance'], self._point(shown, camera_point(shown)), cameras)
            return shown

        skip = {cam_id: point for cam_id, point in skip.items() if meters(position, point) < PASSED_DISTANCE}
        if shown is not None:
            shown['skip'] = skip
        ahead = shown if shown is not None and not shown['passed'] else None

        if ahead is not None:
            if heading is None and self.has_path(ahead):  # Cannot tell which way the car is going, keep it
                return ahead
            point = self._point(ahead, position)
            straight = meters(position, point)
            ahead['nearest'] = min(ahead['nearest'], straight)
            behind = heading is not None and math.cos(math.radians(bearing(*position, *point) - heading)) < 0
            beyond_path = self.has_path(ahead) and self.along(ahead, position, heading, KEEP_DISTANCE, KEEP_HEADING) == 0
            if beyond_path or (behind and ahead['nearest'] <= PASS_RADIUS):
                return self._pass(ahead, straight if behind else 0, point, cameras)

        candidates, unpathed = [], []
        for camera in cameras:
            if self._id(camera) in skip or (shown is not None and shown['passed'] and self._id(camera) == self._id(shown)):
                continue
            if not self.has_path(camera):
                unpathed.append(camera)
                continue
            if heading is None:
                continue
            kept = ahead is not None and self._id(camera) == self._id(ahead)
            distance = self.along(camera, position, heading, KEEP_DISTANCE if kept else MATCH_DISTANCE,
                                  KEEP_HEADING if kept else MATCH_HEADING)
            if distance is not None and 0 < distance <= cam_range:
                candidates.append(dict(camera, distance=round(distance, 1)))

        found = find_straight(unpathed) if unpathed else None
        if ahead is None or self.has_path(ahead):
            found = hold_straight(None, found)
        else:
            found = hold_straight(ahead, found)
        if found is not None:
            candidates.append(found)

        if not candidates:
            return shown if shown is not None and shown['passed'] else None

        best = min(candidates, key=lambda camera: camera['distance'])
        straight = meters(position, self._point(best, position))
        if ahead is not None and self._id(best) == self._id(ahead):
            straight = min(straight, ahead['nearest'])
        return dict(best, passed=False, nearest=straight, updated=now, speed_time=now, skip=skip)

    def _pass(self, camera, distance, point, cameras):
        """The popup state for a camera just passed"""
        # Cameras sharing the spot would otherwise pop up with only meters to go
        skip = dict(camera['skip'])
        skip[self._id(camera)] = point
        for other in cameras:
            other_point = self._point(other, point)
            if meters(point, other_point) < PASS_RADIUS:
                skip[self._id(other)] = other_point
        return dict(camera, passed=True, distance=distance, skip=skip)
