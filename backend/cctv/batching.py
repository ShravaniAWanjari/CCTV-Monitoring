"""Cross-camera batching: one model pass for the frames several cameras are waiting on.

Every camera runs on its own thread and asks the shared detector for one frame at a time, so the GPU did one frame per call
and the CPU paid the whole per-call cost (Python, preprocessing, launch, a spinning wait) for every frame. Measured on one L4
with the 7-model mix, a batch of 16 cut the CPU per camera frame from 123 ms to 23 ms, and 9 ms with the blocking-sync flag
(device.enable_blocking_sync). Detections are the same: a batch only holds frames of one size, model settings and class list.

The batcher is a single worker thread. A camera calls submit() and waits; the worker takes what has queued up (waiting a
couple of milliseconds for company), groups it by key, runs each group in chunks of at most `max_batch`, and hands every
camera its own result. With one camera it is a batch of one, a couple of milliseconds slower."""
import queue
import threading
import time


class _Item:
    __slots__ = ('key', 'frame', 'done', 'result', 'error')

    def __init__(self, key, frame):
        self.key, self.frame, self.done, self.result, self.error = key, frame, threading.Event(), None, None


class MicroBatcher:
    def __init__(self, run, max_batch=16, wait_ms=2.0, name='batcher'):
        """`run(key, frames)` returns one result per frame, in order. It is called on the worker thread only."""
        self._run = run
        self.max_batch = max(1, int(max_batch))
        self.wait = max(0.0, float(wait_ms)) / 1000.0
        self._queue = queue.Queue()
        self.batches = 0
        self.frames = 0
        self.largest = 0
        self.thread = threading.Thread(target=self._work, name=name, daemon=True)
        self.thread.start()

    def submit(self, key, frame):
        item = _Item(key, frame)
        self._queue.put(item)
        item.done.wait()
        if item.error is not None:
            raise item.error
        return item.result

    @property
    def average_batch(self):
        return self.frames / self.batches if self.batches else 0.0

    def _gather(self):
        items = [self._queue.get()]
        deadline = time.monotonic() + self.wait
        while len(items) < self.max_batch * 4:
            left = deadline - time.monotonic()
            try:
                items.append(self._queue.get_nowait() if left <= 0 else self._queue.get(timeout=left))
            except queue.Empty:
                break
        return items

    def _work(self):
        while True:
            items = self._gather()
            groups = {}
            for item in items:
                groups.setdefault(item.key, []).append(item)
            for key, group in groups.items():
                for start in range(0, len(group), self.max_batch):
                    self._finish(key, group[start:start + self.max_batch])

    def _finish(self, key, chunk):
        try:
            results = self._run(key, [item.frame for item in chunk])
            if len(results) != len(chunk):
                raise RuntimeError(f'the batch run returned {len(results)} results for {len(chunk)} frames')
        except Exception as error:                                                                      # noqa: BLE001
            if len(chunk) == 1:
                chunk[0].error = error
            else:       # one bad frame must not take the others down: run them one at a time
                for item in chunk:
                    try:
                        item.result = self._run(key, [item.frame])[0]
                    except Exception as single:                                                          # noqa: BLE001
                        item.error = single
        else:
            for item, result in zip(chunk, results):
                item.result = result
            self.batches += 1
            self.frames += len(chunk)
            self.largest = max(self.largest, len(chunk))
        for item in chunk:
            item.done.set()
