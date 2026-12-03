"""Is detection faster with the GPU offload changes? Runs the same cameras through the detectors twice, one frame at a time per
camera (how the service worked before) and with cross-camera batching (batching.py), and prints in the console which is faster,
how much CPU each frame costs, and whether the detections came out the same.

    cd backend
    python tools/detect_speed.py                       # 8 cameras, 15 s a mode, the shipped sample videos, people and vehicles
    python tools/detect_speed.py --cameras 16 --seconds 30 --models det,fire,pose
    python tools/detect_speed.py --require-faster      # exit code 1 if batching is not faster (for a deployment check)

What it measures, per mode: camera frames a second (one camera frame = one pass of every model chosen with --models), CPU
milliseconds per camera frame and cores busy (this process, every thread), the time one call waits (median and 95th percentile),
GPU busy % when nvidia-smi is there, and the size of the batches. The detections are compared frame by frame; a batch must
give boxes within 1 pixel and 0.02 confidence of the same frame alone.

Settings it reads: CCTV_DEVICE (auto), CCTV_BATCH_MAX (16), CCTV_BATCH_WAIT_MS (2), CCTV_CUDA_SPIN (1 keeps the
spinning wait; the default sleeps, which is where most of the CPU saving on a GPU comes from)."""
import argparse
import os
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cctv import config, device as device_module                                                    # noqa: E402

VEHICLES_AND_PEOPLE = (0, 2, 3, 5, 7)


def load_frames(folder, per_clip, width):
    import cv2
    clips = sorted(p for p in Path(folder).glob('*') if p.suffix.lower() in config.VIDEO_SUFFIXES and not p.name.startswith('._'))
    frames = []
    for clip in clips:
        cap = cv2.VideoCapture(str(clip))
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        for k in range(per_clip):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(total * (k + 0.5) / per_clip) if total else k * 10)
            ok, frame = cap.read()
            if not ok:
                continue
            if frame.shape[1] > width:
                frame = cv2.resize(frame, (width, int(frame.shape[0] * width / frame.shape[1])))
            frames.append(frame)
        cap.release()
    if not frames:
        raise SystemExit(f'no video frames found in {folder}')
    return frames


def gpu_busy_sampler(stop, samples):
    while not stop.is_set():
        try:
            out = subprocess.run(['nvidia-smi', '--query-gpu=utilization.gpu', '--format=csv,noheader,nounits'],
                                 capture_output=True, text=True, timeout=3).stdout.split()
            samples.append(float(out[0]))
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            return
        stop.wait(0.5)


def run_mode(label, calls, frames, cameras, seconds, warm=2.0):
    """`calls` is the list of (name, function(frame)) one camera frame goes through. Returns the measurements."""
    stop, counted = threading.Event(), threading.Event()
    done, waits, lock = [0] * cameras, [], threading.Lock()

    def camera(i):
        k = i
        while not stop.is_set():
            frame = frames[k % len(frames)]
            k += cameras
            for _, call in calls:
                t0 = time.perf_counter()
                call(frame)
                if counted.is_set():
                    with lock:
                        waits.append(time.perf_counter() - t0)
            if counted.is_set():
                done[i] += 1

    threads = [threading.Thread(target=camera, args=(i,), daemon=True) for i in range(cameras)]
    for t in threads:
        t.start()
    time.sleep(warm)
    gpu, gpu_stop = [], threading.Event()
    threading.Thread(target=gpu_busy_sampler, args=(gpu_stop, gpu), daemon=True).start()
    cpu0, wall0 = time.process_time(), time.perf_counter()
    counted.set()
    time.sleep(seconds)
    counted.clear()
    cpu, wall = time.process_time() - cpu0, time.perf_counter() - wall0
    stop.set()
    gpu_stop.set()
    for t in threads:
        t.join(timeout=30)
    frames_done = sum(done)
    waits.sort()
    return {
        'label': label, 'frames': frames_done, 'fps': frames_done / wall,
        'cpu_ms': cpu * 1000 / max(1, frames_done), 'cores': cpu / wall,
        'wait_p50': statistics.median(waits) * 1000 if waits else 0, 'wait_p95': waits[int(len(waits) * 0.95)] * 1000 if waits else 0,
        'gpu': statistics.mean(gpu) if gpu else None,
    }


