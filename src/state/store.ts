import { backend, isOnline } from '../lib/backend';
import { reportRef } from '../lib/refs';
import { createStore, uid, useStore } from '../lib/persist';
import { demoSetup } from '../lib/setup';
import { seedHistory, seedOpenNow } from '../data/history';
import { DOWN_FOR_MIN, AREA_DEPARTMENT, POLICIES, TEAMS, USERS, seedAlerts, seedCameras, seedRules, seedWalls, AREAS } from '../data/seed';
import type { ActivityEntry, Alert, Camera, Policy, Priority, Report, ReportType, Rule, User, Wall } from '../data/types';

// Shared state for every screen. Seed times are relative to the first time the
// prototype opens, so the sample alerts always look recent.

const startedAt = createStore<number>('startedAt', () => Date.now());
const T0 = startedAt.get();
/** When a camera became offline or degraded. Saved data from before this was recorded falls back to the sample times. */
export const unavailableSince = (c: Camera) => c.statusSince ?? T0 - (DOWN_FOR_MIN[c.id] ?? 30) * 60000;
/** A set-up saved from this console (src/data/demo-state.json), when there is one; a first visit starts from it. It is built at the
 *  moment a store is seeded, not when the page loaded, so Reset sample data puts the alerts back at their fresh ages even when
 *  the page has been open for hours. */
const setup = () => demoSetup(Date.now());

export const cameraStore = createStore<Camera[]>('cameras', () => setup()?.cameras ?? seedCameras(Date.now()));
export const ruleStore = createStore<Rule[]>('rules', () => setup()?.rules ?? seedRules(cameraStore.get(), Date.now()));
/** Only real cameras (the ones with a video or stream, run by the detection service) have alerts. The other cameras are dots on the
 *  map: no sample alert is made for them, so nothing on screen is a detection we cannot make. */
const isReal = (id: string) => !!cameraStore.get().find((c) => c.id === id)?.source;
export const alertStore = createStore<Alert[]>('alerts', () => {
  const now = Date.now();
  return setup()?.alerts ?? [...seedHistory(now, cameraStore.get(), ruleStore.get()), ...seedAlerts(now), ...seedOpenNow(now, cameraStore.get(), ruleStore.get())].filter((a) => isReal(a.cameraId));
});
export const wallStore = createStore<Wall[]>('walls', () => setup()?.walls ?? seedWalls(cameraStore.get()));
export const policyStore = createStore<Policy[]>('policies', () => setup()?.policies ?? POLICIES);
export const sessionStore = createStore<{ userId: string; live: boolean }>('session', { userId: 'u-priya', live: true });
const counters = createStore<{ alert: number; Incident: number; Observation: number; 'Near miss': number }>('counters', {
  alert: 1042,
  Incident: 1408,
  Observation: 1586,
  'Near miss': 413,
});

/** Every alert has its own number. Saved data can hold two alerts with one number (a counter that was reset or another window
 *  counted past this one): the oldest keeps it and the later ones are renumbered, so each row opens its own alert and snapshot.
 *  The counter is also moved past the highest number in use. Runs once when the console loads. */
function repairAlertIds() {
  const list = alertStore.get();
  const seen = new Set<string>();
  let top = counters.get().alert - 1;
  for (const a of list) top = Math.max(top, Number(a.id.replace(/\D/g, '')) || 0);
  const oldestFirst = [...list].sort((a, b) => a.at - b.at);
  const rename = new Map<Alert, string>();
  for (const a of oldestFirst) {
    if (seen.has(a.id)) rename.set(a, `ALT-${++top}`);
    seen.add(rename.get(a) ?? a.id);
  }
  if (rename.size) alertStore.set((l) => l.map((a) => (rename.has(a) ? { ...a, id: rename.get(a)! } : a)));
  if (top >= counters.get().alert) counters.set((c) => ({ ...c, alert: top + 1 }));
}
repairAlertIds();

/** A browser that saved alerts of the sample cameras (from before they stopped having any) loses them. Runs once when the console loads. */
function dropSampleCameraAlerts() {
  if (alertStore.get().some((a) => !isReal(a.cameraId))) alertStore.set((list) => list.filter((a) => isReal(a.cameraId)));
}
dropSampleCameraAlerts();

/** The levels of the use cases the service really runs: fire, smoke, collision and spill are P1 (incidents); intrusion, near miss, vehicle and
 *  person proximity, speeding and crowd gathering are P2; phone use, dwell time and people counting are P3. A browser that saved the
 *  rules and alerts before this takes the new levels once; a level an admin sets afterwards is left alone. */
