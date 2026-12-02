"""Liquid spills inside a drawn area, on generated pictures: a grey textured yard, then a dark patch that appears and stays."""
import numpy as np

from cctv.intrusion import Rule, ZonePx
from cctv.spill import SpillRule
from cctv.zonerules import VEHICLE_ID_OFFSET, build_engine, settings_for

W, H, FPS = 640, 360, 5
RNG = np.random.default_rng(7)
YARD = np.clip(140 + RNG.normal(0, 12, (H, W)), 0, 255).astype(np.float32)
AREA = ZonePx(id='a', name='Under the crane', points=np.array([[100, 120], [540, 120], [540, 340], [100, 340]], dtype=np.int32),
              points_pct=[])


def rule(**kw):
    base = dict(dwell_seconds=10.0, min_frames=3, min_confidence=0.0, repeat_seconds=300.0)
    base.update(kw)
    return Rule(**base)


def picture(light=1.0, patch=None, dark=0.55, box=None):
    img = YARD * light
    if patch is not None:
        x1, y1, x2, y2 = patch
        img[y1:y2, x1:x2] *= dark
    if box is not None:                               # a dark vehicle
        x1, y1, x2, y2 = box
        img[y1:y2, x1:x2] = 40
    return np.repeat(np.clip(img, 0, 255).astype(np.uint8)[:, :, None], 3, axis=2)


def run(engine, pictures, occupied=None):
    alerts = []
    for k, img in enumerate(pictures):
        engine.frame = img
        engine.occupied = (occupied(k) if occupied else [])
        _, events = engine.update(k / FPS, [])
        alerts += events
    return alerts


def clean(seconds):
    return [picture() for _ in range(int(seconds * FPS))]


def test_a_dark_patch_that_appears_and_stays_alerts_once_boxed_round_it():
    patch = (250, 200, 380, 290)
    alerts = run(SpillRule([AREA], rule()), clean(5) + [picture(patch=patch) for _ in range(20 * FPS)])
    assert len(alerts) == 1
    x1, y1, x2, y2 = alerts[0]['box_px']
    assert abs(x1 - 250) < 25 and abs(x2 - 380) < 25 and abs(y1 - 200) < 25 and abs(y2 - 290) < 25
    assert alerts[0]['zone_name'] == 'Under the crane'


def test_it_waits_the_rule_time_before_alerting():
    patch = (250, 200, 380, 290)
    assert run(SpillRule([AREA], rule()), clean(5) + [picture(patch=patch) for _ in range(6 * FPS)]) == []


def test_a_change_of_light_over_the_whole_yard_is_not_a_spill():
    assert run(SpillRule([AREA], rule()), clean(5) + [picture(light=0.6) for _ in range(20 * FPS)]) == []


def test_a_vehicle_driving_through_is_not_a_spill():
    frames = clean(5) + [picture(box=(60 + 25 * k, 200, 200 + 25 * k, 300)) for k in range(20)] + clean(15)
    assert run(SpillRule([AREA], rule()), frames) == []


def test_a_parked_vehicle_the_detector_finds_is_left_out():
    parked = (250, 200, 380, 290)
    frames = clean(5) + [picture(box=parked) for _ in range(20 * FPS)]
    found = lambda k: [parked] if k >= 5 * FPS else []
    assert run(SpillRule([AREA], rule()), frames, occupied=found) == []


def test_a_patch_outside_the_drawn_area_is_ignored():
    outside = (10, 10, 90, 100)
    assert run(SpillRule([AREA], rule()), clean(5) + [picture(patch=outside) for _ in range(20 * FPS)]) == []


def test_a_patch_smaller_than_the_least_size_is_ignored():
    tiny = (300, 250, 312, 262)
    assert run(SpillRule([AREA], rule(), min_area=0.01), clean(5) + [picture(patch=tiny) for _ in range(20 * FPS)]) == []


def test_the_console_settings_reach_the_engine():
    s = settings_for(dict(condition='spill'))
    assert s.dwell_seconds == 10 and s.min_frames == 3 and s.repeat_seconds == 300
    eng = build_engine(dict(condition='spill', zoneIds=[], spillArea=2, spillDarker=30), [], W, H)
    assert isinstance(eng, SpillRule) and eng.min_area == 0.02 and eng.model.darker == 0.3


