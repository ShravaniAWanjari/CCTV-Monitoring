"""Liquid on the ground inside a drawn area: oil, fuel, hydraulic fluid, a leaking container.

There is no trained spill model yet, so the rule compares the area with a picture of it when clean, learned from the
camera itself. A spill shows as a patch that turns clearly darker than the clean picture, or loses the ground's texture (a glossy pool on a
wet deck is barely darker, as it reflects the sky, but it is smooth where the concrete was rough), or, as a separate cue
that looks at colour only, changes colour against the clean picture (a sheen of oil on water is neither darker nor smoother,
as the water keeps moving, but turns the water's grey-green towards brown and rainbow), and then stays, so:

  - the clean picture is a very slow average of the area (minutes), so a passing vehicle or person barely marks it, and it
    is not updated where people or vehicles are found;
  - each frame is compared with it after taking out a change of light over the whole area (cloud, dusk, rain on everything):
    the typical brightness ratio of the area is divided out, so only a patch darker than its surroundings is left;
  - places where the detector finds a person or vehicle are left out (a parked truck is dark too);
  - each frame is first aligned to the clean picture, so a camera that shakes or zooms a little does not leave fake patches;
  - a patch is judged on a short average (a couple of seconds), which blurs out what passes, and must be big enough, and the
    same ground must have looked like spill for the whole of the rule's time: a cloud shadow or a glint sliding over a wet
    deck looks like spill too, but never in one place for long. A pool's own ripples and reflections do not stop it counting
    (gaps of up to a second are bridged);
  - what was on the ground while the clean picture was first taken is not a spill when it goes: the first clean picture keeps
    each spot's darkest look (a glint passing then is left out), and a patch that already looks like spill when watching
    begins is relearned at once instead of kept.

  - a change over most of the picture at once is not a spill: the camera was knocked or moved, rain wet everything, the
    camera switched to night mode. The clean picture is then taken again;
  - a patch that has gained texture is a thing put down (pallets, crates, a container's ribs, a parked trailer the detector
    does not know), not a liquid, which only ever darkens, smooths or tints the ground.

The alert is boxed round the patch. A trained spill model can replace candidate_mask() later without changing the rule.
"""
import cv2
import numpy as np

WORK_WIDTH = 320                # the area is analysed at this width: spills are big, and it keeps the cost tiny
CLEAN_SECONDS = 600.0           # how slowly the clean picture follows the scene where nothing is found
SPILL_ABSORB_SECONDS = 3600.0   # and how slowly a patch that stays is taken into it (so a spill does not vanish by itself)
SHORT_SECONDS = 2.0             # the short average that tells a still patch from something passing
ALIGN_WIDTH = 160               # frames are aligned to the clean picture at this width (shake and slight zoom)
WARM_FRAMES = 3                 # and over at least this many frames (more would take a short looped clip's spill for the ground)
WARM_SECONDS = 3.0              # nothing is reported in the first seconds, while the clean picture is first taken
DARKER = 0.20                   # default: a spill is at least this much darker than the clean picture, light change taken out
SMOOTHER = 0.45                 # or has lost at least this share of the ground's texture there, and is not brighter
TEXTURE_PX = 7                  # the window (at work size) the texture is measured over
COLOUR_SHIFT = 3.0              # or its colour (Lab a and b, brightness left out) has moved this far from the clean colour
GAP_SECONDS = 1.0               # a spot that stops looking like spill for no longer than this still counts as the same spill
SCENE_CHANGE = 0.3              # more than this share of the whole picture changed either way (darker or brighter, smoother
SCENE_JUMP = 0.25               # or rougher, tinted), and this much more of it within SCENE_SECONDS: the scene changed at once
SCENE_SECONDS = 2.0             # (camera knocked, lights off, night mode). A spill spreads; it does not change a third at once
ADDED_TEXTURE = 1.5             # a patch whose texture is typically this many times the clean ground's is an object put down
MIN_AREA = 0.01                 # default: and covers at least this share of the drawn area


