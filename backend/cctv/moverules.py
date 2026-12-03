"""More rules in the same pure-logic style as zonerules.py: how things move and how they relate to each other.

Each engine is fed the tracks of one analysed frame, [(track_id, x1, y1, x2, y2, confidence)] in pixels, and a time in seconds, and
answers (info, events) like the engines in zonerules. Track ids say what a track is: people below VEHICLE_ID_OFFSET, vehicles from
there, left-behind-object candidates from OBJECT_ID_OFFSET, phones (a fresh id each frame, never tracked) from PHONE_ID_OFFSET.

  near        a person comes within a set distance of a moving vehicle (pedestrian and vehicle, man and machine)
  fewer       fewer than N people stay in a zone, but at least one (a lone worker where a team is needed)
  absent      nobody is in a zone for a while (a required post is empty)
  wrongway    a line is crossed against the allowed direction
  tailgate    a second person crosses a line the same way within a few seconds of the first
  speeding    a vehicle is faster than a limit (the speed comes from a rough scale: metres across the picture)
  running     a person moves faster than a walking pace, in body heights a second
  abandoned   an object that was near a person stays still with nobody near it
  phone       a phone is held up at a person's head and chest, in a zone

None of them knows about cameras or models, so each is unit-tested on its own (tests/test_move_rules.py).
"""
import math
from collections import deque
from dataclasses import dataclass, field

import cv2
import numpy as np

from cctv.intrusion import FORGET_AFTER_SECONDS, Rule
from cctv.zonerules import (CrowdRule, LineRule, VEHICLE_ID_OFFSET, WHOLE_VIEW, _foot, _side)

OBJECT_ID_OFFSET = 2_000_000
PHONE_ID_OFFSET = 3_000_000
OBJECT_CLASSES = (24, 26, 28)              # COCO: backpack, handbag, suitcase
PHONE_CLASS = 67                           # COCO: cell phone
OBJECT_FLOOR = 0.25
PHONE_FLOOR = 0.25                         # the detector keeps phones above this; each rule then picks its own floor
PHONE_CONFIDENCE = 0.35                    # default: a phone must be at least this sure to count (look-alikes score 0.25 to 0.34)
PHONE_PAD = 0.15                           # a phone this far outside the person's box (share of its width and height) is still in their hands
MOVING_PX = 30.0                           # a vehicle that went this far (at 1280 px wide) in about a second is moving
NEAR_PX = 80.0                             # old default: this close (box to box, at 1280 px wide) is "near"
NEAR_HEIGHTS = 1.0                         # default: within this many person heights (box to box) is "near"
PERSON_MOVE_HEIGHTS = 0.4                 # a person who never moved this far (in their own heights) is a sign, pole or flag the detector
                                           # calls a person, not someone to alert on: one such "person" at a car park exit gave 20 alerts
VEHICLE_MOVING_WIDTHS = 0.3                # a vehicle whose centre goes this many of its own widths in a second is moving
VEHICLE_FAST_WIDTHS = 0.8                 # judged on one frame alone, a vehicle counts as moving only this fast (box wobble stays below it)
SPEED_WINDOW = 1.0                        # seconds a vehicle's speed is measured over
OWNER_PX = 150.0                           # default: an object this close to a person still has someone with it
OBJECT_WOBBLE_PX = 10.0                    # a still object's box moves this much from noise alone
TRAIL_SECONDS = 3.0
SPEED_CAR_HEIGHT_M = 1.5                   # speeding: a typical car is this tall (metres); with its box height it gives metres a pixel at each row
SPEED_CAL_MIN_VEHICLES = 6                 # vehicles seen at once or lately before the ground scale is learned
SPEED_CAL_DEPTH = 1.3                      # and the tallest box must be this many times the smallest (different distances)
SPEED_CAL_CONF = 0.5                       # only sure vehicle boxes teach the scale
SPEED_CAL_EVERY = 1.0                      # seconds between fits
SPEED_CAL_KEEP_SECONDS = 20.0              # a vehicle not seen for this long stops teaching
SPEED_MIN_HEIGHT_PX = 12                   # boxes shorter than this (at 1280 px wide) are too small to size a car from
PHONE_HOLD_SECONDS = 1.0                   # a phone the detector loses for less than this is still held
PHONE_WRIST_REACH = 0.7                    # with the wrists seen, a phone object must be within this many shoulder widths of one:
                                           # a phone in use is in a hand; binoculars hanging on the chest are not
PHONE_BINOCULARS_SECONDS = 4.0             # after the binoculars posture, phone objects at the person are ignored this long
PHONE_MIN_SIGNS = 2                        # frames that actually show a sign before a spell of phone use counts: one frame
                                           # where binoculars score as a phone must not be carried through the whole time asked
RUN_BODY_HEIGHTS = 1.6                     # default running pace in body heights a second (walking is about 0.8)


def kind_of(track_id):
    """person, vehicle, object or phone, by the id ranges above."""
    if track_id >= PHONE_ID_OFFSET:
        return 'phone'
    if track_id >= OBJECT_ID_OFFSET:
        return 'object'
    return 'vehicle' if track_id >= VEHICLE_ID_OFFSET else 'person'


def _in_zones(zones, point):
    for z in zones:
        if cv2.pointPolygonTest(z.points.astype(np.float32), (float(point[0]), float(point[1])), False) >= 0:
            return z
    return None


def _gap(a, b):
    """Distance in pixels between two boxes' edges; 0 when they touch or overlap."""
    dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return math.hypot(dx, dy)


class _Trail:
    """Where a track has been in the last few seconds: (seconds, foot x, foot y, box height)."""

    def __init__(self):
        self.points = deque()

    def add(self, seconds, foot, height):
        self.points.append((seconds, foot[0], foot[1], height))
        while self.points and seconds - self.points[0][0] > TRAIL_SECONDS:
            self.points.popleft()

    def speed(self, seconds, window=1.0, min_span=0.5, metres_at=None):
        """(pixels a second, mean box height) over about `window` seconds, or None when the track is too new to say. With
        `metres_at` (a function of the picture row that gives metres a pixel there) the first number is metres a second instead:
        the same pixels mean less ground near the top of the picture than at the bottom."""
        old = next((p for p in self.points if seconds - p[0] <= window + 0.3), None)
        if old is None or seconds - old[0] < min_span:
            return None
        new = self.points[-1]
        dt = new[0] - old[0]
        if dt <= 0:
            return None
        height = sum(p[3] for p in self.points if p[0] >= old[0]) / max(1, sum(1 for p in self.points if p[0] >= old[0]))
        moved = math.hypot(new[1] - old[1], new[2] - old[2])
        if metres_at is not None:
            moved *= (metres_at(old[2]) + metres_at(new[2])) / 2
        return moved / dt, height

    def moved(self, seconds, window=1.0):
        old = next((p for p in self.points if seconds - p[0] <= window + 0.3), None)
        if old is None or seconds - old[0] < 0.5:
            return 0.0
        return math.hypot(self.points[-1][1] - old[1], self.points[-1][2] - old[2])