def tinted(tint=None, patch=None, cast=(0, 0, 0)):
    """Grey-green water; `tint` (B, G, R added) on the patch keeps its brightness but changes its colour; `cast` tints it all."""
    img = picture().astype(np.float32) + np.array([6, 4, -8], dtype=np.float32) + np.array(cast, dtype=np.float32)
    if patch is not None:
        x1, y1, x2, y2 = patch
        img[y1:y2, x1:x2] += np.array(tint, dtype=np.float32)
    return np.clip(img, 0, 255).astype(np.uint8)


def test_a_patch_that_changes_colour_but_not_brightness_alerts():
    patch = (250, 200, 380, 290)
    brown = (-14, 0, 12)                              # oil turning grey-green water brown, no darker on the whole
    alerts = run(SpillRule([AREA], rule()), [tinted() for _ in range(5 * FPS)] + [tinted(brown, patch) for _ in range(20 * FPS)])
    assert len(alerts) == 1
    x1, y1, x2, y2 = alerts[0]['box_px']
    assert abs(x1 - 250) < 25 and abs(x2 - 380) < 25


def test_a_colour_cast_over_the_whole_picture_is_not_a_spill():
    warm = (-12, 0, 12)                               # sodium lights coming on, or a white-balance change
    assert run(SpillRule([AREA], rule()), [tinted() for _ in range(5 * FPS)] + [tinted(cast=warm) for _ in range(20 * FPS)]) == []


def test_a_dark_patch_sliding_across_the_yard_like_a_cloud_shadow_is_not_a_spill():
    frames = clean(5) + [picture(patch=(100 + 12 * k, 200, 260 + 12 * k, 300)) for k in range(30 * FPS // 3)]   # 60 px a second
    assert run(SpillRule([AREA], rule()), frames) == []


def test_a_bright_glint_while_watching_starts_does_not_leave_a_spill_behind_when_it_goes():
    glint = [np.clip(picture().astype(np.int16) + np.pad(np.full((90, 130, 3), 80, np.int16), ((200, H - 290), (250, W - 380), (0, 0))), 0, 255).astype(np.uint8)
             for _ in range(2 * FPS)]
    assert run(SpillRule([AREA], rule()), glint + clean(30)) == []


def pallets(img, patch):
    """Slatted crates put down on the patch: dark boards with bright gaps, much more texture than the yard."""
    out = img.copy()
    x1, y1, x2, y2 = patch
    for x in range(x1, x2, 12):
        out[y1:y2, x:x + 8] = 45
        out[y1:y2, x + 8:x + 12] = 170
    return out


def test_crates_put_down_are_not_a_spill():
    patch = (250, 200, 380, 290)
    assert run(SpillRule([AREA], rule()), clean(5) + [pallets(picture(), patch) for _ in range(20 * FPS)]) == []


def test_the_camera_knocked_to_a_new_view_is_not_a_spill_and_the_ground_is_learned_again():
    def view(shift):                                                          # a quay with dark hulls, seen from a camera
        img = picture().copy()
        for x in range(-640, W, 220):
            img[:, max(0, x + shift):max(0, x + shift + 90)] = (img[:, max(0, x + shift):max(0, x + shift + 90)] * 0.35).astype(np.uint8)
        return img
    engine = SpillRule([AREA], rule())
    assert run(engine, [view(0) for _ in range(5 * FPS)] + [view(110) for _ in range(25 * FPS)]) == []   # knocked half a hull over
    assert engine.model.relearned >= 1


def test_floodlights_going_off_over_a_large_part_of_the_yard_is_not_a_spill():
    wet = picture().astype(np.float32)
    wet[:, : int(W * 0.4)] *= 0.6                                              # the lights over 40 % of the yard go off
    wet = np.clip(wet, 0, 255).astype(np.uint8)
    assert run(SpillRule([AREA], rule()), clean(5) + [wet for _ in range(25 * FPS)]) == []
