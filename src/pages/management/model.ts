import type { Alert, Camera, Priority } from '../../data/types';
import { createStore } from '../../lib/persist';
import { cameraStore, isOpen } from '../../state/store';

// Camera Management: the terminal as five map areas, a health for every camera, and where each camera sits on the aerial map.
// Everything comes from the camera and alert stores, so the map follows the rest of the console.

export type AreaKey = 'berth' | 'yard' | 'gate' | 'workshop' | 'reefer';
export type Pt = [number, number];
export type Health = 'critical' | 'warning' | 'observation' | 'normal' | 'offline';

export interface MapArea {
  key: AreaKey;
  name: string;
  blurb: string;
  /** The work areas (data/seed.ts) this map area is made of. */
  from: string[];
  /** Sub-areas, in tab order. */
  subs: string[];
  /** The area's outline, in map coordinates (see project). */
  poly: Pt[];
  /** Where its label sits on the map. */
  label: Pt;
}

export const AREAS_MAP: MapArea[] = [
  {
    key: 'berth', name: 'Container berth', blurb: 'Quay cranes, berths and gangways', from: ['quay', 'deck'],
    subs: ['Quay cranes', 'Berths', 'Gangways'],
    poly: [[14, 4], [986, 4], [986, 112], [14, 112]], label: [470, -108],
  },
  {
    key: 'yard', name: 'Container yard', blurb: 'Yard blocks, lanes, walkways and the hazardous bay', from: ['yard', 'hazmat'],
    subs: ['Yard blocks', 'Hazardous bay'],
    poly: [[160, 124], [780, 124], [780, 352], [160, 352]], label: [470, 446],
  },
  {
    key: 'gate', name: 'Main gate', blurb: 'Gate lanes and the perimeter', from: ['gate', 'perimeter'],
    subs: ['Gate lanes', 'Perimeter'],
    poly: [[792, 246], [986, 246], [986, 408], [792, 408]], label: [880, 448],
  },
  {
    key: 'workshop', name: 'Workshop', blurb: 'Maintenance workshop bays', from: ['workshop'],
    subs: ['Workshop bays'],
    poly: [[14, 124], [150, 124], [150, 352], [14, 352]], label: [10, 380],
  },
  {
    key: 'reefer', name: 'Reefer area', blurb: 'Reefer plug area', from: ['reefer'],
    subs: ['Reefer racks'],
    poly: [[792, 124], [986, 124], [986, 236], [792, 236]], label: [900, 142],
  },
];
export const AREA_BY_KEY = Object.fromEntries(AREAS_MAP.map((a) => [a.key, a])) as Record<AreaKey, MapArea>;
const AREA_OF_WORK: Record<string, AreaKey> = Object.fromEntries(AREAS_MAP.flatMap((a) => a.from.map((w) => [w, a.key])));

export const areaKeyOf = (c: Camera): AreaKey => AREA_OF_WORK[c.areaId] ?? 'yard';

/** The sub-area (a tab on the area page) of a camera. */
export function subAreaOf(c: Camera): string {
  switch (c.areaId) {
    case 'quay': return 'Quay cranes';
    case 'deck': return /gangway/i.test(c.name) ? 'Gangways' : 'Berths';
    case 'hazmat': return 'Hazardous bay';
    case 'perimeter': return 'Perimeter';
    case 'gate': return 'Gate lanes';
    case 'workshop': return 'Workshop bays';
    case 'reefer': return 'Reefer racks';
    default: return 'Yard blocks';
  }
}

// ── Health ──
export const HEALTHS: Health[] = ['critical', 'warning', 'observation', 'normal', 'offline'];
export const HEALTH_NAME: Record<Health, string> = { critical: 'Critical', warning: 'Warning', observation: 'Observation', normal: 'Normal', offline: 'Offline' };

const RANK: Record<Priority, number> = { P1: 1, P2: 2, P3: 3, P4: 4 };

/** The most urgent open alert of each camera. */
export function topAlertByCamera(alerts: Alert[]): Map<string, Priority> {
  const out = new Map<string, Priority>();
  for (const a of alerts) {
    if (!isOpen(a)) continue;
    const cur = out.get(a.cameraId);
    if (!cur || RANK[a.priority] < RANK[cur]) out.set(a.cameraId, a.priority);
  }
  return out;
}