def _texture(img):
    """How rough the picture is around each pixel: the standard deviation over a TEXTURE_PX window."""
    mean = cv2.blur(img, (TEXTURE_PX, TEXTURE_PX))
    return np.sqrt(np.maximum(0.0, cv2.blur(img * img, (TEXTURE_PX, TEXTURE_PX)) - mean * mean))


def _colour(frame, shape):
    """The picture's colour without its brightness (Lab a and b, centred on grey) at work size; grey for a grey picture."""
    if frame.ndim != 3:
        return np.zeros(shape + (2,), dtype=np.float32)
    small = cv2.resize(frame, (shape[1], shape[0]), interpolation=cv2.INTER_AREA)
    ab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB)[..., 1:].astype(np.float32) - 128.0
    return cv2.GaussianBlur(ab, (5, 5), 0)


def _mask(points, shape):
    m = np.zeros(shape, dtype=np.uint8)
    cv2.fillPoly(m, [np.asarray(points, dtype=np.int32)], 1)
    return m.astype(bool)


class SpillModel:
    """The clean picture of one camera's watched areas and the patches that look like spills, at WORK_WIDTH."""

    def __init__(self, darker=DARKER):
        self.darker = darker
        self.clean = self.short = None
        self.clean_ab = self.short_ab = None
        self.size = None
        self.started = self.last = None
        self.age = self.last_on = self.suspect = None   # per spot: seconds it has looked like spill, when it last did, start-up leftovers
        self.texture = None             # this frame's texture against the clean ground's, per spot (1: the same)
        self.changed_any = None         # spots changed in any direction this frame (darker, brighter, smoother, rougher, tinted)
        self.changed = 0                # frames in a row with most of the picture changed
        self.shares = []                # (seconds, share of the picture changed) over the last SCENE_SECONDS or so
        self.relearned = 0              # times the clean picture was taken again after a change over the whole scene

    def reset(self):
        self.clean = self.short = None
        self.clean_ab = self.short_ab = None
        self.age = self.last_on = self.suspect = None

    def update(self, frame, seconds, occupied_boxes):
        """Learn from this frame; return (candidate mask, still mask, scale) at work size. `occupied_boxes` are the people and
        vehicles found, in picture pixels: left out of both the learning and the result."""
        h, w = frame.shape[:2]
        scale = WORK_WIDTH / w
        small = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame,
                           (WORK_WIDTH, max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA).astype(np.float32)
        small = cv2.GaussianBlur(small, (5, 5), 0)
        ab = _colour(frame, small.shape)
        occupied = np.zeros(small.shape, dtype=bool)
        for x1, y1, x2, y2 in occupied_boxes:
            pad = 0.15 * (x2 - x1)
            occupied[max(0, int((y1 - pad) * scale)):int((y2 + pad) * scale) + 1, max(0, int((x1 - pad) * scale)):int((x2 + pad) * scale) + 1] = True
        if self.clean is None or self.size != small.shape:
            self.clean, self.short, self.size = small.copy(), small.copy(), small.shape
            self.clean_ab, self.short_ab = ab.copy(), ab.copy()
            self.started = self.last = seconds
            self.frames = 0
            self.age, self.last_on, self.suspect = np.zeros(small.shape, np.float32), np.full(small.shape, -1e9, np.float32), None
            return np.zeros(small.shape, dtype=bool), np.zeros(small.shape, dtype=bool), scale
        warp = self.align(small)
        if warp is not None:
            size = (small.shape[1], small.shape[0])
            small = cv2.warpAffine(small, warp, size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
            occupied = cv2.warpAffine(occupied.astype(np.uint8), warp, size, flags=cv2.INTER_NEAREST | cv2.WARP_INVERSE_MAP).astype(bool)
            ab = cv2.warpAffine(ab, warp, size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderMode=cv2.BORDER_REPLICATE)
        dt = seconds - self.last if seconds > self.last else 0.2          # a video file that starts again: carry on
        self.last = seconds
        self.short += (small - self.short) * min(1.0, dt / SHORT_SECONDS)
        self.short_ab += (ab - self.short_ab) * min(1.0, dt / SHORT_SECONDS)
        still = np.ones(small.shape, dtype=bool)
        candidate = self.candidate_mask(self.short, occupied)
        free = ~occupied
        share = float(self.changed_any[free].mean()) if free.any() else 0.0
        self.shares = [(t, v) for t, v in self.shares if seconds - t <= max(SCENE_SECONDS, 3.0 * dt)] + [(seconds, share)]
        before = min(v for _, v in self.shares)
        if share > SCENE_CHANGE and (share - before >= SCENE_JUMP or self.changed):   # a jump, then still changed (not fog alone)
            self.changed += 1
        else:
            self.changed = 0
        if self.changed >= 2 and self.frames >= WARM_FRAMES:
            # Most of the picture changed (camera moved, rain, night mode): take the clean picture again from now.
            self.clean, self.short, self.clean_ab, self.short_ab = small.copy(), small.copy(), ab.copy(), ab.copy()
            self.started, self.frames, self.changed, self.suspect = seconds, 0, 0, None
            self.age[:] = 0.0
            self.shares = []
            self.relearned += 1
            return np.zeros(small.shape, dtype=bool), still, scale
        self.frames += 1
        warm = (seconds - self.started < WARM_SECONDS or self.frames < WARM_FRAMES) if seconds >= self.started else False
        fast = min(1.0, dt / (WARM_SECONDS / 3 if warm else CLEAN_SECONDS))
        slow = min(1.0, dt / SPILL_ABSORB_SECONDS)
        if not warm:
            # Leftovers of the start-up picture: spots that look like spill the moment watching begins are relearned at once.
            self.suspect = candidate.copy() if self.suspect is None else self.suspect & candidate
        relearn = min(1.0, dt / (WARM_SECONDS / 3))
        rate = np.where(candidate & (not warm), slow, fast).astype(np.float32)
        if self.suspect is not None:
            rate[self.suspect] = relearn
            candidate &= ~self.suspect
        rate[occupied] = 0.0
        if warm:
            # While the clean picture is first taken it keeps each spot's darkest look: a glint or a light passing then is not
            # taken for the ground's brightness (the rule never looks for ground turning brighter, so too dark does no harm).
            self.clean = np.where(occupied, self.clean, np.minimum(self.clean, small))
        else:
            self.clean += (small - self.clean) * rate
        self.clean_ab += (ab - self.clean_ab) * rate[..., None]
        if warm:
            candidate[:] = False
        # How long each spot has looked like spill, bridging short gaps (ripples) and people or vehicles standing on it.
        self.last_on[candidate] = seconds
        alive = candidate | occupied | (seconds - self.last_on <= max(GAP_SECONDS, 1.5 * dt))   # one missed frame at a low rate too
        self.age = np.where(alive & (candidate | (self.age > 0)), self.age + dt, 0.0).astype(np.float32)
        return candidate & ~occupied, still, scale

    def align(self, small):
        """The affine warp from the clean picture to this frame (shake, slight zoom), or None when they cannot be matched."""
        k = ALIGN_WIDTH / small.shape[1]
        a = cv2.resize(self.clean, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        b = cv2.resize(small, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        warp = np.eye(2, 3, dtype=np.float32)
        try:
            _, warp = cv2.findTransformECC(a, b, warp, cv2.MOTION_AFFINE, (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 40, 1e-4), None, 3)
        except cv2.error:
            return None
        warp[:, 2] /= k                                                   # the shift back at work size
        if abs(warp[0, 0] - 1) > 0.25 or abs(warp[1, 1] - 1) > 0.25 or abs(warp[0, 1]) > 0.2 or abs(warp[1, 0]) > 0.2:
            return None                                                   # too far off to trust: the camera was moved
        return warp

    def candidate_mask(self, now, occupied):
        """Pixels clearly darker than the clean picture, or much smoother than it and not brighter, once a change over the whole
        picture (light, fog, a soft focus) is divided out."""
        free = ~occupied
        ratio = (now + 1.0) / (self.clean + 1.0)
        typical = float(np.median(ratio[free])) if free.any() else 1.0
        darker = ratio < typical * (1.0 - self.darker)
        texture = (_texture(now) + 2.0) / (_texture(self.clean) + 2.0)
        usual = float(np.median(texture[free])) if free.any() else 1.0
        self.texture = texture / max(usual, 1e-6)
        smoother = (texture < usual * (1.0 - SMOOTHER)) & (ratio < typical * 1.05)
        tinted = self.colour_mask(free)
        brighter = ratio > typical / (1.0 - self.darker)
        rougher = texture > usual / (1.0 - SMOOTHER)
        self.changed_any = darker | smoother | tinted | brighter | rougher
        return darker | smoother | tinted

    def colour_mask(self, free):
        """The colour-only cue: pixels whose colour (not brightness) moved COLOUR_SHIFT from the clean picture's, once a
        tint over the whole picture (dusk, sodium lights, a white-balance change) is taken out."""
        if self.short_ab is None:
            return np.zeros(free.shape, dtype=bool)
        d = self.short_ab - self.clean_ab
        if free.any():
            d = d - np.median(d[free], axis=0)
        return np.hypot(d[..., 0], d[..., 1]) > COLOUR_SHIFT


class SpillRule:
    """The spill rule for one camera: per drawn area, the biggest patch of ground that has looked like spill for the whole of
    the rule's time, covering at least `min_area` of the area, then one alert, and not again for the repeat time. The camera hands it
    the frame (`frame`) before each update; the people and vehicles come in as tracks."""
    kind = 'spill'
    subject = 'any'

    def __init__(self, zones, rule, scale=1.0, min_area=MIN_AREA, darker=DARKER):
        import copy
        from cctv.moverules import _SustainedRule
        held = copy.copy(rule)
        held.dwell_seconds = 0.0                # the time is counted per spot of ground (SpillModel.age), not per area
        self._base = _SustainedRule(zones, held, scale)
        self.stay = float(rule.dwell_seconds)
        self.zones, self.rule, self.scale = zones, rule, scale
        self.state = self._base.state
        self.min_area, self.model = min_area, SpillModel(darker)
        self.frame = None
        self.occupied = None            # people and vehicles found this frame, in picture pixels (set by the camera)
        self._masks = None

    @property
    def watch_points(self):
        return np.concatenate([z.points for z in self.zones])

    @property
    def alert_count(self):
        return self._base.alert_count

    def _object(self, patch):
        """Whether a patch gained texture against the clean ground: something put down, not a liquid."""
        t = self.model.texture
        return t is not None and patch.sum() >= 4 and float(np.median(t[patch])) >= ADDED_TEXTURE

    def update(self, seconds, tracks):
        from cctv.moverules import _Watch, kind_of
        if self.frame is None:
            return {}, []
        frame, self.frame = self.frame, None
        boxes = self.occupied if self.occupied is not None else [tuple(float(v) for v in t[1:5]) for t in tracks
                                                                if kind_of(int(t[0])) in ('person', 'vehicle')]
        self.occupied = None
        found, _, scale = self.model.update(frame, seconds, boxes)
        if self._masks is None or self._masks[0] != found.shape:
            self._masks = (found.shape, [(z, _mask(z.points * scale, found.shape)) for z in self.zones])
        events = []
        for zone, m in self._masks[1]:
            patch = (found & m & (self.model.age >= self.stay)).astype(np.uint8)
            patch = cv2.morphologyEx(patch, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
            patch = cv2.morphologyEx(patch, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
            n, labels, stats, _ = cv2.connectedComponentsWithStats(patch, connectivity=8)
            area = max(1, int(m.sum()))
            best = max((i for i in range(1, n) if not self._object(labels == i)), key=lambda i: stats[i, cv2.CC_STAT_AREA], default=None)
            holds = best is not None and stats[best, cv2.CC_STAT_AREA] >= self.min_area * area
            st = self.state.setdefault(zone.id, _Watch())
            st.last_seen = seconds
            if self._base._hold(st, seconds, holds, 1.0) and holds:
                x, y, w, h = stats[best, :4]
                share = round(float(stats[best, cv2.CC_STAT_AREA]) / area, 3)
                events.append(self._base._event(0, seconds, zone, st, share=share,
                                                box_px=(x / scale, y / scale, (x + w) / scale, (y + h) / scale)))
        return {}, events