def _info(flagged=False, zone=None):
    return dict(zone=zone, inside=zone is not None, flagged=flagged, moved=True, waiting=False)


@dataclass
class _Watch:
    """What one track needs to remember to be alerted on after a while, and not again too soon."""
    frames: int = 0
    peak: float = 0.0
    since: float = None
    flagged: bool = False
    last_alert: float = None
    alerts: int = 0
    last_seen: float = 0.0
    trail: _Trail = field(default_factory=_Trail)
    extra: float = 0.0
    level: str = None             # phone rule: 'confirmed' or 'possible' for the current spell
    cue: str = None
    cue_conf: float = 0.0
    signs: int = 0                # phone rule: frames in the current spell that showed a sign
    binoculars_until: float = 0.0
    first_sign: float = 0.0


class _SustainedRule:
    """Shared by the per-track rules: a condition that must hold for `dwell_seconds` and `min_frames` frames before one alert,
    then not again for `repeat_seconds`. Subclasses answer `check(...)` each frame."""
    kind = ''
    subject = 'person'

    def __init__(self, zones, rule, scale=1.0):
        self.zones, self.rule, self.scale = zones, rule, scale
        self.state, self.alert_count, self.suppressed_count = {}, 0, 0

    @property
    def watch_points(self):
        return np.concatenate([z.points for z in self.zones])

    def _hold(self, st, seconds, holds, confidence):
        """Advance one track's timer. True when an alert is due now."""
        rule = self.rule
        st.peak = max(st.peak, float(confidence))
        if not holds:
            st.since, st.frames, st.flagged = None, 0, False
            return False
        if st.since is None:
            st.since = seconds
        st.frames += 1
        ready = seconds - st.since >= rule.dwell_seconds and st.frames >= rule.min_frames and st.peak >= rule.min_confidence
        if not ready:
            return False
        if st.flagged:
            again = rule.repeat_seconds > 0 and st.last_alert is not None and seconds - st.last_alert >= rule.repeat_seconds
            if not again:
                return False
        st.flagged = True
        if st.last_alert is not None and seconds - st.last_alert < rule.repeat_seconds:
            self.suppressed_count += 1
            return False
        st.alerts += 1
        st.last_alert = seconds
        self.alert_count += 1
        return True

    def _event(self, track_id, seconds, zone, st, **extra):
        return dict(type='alert', id=track_id, seconds=seconds, zone_id=zone.id if zone else WHOLE_VIEW['id'],
                    zone_name=zone.name if zone else WHOLE_VIEW['name'], confidence=round(st.peak, 3), reentry=st.alerts > 1,
                    dwell=round(seconds - st.since, 2) if st.since is not None else 0.0, frames=st.frames, moved=0.0, **extra)

    def _forget(self, seconds):
        for track_id, st in list(self.state.items()):
            if seconds - st.last_seen > FORGET_AFTER_SECONDS:
                del self.state[track_id]


# ── a person near a moving vehicle ──────────────────────────────────────────────────────────────────────────────────
class NearRule(_SustainedRule):
    kind = 'near'
    subject = 'any'

    def __init__(self, zones, rule, near_px=NEAR_PX, scale=1.0, near_heights=None, moving_only=True):
        super().__init__(zones, rule, scale)
        self.near_px = near_px
        self.near_heights = near_heights        # when set, "near" is this many person heights instead of near_px pixels
        self.moving_only = moving_only          # False: a person beside a parked vehicle counts too
        self.vehicles = {}
        self._history = deque()                 # (seconds, [(x1, y1, x2, y2)]) of the vehicles, over the last second or so
        self._fast_last = []                    # vehicles measured as moving in the last frame
        self._origin = {}                       # person track id -> (foot x, foot y) where it was first seen

    def _speeds(self, seconds, boxes):
        """Each vehicle's speed in its own widths a second, or None when it cannot be told. The vehicle tracker follows by
        overlap, which a vehicle at a few frames a second leaves behind, so its id says nothing about motion; vehicles are
        matched by place and size instead.

        Measured over about a second, against the nearest vehicle of about its size then (the slowest reading over the
        frames 0.6 to 1.3 seconds back, as the detector misses a vehicle now and then): a parked vehicle's box wobbles by
        a few pixels from frame to frame, which over one frame reads as slow driving but does not add up over a second. A
        vehicle too fast to be matched a second later is judged on the last frame alone, and only when it is clearly fast
        and nothing of its size stood where it is now a second ago (so a parked vehicle the detector missed for a frame and
        then matched to its neighbour is not taken for a moving one)."""
        history = self._history
        history.append((seconds, list(boxes)))
        while history and seconds - history[0][0] > SPEED_WINDOW + 0.5:
            history.popleft()
        last = history[-2] if len(history) >= 2 else None
        # every frame from 0.6 to 1.3 seconds back: the detector misses a vehicle now and then, so one of them may lack it
        earlier = [h for h in history if SPEED_WINDOW * 0.6 <= seconds - h[0] <= SPEED_WINDOW + 0.3]
        recent_frames = [h for h in history if 0.3 <= seconds - h[0] < SPEED_WINDOW * 0.6]
        speeds = []
        for b in boxes:
            w = max(1.0, b[2] - b[0])
            found = [v for v in (self._nearest(b, h, seconds, reach=1.6 * w * (seconds - h[0])) for h in earlier) if v is not None]
            steady = min(found) if found else None      # if it stood about here in any of them, it is not driving
            if steady is None and any(self._nearest(b, h, seconds, reach=0.15 * w) is not None for h in list(history)[:-1]):
                steady = 0.0                            # too soon to say over a second, but it stood just here a moment ago
            if steady is not None and steady >= VEHICLE_MOVING_WIDTHS:
                # cross-check over the last half second: a parked vehicle the detector missed for a whole second is matched to
                # a neighbour then, but it stood still just now
                recent = [v for v in (self._nearest(b, h, seconds, reach=1.6 * w * (seconds - h[0])) for h in recent_frames) if v is not None]
                if recent and min(recent) < VEHICLE_MOVING_WIDTHS / 2:
                    steady = min(recent)
            if steady is not None:
                speeds.append(steady)
                continue
            quick = self._nearest(b, last, seconds, reach=1.6 * w)
            speeds.append(quick if quick is not None and quick >= VEHICLE_FAST_WIDTHS else None)
        return speeds

    @staticmethod
    def _nearest(b, frame, seconds, reach):
        """Widths a second from `b` to the nearest vehicle of about its size in `frame` (seconds, boxes), within `reach` px."""
        if frame is None or seconds <= frame[0]:
            return None
        w = max(1.0, b[2] - b[0])
        best = None
        for q in frame[1]:
            d = math.hypot((b[0] + b[2] - q[0] - q[2]) / 2, (b[1] + b[3] - q[1] - q[3]) / 2)
            if d <= reach and 0.7 <= (q[2] - q[0]) / w <= 1.4 and (best is None or d < best):
                best = d
        return None if best is None else best / w / (seconds - frame[0])

    def update(self, seconds, tracks):
        """The alert is on the person; it carries `distance` (pixels, box to box) and the vehicle's id."""
        info, events = {}, []
        vehicles = [t for t in tracks if kind_of(int(t[0])) == 'vehicle']
        moving, fast_now = [], []
        speeds = self._speeds(seconds, [t[1:5] for t in vehicles])
        for (tid, x1, y1, x2, y2, conf), speed in zip(vehicles, speeds):
            trail = self.vehicles.setdefault(int(tid), _Watch())
            trail.last_seen = seconds
            trail.trail.add(seconds, _foot(x1, y1, x2, y2), y2 - y1)
            box = (x1, y1, x2, y2)
            fast = speed is not None and speed >= VEHICLE_MOVING_WIDTHS
            if fast:
                fast_now.append(box)
            # Measured moving in this frame and the last, about here: a parked vehicle the detector sees only now and then
            # can measure as moving once (matched to a neighbour), but a vehicle that is driving is seen frame after frame.
            confirmed = fast and any(math.hypot((x1 + x2 - q[0] - q[2]) / 2, (y1 + y2 - q[1] - q[3]) / 2) <= 1.6 * max(1.0, x2 - x1)
                                     for q in self._fast_last)
            if not self.moving_only or trail.trail.moved(seconds) >= MOVING_PX * self.scale or confirmed:
                moving.append((int(tid), box))
            info[int(tid)] = _info()
        self._fast_last = fast_now
        for tid, x1, y1, x2, y2, conf in tracks:
            tid = int(tid)
            if kind_of(tid) != 'person':
                continue
            st = self.state.setdefault(tid, _Watch())
            st.last_seen = seconds
            foot = _foot(x1, y1, x2, y2)
            origin = self._origin.setdefault(tid, foot)
            st.extra = max(st.extra, math.hypot(foot[0] - origin[0], foot[1] - origin[1]))     # the furthest it has been from there
            zone = _in_zones(self.zones, foot)
            nearest = None
            if zone is not None and st.extra >= PERSON_MOVE_HEIGHTS * (y2 - y1):
                reach = self.near_heights * (y2 - y1) if self.near_heights else self.near_px * self.scale
                for vid, box in moving:
                    gap = _gap((x1, y1, x2, y2), box)
                    if gap <= reach and (nearest is None or gap < nearest[0]):
                        nearest = (gap, vid)
            if self._hold(st, seconds, nearest is not None, conf):
                events.append(self._event(tid, seconds, zone, st, distance=round(nearest[0], 1), other=nearest[1] % VEHICLE_ID_OFFSET))
            info[tid] = _info(flagged=st.flagged and nearest is not None, zone=zone.id if zone else None)
        for tid in [t for t in self._origin if t not in self.state]:
            del self._origin[tid]
        self._forget(seconds)
        for vid, st in list(self.vehicles.items()):
            if seconds - st.last_seen > FORGET_AFTER_SECONDS:
                del self.vehicles[vid]
        return info, events


