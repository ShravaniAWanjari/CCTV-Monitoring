"""The detection service behind the console: camera sources, frames for drawing zones, live previews, and alerts.

    ./run.sh                    # then the console talks to http://127.0.0.1:8830

Everything listens on localhost only. The console (npm run dev) proxies /api here; the single-file build calls it
directly, which is why cross-origin requests are allowed.
"""
import argparse
import asyncio
import os
import re
import hashlib
import json
import time
import shutil
import uuid
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

import cv2

from cctv import config, sources
from cctv.registry import Invalid, Registry

HEX12 = re.compile(r'^[0-9a-f]{12}$')
EVENT_ID = re.compile(r'^EV-[0-9a-f]{8}$')
registry = Registry()
app = FastAPI(title='GYT CCTV · detection service')
app.add_middleware(CORSMiddleware, allow_origins=['*'], allow_methods=['*'], allow_headers=['*'])


def _apply_seed():
    """The site ships with its cameras and rules (seed/state.json) and the pictures of its sample alerts (seed/snapshots),
    so a fresh deployment comes up with the same cameras running. The shipped state replaces the saved one once per
    version of that file (a new version is a new deployment of the set-up), and the pictures are copied when missing."""
    state = config.SEED / 'state.json'
    if state.exists():
        digest = hashlib.sha1(state.read_bytes()).hexdigest()
        marker = config.DATA / '.seed-version'
        if not marker.exists() or marker.read_text().strip() != digest:
            shutil.copyfile(state, config.STATE_FILE)
            marker.write_text(digest)
    shipped = config.SEED / 'clips'
    for clip in shipped.glob('*.mp4') if shipped.exists() else []:
        target = config.CLIPS / clip.name
        if not target.exists():
            shutil.copyfile(clip, target)
    pictures = config.SEED / 'snapshots'
    for picture in pictures.glob('*.jpg') if pictures.exists() else []:
        target = config.SNAPSHOTS / picture.name
        if not target.exists():
            shutil.copyfile(picture, target)


@app.on_event('startup')
def _startup():
    for folder in (config.FRAMES, config.UPLOADS, config.SNAPSHOTS, config.CLIPS):
        folder.mkdir(parents=True, exist_ok=True)
    # Demo videos are named <12 hex id>.<ext>, so the console's sample cameras can point at them like any upload.
    for video in config.SAMPLES.glob('*') if config.SAMPLES.exists() else []:
        if video.suffix.lower() not in config.VIDEO_SUFFIXES or not HEX12.match(video.stem):
            continue
        target = config.UPLOADS / video.name
        # Copied when missing, and again when a sample was replaced under the same id (a different size), so cameras
        # already pointing at it play the new video instead of a stale copy kept on the data volume.
        if not target.exists() or target.stat().st_size != video.stat().st_size:
            shutil.copyfile(video, target)
    _apply_seed()
    registry.load()


@app.on_event('shutdown')
def _shutdown():
    registry.shutdown()


def bad(error):
    return HTTPException(400, str(error))


@app.get('/api/health')
def health():
    return dict(ok=True, epoch=registry.epoch, detector=registry.detector_loaded, device=registry.device, runtime=registry.runtime,
                maxFps=config.max_fps() if registry.detector_loaded else None, cameras=len(registry.cameras), rules=len(registry.rules))


