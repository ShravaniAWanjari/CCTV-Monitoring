"""Which device the models run on, one rule for the detectors and the tracker.

CCTV_DEVICE: `auto` (default) uses the first NVIDIA GPU if there is one, then Apple's GPU, then the CPU. Set it to
`cpu`, `mps`, `cuda`, or `cuda:1` to force one. A device that is not available falls back to the CPU with a message on
stderr, so a wrong setting slows detection down instead of stopping it. Needs no import of the rest of the service, so
the tracker worker (a separate Python environment) can use it too.
"""
import os
import sys

_cache = {}
_blocking = {}


def enable_blocking_sync():
    """Make every wait for the GPU sleep instead of spinning a CPU core: sets CUDA's blocking-sync scheduling flag on the
    primary context through the driver, which has to happen before PyTorch creates that context. Measured on one L4 with
    batches of frames: the CPU per camera frame fell from 23.7 ms to 9.2 ms (0.46 cores instead of 1.2) for 3% fewer frames
    a second. CCTV_CUDA_SPIN=1 keeps the default spinning wait. Returns whether the flag is set; false if the driver
    library is missing or a context already exists."""
    if 'done' in _blocking:
        return _blocking['done']
    import ctypes
    ok = False
    if os.environ.get('CCTV_CUDA_SPIN', '').strip().lower() not in ('1', 'on', 'true', 'yes'):
        for name in ('libcuda.so.1', 'nvcuda.dll', 'libcuda.dylib'):
            try:
                cuda = ctypes.CDLL(name)
            except OSError:
                continue
            try:
                if cuda.cuInit(0) != 0:
                    break
                dev = ctypes.c_int()
                if cuda.cuDeviceGet(ctypes.byref(dev), 0) != 0:
                    break
                ok = cuda.cuDevicePrimaryCtxSetFlags(dev, 0x04) == 0          # CU_CTX_SCHED_BLOCKING_SYNC
            except Exception:                                                                            # noqa: BLE001
                ok = False
            break
    _blocking['done'] = ok
    return ok


def pick_device(allow_mps=True):
    """'cuda:0', 'cuda:N', 'mps' or 'cpu'. The pose model passes allow_mps=False (it misreads keypoints there); the tracker's
    re-identification may use mps, and is told not to with CCTV_TRACKER_MPS=0."""
    key = (os.environ.get('CCTV_DEVICE', ''), allow_mps)
    if key in _cache:
        return _cache[key]
    import torch
    want = (key[0].strip().lower() or 'auto')
    cuda, mps = torch.cuda.is_available(), torch.backends.mps.is_available()
    if want == 'auto':
        device = 'cuda:0' if cuda else 'mps' if (mps and allow_mps) else 'cpu'
    elif want.startswith('cuda'):
        device = want if want != 'cuda' else 'cuda:0'
        if not cuda or (':' in device and int(device.split(':')[1] or 0) >= torch.cuda.device_count()):
            print(f'CCTV_DEVICE={want} is not available here; using the CPU', file=sys.stderr)
            device = 'cpu'
    elif want == 'mps':
        device = 'mps' if (mps and allow_mps) else 'cpu'
        if device == 'cpu':
            print('CCTV_DEVICE=mps is not available here; using the CPU', file=sys.stderr)
    elif want == 'cpu':
        device = 'cpu'
    else:
        print(f'CCTV_DEVICE={want} is not understood (use auto, cpu, mps, cuda or cuda:N); using auto', file=sys.stderr)
        os.environ['CCTV_DEVICE'] = ''
        return pick_device(allow_mps)
    if device.startswith('cuda'):
        enable_blocking_sync()
    _cache[key] = device
    return device


def half_precision(device):
    """Half precision roughly doubles speed on an NVIDIA GPU; the CPU and Apple's GPU stay in full precision."""
    return device.startswith('cuda')