# ── too few people ──────────────────────────────────────────────────────────────────────────────────────────────────
class CountBelowRule(CrowdRule):
    """The crowd rule turned round: a zone with fewer than `limit` people breaches. `lone` ignores an empty zone (a lone
    worker is one person where a team is needed); without it an empty zone breaches too (a post nobody is at)."""

    def __init__(self, zones, rule, limit, scale=1.0, subject='person', kind='fewer', lone=True):
        super().__init__(zones, rule, limit, scale, subject, kind)
        self.lone = lone

    def breached(self, n):
        return 0 < n < self.limit if self.lone else n < self.limit


# ── lines: wrong way, tailgating ────────────────────────────────────────────────────────────────────────────────────
class WrongWayRule(LineRule):
    """A crossing alerts only when it is NOT in `allowed` (1 right of the line as drawn from its first to its last point, -1 left)."""

    def __init__(self, lines, rule, allowed, scale=1.0, subject='person', kind='wrongway'):
        super().__init__(lines, rule, scale=scale, subject=subject, kind=kind)
        self.allowed = allowed

    def update(self, seconds, tracks):
        info, events = super().update(seconds, tracks)
        kept = [e for e in events if e['type'] != 'alert' or e['direction'] != self.allowed]
        self.alert_count -= len(events) - len(kept)          # the crossings the right way were counted by LineRule; take them back
        return info, kept


class TailgateRule(LineRule):
    """A crossing alerts when another track crossed the same line the same way within `gap_seconds` before it."""

    def __init__(self, lines, rule, gap_seconds=3.0, scale=1.0, subject='person', kind='tailgate'):
        super().__init__(lines, rule, scale=scale, subject=subject, kind=kind)
        self.gap_seconds = gap_seconds
        self.recent = {}                                # (line id, direction) -> [(seconds, track id)]

    def update(self, seconds, tracks):
        info, events = super().update(seconds, tracks)
        kept = []
        for e in events:
            if e['type'] != 'alert':
                kept.append(e)
                continue
            key = (e['zone_id'], e['direction'])
            trail = [(t, i) for t, i in self.recent.get(key, []) if seconds - t <= self.gap_seconds]
            follows = next((i for t, i in reversed(trail) if i != e['id']), None)
            self.recent[key] = trail + [(seconds, e['id'])]
            if follows is None:
                self.alert_count -= 1
                continue
            e['gap'] = round(seconds - max(t for t, i in trail if i == follows), 1)
            e['other'] = follows
            kept.append(e)
        return info, kept


