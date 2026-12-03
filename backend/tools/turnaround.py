"""Turnaround benchmark: how long the real service takes to analyse the 11 sample cameras, and what it costs in CPU and GPU.

    PY=<the service's python>
    $PY backend/tools/turnaround.py                      # every configuration below, one after the other
    $PY backend/tools/turnaround.py --configs baseline,all --out result.json

For each configuration it starts the service on its own port with its own empty data folder, gives it the sample cameras of
seed/state.json (their videos are in backend/samples), and times how long each camera takes to analyse its video once with
every rule on (the pass a sample camera makes when it is added): sync to "analysed once". While the service works it samples
once a second: the CPU of the service and its tracker workers, memory, and on an NVIDIA GPU the GPU's busy share, its memory,
the video decoder and encoder, and power. Afterwards it prints one comparison table against the first configuration.

Configurations (each switches the optimisation on its own, except `all`):
    baseline   one frame at a time, PyTorch models, OpenCV decode and JPEG on the CPU, CUDA's default spinning wait
    batching   frames of different cameras go through a model together, and waits for the GPU sleep instead of spinning
    tensorrt   TensorRT FP16 engines for the detector, fire and pose models
    nvdec      the video decoder of the GPU for sample files
    nvjpeg     JPEG compression on the GPU
    all        all of the above, which is what the service does by itself on a CUDA machine

Engines are built the first time (minutes) and kept in a folder shared by the runs; a configuration that needs one gets it
in a first, unmeasured run. Run it on an idle machine."""
import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
OFF = dict(CCTV_BATCH='off', CCTV_TENSORRT='off', CCTV_NVDEC='off', CCTV_NVJPEG='off', CCTV_CUDA_SPIN='1')
CONFIGS = {
    'baseline': dict(OFF),
    'batching': dict(OFF, CCTV_BATCH='on', CCTV_CUDA_SPIN=''),   # on a machine without CUDA the service leaves this off by itself; here it is forced
    'tensorrt': dict(OFF, CCTV_TENSORRT='on'),
    'nvdec': dict(OFF, CCTV_NVDEC='on'),
    'nvjpeg': dict(OFF, CCTV_NVJPEG='on'),
    'all': dict(CCTV_BATCH='on', CCTV_TENSORRT='on', CCTV_NVDEC='on', CCTV_NVJPEG='on', CCTV_CUDA_SPIN=''),
}