def same_boxes(a, b):
    a, b = np.asarray(a, dtype=float).reshape(-1, 6), np.asarray(b, dtype=float).reshape(-1, 6)
    if len(a) != len(b):
        return False
    if not len(a):
        return True
    a, b = a[np.lexsort((a[:, 0], a[:, 1]))], b[np.lexsort((b[:, 0], b[:, 1]))]
    return bool(np.abs(a[:, :4] - b[:, :4]).max() <= 1.0 and np.abs(a[:, 4] - b[:, 4]).max() <= 0.02 and (a[:, 5] == b[:, 5]).all())


def describe_diff(a, b):
    """Say exactly how two detection lists differ: boxes only one side has (with confidence), and how far matching boxes moved."""
    a, b = np.asarray(a, dtype=float).reshape(-1, 6), np.asarray(b, dtype=float).reshape(-1, 6)

    def overlap(p, q):
        w, h = min(p[2], q[2]) - max(p[0], q[0]), min(p[3], q[3]) - max(p[1], q[1])
        inter = max(0, w) * max(0, h)
        return inter / max(1e-9, (p[2] - p[0]) * (p[3] - p[1]) + (q[2] - q[0]) * (q[3] - q[1]) - inter)

    only_a = [r for r in a if not any(r[5] == q[5] and overlap(r, q) >= 0.5 for q in b)]
    only_b = [q for q in b if not any(r[5] == q[5] and overlap(r, q) >= 0.5 for r in a)]
    moved = [max(abs(r[:4] - q[:4])) for r in a for q in b if r[5] == q[5] and overlap(r, q) >= 0.5]
    parts = [f'{len(a)} boxes alone vs {len(b)} batched']
    if only_a:
        parts.append('only alone: ' + ', '.join(f'class {int(r[5])} conf {r[4]:.2f}' for r in only_a))
    if only_b:
        parts.append('only batched: ' + ', '.join(f'class {int(r[5])} conf {r[4]:.2f}' for r in only_b))
    if moved:
        parts.append(f'matching boxes moved up to {max(moved):.1f} px')
    return '; '.join(parts)


