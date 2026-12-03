"""Two objects colliding, on made-up tracks: touching, on the same patch of ground, after closing in, and the striker stays."""
import numpy as np

from cctv.intrusion import ZonePx
from cctv.moverules import CollisionRule
from cctv.zonerules import build_engine, settings_for
from test_move_rules import FULL, H, V, W, box, person, rule, run


def drive_into(target_x, start_x, speed_px, n=25, target_y=500, mover_y=500, mover_w=200, target_w=200, people=False, stop_on_contact=True):
    """A vehicle (or person) parked at target_x; another drives towards it from start_x at speed_px a frame (5 frames a second)
    and stops when it touches. Boxes' feet at the y given, so equal y = the same patch of ground."""
    frames, x = [], start_x
    for k in range(n):
        target = person(1, target_x, target_y, h=100, w=40) if people else box(V + 1, target_x, target_y, target_w, 120)
        frames.append([target, box(V + 2, x, mover_y, mover_w, 120)])
        right_edge_target = target_x - (20 if people else target_w / 2)
        if not (stop_on_contact and x + mover_w / 2 >= right_edge_target):
            x = min(x + speed_px, right_edge_target - mover_w / 2 + (0 if stop_on_contact else 10_000))
    return frames


def test_a_vehicle_driving_into_a_parked_one_alerts_on_the_mover_boxed_round_both():
    alerts = run(CollisionRule([FULL], rule()), drive_into(target_x=900, start_x=300, speed_px=60))
    assert len(alerts) == 1
    a = alerts[0]
    assert a['id'] == V + 2 and a['other'] == 1
    x1, y1, x2, y2 = a['box_px']
    assert x1 < 900 - 100 - 150 and x2 >= 900 + 100        # covers both vehicles


def test_a_vehicle_passing_behind_another_is_not_a_collision():
    # the mover is further away (its feet higher in the picture), so it overlaps the parked one without touching it
    frames = drive_into(target_x=900, start_x=300, speed_px=60, mover_y=360, stop_on_contact=False, n=20)
    assert run(CollisionRule([FULL], rule()), frames) == []


def test_two_parked_vehicles_touching_do_not_alert():
    frames = [[box(V + 1, 500, 500, 200, 120), box(V + 2, 700, 500, 200, 120)] for _ in range(20)]
    assert run(CollisionRule([FULL], rule()), frames) == []


def test_two_vehicles_driving_side_by_side_do_not_alert():
    frames = [[box(V + 1, 300 + 40 * k, 500, 200, 120), box(V + 2, 500 + 40 * k, 500, 200, 120)] for k in range(15)]
    assert run(CollisionRule([FULL], rule()), frames) == []


def test_the_alert_comes_once_the_striker_is_seen_to_stay_put():
    alerts = run(CollisionRule([FULL], rule()), drive_into(target_x=900, start_x=300, speed_px=60))
    assert alerts and alerts[0]['seconds'] - alerts[0]['contact_seconds'] >= 2.0


def test_a_near_miss_whose_boxes_touch_in_the_picture_but_drives_on_is_not_a_collision():
    # the mover meets the parked one's box on the same ground line and carries straight on through and away
    frames = drive_into(target_x=900, start_x=300, speed_px=60, stop_on_contact=False, n=25)
    assert run(CollisionRule([FULL], rule()), frames) == []


def test_two_vehicles_the_detector_merges_into_one_box_at_impact_still_count():
    frames = []
    for k in range(30):
        a, b = 300 + 40 * min(k, 5), 900 - 40 * min(k, 5)      # head on; 80 px apart at k=4, touching at k=5
        if k < 5:
            frames.append([box(V + 1, a, 500, 200, 120), box(V + 2, b, 500, 200, 120)])
        else:                                                 # from the impact on, one box round both
            frames.append([box(V + 3, (a + b) / 2, 500, b - a + 200, 120)])
    alerts = run(CollisionRule([FULL], rule()), frames)
    assert len(alerts) == 1


def head_on_with_one_driving_at_the_camera(n=40):
    """A forklift crossing the picture meets a van coming straight at the camera, whose box grows about 1.14 times a frame (almost
    twice in a second): the detector sees the two as one box at impact, and they stay where they met."""
    frames, joined = [], None
    for k in range(n):
        if joined is None:
            fork_x, van_w = 150 + 35 * k, 100 * 1.14 ** k
            van_x = 800 - 35 * k
            fork, van = box(V + 1, fork_x, 505, 280, 210), box(V + 2, van_x, 410 + 17 * k, van_w, 0.75 * van_w)
            if fork[3] >= van[1]:                                # the boxes meet
                joined = box(V + 3, (fork[1] + van[3]) / 2, 520, van[3] - fork[1], 215)
                frames.append([joined])
            else:
                frames.append([fork, van])
        else:
            frames.append([joined])
    return frames


