import { useMemo, useRef, useState, type ReactNode } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router';
import { Icon } from '../../components/Icon';
import { CameraView, Modal } from '../../components/ui';
import type { Camera } from '../../data/types';
import { uid, useStore } from '../../lib/persist';
import { isAdmin, toast, useAlerts, useCameras, useMe } from '../../state/store';
import {
  AREA_BY_KEY, AREAS_MAP, areaKeyOf, groupStore, HEALTH_NAME, HEALTHS, healthCounts, healthOf, inside, spotOf, subAreaOf, topAlertByCamera,
  type AreaKey, type CamGroup, type Health, type MapArea, type Pt,
} from './model';
import { PortMap } from './PortMap';
import '../overview-gyt.css';
import './management.css';

// Camera Management: the terminal on an aerial map, the cameras of each area, and camera groups. It replaces the video wall as
// the place to find a camera; the walls themselves are still set up under Configuration.

const SITE = 'North Quay Terminal';
const plural = (n: number, w: string) => `${n.toLocaleString('en-GB')} ${w}${n === 1 ? '' : 's'}`;

/** The cameras with their health, worked out once per change. */
function useFleet() {
  const cams = useCameras();
  const alerts = useAlerts();
  return useMemo(() => {
    const tops = topAlertByCamera(alerts);
    const health = new Map<string, Health>(cams.map((c) => [c.id, healthOf(c, tops.get(c.id))]));
    return { cams, health, counts: healthCounts(cams, tops) };
  }, [cams, alerts]);
}

const cameraLink = (admin: boolean, c: Camera) => (admin ? `/cameras/${c.id}` : '/cameras');

function Head({ title, onCreate, crumbs }: { title: string; onCreate: () => void; crumbs: ReactNode }) {
  return (
    <>
      <nav className="mg-crumb" aria-label="Breadcrumb">
        {crumbs}
      </nav>
      <header className="ovhead">
        <div className="ovhead__title">
          <h1>{title}</h1>
        </div>
        <div className="ovhead__actions">
          <span className="mg-net">
            <i aria-hidden="true" />
            Demo network
          </span>
          <button type="button" className="gbtn gbtn--primary" onClick={onCreate}>
            <Icon name="plus" size={16} stroke={2} />
            Create group
          </button>
        </div>
      </header>
    </>
  );
}

function Strip({ counts, total }: { counts: Record<Health, number>; total: number }) {
  const cells: { icon: 'camera' | 'check' | 'warning' | 'wifi-off'; n: number; label: string; tone: string }[] = [
    { icon: 'camera', n: total, label: 'Total cameras', tone: '' },
    { icon: 'check', n: counts.normal, label: 'Online', tone: 'ok' },
    { icon: 'warning', n: counts.critical + counts.warning + counts.observation, label: 'Needs attention', tone: 'crit' },
    { icon: 'wifi-off', n: counts.offline, label: 'Offline', tone: 'off' },
  ];
  return (
    <div className="mg-strip">
      {cells.map((c) => (
        <div key={c.label} className={`mg-strip__cell${c.tone ? ` is-${c.tone}` : ''}`}>
          <Icon name={c.icon} size={26} stroke={1.6} />
          <div>
            <strong className="mono">{c.n.toLocaleString('en-GB')}</strong>
            <span>{c.label}</span>
          </div>
        </div>
      ))}
    </div>
  );
}

/** The camera card: its picture, number and place, and its health. */
function Card({ cam, health }: { cam: Camera; health: Health }) {
  const admin = isAdmin(useMe());
  return (
    <Link to={cameraLink(admin, cam)} className="mg-card" title={`${cam.id} · ${cam.name}`}>
      <div className="mg-card__pic">
        <CameraView cam={cam} still caption={false} />
        <span className="mg-tag">{cam.id}</span>
        <span className="mg-tag mg-tag--feed">
          <i aria-hidden="true" />
          {cam.source ? 'Live feed' : 'Demo feed'}
        </span>
      </div>
      <div className="mg-card__foot">
        <div>
          <strong>{cam.id}</strong>
          <span>{subAreaOf(cam)} · {cam.name}</span>
        </div>
        <i className={`mg-dot mg-dot--${health}`} title={HEALTH_NAME[health]} aria-label={HEALTH_NAME[health]} />
      </div>
    </Link>
  );
}