const USE_CASE_LEVEL: Record<string, Priority> = { 'R-14': 'P2', 'R-15': 'P1', 'R-16': 'P3', 'R-17': 'P3', 'R-18': 'P3', 'R-19': 'P2', 'R-20': 'P3', 'R-21': 'P2', 'R-22': 'P1', 'R-23': 'P1', 'R-24': 'P2' };
function applyUseCaseLevels() {
  try {
    if (localStorage.getItem('gyt.levels.v1')) return;
    localStorage.setItem('gyt.levels.v1', '1');
  } catch {
    return;
  }
  ruleStore.set((list) => list.map((r) => (USE_CASE_LEVEL[r.id] ? { ...r, priority: USE_CASE_LEVEL[r.id], report: r.id === 'R-24' ? 'Observation' : r.report } : r)));
  alertStore.set((list) => list.map((a) => (USE_CASE_LEVEL[a.ruleId] ? { ...a, priority: USE_CASE_LEVEL[a.ruleId] } : a)));
}
applyUseCaseLevels();

/** Sample videos no longer shipped: the long berth 3 gate video, cut into one clip per use case (intrusion, vehicle dwell,
 *  pedestrian vehicle proximity). A browser that saved its cameras before that still points those cameras at it, and sends
 *  them to the detection service on connecting, which would then have no video for them. */
const RETIRED_SAMPLES = ['5a3b1e000007'];

/** A camera still on a retired sample video takes the shipped camera's video and zones (same camera id, so its rules and
 *  alerts stay with it). Runs once when the console loads; a camera the user set up on such a video themselves is left. */
function followShippedSamples() {
  const retired = (c: Camera) => c.source?.kind === 'upload' && RETIRED_SAMPLES.includes(c.source.uploadId ?? '');
  if (!cameraStore.get().some(retired)) return;
  const shipped = new Map((setup()?.cameras ?? []).map((c) => [c.id, c]));
  cameraStore.set((list) =>
    list.map((c) => {
      const s = shipped.get(c.id);
      return retired(c) && s?.source ? { ...c, source: s.source, zones: s.zones, stream: s.stream, resolution: s.resolution, fps: s.fps } : c;
    }),
  );
}
followShippedSamples();


/** Live people/vehicle counts per camera, from the engine. Memory only. */
export const activityStore = createStore<Record<string, number>>('activity', {}, { persist: false });

export const useCameras = () => useStore(cameraStore);
export const useRules = () => useStore(ruleStore);
export const useAlerts = () => useStore(alertStore);
export const useWalls = () => useStore(wallStore);
export const usePolicies = () => useStore(policyStore);
export const useSession = () => useStore(sessionStore);
export const useActivity = () => useStore(activityStore);

export const TEAMS_BY_ID = Object.fromEntries(TEAMS.map((t) => [t.id, t]));
export const USERS_BY_ID = Object.fromEntries(USERS.map((u) => [u.id, u]));
export const AREAS_BY_ID = Object.fromEntries(AREAS.map((a) => [a.id, a]));

export const userName = (id?: string) => (id === 'system' ? 'System' : id ? (USERS_BY_ID[id]?.name ?? id) : '');

export function useMe(): User {
  const { userId } = useSession();
  return USERS_BY_ID[userId] ?? USERS[0];
}

export const isAdmin = (u: User) => u.role === 'Safety admin';

/** Who can do what, by role.
 *  - Configuration (alert levels, rules, camera set-up, new walls): the safety admin only.
 *  - Alerts: the safety admin, HSE manager and terminal manager see every alert; an operator or supervisor sees the alerts of the
 *    work areas their team covers.
 *  - Reporting an alert: everyone except the control room operator, who reviews and escalates. */
export const canConfigure = (u: User) => isAdmin(u);
export const seesAllAlerts = (u: User) => isAdmin(u) || u.role === 'HSE manager' || u.role === 'Terminal manager';
export const mayReport = (u: User) => u.role !== 'Control room operator';
/** The areas an operator or supervisor can see alerts for: those of their team. */
export const alertAreasFor = (u: User): string[] | 'all' => (seesAllAlerts(u) ? 'all' : (TEAMS_BY_ID[u.teamId]?.areaIds ?? []));

/** A role name inside a sentence: lower case, but HSE stays HSE. */
export const roleText = (r: string) => r.toLowerCase().replace('hse', 'HSE');

export const departmentOf = (cam: Camera) => cam.department ?? AREA_DEPARTMENT[cam.areaId] ?? 'Unassigned';
export const teamOfCamera = (cam: Camera) => TEAMS.find((t) => t.id !== 't-hse' && t.areaIds.includes(cam.areaId))?.id ?? 't-hse';

/** People of a role who look after a camera's area: its team first, otherwise anyone with that role. */
export function peopleFor(role: string, cam: Camera): User[] {
  const team = teamOfCamera(cam);
  const inTeam = USERS.filter((u) => u.role === role && u.teamId === team);
  return inTeam.length ? inTeam : USERS.filter((u) => u.role === role);
}