# ── speed ───────────────────────────────────────────────────────────────────────────────────────────────────────────
class SpeedingRule(_SustainedRule):
    """A vehicle goes faster than the limit for the rule's time. Speed is ground speed: how far its feet moved, in metres.

    The picture is not one scale. A car near the camera is big and a car far away is small, so the same pixels a second mean
    a slow car near the bottom of the picture and a fast one near the top. The rule learns the scale from the vehicles it sees:
    a vehicle's box is taller the lower its feet are (height = a x row + b), and a typical car is SPEED_CAR_HEIGHT_M tall, so
    metres a pixel at any row = that height / the box height there. Parked cars are enough to learn it. Until it has seen
    enough vehicles at different distances (or when the picture has no depth, as seen from straight above), the one scale of the
    rule is used: `metres_per_px`, the rule's "metres across the picture" over the picture width."""
    kind = 'speeding'
    subject = 'vehicle'

    def __init__(self, zones, rule, limit_kmh, metres_per_px, scale=1.0):
        super().__init__(zones, rule, scale)
        self.limit_kmh, self.metres_per_px = limit_kmh, metres_per_px
        self._seen = {}                  # track id -> (feet row, box height, last seconds): the latest of each vehicle seen
        self._ground = None              # (a, b): box height = a x feet row + b, once learned
        self._fitted = None              # when it was last worked out

    @property
    def calibrated(self):
        return self._ground is not None

    def _metres_at(self, row):
        a, b = self._ground
        return SPEED_CAR_HEIGHT_M / max(SPEED_MIN_HEIGHT_PX * self.scale, a * row + b)

    def _learn(self, seconds, tracks):
        for tid, x1, y1, x2, y2, conf in tracks:
            if conf >= SPEED_CAL_CONF and y2 - y1 >= SPEED_MIN_HEIGHT_PX * self.scale:
                self._seen[int(tid)] = (float(y2), float(y2 - y1), seconds)
        for tid in [t for t, v in self._seen.items() if seconds - v[2] > SPEED_CAL_KEEP_SECONDS]:
            del self._seen[tid]
        if self._fitted is not None and seconds - self._fitted < SPEED_CAL_EVERY:
            return
        self._fitted = seconds
        pts = np.array([(v[0], v[1]) for v in self._seen.values()], dtype=float)
        if len(pts) < SPEED_CAL_MIN_VEHICLES:
            return
        for _ in range(3):                                   # a line through (row, height), leaving out what is far off it
            if len(pts) < SPEED_CAL_MIN_VEHICLES:
                self._ground = None
                return
            if float(np.ptp(pts[:, 0])) < 1.0:                    # every vehicle on one row: no line to fit
                self._ground = None
                return
            a, b = np.polyfit(pts[:, 0], pts[:, 1], 1)
            off = np.abs(pts[:, 1] - (a * pts[:, 0] + b))
            keep = off <= max(3.0, 2.5 * float(np.median(off)))
            if keep.all():
                break
            pts = pts[keep]
        rows, heights = pts[:, 0], pts[:, 1]
        # The vehicles must be at different distances (feet rows well apart, heights clearly different), and nearer must be taller.
        spread_ok = rows.max() - rows.min() >= 1.2 * float(np.median(heights)) and heights.max() >= SPEED_CAL_DEPTH * heights.min()
        self._ground = (float(a), float(b)) if spread_ok and a > 0 else None

    def update(self, seconds, tracks):
        """The alert carries `speed` (km/h) and `limit`; `ground` says whether the speed is in ground metres learned from the
        vehicles in view (the usual case) or from the one scale of the rule."""
        info, events = {}, []
        self._learn(seconds, tracks)
        ground = self._ground is not None
        for tid, x1, y1, x2, y2, conf in tracks:
            tid = int(tid)
            st = self.state.setdefault(tid, _Watch())
            st.last_seen = seconds
            foot = _foot(x1, y1, x2, y2)
            zone = _in_zones(self.zones, foot)
            if zone is not None:
                st.trail.add(seconds, foot, y2 - y1)
            measured = st.trail.speed(seconds, metres_at=self._metres_at if ground else None) if zone is not None else None
            kmh = (measured[0] * (1.0 if ground else self.metres_per_px) * 3.6) if measured else 0.0
            if self._hold(st, seconds, kmh > self.limit_kmh, conf):
                events.append(self._event(tid, seconds, zone, st, speed=round(kmh, 1), limit=self.limit_kmh, ground=ground))
            info[tid] = _info(flagged=st.flagged and kmh > self.limit_kmh, zone=zone.id if zone else None)
        self._forget(seconds)
        return info, events


class RunningRule(_SustainedRule):
    kind = 'running'
    subject = 'person'

    def __init__(self, zones, rule, body_heights=RUN_BODY_HEIGHTS, scale=1.0):
        super().__init__(zones, rule, scale)
        self.body_heights = body_heights

    def update(self, seconds, tracks):
        """Pace in body heights a second, so a near and a far runner read alike. A walking person is about 0.8."""
        info, events = {}, []
        for tid, x1, y1, x2, y2, conf in tracks:
            tid = int(tid)
            st = self.state.setdefault(tid, _Watch())
            st.last_seen = seconds
            foot = _foot(x1, y1, x2, y2)
            zone = _in_zones(self.zones, foot)
            st.trail.add(seconds, foot, y2 - y1)
            measured = st.trail.speed(seconds) if zone is not None else None
            pace = measured[0] / measured[1] if measured and measured[1] > 0 else 0.0
            fast = pace >= self.body_heights
            if self._hold(st, seconds, fast, conf):
                events.append(self._event(tid, seconds, zone, st, speed=round(pace, 2), limit=self.body_heights))
            info[tid] = _info(flagged=st.flagged and fast, zone=zone.id if zone else None)
        self._forget(seconds)
        return info, events


# ── a left-behind object ────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class _Object:
    anchor: tuple = None
    since: float = 0.0
    attended: bool = False          # a person was seen with it at some point: something was left, not just "was there"
    flagged: bool = False
    last_alert: float = None
    alerts: int = 0
    frames: int = 0
    peak: float = 0.0
    last_seen: float = 0.0


class AbandonedRule:
    kind = 'abandoned'
    subject = 'any'

    def __init__(self, zones, rule, owner_px=OWNER_PX, scale=1.0):
        self.zones, self.rule, self.scale, self.owner_px = zones, rule, scale, owner_px
        self.state, self.alert_count, self.suppressed_count = {}, 0, 0

    @property
    def watch_points(self):
        return np.concatenate([z.points for z in self.zones])

    def update(self, seconds, tracks):
        """An object counts as left when it has been near a person, stays still for the rule's time (box moves no more than a
        few pixels), and nobody has been within `owner_px` of it since. The alert is on the object."""
        info, events = {}, []
        rule = self.rule
        people = [t[1:5] for t in tracks if kind_of(int(t[0])) == 'person']
        wobble = OBJECT_WOBBLE_PX * self.scale
        for tid, x1, y1, x2, y2, conf in tracks:
            tid = int(tid)
            if kind_of(tid) != 'object':
                continue
            box = (x1, y1, x2, y2)
            foot = _foot(*box)
            zone = _in_zones(self.zones, foot)
            st = self.state.setdefault(tid, _Object())
            st.last_seen, st.peak = seconds, max(st.peak, float(conf))
            attended = any(_gap(box, p) <= self.owner_px * self.scale for p in people)
            if zone is None:
                info[tid] = _info()
                continue
            st.attended = st.attended or attended
            if st.anchor is None or math.dist(foot, st.anchor) > wobble or attended:
                if st.flagged and not attended:
                    pass
                st.anchor, st.since, st.frames = foot, seconds, 0
                st.flagged = st.flagged and not attended
            st.frames += 1
            left_for = seconds - st.since
            ready = (st.attended and not attended and left_for >= rule.dwell_seconds and st.frames >= rule.min_frames
                     and st.peak >= rule.min_confidence)
            again = st.flagged and st.alerts and rule.repeat_seconds > 0 and seconds - st.last_alert >= rule.repeat_seconds
            if ready and (not st.flagged or again):
                st.flagged = True
                st.alerts += 1
                st.last_alert = seconds
                self.alert_count += 1
                events.append(dict(type='alert', id=tid, seconds=seconds, zone_id=zone.id, zone_name=zone.name,
                                   confidence=round(st.peak, 3), reentry=st.alerts > 1, dwell=round(left_for, 2),
                                   frames=st.frames, moved=0.0))
            info[tid] = _info(flagged=st.flagged, zone=zone.id)
        for tid, st in list(self.state.items()):
            if seconds - st.last_seen > FORGET_AFTER_SECONDS:
                del self.state[tid]
        return info, events


