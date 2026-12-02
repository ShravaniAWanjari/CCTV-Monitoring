"""DEMO: a camera on an uploaded video analyses it once, then plays on without detection until its set-up changes."""
from cctv import camera_runner, config, sources
from cctv.camera_runner import CameraRunner


def runner(source, rules, zones=None):
    r = CameraRunner.__new__(CameraRunner)
    r.camera = dict(id='CAM-1', zones=zones or [], source=source)
    r.rules, r.external = rules, False
    return r


UPLOAD = sources.Source('upload', upload_id='5a3b1e00000c')
RULES = [dict(id='R-22', condition='spill', durationSec=10, updatedAt=1, name='Spill')]


def test_only_uploaded_videos_are_analysed_once():
    assert runner(UPLOAD, RULES)._once_signature()
    assert runner(sources.Source('stream', url='rtsp://cam/1'), RULES)._once_signature() is None


def test_the_same_set_up_is_not_analysed_again_and_a_change_is(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'ANALYSED_FILE', tmp_path / 'analysed.json')
    first = runner(UPLOAD, RULES)._once_signature()
    camera_runner._mark_analysed('CAM-1', first)
    assert camera_runner._analysed()['CAM-1']['sig'] == runner(UPLOAD, [dict(RULES[0], updatedAt=99, name='Renamed')])._once_signature()
    assert camera_runner._analysed()['CAM-1']['sig'] != runner(UPLOAD, [dict(RULES[0], durationSec=5)])._once_signature()      # a rule changed
    assert camera_runner._analysed()['CAM-1']['sig'] != runner(UPLOAD, RULES, zones=[dict(id='z', points=[[0, 0]])])._once_signature()


def test_it_can_be_turned_off(monkeypatch):
    monkeypatch.setattr(config, '_ONCE_SET', 'off')
    assert runner(UPLOAD, RULES)._once_signature() is None


def test_one_vehicle_split_in_two_tracks_is_boxed_once():
    from cctv.camera_runner import _distinct
    boxes = [(100, 100, 200, 160, 0.85), (105, 102, 198, 158, 0.27), (400, 100, 500, 160, 0.7)]
    assert sorted(b[4] for b in _distinct(boxes)) == [0.7, 0.85]


def test_the_alerts_of_the_one_pass_are_kept_and_an_older_file_still_reads(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'ANALYSED_FILE', tmp_path / 'analysed.json')
    camera_runner._mark_analysed('CAM-1', 'abc', [dict(id='EV-1', ruleId='R-22', sample=True)])
    entry = camera_runner._analysed()['CAM-1']
    assert entry.pop('at') > 0                                                 # when the pass started
    assert entry == dict(sig='abc', events=[dict(id='EV-1', ruleId='R-22', sample=True)])
    (tmp_path / 'analysed.json').write_text('{"CAM-2": "def"}')                 # saved before alerts were kept
    assert camera_runner._analysed()['CAM-2'] == dict(sig='def', events=[])


def test_an_alert_of_the_one_pass_is_marked_and_kept():
    r = runner(UPLOAD, RULES)
    sent = []
    r.emit, r._once_events = sent.append, []
    r._emit(dict(id='EV-1'))
    assert sent == [dict(id='EV-1', sample=True)] and r._once_events == [dict(id='EV-1', sample=True)]
    r._once_events = None                                                     # a live camera, or one already analysed
    r._emit(dict(id='EV-2'))
    assert sent[-1] == dict(id='EV-2')


def test_marks_made_by_an_older_version_do_not_count(monkeypatch):
    now = runner(UPLOAD, RULES)._once_signature()
    monkeypatch.setattr(camera_runner, 'ANALYSE_VERSION', camera_runner.ANALYSE_VERSION - 1)
    assert runner(UPLOAD, RULES)._once_signature() != now                      # an older pass: analysed again


def test_reanalysing_forgets_only_the_cameras_asked_for(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'ANALYSED_FILE', tmp_path / 'analysed.json')
    for cam in ('CAM-1', 'CAM-2'):
        camera_runner._mark_analysed(cam, 'abc', [])
        camera_runner._replayed.add((cam, 'abc'))
    camera_runner.clear_analysed(['CAM-1'])
    assert list(camera_runner._analysed()) == ['CAM-2'] and ('CAM-1', 'abc') not in camera_runner._replayed
    camera_runner.clear_analysed()
    assert camera_runner._analysed() == {}


def test_a_pass_runs_again_every_few_minutes_and_only_once_when_set_to_0():
    from cctv.camera_runner import _between_passes
    saved = dict(sig='abc', events=[], at=1000.0)
    assert _between_passes(saved, 'abc', 300, 1100.0) == (True, 1300.0)          # 100 s after the last pass: wait
    assert _between_passes(saved, 'abc', 300, 1301.0) == (False, None)            # 5 minutes on: analyse again
    assert _between_passes(saved, 'abc', 0, 99999.0) == (True, None)              # 0: only once
    assert _between_passes(saved, 'other', 300, 1100.0) == (False, None)          # the set-up changed: analyse now
    assert _between_passes(dict(sig='abc', events=[]), 'abc', 300, 1100.0) == (False, None)   # saved before times were kept


def test_the_next_pass_is_an_hour_after_the_last_one_started(tmp_path, monkeypatch):
    from cctv.camera_runner import _between_passes
    monkeypatch.setattr(config, 'ANALYSED_FILE', tmp_path / 'analysed.json')
    camera_runner._mark_analysed('CAM-1', 'abc', [], started=1000.0)          # the pass started at 1000 and took a while
    saved = camera_runner._analysed()['CAM-1']
    assert saved['at'] == 1000.0
    assert _between_passes(saved, 'abc', 3600, 4599.0) == (True, 4600.0)       # due exactly an hour after it started
    assert _between_passes(saved, 'abc', 3600, 4600.0) == (False, None)