def test_a_vehicle_driving_at_the_camera_that_grows_a_lot_between_frames_is_still_a_crash():
    alerts = run(CollisionRule([FULL], rule()), head_on_with_one_driving_at_the_camera())
    assert len(alerts) == 1


def test_the_forklift_and_van_crash_as_a_cpu_service_sees_it_is_a_crash():
    """What the detection service on a CPU (960 px) gave the collision rule for the forklift and van video (3024 x 1686, 13 frames a
    second, every third frame): they hit at about 3.1 s, the forklift backs away for the next seconds and the van turns, and the two
    stay side by side. The striker does not "stay where it hit", so this was judged a near miss and no alert came."""
    import json
    from pathlib import Path
    frames = json.loads((Path(__file__).parent / 'data' / 'collision_forklift_van_cpu.json').read_text())
    w, h = 3024, 1686
    zone = ZonePx(id='z', name='Yard', points=np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.int32), points_pct=[[0, 0], [100, 0], [100, 100], [0, 100]])
    engine = CollisionRule([zone], rule(), scale=w / 1280)
    alerts = []
    for seconds, tracks in frames:
        _, events = engine.update(seconds, [tuple(t) for t in tracks])
        alerts += [e for e in events if e['type'] == 'alert']
    assert len(alerts) == 1 and 2.5 < alerts[0]['contact_seconds'] < 3.5


def test_two_vehicles_that_meet_and_then_go_their_own_ways_are_not_a_crash():
    # the same meeting, but both drive on in the direction they came from and are well apart a second later
    frames = []
    for k in range(30):
        a = 300 + 60 * k if 300 + 60 * k + 100 < 900 - 100 else None
        frames.append([box(V + 1, 900 + 60 * max(0, k - 5), 500, 200, 120), box(V + 2, min(300 + 60 * k, 700), 500, 200, 120)] if k < 6 else
                      [box(V + 1, 900 + 80 * (k - 5), 500, 200, 120), box(V + 2, 700 - 80 * (k - 5), 500, 200, 120)])
    assert run(CollisionRule([FULL], rule()), frames) == []


def test_a_person_walking_into_a_parked_vehicle_is_not_struck():
    frames = [[box(V + 1, 900, 500, 200, 120), person(1, min(400 + 40 * k, 780), 500)] for k in range(25)]
    assert run(CollisionRule([FULL], rule()), frames) == []


def test_a_person_struck_by_a_vehicle_counts_only_when_people_count():
    frames = drive_into(target_x=900, start_x=400, speed_px=60, people=True)
    hit = run(CollisionRule([FULL], rule(), with_people=True), frames)
    assert hit and hit[0]['id'] == V + 2 and hit[0]['other'] == 1
    assert run(CollisionRule([FULL], rule(), with_people=False), frames) == []


def test_two_people_bumping_into_each_other_is_not_this_rule():
    frames = [[person(1, 300 + 30 * k, 500), person(2, 700 - 30 * k, 500)] for k in range(10)]
    assert run(CollisionRule([FULL], rule()), frames) == []


def test_one_collision_one_alert_until_the_repeat_time():
    frames = drive_into(target_x=900, start_x=300, speed_px=60, n=40)     # they stay touching afterwards
    assert len(run(CollisionRule([FULL], rule(repeat_seconds=30.0)), frames)) == 1


def test_the_console_settings_reach_the_engine():
    s = settings_for(dict(condition='collision'))
    assert s.dwell_seconds == 0 and s.min_frames == 1 and s.repeat_seconds == 30
    any_kind = build_engine(dict(condition='collision', zoneIds=[]), [], W, H)
    vehicles = build_engine(dict(condition='collision', subject='vehicle', collisionPeople=False, zoneIds=[]), [], W, H)
    assert isinstance(any_kind, CollisionRule) and any_kind.with_people and any_kind.subject == 'any'
    assert vehicles.with_people is False and vehicles.subject == 'vehicle'


def test_a_camera_with_only_collision_spill_or_left_object_rules_runs_without_the_people_tracker():
    from cctv.camera_runner import needs_tracker
    from cctv.spill import SpillRule
    collision = build_engine(dict(condition='collision', zoneIds=[]), [], W, H)
    spill = SpillRule([FULL], rule())
    left = build_engine(dict(condition='abandoned', zoneIds=[]), [], W, H)
    intrusion = build_engine(dict(condition='dwells', subject='person', zoneIds=[]), [], W, H)
    assert needs_tracker([(collision, {}), (spill, {}), (left, {})]) is False
    assert needs_tracker([(collision, {}), (intrusion, {})]) is True       # a rule that follows a person brings it back