# ── a phone held up ─────────────────────────────────────────────────────────────────────────────────────────────────
class PhoneRule(_SustainedRule):
    """A person in a zone using a phone. What can be seen of a phone depends on the scene (scene.py), which the camera runner
    sets on `self.scene` before each update, together with `self.cues`: {person track id: (posture, [lights])} from phonecues.py.

      day, night-lit   the phone object at the person (sure enough) -> phone use
                       a weaker phone object with a call or texting posture -> phone use
      night-lit, dark  a screen's light at the hands or face -> phone use
      any              a flashlight-like light at the hands -> possible phone use (a work torch looks the same)
      any              a hand held at the ear (call posture) without a phone seen -> possible phone use (radios are held there too)
      night-ir         an infrared picture shows little of a screen: a screen's light there is only possible phone use

    An alert says `level`: 'confirmed' when any sure sign was seen during the time held, else 'possible' (to be verified by a
    person), and `cue`, the strongest sign seen."""
    kind = 'phone'
    subject = 'any'

    def __init__(self, zones, rule, phone_confidence=PHONE_CONFIDENCE, scale=1.0):
        super().__init__(zones, rule, scale)
        self.phone_confidence = max(PHONE_FLOOR, float(phone_confidence))
        self.scene = None
        self.cues = {}
        self._last_seconds = None
        self._gap = 0.0

    def in_zone(self, box):
        """The zone a person box is in (by the feet, or by the middle when the feet are cut off), else None. The camera runner
        uses it to look for posture and lights only on people a phone rule cares about."""
        x1, y1, x2, y2 = box
        return _in_zones(self.zones, _foot(x1, y1, x2, y2)) or _in_zones(self.zones, ((x1 + x2) / 2, (y1 + y2) / 2))

    def _signs(self, tid, box, phones, seconds):
        """[(level, cue, confidence)] for one person in this frame, and the zone a phone in their hands is in."""
        x1, y1, x2, y2 = box
        width, height = x2 - x1, y2 - y1
        cue = self.cues.get(tid, (None, []))
        pose, lights = cue[0], cue[1]
        wrists, reach = (cue[2], cue[3]) if len(cue) > 3 else ([], 0.0)    # wrist points and shoulder width, when pose saw them
        st = self.state[tid]
        if pose == 'binoculars':
            st.binoculars_until = seconds + PHONE_BINOCULARS_SECONDS
        night = self.scene in ('night-lit', 'night-dark', 'night-ir')
        signs, zone = [], None
        for _, px1, py1, px2, py2, pconf in phones:
            cx, cy = (px1 + px2) / 2, (py1 + py2) / 2
            if x1 - PHONE_PAD * width <= cx <= x2 + PHONE_PAD * width and y1 - PHONE_PAD * height <= cy <= y2:
                zone = zone or _in_zones(self.zones, (cx, cy))
                if seconds < st.binoculars_until:
                    continue          # binoculars at the face score as a phone up to 0.71 (measured): a phone object is not
                                      # trusted while the binoculars posture was seen; a phone's light at night still counts
                if wrists and min(math.hypot(cx - wx, cy - wy) for wx, wy in wrists) > PHONE_WRIST_REACH * reach:
                    continue          # not in a hand: binoculars or a radio hanging on the chest
                if pconf >= self.phone_confidence:
                    signs.append(('confirmed', 'phone', pconf))
                elif pose in ('call', 'texting'):
                    signs.append(('confirmed', f'phone and {pose} posture', pconf))
        for light in lights:
            if light.kind == 'screen' and self.scene in ('night-lit', 'night-dark'):
                signs.append(('confirmed', 'screen light', light.score))
            elif light.kind == 'screen' and night:
                signs.append(('possible', 'screen light (infrared camera)', light.score))
            elif light.kind == 'flashlight':
                signs.append(('possible', 'flashlight', light.score))
        if pose == 'call' and not signs:
            signs.append(('possible', 'hand at ear', 0.5))
        return signs, zone

    def update(self, seconds, tracks):
        """A phone counts when its centre is inside a person's box (a little beyond it at the sides and top), from the head down
        to the feet. A sign seen within the hold time still counts, because phones and their lights are small and flicker; the
        hold stretches with the time between analysed frames, so a slow camera does not lose every sign between two frames."""
        info, events = {}, []
        if self._last_seconds is not None and seconds > self._last_seconds:
            self._gap = seconds - self._last_seconds
        self._last_seconds = seconds
        hold = max(PHONE_HOLD_SECONDS, 2.2 * self._gap)     # one missed frame between two signs still holds
        phones = [t for t in tracks if kind_of(int(t[0])) == 'phone' and t[5] >= PHONE_FLOOR]
        for tid, x1, y1, x2, y2, conf in tracks:
            tid = int(tid)
            if kind_of(tid) != 'person':
                continue
            st = self.state.setdefault(tid, _Watch())
            st.last_seen = seconds
            box = (x1, y1, x2, y2)
            zone = _in_zones(self.zones, _foot(x1, y1, x2, y2))
            signs, phone_zone = self._signs(tid, box, phones, seconds)
            if signs:
                # Feet cut off at the picture's edge are outside a zone drawn a little short of it: the phone in the zone counts too.
                zone = zone or phone_zone or self.in_zone(box)
                if not st.extra or seconds - st.extra > hold:
                    st.level, st.cue, st.cue_conf = None, None, 0.0          # a new spell of phone use
                    st.signs, st.first_sign = 0, seconds
                st.extra = seconds
                st.signs += 1
                for level, cue, sconf in signs:
                    better = (level == 'confirmed' and st.level != 'confirmed') or (level == st.level and sconf > st.cue_conf) or st.level is None
                    if better:
                        st.level, st.cue, st.cue_conf = level, cue, float(sconf)
            # A hand at the ear with no phone seen is weak evidence and pose flickers on hidden hands (binoculars, a helmet
            # strap): it must be seen on every frame of the time asked, with no carry-over between frames.
            carry = 0.0 if st.cue == 'hand at ear' else hold
            holding = zone is not None and st.extra > 0 and seconds - st.extra <= carry and st.signs >= PHONE_MIN_SIGNS
            if holding and st.since is None:
                st.since = st.first_sign                  # the time asked counts from the first sign, not the second
            if self._hold(st, seconds, holding, conf):
                events.append(self._event(tid, seconds, zone, st, level=st.level or 'possible', cue=st.cue or 'phone',
                                          scene=self.scene or 'unknown'))
            info[tid] = _info(flagged=st.flagged and holding, zone=zone.id if zone else None)
        self._forget(seconds)
        return info, events