def call(port, path, body=None):
    request = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=json.dumps(body).encode() if body is not None else None,
                                     method='POST' if body is not None else 'GET', headers={'content-type': 'application/json'})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def smi(fields):
    try:
        out = subprocess.run(['nvidia-smi', f'--query-gpu={fields}', '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=5)
        if out.returncode:
            return None
        return [float(v) if v.strip() not in ('', 'N/A', '[N/A]', '[Not Supported]') else None for v in out.stdout.strip().splitlines()[0].split(',')]
    except Exception:                                                                                   # noqa: BLE001
        return None


def mac_gpu_busy():
    """The Apple GPU's busy share in percent (ioreg, no sudo); None elsewhere."""
    import re
    try:
        out = subprocess.run(['ioreg', '-r', '-d', '1', '-c', 'AGXAccelerator'], capture_output=True, text=True, timeout=5).stdout
        found = re.search(r'"Device Utilization %"=(\d+)', out)
        return float(found.group(1)) if found else None
    except Exception:                                                                                   # noqa: BLE001
        return None


class Sampler(threading.Thread):
    """Once a second: CPU cores used by the service tree, memory, and the GPU's counters."""

    FIELDS = ['utilization.gpu', 'utilization.memory', 'memory.used', 'power.draw', 'utilization.decoder', 'utilization.encoder']

    def __init__(self, pid):
        super().__init__(daemon=True)
        import psutil
        self.psutil, self.pid, self.rows, self.stop_flag = psutil, pid, [], threading.Event()
        self.fields = self.FIELDS if smi(','.join(self.FIELDS)) else (self.FIELDS[:4] if smi(','.join(self.FIELDS[:4])) else None)
        self.last = {}

    def tree(self):
        try:
            root = self.psutil.Process(self.pid)
            return [root] + root.children(recursive=True)
        except self.psutil.Error:
            return []

    def cpu_seconds(self):
        total = 0.0
        for p in self.tree():
            try:
                t = p.cpu_times()
                total += t.user + t.system
                self.last[p.pid] = t.user + t.system
            except self.psutil.Error:
                pass
        return total + 0.0

    def run(self):
        before, at = self.cpu_seconds(), time.time()
        while not self.stop_flag.wait(1.0):
            now = time.time()
            cpu = self.cpu_seconds()
            rss = 0
            for p in self.tree():
                try:
                    rss += p.memory_info().rss
                except self.psutil.Error:
                    pass
            row = dict(t=now, cores=(cpu - before) / max(now - at, 1e-6), rss_mb=rss / 1048576, host=self.psutil.cpu_percent(interval=None))
            before, at = cpu, now
            if not self.fields:
                g = mac_gpu_busy()
                if g is not None:
                    row['gpu'] = g
            if self.fields:
                g = smi(','.join(self.fields))
                if g:
                    row.update(zip(('gpu', 'gpu_mem_util', 'gpu_mem_mb', 'power_w', 'decoder', 'encoder'), g))
            self.rows.append(row)


def one_run(config_name, env_extra, args, shared_models, first):
    port = args.port
    work = Path(args.work) / f'{config_name}{"-build" if first else ""}'
    shutil.rmtree(work, ignore_errors=True)
    (work / 'uploads').mkdir(parents=True)
    models = work / 'models'
    shared_models.mkdir(parents=True, exist_ok=True)
    models.symlink_to(shared_models, target_is_directory=True)           # engines built once are reused by every run
    state = json.loads((HERE / 'seed' / 'state.json').read_text())
    for cam in state['cameras']:
        shutil.copy(HERE / 'samples' / f'{cam["source"]["uploadId"]}.mp4', work / 'uploads' / f'{cam["source"]["uploadId"]}.mp4')
    env = dict(os.environ, CCTV_DATA=str(work), CCTV_ANALYSE_EVERY='0', CCTV_ANALYSE_ONCE='on')
    env.update({k: v for k, v in env_extra.items() if v != ''})
    for k, v in env_extra.items():
        if v == '':
            env.pop(k, None)
    if args.device:
        env['CCTV_DEVICE'] = args.device
    log = open(work / 'service.log', 'w')
    service = subprocess.Popen([sys.executable, '-m', 'cctv.server', '--port', str(port)], cwd=HERE, env=env, stdout=log, stderr=subprocess.STDOUT)
    sampler = Sampler(service.pid)
    try:
        for _ in range(180):
            try:
                call(port, '/api/health')
                break
            except Exception:                                                                           # noqa: BLE001
                time.sleep(1)
        sampler.start()
        began = time.time()
        problems = call(port, '/api/sync', dict(cameras=state['cameras'], rules=state['rules'], replace=True)).get('problems')
        if problems:
            print('  sync problems:', problems, flush=True)
        done_at, first_frame, last = {}, None, {}
        limit = began + args.timeout
        while time.time() < limit and len(done_at) < len(state['cameras']):
            time.sleep(0.5)
            cams = call(port, '/api/events?since=0')['cameras']
            for cam_id, st in cams.items():
                if st.get('frames', 0) and first_frame is None:
                    first_frame = time.time() - began
                if st.get('analysedOnce') and cam_id not in done_at:
                    done_at[cam_id] = time.time() - began
                last[cam_id] = st
        wall = time.time() - began
        sampler.stop_flag.set()
        sampler.join(timeout=5)
        names = {c['id']: c.get('name', c['id']) for c in state['cameras']}
        frames = sum(st.get('frames', 0) for st in last.values())
        cpu_total = sampler.cpu_seconds()
        rows = [r for r in sampler.rows if r['t'] >= began]
        stage = {}
        for st in last.values():
            for k, v in (st.get('stageMs') or {}).items():
                stage.setdefault(k, []).append(v)
        runtimes = {st.get('decoder') for st in last.values() if st.get('decoder')}

        def stat(key, how=statistics.fmean):
            vals = [r[key] for r in rows if r.get(key) is not None]
            return how(vals) if vals else None
        return dict(config=config_name, wall=wall, finished=len(done_at), cameras=len(state['cameras']), first_frame=first_frame,
                    per_camera={names[c]: round(t, 1) for c, t in sorted(done_at.items(), key=lambda kv: kv[1])},
                    mean_camera=statistics.fmean(done_at.values()) if done_at else None, frames=frames,
                    cpu_seconds=cpu_total, cores_avg=stat('cores'), cores_peak=stat('cores', max), host_avg=stat('host'),
                    rss_peak=stat('rss_mb', max), gpu_avg=stat('gpu'), gpu_peak=stat('gpu', max), gpu_mem_avg=stat('gpu_mem_util'),
                    gpu_mb_peak=stat('gpu_mem_mb', max), decoder_avg=stat('decoder'), decoder_peak=stat('decoder', max),
                    encoder_avg=stat('encoder'), power_avg=stat('power_w'), power_peak=stat('power_w', max),
                    stage_ms={k: round(statistics.fmean(v), 1) for k, v in stage.items()}, decoders=sorted(runtimes),
                    series=[{k: (round(v, 1) if isinstance(v, float) else v) for k, v in r.items() if k != 't'} for r in rows])
    finally:
        sampler.stop_flag.set()
        service.terminate()
        try:
            service.wait(timeout=15)
        except subprocess.TimeoutExpired:
            service.kill()
        log.close()


def fmt(v, spec='.1f', none='-'):
    return none if v is None else format(v, spec)


def show(result):
    print(f'\n== {result["config"]}: {result["finished"]}/{result["cameras"]} cameras finished in {result["wall"]:.1f} s '
          f'(mean {fmt(result["mean_camera"])} s each, first frame after {fmt(result["first_frame"])} s)', flush=True)
    print('   per camera (s):', ', '.join(f'{k.split(" ")[0]} {v}' for k, v in result['per_camera'].items()))
    print(f'   CPU: {result["cpu_seconds"]:.0f} CPU-seconds, {fmt(result["cores_avg"], ".2f")} cores on average, peak {fmt(result["cores_peak"], ".2f")}; '
          f'memory peak {fmt(result["rss_peak"], ".0f")} MB')
    print(f'   GPU: busy {fmt(result["gpu_avg"], ".0f")}% on average (peak {fmt(result["gpu_peak"], ".0f")}%), memory {fmt(result["gpu_mb_peak"], ".0f")} MB, '
          f'decoder {fmt(result["decoder_avg"], ".0f")}%, power {fmt(result["power_avg"], ".0f")} W')
    print('   per frame, ms:', ', '.join(f'{k} {v}' for k, v in sorted(result['stage_ms'].items(), key=lambda kv: -kv[1])), flush=True)


def compare(results):
    base = results[0]
    print('\n' + '=' * 118)
    print(f'{"configuration":<10} {"turnaround":>11} {"speed-up":>9} {"mean/camera":>12} {"frames/s":>9} {"CPU-s":>7} {"CPU cut":>8} {"cores":>6} '
          f'{"GPU avg":>8} {"GPU peak":>9} {"decoder":>8} {"GPU MB":>7} {"RAM MB":>7}')
    for r in results:
        speed = base['wall'] / r['wall'] if r['wall'] else 0
        cut = base['cpu_seconds'] / r['cpu_seconds'] if r['cpu_seconds'] else 0
        print(f'{r["config"]:<10} {r["wall"]:>9.1f} s {speed:>8.2f}x {fmt(r["mean_camera"]):>10} s {r["frames"] / r["wall"]:>9.1f} {r["cpu_seconds"]:>7.0f} '
              f'{cut:>7.2f}x {fmt(r["cores_avg"], ".2f"):>6} {fmt(r["gpu_avg"], ".0f"):>7}% {fmt(r["gpu_peak"], ".0f"):>8}% {fmt(r["decoder_avg"], ".0f"):>7}% '
              f'{fmt(r["gpu_mb_peak"], ".0f"):>7} {fmt(r["rss_peak"], ".0f"):>7}')
    print('turnaround = from adding the cameras to the last one finishing its pass; CPU-s = CPU seconds used by the service and its tracker workers')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--configs', default=','.join(CONFIGS))
    ap.add_argument('--out', default='turnaround.json')
    ap.add_argument('--work', default=str(Path.cwd() / 'turnaround_data'))
    ap.add_argument('--port', type=int, default=8851)
    ap.add_argument('--device', default=os.environ.get('CCTV_DEVICE', ''))
    ap.add_argument('--timeout', type=int, default=900, help='seconds to wait for all cameras in one run')
    args = ap.parse_args()
    shared = Path(args.work) / 'engines'
    results = []
    nvidia = shutil.which('nvidia-smi') is not None
    for name in args.configs.split(','):
        env = CONFIGS[name]
        if not nvidia and name in ('tensorrt', 'nvdec', 'nvjpeg', 'all'):
            print(f'\n[{name}] skipped: needs an NVIDIA GPU (this machine has none)', flush=True)
            continue
        if env.get('CCTV_TENSORRT') == 'on':
            print(f'\n[{name}] first run builds the TensorRT engines (not measured) ...', flush=True)
            one_run(name, env, args, shared, first=True)
        print(f'\n[{name}] measuring ...', flush=True)
        result = one_run(name, env, args, shared, first=False)
        show(result)
        results.append(result)
        Path(args.out).write_text(json.dumps(results, indent=1))
    compare(results)


if __name__ == '__main__':
    main()