// ── Aerial view ──
function Aerial({ onArea }: { onArea: (k: AreaKey) => void }) {
  const { cams, health, counts } = useFleet();
  const [filter, setFilter] = useState<Health | 'all'>('all');
  const [pinned, setPick] = useState<Camera>();
  const [over, setOver] = useState<Camera>();
  const leave = useRef<number | undefined>(undefined);
  // The card follows the pointer over a dot; it lingers a moment so the pointer can reach it, and a click pins it.
  const hover = (c: Camera | null) => {
    window.clearTimeout(leave.current);
    if (c) setOver(c);
    else leave.current = window.setTimeout(() => setOver(undefined), 300);
  };
  const keep = () => window.clearTimeout(leave.current);
  const pick = over ?? pinned;
  const admin = isAdmin(useMe());
  const offline = (a: MapArea) => cams.filter((c) => areaKeyOf(c) === a.key && c.status === 'offline').length;
  return (
    <section className="mg-panel" aria-label="Aerial view">
      <div className="mg-chips" role="tablist" aria-label="Show cameras">
        <button type="button" role="tab" aria-selected={filter === 'all'} onClick={() => setFilter('all')}>
          All cameras <b className="mono">{cams.length.toLocaleString('en-GB')}</b>
        </button>
        {HEALTHS.map((h) => (
          <button key={h} type="button" role="tab" aria-selected={filter === h} onClick={() => setFilter(filter === h ? 'all' : h)}>
            <i className={`mg-dot mg-dot--${h}`} aria-hidden="true" />
            {HEALTH_NAME[h]} <b className="mono">{counts[h].toLocaleString('en-GB')}</b>
          </button>
        ))}
      </div>
      <div className="mg-aerial">
        <div className="mg-aerial__map">
          <PortMap cams={cams} health={health} filter={filter} onArea={onArea} onPick={setPick} onHover={hover} active={pick?.id} />
          {pick && (
            <div className="mg-pick" role="dialog" aria-label={`Camera ${pick.id}`} onPointerEnter={keep} onPointerLeave={() => hover(null)}>
              <div className="mg-pick__pic">
                <CameraView cam={pick} still caption={false} />
              </div>
              <div className="mg-pick__body">
                <strong>{pick.id}</strong>
                <span>{pick.name}</span>
                <span className="mg-pick__st">
                  <i className={`mg-dot mg-dot--${health.get(pick.id) ?? 'normal'}`} aria-hidden="true" />
                  {HEALTH_NAME[health.get(pick.id) ?? 'normal']} · {AREA_BY_KEY[areaKeyOf(pick)].name}
                </span>
                <Link className="gbtn gbtn--sm" to={cameraLink(admin, pick)}>
                  Open camera
                </Link>
              </div>
              <button type="button" className="mg-pick__x" onClick={() => (setPick(undefined), setOver(undefined))} aria-label="Close">
                <Icon name="close" size={14} />
              </button>
            </div>
          )}
        </div>
        <aside className="mg-areas" aria-label="Areas and zones">
          <h2>
            Areas &amp; zones <span className="mono">{AREAS_MAP.length}</span>
          </h2>
          <ul>
            {AREAS_MAP.map((a) => {
              const n = cams.filter((c) => areaKeyOf(c) === a.key).length;
              return (
                <li key={a.key}>
                  <button type="button" onClick={() => onArea(a.key)}>
                    <span className="mg-areas__name">
                      <strong>{a.name}</strong>
                      <Icon name="chevron-right" size={16} />
                    </span>
                    <span className="mg-areas__blurb">{a.blurb}</span>
                    <span className="mg-areas__n">
                      <span className="mono">{plural(n, 'camera')}</span>
                      {offline(a) > 0 && <span className="mg-areas__off mono">{offline(a)} offline</span>}
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </aside>
      </div>
      <footer className="mg-foot">
        <span>
          Terminal network <strong className="mono">{plural(cams.length, 'registered camera')}</strong>
        </span>
        <span>Vector layout of the terminal · Sample camera feeds</span>
      </footer>
    </section>
  );
}

// ── Camera groups ──
function Groups({ onEdit }: { onEdit: (g: CamGroup) => void }) {
  const { cams } = useFleet();
  const groups = useStore(groupStore);
  const byId = useMemo(() => new Map(cams.map((c) => [c.id, c])), [cams]);
  if (!groups.length) {
    return (
      <section className="mg-panel mg-empty">
        <strong>No camera groups yet</strong>
        <span>Group cameras by area or by drawing a shape on the map, then watch them together.</span>
      </section>
    );
  }
  return (
    <section className="mg-panel mg-groups" aria-label="Camera groups">
      {groups.map((g) => {
        const members = g.cameraIds.map((id) => byId.get(id)).filter((c): c is Camera => !!c);
        const cover = members.find((c) => c.status === 'online') ?? members[0];
        return (
          <div key={g.id} className="mg-group">
            <Link to={`/management/group/${g.id}`} className="mg-group__pic" aria-label={`Open ${g.name}`}>
              {cover ? <CameraView cam={cover} still caption={false} /> : <span className="mg-group__none">No cameras</span>}
              {cover && <span className="mg-tag">{cover.id}</span>}
              {cover && (
                <span className="mg-tag mg-tag--feed">
                  <i aria-hidden="true" />
                  {cover.source ? 'Live feed' : 'Demo feed'}
                </span>
              )}
            </Link>
            <div className="mg-group__foot">
              <Link to={`/management/group/${g.id}`}>
                <strong>{g.name}</strong>
                <span>{plural(members.length, 'camera')} · {g.kind === 'area' ? 'Area boundary' : 'Custom group'}</span>
              </Link>
              <button type="button" className="gbtn gbtn--icon gbtn--quiet" onClick={() => onEdit(g)} aria-label={`Edit ${g.name}`} title="Edit group">
                <Icon name="edit" size={17} />
              </button>
            </div>
          </div>
        );
      })}
    </section>
  );
}

/** The Camera Management screen. */
export function CameraManagement() {
  const nav = useNavigate();
  const { cams, counts } = useFleet();
  const groups = useStore(groupStore);
  const [params, setParams] = useSearchParams();
  const tab = params.get('tab') === 'groups' ? 'groups' : 'aerial';
  const [dialog, setDialog] = useState<{ edit?: CamGroup } | null>(null);
  const setTab = (t: 'aerial' | 'groups') => setParams(t === 'groups' ? { tab: 'groups' } : {}, { replace: true });
  return (
    <div className="page page--wide gyt gyt-mg">
      <Head
        title="Camera Management"
        onCreate={() => setDialog({})}
        crumbs={
          <>
            <Link to="/">Home</Link>
            <Icon name="chevron-right" size={13} />
            <span>Camera Management</span>
          </>
        }
      />
      <Strip counts={counts} total={cams.length} />
      <div className="mg-tabs" role="tablist" aria-label="Camera Management views">
        <button type="button" role="tab" aria-selected={tab === 'aerial'} onClick={() => setTab('aerial')}>
          <Icon name="map" size={18} />
          Aerial view
        </button>
        <button type="button" role="tab" aria-selected={tab === 'groups'} onClick={() => setTab('groups')}>
          <Icon name="grid" size={18} />
          Camera groups <b className="mono">{groups.length}</b>
        </button>
        <span className="mg-tabs__site">{SITE}</span>
      </div>
      {tab === 'aerial' ? <Aerial onArea={(k) => nav(`/management/area/${k}`)} /> : <Groups onEdit={(g) => setDialog({ edit: g })} />}
      {dialog && <GroupDialog edit={dialog.edit} onClose={() => setDialog(null)} />}
    </div>
  );
}

// ── An area or a group: its cameras ──
const STATUS_FILTERS: { value: 'all' | 'normal' | 'attention' | 'offline'; label: string }[] = [
  { value: 'all', label: 'All statuses' },
  { value: 'normal', label: 'Online' },
  { value: 'attention', label: 'Needs attention' },
  { value: 'offline', label: 'Offline' },
];
const PAGE = 48;

function CameraSet({
  title, blurb, cams, health, tabs, focus, crumb, groups, onEditGroup,
}: {
  title: string;
  blurb: string;
  cams: Camera[];
  health: Map<string, Health>;
  tabs: { label: string; test: (c: Camera) => boolean }[];
  focus?: AreaKey;
  crumb: string;
  groups: CamGroup[];
  onEditGroup: (g: CamGroup) => void;
}) {
  const [creating, setCreating] = useState(false);
  const [view, setView] = useState<'grid' | 'list'>('grid');
  const [q, setQ] = useState('');
  const [status, setStatus] = useState<(typeof STATUS_FILTERS)[number]['value']>('all');
  const [tab, setTab] = useState(0);
  const [limit, setLimit] = useState(PAGE);
  const all = useFleet();
  const admin = isAdmin(useMe());
  const list = useMemo(() => {
    const t = tabs[tab] ?? tabs[0];
    const s = q.trim().toLowerCase();
    return cams.filter((c) => {
      const h = health.get(c.id) ?? 'normal';
      if (!t.test(c)) return false;
      if (status === 'normal' && h !== 'normal') return false;
      if (status === 'attention' && h !== 'critical' && h !== 'warning' && h !== 'observation') return false;
      if (status === 'offline' && h !== 'offline') return false;
      return !s || `${c.id} ${c.name} ${subAreaOf(c)}`.toLowerCase().includes(s);
    });
  }, [cams, health, tabs, tab, q, status]);
  const offlineN = cams.filter((c) => c.status === 'offline').length;
  const reset = () => setLimit(PAGE);
  return (
    <div className="page page--wide gyt gyt-mg">
      <Head
        title={title}
        onCreate={() => setCreating(true)}
        crumbs={
          <>
            <Link to="/">Home</Link>
            <Icon name="chevron-right" size={13} />
            <Link to="/management">Camera Management</Link>
            <Icon name="chevron-right" size={13} />
            <span>{crumb}</span>
          </>
        }
      />
      <section className="mg-panel">
        <div className="mg-set__bar">
          <Link to="/management" className="mg-back">
            <Icon name="arrow-left" size={18} />
            All areas
          </Link>
          <span className="spacer" />
          <strong className="mono">{plural(cams.length, 'camera')}</strong>
          {offlineN > 0 && <span className="mg-set__off mono">{offlineN} offline</span>}
        </div>
        <div className="mg-set">
          <div className="mg-set__main">
            <div className="mg-set__head">
              <div>
                <h2>{title} cameras</h2>
                <p>{blurb}</p>
              </div>
              <div className="mg-views" role="group" aria-label="View">
                <button type="button" aria-pressed={view === 'grid'} onClick={() => setView('grid')} aria-label="Pictures" title="Pictures">
                  <Icon name="grid" size={18} />
                </button>
                <button type="button" aria-pressed={view === 'list'} onClick={() => setView('list')} aria-label="List" title="List">
                  <Icon name="list" size={18} />
                </button>
              </div>
            </div>
            <div className="mg-set__filters">
              <label className="mg-search">
                <Icon name="search" size={17} />
                <input value={q} onChange={(e) => (setQ(e.target.value), reset())} placeholder="Search camera or location" aria-label="Search cameras" />
              </label>
              <select value={status} onChange={(e) => (setStatus(e.target.value as typeof status), reset())} aria-label="Status">
                {STATUS_FILTERS.map((s) => (
                  <option key={s.value} value={s.value}>
                    {s.label}
                  </option>
                ))}
              </select>
            </div>
            {tabs.length > 1 && (
              <div className="mg-subtabs" role="tablist" aria-label="Sub-areas">
                {tabs.map((t, i) => (
                  <button key={t.label} type="button" role="tab" aria-selected={tab === i} onClick={() => (setTab(i), reset())}>
                    {t.label}
                  </button>
                ))}
              </div>
            )}
            {list.length === 0 ? (
              <div className="mg-empty">
                <strong>No cameras here</strong>
                <span>Change the search or the status.</span>
              </div>
            ) : view === 'grid' ? (
              <div className="mg-cards">
                {list.slice(0, limit).map((c) => (
                  <Card key={c.id} cam={c} health={health.get(c.id) ?? 'normal'} />
                ))}
              </div>
            ) : (
              <table className="mg-table">
                <thead>
                  <tr>
                    <th>Camera</th>
                    <th>Location</th>
                    <th>Sub-area</th>
                    <th>Status</th>
                  </tr>
                </thead>
                <tbody>
                  {list.slice(0, limit * 2).map((c) => {
                    const h = health.get(c.id) ?? 'normal';
                    return (
                      <tr key={c.id}>
                        <td>
                          <Link to={cameraLink(admin, c)} className="mono">
                            {c.id}
                          </Link>
                        </td>
                        <td>{c.name}</td>
                        <td>{subAreaOf(c)}</td>
                        <td>
                          <span className="mg-st">
                            <i className={`mg-dot mg-dot--${h}`} aria-hidden="true" />
                            {HEALTH_NAME[h]}
                          </span>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
            {list.length > (view === 'grid' ? limit : limit * 2) && (
              <button type="button" className="gbtn mg-more" onClick={() => setLimit((l) => l + PAGE)}>
                Show more ({list.length - (view === 'grid' ? limit : limit * 2)} left)
              </button>
            )}
          </div>
          <aside className="mg-set__side">
            <h3>{focus ? 'Area location' : 'Group location'}</h3>
            <div className="mg-mini">
              <PortMap cams={focus ? all.cams : cams} health={all.health} focus={focus} callouts={false} compact />
            </div>
            <h3>Camera groups</h3>
            <ul className="mg-sidegroups">
              {groups.length === 0 && <li className="mg-sidegroups__none">None include these cameras.</li>}
              {groups.map((g) => (
                <li key={g.id}>
                  <Icon name="camera" size={17} />
                  <Link to={`/management/group/${g.id}`}>{g.name}</Link>
                  <span className="mono">{g.cameraIds.length}</span>
                  <button type="button" className="gbtn gbtn--icon gbtn--quiet" onClick={() => onEditGroup(g)} aria-label={`Edit ${g.name}`}>
                    <Icon name="edit" size={16} />
                  </button>
                </li>
              ))}
            </ul>
          </aside>
        </div>
      </section>
      {creating && <GroupDialog onClose={() => setCreating(false)} />}
    </div>
  );
}

/** An area of the map: its cameras, split by sub-area. */
export function AreaPage() {
  const { key } = useParams();
  const { cams, health } = useFleet();
  const groups = useStore(groupStore);
  const [editing, setEditing] = useState<CamGroup>();
  const area = AREA_BY_KEY[key as AreaKey];
  const mine = useMemo(() => (area ? cams.filter((c) => areaKeyOf(c) === area.key) : []), [cams, area]);
  const tabs = useMemo(() => (area ? [{ label: 'All cameras', test: () => true }, ...area.subs.map((s) => ({ label: s, test: (c: Camera) => subAreaOf(c) === s }))] : []), [area]);
  const inArea = useMemo(() => new Set(mine.map((c) => c.id)), [mine]);
  if (!area) return <NotFound what="area" />;
  return (
    <>
      <CameraSet
        title={area.name}
        blurb={area.blurb}
        cams={mine}
        health={health}
        tabs={tabs}
        focus={area.key}
        crumb={area.name}
        groups={groups.filter((g) => g.cameraIds.some((id) => inArea.has(id)))}
        onEditGroup={setEditing}
      />
      {editing && <GroupDialog edit={editing} onClose={() => setEditing(undefined)} />}
    </>
  );
}

/** A camera group: its cameras, split by area. */
export function GroupPage() {
  const { id } = useParams();
  const { cams, health } = useFleet();
  const groups = useStore(groupStore);
  const [editing, setEditing] = useState<CamGroup>();
  const group = groups.find((g) => g.id === id);
  const mine = useMemo(() => {
    const ids = new Set(group?.cameraIds ?? []);
    return cams.filter((c) => ids.has(c.id));
  }, [cams, group]);
  const areas = useMemo(() => AREAS_MAP.filter((a) => mine.some((c) => areaKeyOf(c) === a.key)), [mine]);
  const tabs = useMemo(() => [{ label: 'All cameras', test: () => true }, ...areas.map((a) => ({ label: a.name, test: (c: Camera) => areaKeyOf(c) === a.key }))], [areas]);
  if (!group) return <NotFound what="group" />;
  return (
    <>
      <CameraSet
        title={group.name}
        blurb={group.kind === 'area' ? 'A group made from a whole area' : 'A custom group of cameras'}
        cams={mine}
        health={health}
        tabs={tabs}
        crumb={group.name}
        groups={groups.filter((g) => g.id === group.id)}
        onEditGroup={setEditing}
      />
      {editing && <GroupDialog edit={editing} onClose={() => setEditing(undefined)} />}
    </>
  );
}

function NotFound({ what }: { what: string }) {
  return (
    <div className="page gyt gyt-mg">
      <section className="mg-panel mg-empty">
        <strong>That {what} does not exist</strong>
        <Link to="/management" className="gbtn">
          Back to Camera Management
        </Link>
      </section>
    </div>
  );
}

// ── Create or edit a group ──
function GroupDialog({ edit, onClose }: { edit?: CamGroup; onClose: () => void }) {
  const { cams, health, counts } = useFleet();
  const nav = useNavigate();
  const [name, setName] = useState(edit?.name ?? '');
  const [mode, setMode] = useState<'area' | 'polygon'>('area');
  const [sel, setSel] = useState<Set<string>>(() => new Set(edit?.cameraIds ?? []));
  const [q, setQ] = useState('');
  const [filter, setFilter] = useState<Health | 'all'>('all');
  const [pts, setPts] = useState<Pt[]>([]);
  const [closed, setClosed] = useState(false);

  const toggle = (id: string) => setSel((s) => (s.has(id) ? new Set([...s].filter((x) => x !== id)) : new Set([...s, id])));
  const ofArea = (k: AreaKey) => cams.filter((c) => areaKeyOf(c) === k);
  const setMany = (ids: string[], on: boolean) => setSel((s) => (on ? new Set([...s, ...ids]) : new Set([...s].filter((x) => !ids.includes(x)))));
  const found = useMemo(() => {
    const s = q.trim().toLowerCase();
    return cams.filter((c) => !s || `${c.id} ${c.name} ${subAreaOf(c)}`.toLowerCase().includes(s)).slice(0, 150);
  }, [cams, q]);

  const closeShape = () => {
    if (pts.length < 3) return;
    setClosed(true);
    setMany(cams.filter((c) => inside(pts, spotOf(c))).map((c) => c.id), true);
  };
  const clearShape = () => (setPts([]), setClosed(false));

  const ok = name.trim().length > 0 && sel.size > 0;
  const save = () => {
    const cameraIds = cams.filter((c) => sel.has(c.id)).map((c) => c.id);
    if (edit) {
      groupStore.set((l) => l.map((g) => (g.id === edit.id ? { ...g, name: name.trim(), cameraIds, kind: 'custom' } : g)));
      toast(`Saved ${name.trim()}`);
      onClose();
    } else {
      const g: CamGroup = { id: uid('grp'), name: name.trim(), cameraIds, kind: 'custom' };
      groupStore.set((l) => [...l, g]);
      toast(`Created ${g.name} with ${plural(cameraIds.length, 'camera')}`);
      onClose();
      nav(`/management/group/${g.id}`);
    }
  };
  const remove = () => {
    if (!edit) return;
    groupStore.set((l) => l.filter((g) => g.id !== edit.id));
    toast(`Removed ${edit.name}`);
    onClose();
    nav('/management?tab=groups');
  };

  return (
    <Modal
      title={edit ? 'Edit camera group' : 'Create camera group'}
      onClose={onClose}
      wide
      footer={
        <>
          {edit && (
            <button type="button" className="gbtn gbtn--danger" onClick={remove}>
              Delete group
            </button>
          )}
          <span className="spacer" />
          <button type="button" className="gbtn gbtn--quiet" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="gbtn gbtn--primary" disabled={!ok} onClick={save}>
            {edit ? 'Save group' : 'Create group'}
          </button>
        </>
      }
    >
      <div className="gyt gyt-mg mg-gd">
        <p className="mg-gd__sub">
          {plural(sel.size, 'camera')} selected · {SITE}
        </p>
        <div className="mg-gd__cols">
          <div className="mg-gd__left">
            <label className="mg-field">
              <span>Group name</span>
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Group name" autoFocus />
            </label>
            <div className="mg-gd__modes" role="tablist" aria-label="How to choose cameras">
              <button type="button" role="tab" aria-selected={mode === 'area'} onClick={() => setMode('area')}>
                <Icon name="cursor" size={17} />
                By area
              </button>
              <button type="button" role="tab" aria-selected={mode === 'polygon'} onClick={() => setMode('polygon')}>
                <Icon name="polygon" size={17} />
                Polygon
              </button>
            </div>
            {mode === 'area' ? (
              <ul className="mg-gd__areas">
                {AREAS_MAP.map((a) => {
                  const ids = ofArea(a.key).map((c) => c.id);
                  const n = ids.filter((id) => sel.has(id)).length;
                  return (
                    <li key={a.key}>
                      <label>
                        <input
                          type="checkbox"
                          checked={n === ids.length && n > 0}
                          ref={(el) => {
                            if (el) el.indeterminate = n > 0 && n < ids.length;
                          }}
                          onChange={(e) => setMany(ids, e.target.checked)}
                        />
                        <span>{a.name}</span>
                        <span className="mono">{ids.length}</span>
                      </label>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <div className="mg-gd__poly">
                <p>
                  {closed
                    ? `Shape closed: its cameras are selected. Pick or untick cameras to adjust.`
                    : pts.length < 3
                      ? 'Click the map to place the corners of a shape (three at least).'
                      : `${pts.length} corners. Close the shape to select the cameras inside it.`}
                </p>
                <div>
                  <button type="button" className="gbtn gbtn--sm" disabled={closed || pts.length < 3} onClick={closeShape}>
                    Close shape
                  </button>
                  <button type="button" className="gbtn gbtn--sm gbtn--quiet" disabled={closed || pts.length === 0} onClick={() => setPts((p) => p.slice(0, -1))}>
                    Undo corner
                  </button>
                  <button type="button" className="gbtn gbtn--sm gbtn--quiet" disabled={pts.length === 0} onClick={clearShape}>
                    Clear shape
                  </button>
                </div>
              </div>
            )}
            <label className="mg-search mg-search--sm">
              <Icon name="search" size={16} />
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Find cameras" aria-label="Find cameras" />
            </label>
            <ul className="mg-gd__list">
              {found.map((c) => (
                <li key={c.id}>
                  <label>
                    <input type="checkbox" checked={sel.has(c.id)} onChange={() => toggle(c.id)} />
                    <span className="mono">{c.id}</span>
                    <span>{subAreaOf(c)}</span>
                  </label>
                </li>
              ))}
            </ul>
          </div>
          <div className="mg-gd__right">
            <div className="mg-chips mg-chips--sm" role="tablist" aria-label="Show cameras">
              <button type="button" role="tab" aria-selected={filter === 'all'} onClick={() => setFilter('all')}>
                All cameras <b className="mono">{cams.length.toLocaleString('en-GB')}</b>
              </button>
              {HEALTHS.map((h) => (
                <button key={h} type="button" role="tab" aria-selected={filter === h} onClick={() => setFilter(filter === h ? 'all' : h)}>
                  <i className={`mg-dot mg-dot--${h}`} aria-hidden="true" />
                  {HEALTH_NAME[h]} <b className="mono">{counts[h]}</b>
                </button>
              ))}
            </div>
            <PortMap
              cams={cams}
              health={health}
              filter={filter}
              selected={sel}
              callouts={false}
              onPick={mode === 'area' ? (c) => toggle(c.id) : undefined}
              draw={mode === 'polygon' ? { points: pts, closed, onPoint: (p) => setPts((l) => [...l, p]) } : undefined}
              className="pm--dialog"
            />
          </div>
        </div>
      </div>
    </Modal>
  );
}