# ── two objects colliding ───────────────────────────────────────────────────────────────────────────────────────────
COLLIDE_TOUCH = 0.05            # boxes this close, in the smaller one's widths, are touching (0: they meet or overlap)
COLLIDE_NEAR = 0.5              # this close and closing in: about to touch (the detector may see the two as one box next);
                                # at a low frame rate, also any gap they would close within three frames
COLLIDE_SAME_GROUND = 0.35      # bottom edges this close, in the taller one's heights: standing on the same patch of ground
COLLIDE_CLOSING = 0.3           # the gap shrank at least this many widths (of the smaller one) a second just before
COLLIDE_MOVING = 0.15           # and at least one of them moved this many of its own widths a second
COLLIDE_WINDOW = 1.0            # seconds looked back over for closing in and moving
COLLIDE_GROWTH = 1.6            # the same object looks at most this many times bigger or smaller half a second apart; more over longer
COLLIDE_GROWTH_MAX = 2.5        # time (a vehicle driving at the camera), never past this
COLLIDE_IMPACT = 0.25           # the striker still moved this many of its widths a second just before contact: a forklift
                                # easing up to a truck to load has slowed to a crawl by then, a crash has not
COLLIDE_KNOCKED = 0.5           # a struck object that stood still and is then shoved this many of its widths away, or a
COLLIDE_FELL = 0.6              # struck person whose box drops to this share of its height (down), is a crash even if the
                                # striker drives on (a hit-and-run)
NEAR_MISS_GROUND = 0.7          # the near-miss rule: passing close at slightly different depths is what a near miss is, so the
                                # same-ground test allows this many heights of the SMALLER of the two (a big forklift in front
                                # must not pair with a small worker or truck far behind it); a fast pass within COLLIDE_NEAR
                                # widths counts without touching, and between two vehicles both must be moving (driving past
                                # a parked vehicle, or a stack of crates the detector calls one, is not a near miss)
COLLIDE_MIN_PX = 24             # objects narrower than this (far off) are too small to judge a collision on
COLLIDE_MERGED = 0.7            # one box covering this much of each of two vehicles about to touch: the detector merged them
COLLIDE_SETTLE = 1.0            # after contact, wait this long, then watch this long again (COLLIDE_SETTLE) whether the
COLLIDE_STAYED = 0.6            # striker is still there: a box covering this much of where it hit, in at least half the frames.
COLLIDE_TOGETHER_GAP = 0.25     # two vehicles that hit and are still this close (in the smaller one's widths) at the place of the impact...
COLLIDE_TOGETHER_SHARE = 0.75   # ...in this share of the frames afterwards: a crash even if the striker backs off. In a pass they are well apart.
                                # A crash stops it; in a near miss whose boxes only touched in the picture it drives on.


def _cover(q, box):
    """How much of `box` the box `q` covers (0 to 1)."""
    w = max(0.0, min(q[2], box[2]) - max(q[0], box[0]))
    h = max(0.0, min(q[3], box[3]) - max(q[1], box[1]))
    return w * h / max(1.0, (box[2] - box[0]) * (box[3] - box[1]))


def _merged(q, a, b):
    """Whether box `q` is the detector seeing vehicles `a` and `b` (as they were just before) as one: it covers most of each,
    or, when they moved on a lot since (a low frame rate), it spans the gap they were closing and is much wider than either."""
    if _cover(q, a) >= COLLIDE_MERGED and _cover(q, b) >= COLLIDE_MERGED:
        return True
    left, right = (a, b) if a[0] + a[2] <= b[0] + b[2] else (b, a)
    span = (min(left[2], right[0]), max(left[1], right[1]), max(left[2], right[0]), min(left[3], right[3]))   # the gap between them
    return (q[0] <= span[0] and q[2] >= span[2] and q[1] <= (span[1] + span[3]) / 2 <= q[3]
            and q[2] - q[0] >= 1.3 * max(a[2] - a[0], b[2] - b[0]) and _cover(q, a) > 0.3 and _cover(q, b) > 0.3)