def test_a_crash_is_still_caught_at_one_frame_a_second():
    # a CPU camera held to one frame a second: the mover jumps 250 px a frame and stops against the parked one
    frames = drive_into(target_x=900, start_x=200, speed_px=250, n=8)
    assert len(run(CollisionRule([FULL], rule()), frames, fps=1)) == 1


def test_a_higher_minimum_of_frames_still_lets_a_crash_through():
    frames = drive_into(target_x=900, start_x=300, speed_px=60)
    assert len(run(CollisionRule([FULL], rule(min_frames=3)), frames)) == 1


def test_a_forklift_easing_up_to_a_truck_to_load_is_not_a_crash():
    # fast across the yard, then braking hard to a crawl in the last moment before its forks meet the truck, and it stays
    frames, x, speed = [], 300, 60.0
    for k in range(30):
        frames.append([box(V + 1, 900, 500, 200, 120), box(V + 2, x, 500, 200, 120)])
        gap = 800 - (x + 100)
        speed = 60.0 if gap > 60 else max(1.0, gap * 0.4)                      # brakes hard in the last half second
        x = min(x + speed, 700)
    assert run(CollisionRule([FULL], rule()), frames) == []


def test_a_vehicle_that_shoves_a_parked_one_and_drives_on_is_a_crash():
    frames = []
    for k in range(25):
        mover = 300 + 60 * k                                                   # never stops
        parked = 900 if mover + 100 < 800 else 900 + 0.8 * (mover + 100 - 800)  # shoved ahead once struck
        frames.append([box(V + 1, parked, 500, 200, 120), box(V + 2, mover, 500, 200, 120)])
    assert len(run(CollisionRule([FULL], rule()), frames)) == 1


def test_a_person_knocked_down_by_a_vehicle_that_drives_on_is_a_crash():
    frames = []
    for k in range(25):
        x = 400 + 60 * k
        down = x + 100 >= 880 + 120                                            # falls a couple of frames after being struck
        p = person(1, 900, 500, h=40, w=100) if down else person(1, 900, 500)  # lying on the ground once struck
        frames.append([p, box(V + 2, x, 500, 200, 120)])
    hit = run(CollisionRule([FULL], rule()), frames)
    assert len(hit) == 1 and hit[0]['id'] == V + 2


def test_a_person_stepping_away_after_a_vehicle_passes_close_is_not_a_crash():
    frames = []
    for k in range(25):
        x = 400 + 60 * k
        px = 900 if x + 100 < 880 else 900 + 6 * (k - 6)                       # walks off at a normal pace, upright
        frames.append([person(1, px, 500), box(V + 2, x, 500, 200, 120)])
    assert run(CollisionRule([FULL], rule()), frames) == []


def test_the_near_miss_rule_alerts_on_the_pass_and_not_on_the_crash():
    near = build_engine(dict(condition='nearmiss', zoneIds=[]), [], W, H)
    assert near.kind == 'nearmiss' and near.near_miss
    # two vehicles passing close, both moving (judged about 4 s after the pass)
    passing = [[box(V + 1, 1100 - 40 * k, 480, 200, 120), box(V + 2, 200 + 50 * k, 500, 200, 120)] for k in range(40)]
    crash = drive_into(target_x=900, start_x=300, speed_px=60)
    assert len(run(CollisionRule([FULL], rule(), near_miss=True), passing)) == 1
    assert run(CollisionRule([FULL], rule(), near_miss=True), crash) == []


def test_driving_past_a_parked_vehicle_is_not_a_near_miss():
    # the mover passes right beside a parked truck on the same ground and drives on: a crash it is not, nor a near miss
    frames = [[box(V + 1, 900, 500, 200, 120), box(V + 2, 300 + 60 * k, 500, 200, 120)] for k in range(40)]
    assert run(CollisionRule([FULL], rule(), near_miss=True), frames) == []


def test_two_vehicles_passing_close_both_moving_is_a_near_miss():
    frames = [[box(V + 1, 1100 - 40 * k, 480, 200, 120), box(V + 2, 200 + 50 * k, 500, 200, 120)] for k in range(40)]
    assert len(run(CollisionRule([FULL], rule(), near_miss=True), frames)) == 1


def test_a_small_worker_far_behind_a_big_forklift_is_not_beside_it():
    # in the picture the worker's box touches the forklift's, but their feet are far apart for the worker's size: far behind
    frames = [[person(1, 640, 380, h=60, w=24), box(V + 2, 300 + 40 * k, 520, 300, 220)] for k in range(40)]
    assert run(CollisionRule([FULL], rule(), near_miss=True), frames) == []
