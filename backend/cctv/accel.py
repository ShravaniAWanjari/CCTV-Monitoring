"""The NVIDIA-only accelerators, each optional and each falling back to the plain path on any problem:

  TensorRT  the detectors run as FP16 TensorRT engines (a dynamic-batch engine made once per model, kept under DATA/models)
  NVDEC     video files are decoded by the GPU's decoder chip instead of the CPU (PyNvVideoCodec)
  nvJPEG    the preview, snapshot and clip pictures are JPEG-encoded on the GPU (torchvision.io.encode_jpeg)

CCTV_TENSORRT, CCTV_NVDEC and CCTV_NVJPEG take `auto` (default: on when an NVIDIA GPU and the package are there), `on`
or `off`. On the L4 test box these took the CPU per frame from 9 ms (batched PyTorch) to 2.4 ms (TensorRT), decoded 1080p at
285 frames a second a core against 59 (OpenCV), and encoded a 1080p JPEG in 0.3 ms against 8.2 ms."""
import os
import sys
import threading

import cv2
import numpy as np

from cctv import config


def _mode(name):
    return os.environ.get(name, 'auto').strip().lower()


def _wanted(name, device='cuda:0'):
    mode = _mode(name)
    if mode in ('0', 'off', 'false', 'no'):
        return False
    return True if mode in ('1', 'on', 'true', 'yes') else str(device).startswith('cuda')


def _cuda_here():
    try:
        from cctv.device import pick_device
        return pick_device().startswith('cuda')
    except Exception:                                                                                     # noqa: BLE001
        return False


# ── TensorRT ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def tensorrt_model(weights, task, imgsz, batch):
    """A YOLO model backed by a TensorRT FP16 engine made from `weights`, or None to use PyTorch. The engine is dynamic: batches of
    1 to `batch` frames and any picture size from 32 pixels up to four times `imgsz`, which is what the detectors ask for. It takes
    a few minutes to build the first time; it is kept under DATA/models, named for the weights, the GPU and the TensorRT version."""
    if not (_wanted('CCTV_TENSORRT') and _cuda_here()):
        return None
    from pathlib import Path
    try:
        import tensorrt
        import torch
        from ultralytics import YOLO
        weights = Path(weights)
        gpu = torch.cuda.get_device_name(0).replace(' ', '')
        stem = f'{weights.stem}-{int(weights.stat().st_mtime)}-{gpu}-trt{tensorrt.__version__}-b{batch}-s{imgsz}'
        home = config.DATA / 'models'
        engine = home / f'{stem}.engine'
        if not engine.exists():
            home.mkdir(parents=True, exist_ok=True)
            work = home / f'{stem}.pt'
            import shutil
            shutil.copyfile(weights, work)
            print(f'{weights.name}: building a TensorRT engine (a few minutes, once) ...', flush=True)
            made = YOLO(str(work), task=task).export(format='engine', half=True, dynamic=True, batch=batch, imgsz=imgsz, verbose=False)
            Path(made).replace(engine)
            work.unlink(missing_ok=True)
        model = YOLO(str(engine), task=task)
        print(f'{weights.name}: running as a TensorRT engine', flush=True)
        return model
    except Exception as error:                                                                            # noqa: BLE001
        print(f'{Path(weights).name}: TensorRT not used ({type(error).__name__}: {str(error)[:200]}); running with PyTorch', flush=True)
        return None