class CollisionRule(_SustainedRule):
    """Two objects collide: their boxes touch, they stand on the same patch of ground (their bottom edges are at about the same
    height in the picture: from one camera a vehicle passing behind another overlaps it too), in the second before they
    were closing in fast while at least one of them was moving, and afterwards the one that struck stays where it hit.

      - Two vehicles parked side by side, or driving along side by side, never close in and do not count.
      - Two vehicles about to touch that the detector then sees as one box (it often does at the moment of impact) count as
        touching.
      - A person and a vehicle count only when the vehicle is the one moving: a person walking up to a parked vehicle is not
        struck by it. Two people bumping is not this rule.
      - A near miss, where the boxes touch only in the picture as one passes in front of the other, is told apart by what
        follows: the striker drives on. So the alert comes about two seconds after contact.
      - One crash is one alert: contacts where a crash is already being judged or was reported (the people who come to help,
        the wreck settling) do not alert again until the repeat time.

    `with_people`: people count as objects too (a person struck by a vehicle); otherwise vehicles only. The alert is on the
    faster of the two, boxed round both. Objects are matched across frames by place and size, not by tracker id: the vehicle
    tracker follows by overlap, which a vehicle at a few frames a second leaves behind."""
    kind = 'collision'

    def __init__(self, zones, rule, scale=1.0, with_people=True, near_miss=False):
        super().__init__(zones, rule, scale)
        self.subject = 'any' if with_people else 'vehicle'
        self.with_people = with_people
        # near_miss: alert on the contacts judged NOT to be crashes instead (they met in the picture at speed, and the striker
        # drove on and nothing was knocked): the near-miss rule. Everything else is the same.
        self.near_miss = near_miss
        if near_miss:
            self.kind = 'nearmiss'
            # A close pass that ends in a crash a moment later is the crash's, not a near miss: the crash judgement runs
            # alongside, and a pass is reported only once no crash was found where and when it happened.
            self._crashes = CollisionRule(zones, rule, scale, with_people, near_miss=False)
            self._crash_log = []        # (seconds, box round both) of crashes the crash judgement found
        self._history = deque()             # (seconds, [(track id, kind, box)]) over the last second or so
        self._near = {}                     # pair -> (seconds, box a, box b, contact details) for pairs about to touch
        self._pending = []                  # contacts being judged: dicts with t0, striker box and kind, frames seen, kept
        self._incidents = []                # (seconds, box round both) of contacts judged or being judged
        self._last_frame = None             # when the previous frame came: the time between frames sets how far ahead to look

    @staticmethod
    def _options(box, kind, frame, reach, rivals=(), grow=1.6):
        """The boxes in `frame` (seconds, items) of the same kind and about the same size within reach of `box`: [(distance, box)].
        A box that one of `rivals` (the other objects there now) is nearer to is theirs, not this one's: a one-frame ghost box
        must not take over where a vehicle that is still there was a moment ago, and look as if it moved fast."""
        def dist(p, q):
            return math.hypot((p[0] + p[2] - q[0] - q[2]) / 2, (p[1] + p[3] - q[1] - q[3]) / 2)
        w = max(1.0, box[2] - box[0])
        out = []
        for _, k, q in frame[1]:
            if k != kind or not 1.0 / grow <= (q[2] - q[0]) / w <= grow:
                continue
            d = dist(box, q)
            if d > reach * w + 4:
                continue
            if any(r is not box and 0.6 <= (r[2] - r[0]) / max(1.0, q[2] - q[0]) <= 1.6 and dist(r, q) < d for r in rivals):
                continue
            out.append((d, q))
        return out

    @classmethod
    def _match(cls, box, kind, frame, reach=2.0 * COLLIDE_WINDOW):
        """The box in `frame` of the same kind and about the same size nearest to `box`, or None."""
        return min(cls._options(box, kind, frame, reach), default=None, key=lambda o: o[0])

    @staticmethod
    def _growth(dt):
        """How much bigger or smaller (as a factor) the same object may look dt seconds apart. A vehicle driving at the camera
        grows about 1.9 times in a second (a van seen head on), so the limit widens with the time looked back: 1.6 up to half a
        second, then 1.6 for every further half second, never past 2.5 (a different object of that size is not the same one)."""
        return min(COLLIDE_GROWTH_MAX, COLLIDE_GROWTH ** max(1.0, dt / 0.5))

    @classmethod
    def _match_pair(cls, a, ka, b, kb, frame, reach, now=(), dt=None):
        """Where `a` and `b` were in `frame`: two different boxes, the pairing that moved them least (at a low frame rate the
        nearest box to a moving vehicle may be the one it is about to hit), or (None, None). `dt`: seconds since `frame`, which
        sets how much the size of an object may have changed."""
        best = (None, None)
        rivals_a = [q for k, q in now if k == ka and q is not a]
        rivals_b = [q for k, q in now if k == kb and q is not b]
        grow = COLLIDE_GROWTH if dt is None else cls._growth(dt)
        for oa in cls._options(a, ka, frame, reach, rivals_a, grow):
            for ob in cls._options(b, kb, frame, reach, rivals_b, grow):
                if oa[1] != ob[1] and (best[0] is None or oa[0] + ob[0] < best[0][0] + best[1][0]):
                    best = (oa, ob)
        return best

    def _impact(self, sbox, sk, obox, ok_, seconds, step, now=()):
        """How fast the striker was moving just before now, in its own widths a second: over the last frame or so (about
        half a second at most). Falls back to a big number when there is no recent frame to tell."""
        late = next((h for h in reversed(self._history) if min(0.3, 0.9 * step) <= seconds - h[0] <= max(0.7, 1.5 * step)), None)
        if late is None:
            return float('inf')
        dt = seconds - late[0]
        ms, _ = self._match_pair(sbox, sk, obox, ok_, late, max(2.0 * COLLIDE_WINDOW, 2.0 * dt), now, dt)
        return float('inf') if ms is None else ms[0] / max(1.0, sbox[2] - sbox[0]) / dt

    @staticmethod
    def _knocked(box, kind, items, age):
        """Whether a struck object that stood still was knocked: no longer where it was, and a box of its kind and size has
        been shoved at least COLLIDE_KNOCKED widths away; or, for a person, the box near its place dropped to COLLIDE_FELL of
        its height (knocked down)."""
        w, h = max(1.0, box[2] - box[0]), max(1.0, box[3] - box[1])
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        same = [q for _, k, q, _ in items if k == kind]
        if kind == 'person' and any(abs((q[0] + q[2]) / 2 - cx) <= w * 1.5 and q[3] - q[1] <= COLLIDE_FELL * h and q[3] >= box[3] - 0.3 * h
                                    for q in same):
            return True
        if kind == 'person' or any(_cover(q, box) >= COLLIDE_STAYED for q in same):
            return False                                                # a person walking off is not knocked; still there
        return any(0.6 <= (q[2] - q[0]) / w <= 1.6 and COLLIDE_KNOCKED * w <= math.hypot((q[0] + q[2]) / 2 - cx, (q[1] + q[3]) / 2 - cy)
                   <= w * (1.0 + 2.0 * age) for q in same)

    def _known(self, seconds, union, pair=None):
        """A contact here, or between the same two, is part of an incident already being judged or reported."""
        repeat = max(self.rule.repeat_seconds, 3 * COLLIDE_SETTLE)
        return any(seconds - t <= repeat and ((_cover(u, union) > 0.3 or _cover(union, u) > 0.3) or (pair is not None and pr == pair))
                   for t, u, pr in self._incidents)

    def update(self, seconds, tracks):
        info, events = {}, []
        if self.near_miss:
            _, crashes = self._crashes.update(seconds, tracks)
            self._crash_log = [(t, u) for t, u in self._crash_log if seconds - t <= 30.0] + \
                [(e['contact_seconds'], e['box_px']) for e in crashes]
        kinds = ('person', 'vehicle') if self.with_people else ('vehicle',)
        items = [(int(t[0]), kind_of(int(t[0])), tuple(float(v) for v in t[1:5]), float(t[5])) for t in tracks if kind_of(int(t[0])) in kinds]
        step = min(2.0, seconds - self._last_frame) if self._last_frame is not None and seconds > self._last_frame else 0.125
        self._last_frame = seconds
        then = next((h for h in self._history if COLLIDE_WINDOW * 0.5 <= seconds - h[0] <= max(COLLIDE_WINDOW + 0.4, 1.5 * step)), None)
        self._history.append((seconds, [(tid, k, box) for tid, k, box, _ in items]))
        while self._history and seconds - self._history[0][0] > max(COLLIDE_WINDOW + 0.6, 1.5 * step + 0.2):
            self._history.popleft()
        for tid, _, _, _ in items:
            info[tid] = _info()
        contacts = []
        current = [(k, box) for _, k, box, _ in items]          # what is there now: an earlier box nearer one of these is theirs
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                (ta, ka, a, ca), (tb, kb, b, cb) = items[i], items[j]
                if ka == 'person' and kb == 'person':
                    continue                                            # two people bumping is not what this rule is for
                narrow = max(1.0, min(a[2] - a[0], b[2] - b[0]))
                if narrow < COLLIDE_MIN_PX * self.scale:
                    continue                                            # too far off to judge
                gap = _gap(a, b)
                if gap > max(COLLIDE_NEAR, 4.0 * step) * narrow:                # a loose first cut; the real one is below
                    continue
                ground = NEAR_MISS_GROUND * min(a[3] - a[1], b[3] - b[1]) if self.near_miss else COLLIDE_SAME_GROUND * max(a[3] - a[1], b[3] - b[1])
                if abs(a[3] - b[3]) > ground:
                    continue                                            # one is behind the other, not beside it
                foot = ((min(a[0], b[0]) + max(a[2], b[2])) / 2, max(a[3], b[3]))
                zone = _in_zones(self.zones, foot) or _in_zones(self.zones, _foot(*a)) or _in_zones(self.zones, _foot(*b))
                if zone is None or then is None:
                    continue
                dt = seconds - then[0]
                ma, mb = self._match_pair(a, ka, b, kb, then, max(2.0 * COLLIDE_WINDOW, 2.0 * dt), current, dt)
                if ma is None or mb is None:
                    continue
                closing = (_gap(ma[1], mb[1]) - gap) / narrow / dt
                speed_a = ma[0] / max(1.0, a[2] - a[0]) / dt
                speed_b = mb[0] / max(1.0, b[2] - b[0]) / dt
                if closing < COLLIDE_CLOSING or max(speed_a, speed_b) < COLLIDE_MOVING:
                    continue
                if 'person' in (ka, kb) and (speed_b if ka == 'person' else speed_a) < COLLIDE_MOVING:
                    continue                                            # a person walking into a vehicle that stands still
                if self.near_miss and ka == kb == 'vehicle' and min(speed_a, speed_b) < COLLIDE_MOVING:
                    continue                                            # passing something parked or static: not a near miss
                a_struck = speed_a >= speed_b if ka == kb else ka == 'vehicle'     # between a person and a vehicle: the vehicle
                (sid, sk, sbox), (oid, ok_, obox) = ((ta, ka, a), (tb, kb, b)) if a_struck else ((tb, kb, b), (ta, ka, a))
                if self._impact(sbox, sk, obox, ok_, seconds, step, current) < COLLIDE_IMPACT:
                    continue                                            # creeping up to it, as to load or park: not a crash
                hit = dict(zone=zone, conf=min(ca, cb), gap=round(gap, 1), striker=(sid, sk, sbox), other=oid,
                           other_kind=ok_, other_box=obox, other_still=(speed_b if a_struck else speed_a) < COLLIDE_MOVING,
                           union=(min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])), a=a, b=b)
                if gap <= COLLIDE_TOUCH * narrow or (self.near_miss and gap <= COLLIDE_NEAR * narrow):
                    contacts.append(hit)
                elif ka == kb == 'vehicle' and gap <= max(COLLIDE_NEAR, closing * 3 * step) * narrow:   # touching within 3 frames
                    self._near[(min(ta, tb), max(ta, tb))] = (seconds, hit)
        # two vehicles about to touch that the detector now sees as one box
        for key, (t, hit) in list(self._near.items()):
            if seconds - t > max(0.6, 3.2 * step):                      # a frame the detector misses one of them is allowed
                del self._near[key]
            elif t < seconds and any(k == 'vehicle' and _merged(q, hit['a'], hit['b']) for _, k, q, _ in items):
                contacts.append(dict(hit, gap=0.0))
                del self._near[key]
        for hit in contacts:
            pair = frozenset((hit['striker'][0], hit['other']))
            if not self._known(seconds, hit['union'], pair):
                self._incidents.append((seconds, hit['union'], pair))
                self._pending.append(dict(hit, t0=seconds, seen=0, stayed=0, knocked=0, together=0))
        # judge each contact: did the striker stay where it hit?
        for p in list(self._pending):
            age = seconds - p['t0']
            if COLLIDE_SETTLE <= age <= 2 * COLLIDE_SETTLE:
                _, kind, where = p['striker']
                p['seen'] += 1
                there = [c for _, k, q, c in items if k == kind and _cover(q, where) >= COLLIDE_STAYED]
                p['stayed'] += bool(there)
                p['conf'] = max([p['conf']] + there)        # what stayed is as sure as its best detection, not its weakest
                p['knocked'] += p['other_still'] and self._knocked(p['other_box'], p['other_kind'], items, age)
                if kind == 'vehicle' and p['other_kind'] == 'vehicle':
                    # Two vehicles that hit and are still side by side at the place of the impact: the one that struck may back off a
                    # little (a forklift recoiling), but in a pass they are well apart a second later.
                    here = [(q, c) for _, k, q, c in items if k == 'vehicle' and _gap(q, p['union']) <= COLLIDE_NEAR * max(1.0, q[2] - q[0])]
                    pair = [(a, b) for i, (a, _) in enumerate(here) for b, _ in here[i + 1:]
                            if _gap(a, b) <= COLLIDE_TOGETHER_GAP * max(1.0, min(a[2] - a[0], b[2] - b[0]))]
                    if pair:
                        p['together'] += 1
                        p['conf'] = max(p['conf'], min(c for _, c in here))
            wait = 4 * COLLIDE_SETTLE if self.near_miss else 2 * COLLIDE_SETTLE     # a near miss waits for any crash to be judged
            if age < wait:
                info.update({tid: _info(flagged=False, zone=p['zone'].id) for tid in (p['striker'][0], p['other']) if tid in info})
                continue
            self._pending.remove(p)
            if self.near_miss:
                u = p['union']
                if any(p['t0'] - COLLIDE_SETTLE <= t <= p['t0'] + 2 * COLLIDE_SETTLE and (_cover(c, u) > 0.2 or _cover(u, c) > 0.2)
                       for t, c in self._crash_log):
                    continue                                            # it ended in a crash: the crash rule's alert
            else:
                crash = p['seen'] > 0 and (p['stayed'] * 2 >= p['seen'] or p['knocked'] >= 2 or p['together'] >= COLLIDE_TOGETHER_SHARE * p['seen'])
                if not crash:
                    continue                                            # it drove on and nothing was knocked: a near miss
            st = _Watch(since=p['t0'], last_seen=seconds, frames=max(0, p['stayed'] - 1))   # the frames it was seen to stay count
            if self._hold(st, seconds, True, p['conf']):
                st.since = p['t0']
                events.append(self._event(p['striker'][0], seconds, p['zone'], st, other=p['other'] % VEHICLE_ID_OFFSET, gap=p['gap'],
                                          box_px=p['union'], contact_seconds=round(p['t0'], 2)))
                for tid in (p['striker'][0], p['other']):
                    if tid in info:
                        info[tid] = _info(flagged=True, zone=p['zone'].id)
        repeat = max(self.rule.repeat_seconds, 3 * COLLIDE_SETTLE)
        self._incidents = [i for i in self._incidents if seconds - i[0] <= repeat]
        return info, events


# what each engine needs the detectors to find
NEEDS = {
    'near': {'person', 'vehicle'},
    'speeding': {'vehicle'},
    'abandoned': {'person', 'object'},
    'phone': {'person', 'phone', 'pose'},   # pose: hand-at-ear and texting postures, and where the hands are for lights at night
    'down': {'person', 'pose'},          # 'pose' is not a detection class: it asks for the pose model on the people found
    'spill': {'person', 'vehicle'},      # not what it looks for: where people and vehicles stand is left out of the spill check
}
