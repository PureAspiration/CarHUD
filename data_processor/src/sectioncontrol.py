"""Average speed and distance left through section control (average speed camera) zones.

Distance travelled is the speed integrated over time, so it keeps counting in tunnels, where the speed comes from OBD.
"""
import json
import logging
import math
from collections import deque

from haversine import haversine

GATE_RADIUS = 60  # meters from an entry or exit camera that still counts as passing it
GATE_HEADING_TOLERANCE = 60  # degrees between the car and the section's start heading
COAST_REACH = 500  # meters before an entry that GPS may be lost (tunnel mouth) and the entry still be found
SPEED_GAP = 5  # seconds without a speed before the average is shown as unknown


def bearing(lat1, lon1, lat2, lon2):
    """Heading in degrees from the first point to the second"""
    east = (lon2 - lon1) * math.cos(math.radians(lat1))
    return math.degrees(math.atan2(east, lat2 - lat1)) % 360


def meters(a, b):
    """Distance between two (lat, lon) points"""
    return float(haversine(a[0], a[1], b[0], b[1])) * 1000


def find_sections(features):
    """Returns {entry id: [entry, intermediate points..., exit]} as (lon, lat), from the camera GeoJSON features.

    Exit and intermediate ids are "1" + entry id + a three digit sequence number. Gates of opposite directions are
    only meters apart, so they cannot be paired by position.
    """
    entries, points = {}, {}
    for feature in features:
        description = feature['properties'].get('description') or ''
        if not description.startswith('Section control'):
            continue
        cam_id = int(feature['properties']['id'])
        if 'entry' in description:
            entries[cam_id] = feature['geometry']['coordinates']
        else:
            points[cam_id] = feature['geometry']['coordinates']

    sections = {}
    for entry_id, entry in entries.items():
        rest = [points[i] for i in sorted(points) if (i - 1_000_000_000) // 1000 == entry_id]
        if rest:
            sections[str(entry_id)] = [entry] + rest
    return sections


def load_lengths(filename):
    try:
        with open(filename, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        logging.warning(f"{filename} not found, section lengths will be straight line estimates")
        return {}


class SectionControl:
    def __init__(self, features, lengths):
        self.sections = []
        for entry_id, points in find_sections(features).items():
            path = [(lat, lon) for lon, lat in points]
            known = lengths.get(entry_id, {})
            self.sections.append({
                "entry_id": entry_id,
                "entry": path[0],
                "exit": path[-1],
                "length": known.get("length") or sum(meters(a, b) for a, b in zip(path, path[1:])),
                "heading": known.get("heading", bearing(*path[0], *path[1])),
            })
        self.track = deque(maxlen=20)  # Recent fixes, for the heading
        self.active = None  # Section being driven
        self.start_time = 0
        self.travelled = 0
        self.counted_time = None  # Up to when speed has been added to the distances
        self.coasting = None  # [section, meters to its entry] when GPS was lost just before one

    def update(self, now: float, fix, speed_kmh):
        """
        :param now: monotonic time in seconds
        :param fix: (lat, lon) from GPS, or None without a current fix
        :param speed_kmh: current speed, or None if unknown
        :return: None outside a section, otherwise entry_id, average (km/h) and remaining (m). The last two are None if unknown
        """
        if speed_kmh is not None:
            # A short gap is covered by the speed at its end
            step = speed_kmh / 3.6 * (now - self.counted_time) if self.counted_time is not None else 0
            self.counted_time = now
            if self.active:
                self.travelled += step
            if self.coasting:
                self.coasting[1] -= step
                if self.coasting[1] <= 0:
                    self._start(self.coasting[0], now, -self.coasting[1], speed_kmh)

        if fix is not None:
            self._use_fix(now, fix, speed_kmh)
        elif self.track:
            self._coast_towards_entry()
            self.track.clear()

        section = self.active
        if section is None:
            return None
        length = section["length"]
        left = max(length - self.travelled, 0)
        crow = meters(fix, section["exit"]) if fix is not None else 0
        # Missed the exit, or can no longer reach it within the road distance left (turned off or turned back)
        if self.travelled > length + 150 + 0.03 * length or crow > left + 300 + 0.05 * length:
            self.active = None
            return None

        speed_known = self.counted_time is not None and now - self.counted_time <= SPEED_GAP
        elapsed = (self.counted_time or now) - self.start_time
        return {
            "entry_id": section["entry_id"],
            "average": self.travelled / elapsed * 3.6 if speed_known and elapsed >= 2 else None,
            "remaining": max(left, crow) if speed_known or fix is not None else None,
        }

    def _start(self, section, now, travelled, speed_kmh):
        self.active = section
        self.coasting = None
        self.travelled = travelled
        self.start_time = now - (travelled / (speed_kmh / 3.6) if speed_kmh and speed_kmh > 1 else 0)
        self.counted_time = now

    def _heading(self, fix):
        for point in reversed(self.track):
            if meters(point, fix) >= 10:
                return bearing(*point, *fix)
        return None

    @staticmethod
    def _offset(fix, gate, heading):
        """Meters the car is past (negative: before) a gate along its heading, and off to its side"""
        distance = meters(gate, fix)
        angle = math.radians(bearing(*gate, *fix) - heading)
        return distance * math.cos(angle), abs(distance * math.sin(angle))

    def _entries_ahead(self, heading):
        return (s for s in self.sections if abs((heading - s["heading"] + 180) % 360 - 180) <= GATE_HEADING_TOLERANCE)

    def _use_fix(self, now, fix, speed_kmh):
        self.coasting = None
        heading = self._heading(fix)
        if not self.track or meters(self.track[-1], fix) >= 3:
            self.track.append(fix)
        if heading is None:
            return

        # The exit goes first, as the next section can start at the same spot
        if self.active and self.travelled > self.active["length"] / 2:
            if meters(fix, self.active["exit"]) < GATE_RADIUS and self._offset(fix, self.active["exit"], heading)[0] >= 0:
                self.active = None

        for section in self._entries_ahead(heading):
            if section is not self.active and meters(fix, section["entry"]) < GATE_RADIUS and self._offset(fix, section["entry"], heading)[0] >= 0:
                self._start(section, now, self._offset(fix, section["entry"], heading)[0], speed_kmh)
                return

    def _coast_towards_entry(self):
        last = self.track[-1]
        heading = self._heading(last)
        if heading is None:
            return
        for section in self._entries_ahead(heading):
            past, side = self._offset(last, section["entry"], heading)
            if section is not self.active and -COAST_REACH < past < 0 and side < GATE_RADIUS:
                self.coasting = [section, -past]
                return
