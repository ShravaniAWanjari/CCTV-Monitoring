"""Where the back-end finds its models and helper environments.

The detector and tracker weights live in the port-safety project (`barge-intrusion`), so the defaults point there.
Every path can be overridden with an environment variable, so the back-end can run from any machine that has the files.
"""
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent          # backend/
DATA = Path(os.environ.get('CCTV_DATA', HERE / 'data'))
FRAMES = DATA / 'frames'            # one still per "test connection", shown while the zones are drawn
UPLOADS = DATA / 'uploads'
SEED = HERE / 'seed'                # the cameras, rules and alert pictures the site ships with (state.json, snapshots/); see server startup
SAMPLES = HERE / 'samples'          # demo videos shipped with the service; copied into UPLOADS at start so cameras can name them by id
CLIPS = DATA / 'clips'              # a short clip of each incident, saved when its alert is raised
SNAPSHOTS = DATA / 'snapshots'      # the frame each alert was raised on
STATE_FILE = DATA / 'state.json'    # cameras and rules, so a restart does not forget them
# Run only these cameras (comma separated ids, e.g. CCTV_ONLY_CAMERAS=DCK-83); every other camera stays saved but is not analysed.
# For testing one camera on a busy machine: the cameras share the detector, so fewer cameras means more frames for each.
ONLY_CAMERAS = {c.strip() for c in os.environ.get('CCTV_ONLY_CAMERAS', '').split(',') if c.strip()}

PORT_SAFETY = Path(os.environ.get('CCTV_PORT_SAFETY', Path.home() / 'Documents' / 'port-safety '))
BARGE = PORT_SAFETY / 'barge-intrusion'

# The two weight files are kept in backend/weights/ (the Docker image uses them); the port-safety copies are the fallback.
BUNDLED = HERE / 'weights'
YOLO_WEIGHTS = Path(os.environ.get('CCTV_YOLO_WEIGHTS', BUNDLED / 'yolo11s.pt' if (BUNDLED / 'yolo11s.pt').exists() else BARGE / 'yolo11s.pt'))
_REID = 'reid/osnet_ain_x1_0_msmt17.pt'
REID_WEIGHTS = Path(os.environ.get('CCTV_REID_WEIGHTS', BUNDLED / _REID if (BUNDLED / _REID).exists() else BARGE / 'weights' / _REID))
FIRE_WEIGHTS = Path(os.environ.get('CCTV_FIRE_WEIGHTS', BUNDLED / 'dfire-yolov8n.pt' if (BUNDLED / 'dfire-yolov8n.pt').exists() else PORT_SAFETY / 'YOLOv8-Fire-and-Smoke-Detection/models/dfire-yolov8n.pt'))
POSE_WEIGHTS = Path(os.environ.get('CCTV_POSE_WEIGHTS', BUNDLED / 'yolo11s-pose.pt'))
TRACKER_PYTHON = Path(os.environ.get('CCTV_TRACKER_PYTHON', BARGE / '.venv-boxmot/bin/python'))
TRACKER_WORKER = Path(__file__).with_name('tracker_worker.py')
# Cameras that share one tracker process. Each process holds PyTorch and the re-identification model once (about
# 0.3 to 0.5 GB); its cameras take turns, so more cameras per process saves memory and fewer keeps them from waiting.
TRACKER_CAMERAS = max(1, int(os.environ.get('CCTV_TRACKER_CAMERAS', 8)))

# Tallest stream the back-end asks YouTube for. Pedestrians in the ferry camera are about half as tall at 720p.
MAX_STREAM_HEIGHT = int(os.environ.get('CCTV_MAX_HEIGHT', 1080))
# DEMO ONLY. Any rtsp:// address typed for a camera is served from this YouTube live link instead, so a demo can show
# the steps of connecting a camera without a real RTSP camera on the network. The console still shows what was typed.
# Set CCTV_DEMO_RTSP_URL to an empty value to turn it off and open real RTSP addresses.
DEMO_RTSP_URL = os.environ.get('CCTV_DEMO_RTSP_URL', 'https://www.youtube.com/live/QO-hO_kwwmY').strip()
# Detection runs on the area around the drawn zones, resized so its long side is at most this many pixels: 1280 on a GPU.
# A server with no GPU uses CPU_DETECT_SIZE, as a pass at 1280 costs it seconds; CCTV_DETECT_SIZE sets it either way.
_DETECT_SIZE_SET = os.environ.get('CCTV_DETECT_SIZE', '').strip()
DETECT_SIZE = int(_DETECT_SIZE_SET or 1280)
CPU_DETECT_SIZE = 960
# People counting looks again in tiles of the picture (crowdcount.py), one detector pass per tile. On a GPU every tile is looked at
# every frame (0 = all); with no GPU only this many a frame, in turn, the others keeping their last result, as a crowd changes
# slowly. CCTV_TILES_PER_FRAME sets it either way.
_TILES_SET = os.environ.get('CCTV_TILES_PER_FRAME', '').strip()
CPU_TILES_PER_FRAME = 1