// ── Toasts (memory only) ──────────────────────────────────────────
export interface Toast {
  id: string;
  text: string;
  tone?: 'alert';
  link?: string;
}
export const toastStore = createStore<Toast[]>('toasts', [], { persist: false });
export function toast(text: string, opts: { tone?: 'alert'; link?: string } = {}) {
  const t = { id: uid('t'), text, ...opts };
  toastStore.set((s) => [...s.slice(-3), t]);
  window.setTimeout(() => toastStore.set((s) => s.filter((x) => x.id !== t.id)), opts.tone ? 9000 : 4500);
}

// ── Alerts ────────────────────────────────────────────────────────
function patch(id: string, fn: (a: Alert) => Alert) {
  alertStore.set((list) => list.map((a) => (a.id === id ? fn(a) : a)));
}
const note = (a: Alert, e: ActivityEntry): Alert => ({ ...a, activity: [...a.activity, e] });

export function nextAlertId() {
  let n = 0;
  counters.set((c) => {
    // Never hand out a number an alert already has: another window may have counted past this one, or the counter may
    // have been reset while the alerts were kept.
    const taken = new Set(alertStore.get().map((a) => a.id));
    n = c.alert;
    while (taken.has(`ALT-${n}`)) n++;
    return { ...c, alert: n + 1 };
  });
  return `ALT-${n}`;
}

export function nextReportRef(type: ReportType) {
  let n = 0;
  counters.set((c) => {
    n = c[type];
    return { ...c, [type]: c[type] + 1 };
  });
  return reportRef(type, Date.now(), n);
}

export function addAlert(a: Alert) {
  alertStore.set((list) => [a, ...list]);
}

export function acknowledge(id: string, by: string, via: Alert['ackVia'], text?: string) {
  patch(id, (a) =>
    note(
      { ...a, state: 'acknowledged', ackBy: by, ackAt: Date.now(), ackVia: via },
      { at: Date.now(), actor: by, text: `Reviewed ${via === 'mobile' ? 'on the phone' : via === 'wall' ? 'on the video wall' : 'in the console'}${text ? ` · "${text}"` : ''}` },
    ),
  );
}

export function raiseReport(id: string, rec: Omit<Report, 'ref' | 'at'>) {
  const ref = nextReportRef(rec.type);
  patch(id, (a) =>
    note({ ...a, report: { ...rec, ref, at: Date.now() } }, { at: Date.now(), actor: rec.createdBy, text: `${rec.type} ${ref} reported` }),
  );
  return ref;
}

export function assign(id: string, to: string, by: string) {
  patch(id, (a) => note({ ...a, assignee: to }, { at: Date.now(), actor: by, text: `Assigned to ${userName(to)}` }));
}

export function escalate(id: string, to: string, by: string, reason: string) {
  patch(id, (a) =>
    note(
      {
        ...a,
        state: a.state === 'new' ? 'escalated' : a.state,
        escalatedTo: to,
        deliveries: [...a.deliveries, { at: Date.now(), to, channel: 'push', status: 'delivered', reason: 'escalation' }, { at: Date.now(), to, channel: 'call', status: 'sent', reason: 'escalation' }],
      },
      { at: Date.now(), actor: by, text: `Escalated to ${userName(to)} · ${reason}` },
    ),
  );
}

export function resolve(id: string, by: string, text: string) {
  patch(id, (a) => note({ ...a, state: 'resolved' }, { at: Date.now(), actor: by, text: `Closed${text ? ` · ${text}` : ''}` }));
}

export function markFalse(id: string, by: string, text: string) {
  patch(id, (a) =>
    note({ ...a, state: 'false-alarm', ackBy: a.ackBy ?? by, ackAt: a.ackAt ?? Date.now() }, { at: Date.now(), actor: by, text: `Marked as a false alarm${text ? ` · ${text}` : ''}` }),
  );
}

export function addDeliveries(id: string, d: Alert['deliveries'], entry?: ActivityEntry) {
  patch(id, (a) => {
    const next = { ...a, deliveries: [...a.deliveries, ...d] };
    return entry ? note(next, entry) : next;
  });
}

export const isOpen = (a: Alert) => a.state === 'new' || a.state === 'escalated';

// ── Cameras, rules, walls, policies ───────────────────────────────
/** Cameras and rules removed while the detection service was not running; it is told as soon as it is back. */
export const removalStore = createStore<{ cameras: string[]; rules: string[] }>('pendingRemovals', { cameras: [], rules: [] });

function removeFromService(kind: 'cameras' | 'rules', id: string) {
  const call = kind === 'cameras' ? () => backend.deleteCamera(id) : () => backend.deleteRule(id);
  if (isOnline()) call().catch(() => removalStore.set((r) => ({ ...r, [kind]: [...r[kind], id] })));
  else removalStore.set((r) => ({ ...r, [kind]: [...new Set([...r[kind], id])] }));
}