def compare_detections(detector, frames, size):
    """Each frame alone, then every frame at once from its own thread (so the batcher really batches). Returns (same, total)."""
    detector.use_batching(False)
    alone = [detector.detect(f, size, VEHICLES_AND_PEOPLE, conf=0.05) for f in frames]
    detector.use_batching(True)
    together = [None] * len(frames)

    def one(i):
        together[i] = detector.detect(frames[i], size, VEHICLES_AND_PEOPLE, conf=0.05)

    threads = [threading.Thread(target=one, args=(i,)) for i in range(len(frames))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    got = tot = 0
    for i, (a, b) in enumerate(zip(alone, together)):
        g, t = match_rate(a, b)
        got, tot = got + g, tot + t
        if not same_boxes(a, b):
            print(f'  frame {i} differs: {describe_diff(a, b)}', flush=True)
    compare_detections.agree = got / tot if tot else 1.0
    return sum(same_boxes(a, b) for a, b in zip(alone, together)), len(frames)


def match_rate(reference, other):
    """Share of the boxes (confidence 0.3 or more) of `reference` that `other` has too (same class, overlap 0.7 or more), and the same the
    other way round: how much a different engine agrees with PyTorch. 1.0 is the same boxes."""
    def iou(a, b):
        w, h = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
        inter = max(0, w) * max(0, h)
        return inter / max(1e-9, (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)

    def share(x, y):
        x = [r for r in np.asarray(x).reshape(-1, 6) if r[4] >= 0.3]
        y = [r for r in np.asarray(y).reshape(-1, 6) if r[4] >= 0.3]
        return (sum(any(r[5] == q[5] and iou(r, q) >= 0.7 for q in y) for r in x), len(x))
    a, b, c, d = *share(reference, other), *share(other, reference)
    return a + c, b + d


def stage_tensorrt(frames, args, size, calls_for, before_fps):
    """Detections with TensorRT engines, batched, against batched PyTorch: speed, CPU, and how much the boxes agree."""
    import os
    from cctv import detector as detectors
    os.environ['CCTV_TENSORRT'] = 'on'
    print('\n[TensorRT] building or loading the engine (the first time takes minutes) ...', flush=True)
    trt = detectors.Detector()
    if trt.runtime != 'tensorrt':
        return None, 'TensorRT engine not available here (see the message above); skipped'
    trt.use_batching(True)
    r = run_mode('batched + TensorRT', calls_for(trt), frames, args.cameras, args.seconds)
    plain = detectors.Detector.__new__(detectors.Detector)
    os.environ['CCTV_TENSORRT'] = 'off'
    plain = detectors.Detector()
    got, total = 0, 0
    for f in frames:
        ref = plain.detect(f, size, VEHICLES_AND_PEOPLE, conf=0.05)
        eng = trt.detect(f, size, VEHICLES_AND_PEOPLE, conf=0.05)
        g, t = match_rate(ref, eng)
        got, total = got + g, total + t
    r['agree'] = got / total if total else 1.0
    del trt, plain
    return r, None


def stage_decode(args, streams):
    """Decoding video files: OpenCV on the CPU against the GPU's NVDEC, `streams` at once."""
    from cctv import accel
    clips = sorted(p for p in Path(args.clips).glob('*') if p.suffix.lower() in config.VIDEO_SUFFIXES and not p.name.startswith('._'))
    if not clips:
        return None, 'no videos to decode'
    import cv2

    def run(opener, seconds):
        stop, count, px = threading.Event(), [0] * streams, [0] * streams

        def worker(i):
            path = str(clips[i % len(clips)])
            while not stop.is_set():
                cap = opener(path)
                if cap is None:
                    stop.set()
                    return
                while not stop.is_set():
                    ok, frame = cap.read()
                    if not ok:
                        break
                    count[i] += 1
                    px[i] += frame.shape[0] * frame.shape[1]
                cap.release()
        ts = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(streams)]
        for t in ts:
            t.start()
        time.sleep(3)
        c0, p0, cpu0, w0 = sum(count), sum(px), time.process_time(), time.perf_counter()
        time.sleep(seconds)
        done, pix, cpu, wall = sum(count) - c0, sum(px) - p0, time.process_time() - cpu0, time.perf_counter() - w0
        stop.set()
        for t in ts:
            t.join(timeout=20)
        return dict(fps=done / wall, cpu_ms=cpu * 1000 / max(1, done), cores=cpu / wall, mp=pix / max(1, done) / 1e6)

    before = run(lambda p: cv2.VideoCapture(p, cv2.CAP_FFMPEG), args.seconds / 2)
    probe = accel.open_file(str(clips[0]))
    if probe is None:
        return (before, None), 'NVDEC not available here (see the message above); skipped'
    probe.release()
    after = run(lambda p: accel.open_file(p), args.seconds / 2)
    return (before, after), None


def stage_jpeg(frames, seconds):
    """JPEG-encoding 1080p pictures: OpenCV on the CPU against nvJPEG."""
    from cctv import accel
    import cv2
    big = [cv2.resize(f, (1920, 1080)) if f.shape[1] != 1920 else f for f in frames[:8]]

    def run(gpu):
        accel._jpeg_state['ok'] = None
        import os
        os.environ['CCTV_NVJPEG'] = 'on' if gpu else 'off'
        if gpu and not accel._nvjpeg_ready():
            return None
        for f in big:
            accel.encode_jpeg(f, 85)
        n, cpu0, w0 = 0, time.process_time(), time.perf_counter()
        while time.perf_counter() - w0 < seconds:
            for f in big:
                accel.encode_jpeg(f, 85)
                n += 1
        wall, cpu = time.perf_counter() - w0, time.process_time() - cpu0
        return dict(ms=wall * 1000 / n, cpu_ms=cpu * 1000 / n, size=len(accel.encode_jpeg(big[0], 85)))
    before = run(False)
    after = run(True)
    return before, after


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--cameras', type=int, default=8, help='camera threads asking for frames at once (default 8)')
    ap.add_argument('--seconds', type=float, default=15, help='length of each measurement (default 15)')
    ap.add_argument('--models', default='det', help='comma list of det, fire, pose: the models every camera frame goes through')
    ap.add_argument('--size', type=int, default=0, help='detection picture size (default: the service setting for this device)')
    ap.add_argument('--clips', default=str(config.SAMPLES), help='folder of videos to take frames from (default: the shipped samples)')
    ap.add_argument('--width', type=int, default=1920, help='frames wider than this are resized to it (default 1920)')
    ap.add_argument('--require-faster', action='store_true', help='exit 1 if batching is not at least 10%% faster')
    args = ap.parse_args()

    from cctv import detector as detectors
    os.environ['CCTV_TENSORRT'] = 'off'           # the first two measurements are PyTorch; TensorRT is measured as its own step
    wanted = [m.strip() for m in args.models.split(',') if m.strip()]
    size = args.size or config.detect_size_limit()
    print(f'loading models ({", ".join(wanted)}) ...', flush=True)
    models = {}
    if 'det' in wanted:
        models['det'] = detectors.Detector()
    if 'fire' in wanted:
        models['fire'] = detectors.FireDetector()
    if 'pose' in wanted:
        models['pose'] = detectors.PoseDetector()
    any_model = next(iter(models.values()))
    dev = any_model.device
    frames = load_frames(args.clips, per_clip=3, width=args.width)
    sync = device_module.enable_blocking_sync() if str(dev).startswith('cuda') else None

    calls = []
    if 'det' in models:
        calls.append(('det', lambda f: models['det'].detect(f, size, VEHICLES_AND_PEOPLE, conf=0.05)))
    if 'fire' in models:
        calls.append(('fire', lambda f: models['fire'].detect(f)))
    if 'pose' in models:
        calls.append(('pose', lambda f: models['pose'].detect(f, 640)))

    print(f'device {dev}  |  {args.cameras} cameras  |  detect size {size}  |  {len(frames)} distinct frames from {args.clips}')
    print(f'CUDA blocking sync (the waits sleep instead of spin): {sync if sync is not None else "n/a, not an NVIDIA GPU"}')
    print(f'batch max {config.batch_max()}, wait {config.batch_wait_ms()} ms, {args.seconds:.0f} s a mode\n', flush=True)

    results = {}
    for label, on in (('one frame a call (before)', False), ('batched across cameras (now)', True)):
        for m in models.values():
            m.use_batching(on)
        print(f'measuring: {label} ...', flush=True)
        results[on] = run_mode(label, calls, frames, args.cameras, args.seconds)
        results[on]['batch'] = {k: (m._batcher.average_batch, m._batcher.largest) for k, m in models.items() if m._batcher} if on else {}

    same = total = 0
    if 'det' in models:
        print('checking the detections are the same ...', flush=True)
        same, total = compare_detections(models['det'], frames, size)

    before, after = results[False], results[True]
    print('\n' + '=' * 92)
    print(f'{"":30}{"camera fps":>12}{"CPU ms/frame":>14}{"cores busy":>12}{"wait p50":>10}{"wait p95":>10}{"GPU busy":>10}')
    for r in (before, after):
        gpu = f'{r["gpu"]:.0f}%' if r['gpu'] is not None else 'n/a'
        print(f'{r["label"]:30}{r["fps"]:>12.1f}{r["cpu_ms"]:>14.1f}{r["cores"]:>12.2f}{r["wait_p50"]:>8.0f}ms{r["wait_p95"]:>8.0f}ms{gpu:>10}')
    print('=' * 92)
    for name, (avg, big) in after['batch'].items():
        print(f'batches ({name}): {avg:.1f} frames on average, {big} at most')
    speed = after['fps'] / before['fps'] if before['fps'] else 0.0
    cpu_cut = before['cpu_ms'] / after['cpu_ms'] if after['cpu_ms'] else 0.0
    if total:
        agree = getattr(compare_detections, 'agree', 1.0) * 100
        print(f'detections identical: {same} of {total} frames; the same boxes (class, overlap 0.7+, confidence 0.3+) on {agree:.1f}%'
              + ('' if same == total else '  <-- batch composition changes half-precision results slightly'))
    if speed >= 1.10:
        verdict = f'FASTER: {speed:.2f}x the camera frames a second, {cpu_cut:.1f}x less CPU per frame'
    elif speed >= 0.90:
        verdict = f'ABOUT THE SAME speed ({speed:.2f}x), {cpu_cut:.1f}x CPU per frame ' + ('(less)' if cpu_cut > 1 else '(more)')
    else:
        verdict = f'SLOWER: {speed:.2f}x the camera frames a second ({cpu_cut:.1f}x CPU per frame)'
    print(f'\nRESULT: {verdict}')
    if not str(dev).startswith('cuda'):
        print('Note: this machine has no NVIDIA GPU, so the service leaves batching off here (CCTV_BATCH=auto). The big gains are on CUDA.')
    lines = [('batching across cameras', speed, cpu_cut)]

    if str(dev).startswith('cuda') and 'det' in models:
        r, why = stage_tensorrt(frames, args, size, lambda d: [('det', lambda f: d.detect(f, size, VEHICLES_AND_PEOPLE, conf=0.05))], after['fps'])
        print('\n[TensorRT]', why or f'{r["fps"]:.1f} camera fps, {r["cpu_ms"]:.1f} CPU ms/frame, {r["cores"]:.2f} cores; boxes agree with PyTorch on {r["agree"] * 100:.1f}%')
        if r:
            lines.append(('TensorRT engines', r['fps'] / after['fps'], after['cpu_ms'] / r['cpu_ms']))
    else:
        print('\n[TensorRT] skipped: needs an NVIDIA GPU')

    if str(dev).startswith('cuda'):
        res, why = stage_decode(args, args.cameras)
        if res:
            b, a = res
            print(f'\n[NVDEC] OpenCV on the CPU: {b["fps"]:.0f} frames/s, {b["cpu_ms"]:.1f} CPU ms/frame, {b["cores"]:.1f} cores')
            if a:
                print(f'[NVDEC] GPU decoder:       {a["fps"]:.0f} frames/s, {a["cpu_ms"]:.1f} CPU ms/frame, {a["cores"]:.1f} cores')
                lines.append(('NVDEC video decode', a['fps'] / b['fps'], b['cpu_ms'] / a['cpu_ms']))
            else:
                print('[NVDEC]', why)
        else:
            print('\n[NVDEC]', why)
        b, a = stage_jpeg(frames, 5)
        if a:
            print(f'\n[nvJPEG] CPU encoder: {b["ms"]:.2f} ms ({b["cpu_ms"]:.2f} CPU ms) per 1080p picture, {b["size"] // 1024} KB')
            print(f'[nvJPEG] GPU encoder: {a["ms"]:.2f} ms ({a["cpu_ms"]:.2f} CPU ms) per 1080p picture, {a["size"] // 1024} KB')
            lines.append(('nvJPEG encode', b['ms'] / a['ms'], b['cpu_ms'] / a['cpu_ms']))
        else:
            print('\n[nvJPEG] not available here; skipped')
    else:
        print('[NVDEC] and [nvJPEG] skipped: need an NVIDIA GPU')

    print('\n' + '=' * 60 + '\nSUMMARY (higher is better)')
    print(f'{"step":28}{"speed x":>10}{"less CPU x":>14}')
    for name, sp, cp in lines:
        print(f'{name:28}{sp:>10.2f}{cp:>14.1f}')
    print('=' * 60)
    sys.exit(1 if args.require_faster and any(sp < 1.10 for _, sp, _ in lines) else 0)


if __name__ == '__main__':
    main()