def on_cpu():
    """Whether the models run on the CPU (no GPU found, or CCTV_DEVICE=cpu)."""
    from cctv.device import pick_device
    return pick_device() == 'cpu'


def detect_size_limit():
    return DETECT_SIZE if _DETECT_SIZE_SET or not on_cpu() else CPU_DETECT_SIZE


# With no GPU every camera is held to this many analysed frames a second, so a camera whose model is cheap (fire and smoke)
# does not take the CPU from the others; 0 means as fast as it can go, as on a GPU. CCTV_MAX_FPS sets it either way.
_MAX_FPS_SET = os.environ.get('CCTV_MAX_FPS', '').strip()
CPU_MAX_FPS = 1.0
# Phone close-ups (zoom.py) look again at the biggest few small people, one detector pass each. With no GPU only this many
# a frame (the biggest, so the same person is looked at frame after frame). CCTV_ZOOM_PEOPLE sets it either way.
_ZOOM_SET = os.environ.get('CCTV_ZOOM_PEOPLE', '').strip()
CPU_ZOOM_PEOPLE = 1


# DEMO: a camera on an uploaded video (a sample clip playing in a loop) analyses it in one pass, raises its alerts, then plays on
# without detection, as every loop would raise the same alerts again; the pass runs again every analyse_every() seconds, and
# when its video, zones or rules change. Live cameras are not affected. CCTV_ANALYSE_ONCE=off analyses every loop, as before.
_ONCE_SET = os.environ.get('CCTV_ANALYSE_ONCE', '').strip().lower()
ANALYSED_FILE = DATA / 'analysed.json'          # camera id -> what it was analysed with (video, zones, rules)


def analyse_uploads_once():
    return _ONCE_SET not in ('0', 'off', 'false', 'no')


# DEMO: and analyses it again this often (seconds), so the demo keeps raising fresh alerts at a small share of the compute
# of analysing every loop. 0 analyses it only once. CCTV_ANALYSE_EVERY sets it.
_EVERY_SET = os.environ.get('CCTV_ANALYSE_EVERY', '').strip()
ANALYSE_EVERY_DEFAULT = 3600            # an hour


def analyse_every():
    try:
        return max(0.0, float(_EVERY_SET)) if _EVERY_SET else float(ANALYSE_EVERY_DEFAULT)
    except ValueError:
        return float(ANALYSE_EVERY_DEFAULT)


def max_fps():
    return float(_MAX_FPS_SET) if _MAX_FPS_SET else CPU_MAX_FPS if on_cpu() else 0.0


def zoom_people():
    """How many people get a phone close-up a frame, or None for the usual number."""
    return int(_ZOOM_SET) if _ZOOM_SET else CPU_ZOOM_PEOPLE if on_cpu() else None


def tiles_per_frame():
    return int(_TILES_SET) if _TILES_SET else CPU_TILES_PER_FRAME if on_cpu() else 0

# Cross-camera batching (batching.py): the cameras' frames that are waiting at the same moment go through a model in one pass.
# `auto` (default) batches on an NVIDIA GPU only; `on` batches anywhere, `off` does one frame a call as before.
# CCTV_BATCH_MAX is the most frames in a pass (16), CCTV_BATCH_WAIT_MS how long the first waits for company (2).
_BATCH_SET = os.environ.get('CCTV_BATCH', 'auto').strip().lower()


def batching_on(device):
    if _BATCH_SET in ('1', 'on', 'true', 'yes'):
        return True
    if _BATCH_SET in ('0', 'off', 'false', 'no'):
        return False
    return str(device).startswith('cuda')


def _number(name, default, cast):
    try:
        return cast(os.environ.get(name, '').strip() or default)
    except ValueError:
        return cast(default)


def batch_max():
    return max(1, _number('CCTV_BATCH_MAX', 16, int))


def batch_wait_ms():
    return max(0.0, _number('CCTV_BATCH_WAIT_MS', 2.0, float))

# The live preview is downscaled to this width before it is JPEG-encoded.
PREVIEW_WIDTH = int(os.environ.get('CCTV_PREVIEW_WIDTH', 960))

# Folder holding the built console (npm run build). When set and present, the service serves it at / so one address
# gives the whole site; the Docker image does this. Unset when the console runs on its own (npm run dev).
WEB = Path(os.environ['CCTV_WEB']) if os.environ.get('CCTV_WEB') else None

MAX_UPLOAD_BYTES = 2 * 1024 ** 3
VIDEO_SUFFIXES = ('.mp4', '.mov', '.avi', '.mkv', '.webm', '.m4v')
MAX_EVENTS = 300            # alerts kept in memory for the page to fetch