# ── sources: upload, test connection, still frames ───────────────────────────────────────────────────────────────
def save_frame(frame):
    frame_id = uuid.uuid4().hex[:12]
    cv2.imwrite(str(config.FRAMES / f'{frame_id}.jpg'), frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return frame_id


def probe_payload(source):
    try:
        frame, info = sources.probe(source)
    except sources.SourceError as error:
        raise bad(error)
    frame_id = save_frame(frame)
    return dict(frameId=frame_id, frameUrl=f'/api/frames/{frame_id}.jpg', kind=source.kind, **info)


@app.post('/api/sources/probe')
async def probe(request: Request):
    """Test a connection: open the source, read one frame, keep it for the zone editor."""
    body = await request.json()
    try:
        source = sources.source_from_dict(body.get('source'))
    except sources.SourceError as error:
        raise bad(error)
    return await asyncio.to_thread(probe_payload, source)


@app.put('/api/uploads')
async def upload(request: Request, name: str = 'upload.mp4'):
    """Raw-body upload (fetch(file)): no multipart dependency. The file is checked by reading a frame from it."""
    suffix = Path(name).suffix.lower()
    if suffix not in config.VIDEO_SUFFIXES:
        raise HTTPException(400, 'Use an .mp4, .mov, .avi, .mkv or .webm file')
    upload_id = uuid.uuid4().hex[:12]
    config.UPLOADS.mkdir(parents=True, exist_ok=True)
    target = config.UPLOADS / f'{upload_id}{suffix}'
    size = 0
    with target.open('wb') as handle:
        async for chunk in request.stream():
            size += len(chunk)
            if size > config.MAX_UPLOAD_BYTES:
                handle.close()
                target.unlink(missing_ok=True)
                raise HTTPException(413, 'File larger than 2 GB')
            handle.write(chunk)
    try:
        payload = await asyncio.to_thread(probe_payload, sources.Source('upload', upload_id=upload_id))
    except HTTPException:
        target.unlink(missing_ok=True)
        raise HTTPException(400, 'Could not read that video')
    return dict(uploadId=upload_id, name=Path(name).stem[:60], bytes=size, **payload)


def serve_jpeg(folder, name, pattern):
    if not pattern.match(name):
        raise HTTPException(404)
    path = folder / f'{name}.jpg'
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type='image/jpeg', headers={'Cache-Control': 'max-age=3600'})


@app.get('/api/frames/{frame_id}.jpg')
def frame_file(frame_id: str):
    return serve_jpeg(config.FRAMES, frame_id, HEX12)


@app.get('/api/clips/{event_id}.mp4')
def clip_file(event_id: str):
    if not EVENT_ID.match(event_id):
        raise HTTPException(404)
    path = config.CLIPS / f'{event_id}.mp4'
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type='video/mp4', headers={'Cache-Control': 'max-age=3600'})


@app.get('/api/snapshots/{event_id}.jpg')
def snapshot_file(event_id: str):
    return serve_jpeg(config.SNAPSHOTS, event_id, EVENT_ID)


VIDEO_TYPES = {'.mp4': 'video/mp4', '.webm': 'video/webm', '.mov': 'video/quicktime', '.mkv': 'video/x-matroska', '.avi': 'video/x-msvideo'}


@app.get('/api/uploads/{upload_id}/video')
def upload_video(upload_id: str):
    """The uploaded video itself, so the browser plays it directly (with seeking) and the service sends only the boxes."""
    path = sources.upload_path(upload_id)
    if path is None or not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type=VIDEO_TYPES.get(path.suffix.lower(), 'application/octet-stream'),
                        headers={'Cache-Control': 'max-age=3600'})


# ── cameras and rules pushed by the console ──────────────────────────────────────────────────────────────────────────
def guarded(fn, *args):
    try:
        return fn(*args)
    except Invalid as error:
        raise bad(error)


@app.put('/api/cameras/{camera_id}')
async def put_camera(camera_id: str, request: Request):
    body = await request.json()
    body['id'] = camera_id
    await asyncio.to_thread(guarded, registry.put_camera, body)
    return dict(ok=True)


@app.delete('/api/cameras/{camera_id}')
async def delete_camera(camera_id: str):
    await asyncio.to_thread(registry.delete_camera, camera_id)
    return dict(ok=True)


@app.put('/api/rules/{rule_id}')
async def put_rule(rule_id: str, request: Request):
    body = await request.json()
    body['id'] = rule_id
    await asyncio.to_thread(guarded, registry.put_rule, body)
    return dict(ok=True)


@app.delete('/api/rules/{rule_id}')
async def delete_rule(rule_id: str):
    await asyncio.to_thread(registry.delete_rule, rule_id)
    return dict(ok=True)


@app.post('/api/sync')
async def sync(request: Request):
    """The console sends every camera and rule when it opens, so the service matches it exactly (after a restart, a reset, or
    cameras removed on another machine): anything the console does not have is removed from the service."""
    body = await request.json()
    problems = await asyncio.to_thread(registry.sync, body.get('cameras') or [], body.get('rules') or [], bool(body.get('replace')))
    return dict(ok=True, problems=problems)


