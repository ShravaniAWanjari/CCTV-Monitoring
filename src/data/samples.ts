/** Demo videos that ship with the detection service (backend/samples). Picking one in camera set-up connects the camera to
 *  that video, which plays in a loop like a camera that is always on. The id is the file name in backend/samples. `label` is the
 *  name in the Sample Video dropdown; `cameraName` is what the camera is called once it is set up (a name a port would use),
 *  and `fileName` the clip name shown for it. */
export const SAMPLE_VIDEOS = [
  { id: '5a3b1e000005', label: 'Fire and Smoke Detection Sample', cameraName: 'Berth 4 · deck fire watch', fileName: 'berth-4-deck-fire-watch.mp4' },
  { id: '5a3b1e000006', label: 'Fire and Smoke Detection Sample 2', cameraName: 'Berth 5 · deck fire watch', fileName: 'berth-5-deck-fire-watch.mp4' },
  { id: '5a3b1e00000f', label: 'Intrusion Detection Sample', cameraName: 'Berth 3 · access gate', fileName: 'berth-3-access-gate.mp4' },
  { id: '5a3b1e000010', label: 'Vehicle Dwell Time Sample', cameraName: 'Berth 3 · vehicle marshalling lane', fileName: 'berth-3-marshalling-lane.mp4' },
  { id: '5a3b1e000011', label: 'Pedestrian Vehicle Proximity Sample', cameraName: 'Berth 3 · vehicle lane pedestrians', fileName: 'berth-3-vehicle-lane.mp4' },
  { id: '5a3b1e000004', label: 'Fire and Smoke Detection Sample 3', cameraName: 'Berth 6 · deck fire watch', fileName: 'berth-6-deck-fire-watch.mp4' },
  { id: '5a3b1e000008', label: 'People Count Limit Exceeded Sample', cameraName: 'Gate · pedestrian crossing', fileName: 'gate-pedestrian-crossing.mp4' },
  { id: '5a3b1e000009', label: 'Crowd Limit Exceeded Sample', cameraName: 'Berth 2 · night apron', fileName: 'berth-2-night-apron.mp4' },
  { id: '5a3b1e00000a', label: 'Phone Usage Sample', cameraName: 'Gate · guard post', fileName: 'gate-guard-post.mp4' },
  { id: '5a3b1e00000b', label: 'Vehicle Speeding Sample', cameraName: 'Terminal car park', fileName: 'terminal-car-park.mp4' },
  { id: '5a3b1e00000c', label: 'Oil Spill Sample', cameraName: 'Berth 1 · fuel hose quay', fileName: 'berth-1-fuel-hose-quay.mp4' },
  { id: '5a3b1e00000d', label: 'Vehicle Collision Sample', cameraName: 'Yard · forklift and utility lane', fileName: 'yard-forklift-lane.mp4' },
  { id: '5a3b1e00000e', label: 'Near Miss Sample', cameraName: 'Yard · forklift crossing', fileName: 'yard-forklift-crossing.mp4' },
] as const;

/** Pictures taken from each sample video (public/fallback/<id>/1.jpg to <FALLBACK_FRAMES>.jpg). A camera on a sample video shows them
 *  when the detection service is not running (for example the front end on its own), instead of a blank screen. */
export const FALLBACK_FRAMES = 6;
export const hasFallbackFrames = (uploadId?: string) => SAMPLE_VIDEOS.some((v) => v.id === uploadId);