# ── NVDEC ────────────────────────────────────────────────────────────────────────────────────────────────────────────
class NvdecCapture:
    """The parts of cv2.VideoCapture the service uses (read, grab, get, set, isOpened, release) on top of the GPU's video decoder.
    Colour conversion happens on the GPU and the frame comes back as a BGR numpy array, like OpenCV's."""

    def __init__(self, path):
        import PyNvVideoCodec as nvc
        import torch
        self._torch = torch
        self._dec = nvc.SimpleDecoder(str(path), gpu_id=0, use_device_memory=True, output_color_type=nvc.OutputColorType.RGB)
        meta = self._dec.get_stream_metadata()
        self.total = len(self._dec)
        self.fps = float(getattr(meta, 'average_fps', 0) or getattr(meta, 'avg_frame_rate', 0) or 0)
        self.width, self.height = int(getattr(meta, 'width', 0)), int(getattr(meta, 'height', 0))
        self._buffer, self._at, self._decoded = [], 0, 0          # _decoded: frames the decoder has handed over, so it is never asked past the end
        ok, frame = self.read()                  # fail here, where the caller can fall back to OpenCV, not on the first real read
        if not ok:
            raise RuntimeError('NVDEC gave no frame')
        self.width, self.height = frame.shape[1], frame.shape[0]
        self.set(cv2.CAP_PROP_POS_FRAMES, 0)

    def isOpened(self):
        return self._dec is not None

    def _next(self):
        if not self._buffer:
            count = min(8, self.total - self._decoded)
            if count <= 0:
                return None                              # the end of the file
            try:
                got = list(self._dec.get_batch_frames(count) or [])
            except Exception:                            # noqa: BLE001  (the decoder raises where OpenCV would say the video is over)
                got = []
            self._decoded += len(got)
            self._buffer = got[::-1]
        return self._buffer.pop() if self._buffer else None

    def grab(self):
        frame = self._next()
        if frame is None:
            return False
        self._held = frame
        self._at += 1
        return True

    def retrieve(self):
        held, self._held = getattr(self, '_held', None), None
        if held is None:
            return False, None
        t = self._torch.from_dlpack(held)                          # H x W x 3 RGB, on the GPU
        return True, t[..., [2, 1, 0]].contiguous().cpu().numpy()   # to BGR on the GPU, then one copy to the host

    def read(self):
        return self.retrieve() if self.grab() else (False, None)

    def get(self, prop):
        return {cv2.CAP_PROP_FPS: self.fps, cv2.CAP_PROP_FRAME_COUNT: float(self.total), cv2.CAP_PROP_FRAME_WIDTH: float(self.width),
                cv2.CAP_PROP_FRAME_HEIGHT: float(self.height), cv2.CAP_PROP_POS_FRAMES: float(self._at)}.get(prop, 0.0)

    def set(self, prop, value):
        if prop != cv2.CAP_PROP_POS_FRAMES:
            return False
        self._buffer, self._held, self._at = [], None, max(0, min(int(value), max(0, self.total - 1)))
        self._dec.seek_to_index(self._at)
        self._decoded = self._at
        return True

    def release(self):
        self._dec, self._buffer = None, []


def open_file(path):
    """An NvdecCapture for a video file when NVDEC is wanted and works for it, else None (the caller opens it with OpenCV)."""
    if not (_wanted('CCTV_NVDEC') and _cuda_here() and os.path.isfile(str(path))):
        return None
    try:
        return NvdecCapture(path)
    except Exception as error:                                                                            # noqa: BLE001
        if not getattr(open_file, 'told', False):
            open_file.told = True
            print(f'NVDEC not used ({type(error).__name__}: {str(error)[:200]}); decoding with OpenCV', flush=True)
        return None


# ── nvJPEG ───────────────────────────────────────────────────────────────────────────────────────────────────────────
_JPEG_LOCK = threading.Lock()
_jpeg_state = {'ok': None}


def _nvjpeg_ready():
    if _jpeg_state['ok'] is None:
        ok = False
        if _wanted('CCTV_NVJPEG') and _cuda_here():
            try:
                import torch
                import torchvision
                torchvision.io.encode_jpeg(torch.zeros((3, 16, 16), dtype=torch.uint8, device='cuda'), quality=80)
                ok = True
            except Exception as error:                                                                    # noqa: BLE001
                print(f'nvJPEG not used ({type(error).__name__}: {str(error)[:200]}); encoding JPEGs on the CPU', flush=True)
        _jpeg_state['ok'] = ok
    return _jpeg_state['ok']


def encode_jpeg(frame, quality):
    """JPEG bytes of a BGR frame: on the GPU when nvJPEG is wanted and works, else with OpenCV."""
    if _nvjpeg_ready():
        try:
            import torch
            import torchvision
            with _JPEG_LOCK:
                t = torch.from_numpy(np.ascontiguousarray(frame)).cuda(non_blocking=False)
                t = t[..., [2, 1, 0]].permute(2, 0, 1).contiguous()           # BGR HWC -> RGB CHW
                return torchvision.io.encode_jpeg(t, quality=int(quality)).cpu().numpy().tobytes()
        except Exception as error:                                                                        # noqa: BLE001
            _jpeg_state['ok'] = False
            print(f'nvJPEG stopped ({type(error).__name__}: {str(error)[:200]}); encoding JPEGs on the CPU', file=sys.stderr, flush=True)
    return cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])[1].tobytes()