/** Offline first; then, for a real camera, critical (an open P1 alert), warning (P2), observation (P3 or P4), and a degraded picture is a warning; else normal. */
export function healthOf(c: Camera, top?: Priority): Health {
  if (c.status === 'offline') return 'offline';
  // Sample cameras are only dots: up or down. Alerts and a degraded picture are shown only for real cameras (a video or stream the
  // detection service reads).
  if (!c.source) return 'normal';
  if (top === 'P1') return 'critical';
  if (top === 'P2') return 'warning';
  if (top) return 'observation';
  if (c.status === 'degraded') return 'warning';
  return 'normal';
}

export function healthCounts(cams: Camera[], tops: Map<string, Priority>) {
  const n: Record<Health, number> = { critical: 0, warning: 0, observation: 0, normal: 0, offline: 0 };
  for (const c of cams) n[healthOf(c, tops.get(c.id))]++;
  return n;
}

// ── The aerial map ──
// Geometry is written in a flat local frame (x across the terminal, y from the quay back to the yard) and projected onto the
// canvas with one fixed slant, so the island sits at an angle as in an aerial drawing.
export const MAP_W = 1000;
export const MAP_H = 620;
const M = { ox: 150, oy: 112, a: 0.7, b: -0.1, c: 0.13, d: 0.78 };
export const project = ([x, y]: Pt): Pt => [M.ox + M.a * x + M.b * y, M.oy + M.c * x + M.d * y];
export function unproject([X, Y]: Pt): Pt {
  const det = M.a * M.d - M.b * M.c;
  const dx = X - M.ox, dy = Y - M.oy;
  return [(M.d * dx - M.b * dy) / det, (-M.c * dx + M.a * dy) / det];
}
export const pointsOf = (pts: Pt[]) => pts.map((p) => project(p).map((v) => v.toFixed(1)).join(',')).join(' ');

export function inside(poly: Pt[], [x, y]: Pt) {
  let on = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) on = !on;
  }
  return on;
}

const hash = (s: string) => {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
};
const rng = (seed: number) => () => {
  seed = (seed + 0x6d2b79f5) | 0;
  let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
  t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};

const spots = new Map<string, Pt>();
const liveSpots: Pt[] = [];
/** Where a camera sits, in map coordinates: always inside its area, and the same every time. */
export function spotOf(c: Camera): Pt {
  const hit = spots.get(c.id);
  if (hit) return hit;
  const area = AREA_BY_KEY[areaKeyOf(c)];
  const xs = area.poly.map((p) => p[0]), ys = area.poly.map((p) => p[1]);
  const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  const next = rng(hash(c.id));
  let p: Pt = [(x0 + x1) / 2, (y0 + y1) / 2];
  // Real cameras are kept apart from each other, so two never sit on one spot.
  const far = (q: Pt) => !c.source || liveSpots.every((o) => Math.hypot(o[0] - q[0], o[1] - q[1]) > 34);
  for (let i = 0; i < (c.source ? 300 : 40); i++) {
    const q: Pt = [x0 + 8 + next() * (x1 - x0 - 16), y0 + 8 + next() * (y1 - y0 - 16)];
    if (inside(area.poly, q) && far(q)) {
      p = q;
      break;
    }
  }
  if (c.source) liveSpots.push(p);
  spots.set(c.id, p);
  return p;
}

// ── Groups ──
export interface CamGroup {
  id: string;
  name: string;
  cameraIds: string[];
  /** 'area': made from a whole map area. 'custom': picked by the person. */
  kind: 'area' | 'custom';
}

const defaultGroups = (cams: Camera[]): CamGroup[] =>
  AREAS_MAP.map((a) => ({ id: `grp-${a.key}`, name: a.name, kind: 'area' as const, cameraIds: cams.filter((c) => areaKeyOf(c) === a.key).map((c) => c.id) }));

/** The camera groups: one per map area to start with, then whatever people create. */
export const groupStore = createStore<CamGroup[]>('cameraGroups', () => defaultGroups(cameraStore.get()));