@app.post('/api/reanalyse')
async def reanalyse(request: Request):
    """DEMO: sample-video cameras analyse their video once; this runs that pass again (the cameras listed, or all), so their
    alerts are raised afresh. The console's cctv.reanalyse() calls it."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    ids = await asyncio.to_thread(registry.reanalyse, body.get('cameras'))
    return dict(ok=True, cameras=ids)


# ── live: events, status, preview ────────────────────────────────────────────────────────────────────────────────────
@app.get('/api/events')
def events(since: int = 0):
    """Alerts raised since a cursor, plus the state of every camera. The console polls this once a second."""
    found, latest = registry.events_since(since)
    return dict(epoch=registry.epoch, next=latest, events=found, cameras=registry.statuses())


def runner_or_404(camera_id):
    runner = registry.runner(camera_id)
    if runner is None:
        raise HTTPException(404, 'That camera is not running on the service')
    return runner


@app.get('/api/cameras/{camera_id}/frame.jpg')
def camera_frame(camera_id: str, w: int | None = None):
    """The latest picture. `w` asks for a thumbnail at most that wide (the video wall's stills), much cheaper to make."""
    runner = runner_or_404(camera_id)
    runner.want_frame()
    # A camera with no rule that nobody was watching has not read a picture lately: give it a moment to read one.
    deadline = time.time() + 1.0
    while time.time() - runner.full_at > 2.0 and time.time() < deadline and runner.state == 'running':
        time.sleep(0.05)
    data = runner.snapshot(width=max(160, min(w, 3840)) if w else None)
    if data is None:
        raise HTTPException(404, 'No picture yet')
    return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'no-store'})


def overlay_header(overlay):
    return json.dumps(overlay, separators=(',', ':')).encode() if overlay else b'null'


@app.get('/api/cameras/{camera_id}/stream.mjpg')
async def camera_stream(camera_id: str):
    """The live picture, without boxes: each part carries its boxes in an X-Overlay header (JSON, see
    camera_runner.overlay_of) and the console draws them. The camera makes this picture only while a stream is open."""
    runner = runner_or_404(camera_id)

    async def frames():
        with runner.watch():
            last = 0
            while runner.state != 'stopped' and not runner.stop_flag.is_set():
                if runner.seq != last and runner.jpeg:
                    last, data, overlay = runner.seq, runner.jpeg, runner.jpeg_overlay
                    yield (b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' + str(len(data)).encode()
                           + b'\r\nX-Overlay: ' + overlay_header(overlay) + b'\r\n\r\n' + data + b'\r\n')
                else:
                    await asyncio.sleep(0.02)

    return StreamingResponse(frames(), media_type='multipart/x-mixed-replace; boundary=frame',
                             headers={'Cache-Control': 'no-store'})


@app.get('/api/cameras/{camera_id}/overlay')
async def camera_overlay(camera_id: str):
    """Only the boxes, as server-sent events: for a browser that plays the video itself. Each event is one analysed
    frame's overlay; `t` places it in the video. Opening this does not make the camera produce pictures."""
    runner = runner_or_404(camera_id)

    async def events():
        last, quiet = 0, time.time()
        yield b'retry: 2000\n\n'
        while runner.state != 'stopped' and not runner.stop_flag.is_set():
            if runner.overlay_seq != last and runner.overlay:
                last, quiet = runner.overlay_seq, time.time()
                yield b'data: ' + overlay_header(runner.overlay) + b'\n\n'
            else:
                if time.time() - quiet > 15:            # keep the connection alive through proxies
                    quiet = time.time()
                    yield b': ping\n\n'
                await asyncio.sleep(0.03)

    return StreamingResponse(events(), media_type='text/event-stream', headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


if config.WEB and (config.WEB / 'index.html').exists():
    app.mount('/', StaticFiles(directory=config.WEB, html=True), name='console')       # after every /api route

    @app.middleware('http')
    async def revalidate_page(request: Request, call_next):
        """The page itself is never cached (its script and style names change with every build); hashed assets can be."""
        response = await call_next(request)
        if not request.url.path.startswith(('/api', '/assets')):
            response.headers['Cache-Control'] = 'no-cache'
        return response


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--host', default=os.environ.get('CCTV_HOST', '127.0.0.1'))
    parser.add_argument('--port', type=int, default=8830)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level='warning')


if __name__ == '__main__':
    main()