/** Tell the detection service about a change, when it is running. When it is not, it gets everything on reconnect. */
function pushToService(what: string, call: () => Promise<unknown>) {
  if (!isOnline()) return;
  call().catch((e: Error) => toast(`Detection service did not accept ${what}: ${e.message}`, { tone: 'alert' }));
}

export { placementFor, setCameraOnRule } from './placement';
import { placementFor } from './placement';
/** The next free camera number in an area: one past the highest in use, so a removed camera's number is never reused over another. */
export function nextCameraId(areaPrefix: string, cams: Camera[]) {
  const nums = cams.filter((c) => c.id.startsWith(`${areaPrefix}-`)).map((c) => Number(c.id.slice(areaPrefix.length + 1))).filter((n) => Number.isFinite(n));
  return `${areaPrefix}-${String((nums.length ? Math.max(...nums) : 0) + 1).padStart(2, '0')}`;
}

/** Saves a camera. A new one joins the walls that cover its area unless `place` is false, which the camera editor
 *  uses because it already applied what the admin ticked. */
export function saveCamera(cam: Camera, opts: { place?: boolean } = {}) {
  const isNew = !cameraStore.get().some((c) => c.id === cam.id);
  cameraStore.set((list) => (list.some((c) => c.id === cam.id) ? list.map((c) => (c.id === cam.id ? cam : c)) : [...list, cam]));
  if (cam.source) pushToService(`camera ${cam.id}`, () => backend.putCamera(cam));
  if (!isNew) {
    // A zone taken off the camera also leaves the rules that were using it.
    const kept = new Set(cam.zones.map((z) => z.id));
    const stale = (r: Rule) => r.zoneIds.some((z) => z.startsWith(`${cam.id}-`) && !kept.has(z));
    if (ruleStore.get().some(stale)) {
      ruleStore.set((list) => list.map((r) => (stale(r) ? { ...r, zoneIds: r.zoneIds.filter((z) => !z.startsWith(`${cam.id}-`) || kept.has(z)) } : r)));
      if (cam.source) for (const r of ruleStore.get()) if (r.cameraIds.includes(cam.id)) pushToService(`rule ${r.id}`, () => backend.putRule(r));
    }
    return;
  }
  if (opts.place === false) return;
  // A new camera joins the walls that cover its work area, so it shows up at once. Rules are never added for it: someone picks them.
  const onWalls = new Set(placementFor(cam, wallStore.get()).walls);
  wallStore.set((list) => list.map((w) => (onWalls.has(w.id) && !w.rotation.includes(cam.id) ? { ...w, rotation: [...w.rotation, cam.id] } : w)));
}
export function removeCamera(id: string) {
  const real = cameraStore.get().find((c) => c.id === id)?.source;
  cameraStore.set((list) => list.filter((c) => c.id !== id));
  ruleStore.set((list) => list.map((r) => ({ ...r, cameraIds: r.cameraIds.filter((c) => c !== id), zoneIds: r.zoneIds.filter((z) => !z.startsWith(`${id}-`)) })));
  // Nobody can act on an alert from a camera that is gone, so the ones still open are closed (kept as history).
  for (const a of alertStore.get()) if (a.cameraId === id && a.state !== 'resolved' && a.state !== 'false-alarm') resolve(a.id, 'system', 'Camera was removed');
  wallStore.set((list) => list.map((w) => ({ ...w, pinned: w.pinned.map((p) => (p === id ? null : p)), rotation: w.rotation.filter((c) => c !== id) })));
  if (real) {
    removeFromService('cameras', id);
    for (const r of ruleStore.get()) pushToService(`rule ${r.id}`, () => backend.putRule(r));
  }
}
export function saveRule(rule: Rule) {
  ruleStore.set((list) => (list.some((r) => r.id === rule.id) ? list.map((r) => (r.id === rule.id ? rule : r)) : [...list, rule]));
  pushToService(`rule ${rule.id}`, () => backend.putRule(rule));
}
export function deleteRule(id: string) {
  ruleStore.set((list) => list.filter((r) => r.id !== id));
  removeFromService('rules', id);
}
export function saveWall(wall: Wall) {
  wallStore.set((list) => (list.some((w) => w.id === wall.id) ? list.map((w) => (w.id === wall.id ? wall : w)) : [...list, wall]));
}
export function deleteWall(id: string) {
  wallStore.set((list) => list.filter((w) => w.id !== id));
}
export function savePolicies(p: Policy[]) {
  policyStore.set(() => p);
}

export function nextRuleId(rules: Rule[]) {
  const n = rules.reduce((m, r) => Math.max(m, Number(r.id.replace(/\D/g, '')) || 0), 0) + 1;
  return `R-${String(n).padStart(2, '0')}`;
}
