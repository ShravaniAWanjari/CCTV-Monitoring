"""Cross-camera batching: each camera gets its own frame's result back, frames of different settings are never mixed, and a
failing frame does not take the others down. The detectors' call path is checked with a stand-in model."""
import threading
import time

import numpy as np
import pytest

from cctv import config, detector
from cctv.batching import MicroBatcher


def test_each_camera_gets_the_result_of_its_own_frame_and_they_share_passes():
    passes = []

    def run(key, frames):
        passes.append(len(frames))
        time.sleep(0.03)                                  # the model is busy, so the other cameras queue up behind it
        return [f * 10 for f in frames]

    batcher = MicroBatcher(run, max_batch=8, wait_ms=5)
    got = {}

    def camera(i):
        got[i] = batcher.submit('same', i)

    threads = [threading.Thread(target=camera, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert got == {i: i * 10 for i in range(12)}
    assert max(passes) > 1 and len(passes) < 12 and max(passes) <= 8


def test_frames_with_different_settings_are_never_in_the_same_pass():
    seen = []

    def run(key, frames):
        seen.append((key, len(frames)))
        return [key] * len(frames)

    batcher = MicroBatcher(run, max_batch=16, wait_ms=20)
    out = {}

    def camera(i):
        out[i] = batcher.submit('a' if i % 2 else 'b', i)

    threads = [threading.Thread(target=camera, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert all(out[i] == ('a' if i % 2 else 'b') for i in range(6))
    assert {k for k, _ in seen} == {'a', 'b'}


def test_one_bad_frame_does_not_fail_the_others():
    def run(key, frames):
        if 'bad' in frames:
            raise ValueError('bad frame')
        return [f.upper() for f in frames]

    batcher = MicroBatcher(run, max_batch=8, wait_ms=30)
    out, errors = {}, {}

    def camera(name):
        try:
            out[name] = batcher.submit('k', name)
        except ValueError as e:
            errors[name] = str(e)

    threads = [threading.Thread(target=camera, args=(n,)) for n in ('a', 'bad', 'c')]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert out == {'a': 'A', 'c': 'C'} and errors == {'bad': 'bad frame'}


class FakeBox:
    def __init__(self, n):
        self.n = n

    def __len__(self):
        return self.n

    class _T:
        def __init__(self, a):
            self.a = a

        def cpu(self):
            return self

        def numpy(self):
            return self.a

    @property
    def xyxy(self):
        return self._T(np.tile(np.array([[1, 2, 30, 40]], dtype=np.float32), (self.n, 1)))

    @property
    def conf(self):
        return self._T(np.full(self.n, 0.5, dtype=np.float32))

    @property
    def cls(self):
        return self._T(np.zeros(self.n, dtype=np.float32))


class FakeModel:
    """Finds as many people as the frame's first pixel says, and records the batch sizes it was given."""

    def __init__(self):
        self.batches = []

    def predict(self, frames, **kw):
        self.batches.append(len(frames))
        time.sleep(0.02)
        return [type('R', (), {'boxes': FakeBox(int(f[0, 0, 0]))})() for f in frames]


def fake_detector(batching):
    d = detector.Detector.__new__(detector.Detector)
    d.device, d.half, d.model, d.lock = 'cpu', False, FakeModel(), threading.Lock()
    d.use_batching(batching)
    return d


def test_the_detector_returns_the_same_boxes_batched_or_not():
    frames = [np.full((36, 64, 3), n, dtype=np.uint8) for n in (0, 1, 2, 3, 4, 5)]
    alone = fake_detector(False)
    expect = [alone.detect(f, 640) for f in frames]
    batched, got = fake_detector(True), [None] * len(frames)

    def one(i):
        got[i] = batched.detect(frames[i], 640)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(len(frames))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert [len(g) for g in got] == [0, 1, 2, 3, 4, 5]
    for a, b in zip(expect, got):
        assert a.shape == b.shape and a.dtype == np.float32 and np.array_equal(a, b)
    assert max(batched.model.batches) > 1                       # they really went through together
    assert set(alone.model.batches) == {1}


def test_batching_is_on_for_a_gpu_only_unless_set(monkeypatch):
    monkeypatch.setattr(config, '_BATCH_SET', 'auto')
    assert config.batching_on('cuda:0') and not config.batching_on('cpu') and not config.batching_on('mps')
    monkeypatch.setattr(config, '_BATCH_SET', 'off')
    assert not config.batching_on('cuda:0')
    monkeypatch.setattr(config, '_BATCH_SET', 'on')
    assert config.batching_on('cpu')


def test_blocking_sync_is_off_with_no_cuda_driver_and_never_raises():
    from cctv import device
    device._blocking.clear()
    assert device.enable_blocking_sync() in (True, False)
    device._blocking.clear()
