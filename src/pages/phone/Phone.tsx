import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router';
import { Icon, Logo, type IconName } from '../../components/Icon';
import { CameraView, Choice, PRIORITY_NAME, StateChip } from '../../components/ui';
import { USERS } from '../../data/seed';
import type { Alert, Classification, ReportType } from '../../data/types';
import { draftRecord } from '../../lib/assist';
import { ago, duration, hm, useNow } from '../../lib/time';
import { acknowledge, AREAS_BY_ID, isOpen, markFalse, raiseReport, TEAMS_BY_ID, useAlerts, useCameras, usePolicies, useRules, useSession } from '../../state/store';
import '../overview-gyt.css';
import './phone.css';

// What a shift supervisor sees on the phone: the alert arrives as a push,
// they open it, acknowledge it, and report it from the same page.

const SUPERVISORS = USERS.filter((u) => u.role === 'Shift supervisor');
type Page = 'home' | 'alerts' | 'reports' | 'menu' | 'toreport';
const PAGES: Page[] = ['home', 'alerts', 'reports', 'menu', 'toreport'];
const initials = (name: string) => name.split(' ').map((w) => w[0]).join('').slice(0, 2);

/** The phone keeps its real proportions (about 9 : 19): when the window is shorter than the phone, the whole phone shrinks to fit
 *  instead of being squashed. */
function usePhoneScale() {
  const fit = () => Math.min(1, Math.max(0.55, (window.innerHeight - 140) / 830));
  const [scale, setScale] = useState(fit);
  useEffect(() => {
    const on = () => setScale(fit());
    window.addEventListener('resize', on);
    return () => window.removeEventListener('resize', on);
  }, []);
  return scale;
}

/** How urgent an alert is, in words: the time left before it escalates, or that it already has. */
function urgency(a: Alert, policies: ReturnType<typeof usePolicies>, now: number, short = false): { text: string; hot: boolean } | null {
  if (a.state === 'escalated') return { text: short ? 'Escalated' : 'Escalated, not reviewed in time', hot: true };
  const policy = policies.find((p) => p.priority === a.priority);
  if (a.state === 'new' && policy && policy.escalateTo !== 'none') {
    const due = a.at + policy.reviewWithinSec * 1000 - now;
    return due > 0 ? { text: `Escalates in ${duration(due)}`, hot: a.priority === 'P1' } : { text: 'Overdue', hot: true };
  }
  return null;
}

const needsReport = (a: Alert, rules: ReturnType<typeof useRules>) => a.state === 'acknowledged' && !a.report && rules.find((r) => r.id === a.ruleId)?.report !== 'none';

export function Phone() {
  const scale = usePhoneScale();
  const { alertId } = useParams();
  const nav = useNavigate();
  const { userId } = useSession();
  const [asId, setAsId] = useState(() => (SUPERVISORS.some((u) => u.id === userId) ? userId : SUPERVISORS[0].id));
  const as = USERS.find((u) => u.id === asId)!;
  const list = useMyAlerts(asId);
  const page: Page | null = PAGES.includes(alertId as Page) ? (alertId as Page) : alertId ? null : 'home';
  useEffect(() => {
    document.title = 'Safety alerts · GYT CCTV';
  }, []);
  const open = list.filter(isOpen).length;
  const go = (p: Page) => nav(p === 'home' ? '/m' : `/m/${p}`);
  const back = () => (window.history.length > 1 ? nav(-1) : nav('/m/alerts'));
  return (
    <div className="phonepage gyt">
      <div className="phonepage__side">
        <h1>Supervisor's phone</h1>
        <p>This is what a shift supervisor gets on the phone when an alert is sent to them. It stays in step with the console and the wall.</p>
        <Choice id="phone-as" label="Viewing as" value={asId} onChange={setAsId} options={SUPERVISORS.map((u) => ({ value: u.id, label: `${u.name} · ${TEAMS_BY_ID[u.teamId]?.name}` }))} />
      </div>
      <div className={`phone${page ? '' : ' phone--hero'}`} role="region" aria-label="Phone" style={{ zoom: scale }}>
        <div className="phone__island" aria-hidden="true" />
        <div className="phone__status">
          <span>{hm(Date.now())}</span>
          <span className="spacer" />
          <Icon name="wifi" size={14} />
          <span>5G</span>
        </div>
        {page === 'home' && <PhoneHome as={as} list={list} go={go} />}
        {page === 'alerts' && <PhoneList list={list} />}
        {page === 'reports' && <PhoneReports list={list} />}
        {page === 'toreport' && <PhoneToReport list={list} userId={as.id} back={() => go('home')} />}
        {page === 'menu' && <PhoneYou as={as} list={list} setAsId={setAsId} />}
        {!page && <PhoneAlert id={alertId!} userId={as.id} back={back} />}
        {page && (
          <nav className="phone__nav" aria-label="Phone">
            {(
              [
                ['home', 'home', 'Home'],
                ['alerts', 'bell', 'Alerts'],
                ['reports', 'shield', 'Reported'],
                ['menu', 'user', 'You'],
              ] as const
            ).map(([p, icon, label]) => (
              <button key={p} type="button" aria-label={label} aria-current={page === p ? 'page' : undefined} className={page === p || (p === 'reports' && page === 'toreport') ? 'is-on' : ''} onClick={() => go(p)}>
                <span className="phone__navico">
                  <Icon name={icon} size={22} stroke={1.8} />
                  {p === 'alerts' && open > 0 && page !== 'alerts' && <i className="phone__dot" />}
                </span>
                <span>{label}</span>
              </button>
            ))}
          </nav>
        )}
      </div>
    </div>
  );
}


function useMyAlerts(userId: string) {
  const alerts = useAlerts();
  const cams = useCameras();
  const me = USERS.find((u) => u.id === userId)!;
  const areas = TEAMS_BY_ID[me.teamId]?.areaIds ?? [];
  return useMemo(() => {
    const camArea = new Map(cams.map((c) => [c.id, c.areaId]));
    // Alerts of a camera that has since been removed have nothing to show, and a camera that keeps firing (a looping
    // test clip) would bury the rest: one row per camera and kind of alert, the newest, and no more than 25 rows.
    const seen = new Set<string>();
    return alerts
      .filter((a) => camArea.has(a.cameraId) && (a.deliveries.some((d) => d.to === userId) || areas.includes(camArea.get(a.cameraId) ?? '')))
      .filter((a) => {
        const key = `${a.cameraId}|${a.title}`;
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      })
      .slice(0, 25);
  }, [alerts, cams, userId, areas]);
}

/** A screen title: big, bold, one line of context under it, and whatever sits at the right. */
function Top({ title, sub, right, onBack }: { title: string; sub?: string; right?: React.ReactNode; onBack?: () => void }) {
  return (
    <header className="ptop">
      {onBack && <button type="button" className="pcircle" onClick={onBack} aria-label="Go back"><Icon name="arrow-left" size={20} stroke={2.2} /></button>}
      <div className="ptop__text">
        {sub && <span className="ptop__sub">{sub}</span>}
        <h1>{title}</h1>
      </div>
      {right}
    </header>
  );
}

/** One alert: picture, level, title, place, and the one thing to know about its state. */
function AlertCard({ a }: { a: Alert }) {
  const cams = useCameras();
  const policies = usePolicies();
  const now = useNow(5000);
  const cam = cams.find((c) => c.id === a.cameraId);
  const u = urgency(a, policies, now, true);
  return (
    <Link to={`/m/${a.id}`} className={`pitem pitem--${a.priority}`}>
      {cam && (
        <span className="pitem__thumb">
          <CameraView cam={cam} still alert={a} caption={false} />
          <span className="pitem__p">{a.priority}</span>
        </span>
      )}
      <span className="pitem__body">
        <span className="pitem__title">{a.title}</span>
        <span className="pitem__where">
          {cam?.name} · {AREAS_BY_ID[cam?.areaId ?? '']?.name}
        </span>
        <span className="pitem__meta">
          {u ? <span className={`pill${a.state === 'escalated' ? ' pill--esc' : u.hot ? ' pill--hot' : ''}`}><Icon name="clock" size={12} stroke={2} />{u.text}</span> : <StateChip state={a.state} />}
          <span className="pitem__time">{ago(a.at, now)}</span>
        </span>
      </span>
    </Link>
  );
}

function PhoneHome({ as, list, go }: { as: (typeof USERS)[number]; list: Alert[]; go: (p: Page) => void }) {
  const rules = useRules();
  const policies = usePolicies();
  const now = useNow(1000);
  const open = list.filter(isOpen);
  const toReport = list.filter((a) => needsReport(a, rules));
  // Every open P1 comes up as a card in a swipeable row at the top; with none, the most urgent open alert is the one card.
  const byUrgency = [...open].sort((a, b) => a.priority.localeCompare(b.priority) || b.at - a.at);
  const featured = open.some((x) => x.priority === 'P1') ? byUrgency.filter((x) => x.priority === 'P1') : byUrgency.slice(0, 1);
  const first = featured[0];
  const [slide, setSlide] = useState(0);
  const track = useRef<HTMLDivElement>(null);
  const hold = useRef(false);
  // The cards turn by themselves every 3 seconds, and stay put while a finger or the pointer is on them.
  useEffect(() => {
    if (featured.length < 2 || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const t = window.setInterval(() => {
      const el = track.current;
      if (!el || hold.current) return;
      const step = (el.children[1] as HTMLElement | undefined)?.offsetLeft ?? el.clientWidth;
      const at = Math.round(el.scrollLeft / Math.max(1, step - (el.children[0] as HTMLElement).offsetLeft));
      const next = (at + 1) % featured.length;
      el.scrollTo({ left: (el.children[next] as HTMLElement).offsetLeft - (el.children[0] as HTMLElement).offsetLeft, behavior: 'smooth' });
    }, 3000);
    return () => window.clearInterval(t);
  }, [featured.length]);
  const cams = useCameras();
  return (
    <div className="phone__scroll">
      <header className="ptop ptop--brand">
        <Logo size={34} />
        <span className="spacer" />
        <button type="button" className="phone__avatar" onClick={() => go('menu')} aria-label="Your profile">{initials(as.name)}</button>
      </header>

      {first ? (
        <section className="phero" aria-label="Needs you now">
          <div className="phero__row">
            <Link to={first.priority === 'P1' ? '/m/alerts?p=P1' : '/m/alerts'} className="phero__all">
              View all
              <Icon name="chevron-right" size={14} stroke={2.2} />
            </Link>
          </div>
          <div className="phero__track" ref={track} onPointerEnter={() => (hold.current = true)} onPointerLeave={() => (hold.current = false)} onTouchStart={() => (hold.current = true)} onTouchEnd={() => window.setTimeout(() => (hold.current = false), 4000)} onScroll={(e) => {
              const k = e.currentTarget.children;
              const w = k.length > 1 ? (k[1] as HTMLElement).offsetLeft - (k[0] as HTMLElement).offsetLeft : e.currentTarget.clientWidth;
              setSlide(Math.round(e.currentTarget.scrollLeft / Math.max(1, w)));
            }}>
            {featured.map((f) => {
              const u = urgency(f, policies, now, true);
              const cam = cams.find((c) => c.id === f.cameraId);
              return (
                <Link key={f.id} to={`/m/${f.id}`} className="phero__next">
                  <span className="phero__nexttop">
                    <span className={`phero__p phero__p--${f.priority}`}>{f.priority}</span>
                    {u && <span className={`phero__due${u.hot ? ' is-hot' : ''}${f.state === 'escalated' ? ' is-esc' : ''}`}>{u.text}</span>}
                  </span>
                  <strong>{f.title}</strong>
                  <span className="phero__where">{cam?.name} · {ago(f.at, now)}</span>
                  <span className="phero__cta">Review <Icon name="arrow-right" size={16} stroke={2} /></span>
                </Link>
              );
            })}
          </div>
          {featured.length > 1 && (
            <div className="phero__dots" aria-hidden="true">
              {featured.map((f, i) => (
                <i key={f.id} className={i === slide ? 'is-on' : ''} />
              ))}
            </div>
          )}
        </section>
      ) : (
        <section className="phero phero--clear" aria-label="All clear">
          <span className="phero__tick"><Icon name="check" size={26} stroke={2.4} /></span>
          <strong>All clear</strong>
          <span className="phero__unit">Nothing open{toReport.length ? ` · ${toReport.length} to report` : ''}</span>
        </section>
      )}

      <div className="pchips pchips--scroll" role="list">
        {(['P1', 'P2', 'P3', 'P4'] as const).map((p) => (
          <Link key={p} to={`/m/alerts?p=${p}`} role="listitem" className="pstat">
            <span className={`pstat__dot pstat__dot--${p}`} />
            <span className="pstat__n">{open.filter((a) => a.priority === p).length}</span>
            <span>{PRIORITY_NAME[p]}</span>
          </Link>
        ))}
      </div>

      {toReport.length > 0 && (
        <button type="button" className="pnudge" onClick={() => go('toreport')}>
          <span className="pnudge__ico"><Icon name="send" size={18} stroke={1.9} /></span>
          <span><strong>{toReport.length} to report</strong><small>Reviewed, waiting for your report</small></span>
          <Icon name="chevron-right" size={18} stroke={2} />
        </button>
      )}

      <div className="psection">
        <h2>Latest</h2>
        <button type="button" onClick={() => go('alerts')}>See all</button>
      </div>
      {list.slice(0, 3).map((a) => (
        <AlertCard key={a.id} a={a} />
      ))}
      {list.length === 0 && <Empty icon="check" title="You're all caught up" text="New alerts for your area show up here." />}
    </div>
  );
}

function Empty({ icon, title, text }: { icon: IconName; title: string; text: string }) {
  return (
    <div className="pempty">
      <span className="pempty__ico"><Icon name={icon} size={28} stroke={1.6} /></span>
      <strong>{title}</strong>
      <span>{text}</span>
    </div>
  );
}

function PhoneList({ list }: { list: Alert[] }) {
  const [params, setParams] = useSearchParams();
  const nav = useNavigate();
  const p = ['P1', 'P2', 'P3', 'P4'].includes(params.get('p') ?? '') ? (params.get('p') as 'P1' | 'P2' | 'P3' | 'P4') : null;
  const [tab, setTab] = useState<'open' | 'report' | 'all'>('open');
  const rules = useRules();
  const base = p ? list.filter((a) => a.priority === p) : list;
  const counts = { open: base.filter(isOpen).length, report: base.filter((a) => needsReport(a, rules)).length, all: base.length };
  const shown = base.filter((a) => (tab === 'open' ? isOpen(a) : tab === 'report' ? needsReport(a, rules) : true));
  const tabs = [['open', 'Needs you'], ['report', 'To report'], ['all', 'All']] as const;
  return (
    <div className="phone__scroll">
      <Top title={p ? `${PRIORITY_NAME[p]} alerts` : 'Alerts'} sub={p ? `${p} only` : `${counts.open} need${counts.open === 1 ? 's' : ''} you`} onBack={p ? () => nav('/m') : undefined} />
      {p && (
        <button type="button" className="pnudge pnudge--slim" onClick={() => setParams({})}>
          <span className="pnudge__ico"><Icon name="list" size={18} stroke={1.9} /></span>
          <span><strong>Show all alerts</strong><small>Remove the {PRIORITY_NAME[p].toLowerCase()} filter</small></span>
          <Icon name="chevron-right" size={18} stroke={2} />
        </button>
      )}
      <div className="pchips" role="tablist">
        {tabs.map(([k, label]) => (
          <button key={k} type="button" role="tab" aria-selected={tab === k} className="pchip" onClick={() => setTab(k)}>
            {label}
            <span className="pchip__n">{counts[k]}</span>
          </button>
        ))}
      </div>
      {shown.length === 0 && <Empty icon="check" title="Nothing here" text={tab === 'all' ? 'No alerts to show.' : 'Nothing needs you right now.'} />}
      {shown.map((a) => (
        <AlertCard key={a.id} a={a} />
      ))}
    </div>
  );
}

/** Reviewed alerts that still need a report. Report opens the form with that alert already filled in. */
function PhoneToReport({ list, userId, back }: { list: Alert[]; userId: string; back: () => void }) {
  const rules = useRules();
  const cams = useCameras();
  const now = useNow(5000);
  const [target, setTarget] = useState<Alert | null>(null);
  const [toast, setToast] = useState('');
  const todo = list.filter((a) => needsReport(a, rules));
  return (
    <>
      <div className="phone__scroll">
        <Top title="To report" sub={`${todo.length} reviewed, waiting`} onBack={back} />
        {todo.length === 0 && <Empty icon="check" title="All reported" text="Alerts you review that need a report show up here." />}
        {todo.map((a) => {
          const cam = cams.find((c) => c.id === a.cameraId);
          return (
            <div key={a.id} className="prep">
              <Link to={`/m/${a.id}`} className="prep__main">
                <span className="pitem__where">{cam?.name} · reviewed {a.ackAt ? ago(a.ackAt, now) : ''}</span>
                <strong>{a.title}</strong>
                <span className="pill"><Icon name="check" size={12} stroke={2.4} />Reviewed</span>
              </Link>
              <button type="button" className="pbtn pbtn--primary" onClick={() => setTarget(a)}>
                <Icon name="send" size={16} stroke={2} />
                Report
              </button>
            </div>
          );
        })}
      </div>
      {target && (
        <PhoneReport
          alert={target}
          userId={userId}
          onClose={() => setTarget(null)}
          onSent={() => {
            setTarget(null);
            setToast('Report sent');
            window.setTimeout(() => setToast(''), 2400);
          }}
        />
      )}
      {toast && <div className="ptoast" role="status"><Icon name="check" size={16} stroke={2.4} />{toast}</div>}
    </>
  );
}

function PhoneReports({ list }: { list: Alert[] }) {
  const now = useNow(5000);
  const done = list.filter((a) => a.report);
  return (
    <div className="phone__scroll">
      <Top title="Reported" sub={`${done.length} sent`} />
      {done.length === 0 && <Empty icon="shield" title="Nothing reported yet" text="Reports you send from an alert appear here, with the snapshot and clip." />}
      {done.map((a) => (
        <Link key={a.id} to={`/m/${a.id}`} className="preportrow">
          <span className="preportrow__top">
            <span className="pill"><Icon name="shield" size={12} stroke={2} />{a.report!.type}</span>
            <span className="pitem__time">{ago(a.report!.at, now)}</span>
          </span>
          <strong>{a.report!.title}</strong>
          <span className="pitem__where">
            <span className="mono">{a.report!.ref}</span> · {a.report!.severity} · {a.report!.classification}
          </span>
        </Link>
      ))}
    </div>
  );
}

function PhoneYou({ as, list, setAsId }: { as: (typeof USERS)[number]; list: Alert[]; setAsId: (id: string) => void }) {
  const rules = useRules();
  const stats: [number, string][] = [
    [list.filter(isOpen).length, 'Open'],
    [list.filter((a) => needsReport(a, rules)).length, 'To report'],
    [list.filter((a) => a.report).length, 'Reported'],
  ];
  return (
    <div className="phone__scroll">
      <section className="pprofile">
        <span className="phone__avatar phone__avatar--lg">{initials(as.name)}</span>
        <strong>{as.name}</strong>
        <span>{as.role} · {TEAMS_BY_ID[as.teamId]?.name}</span>
        <div className="pprofile__stats">
          {stats.map(([n, l]) => (
            <span key={l}><b>{n}</b>{l}</span>
          ))}
        </div>
      </section>
      <div className="psection"><h2>Switch supervisor</h2></div>
      <div className="plist" role="radiogroup" aria-label="Switch supervisor">
        {SUPERVISORS.map((u) => (
          <button key={u.id} type="button" role="radio" aria-checked={u.id === as.id} onClick={() => setAsId(u.id)}>
            <span className="phone__avatar">{initials(u.name)}</span>
            <span><strong>{u.name}</strong><small>{TEAMS_BY_ID[u.teamId]?.name}</small></span>
            <span className="pradio" />
          </button>
        ))}
      </div>
      <a className="pnudge" href="tel:+910000000000">
        <span className="pnudge__ico"><Icon name="phone" size={18} stroke={1.9} /></span>
        <span><strong>Call control room</strong><small>Reach the operators on shift</small></span>
        <Icon name="chevron-right" size={18} stroke={2} />
      </a>
    </div>
  );
}

function PhoneAlert({ id, userId, back }: { id: string; userId: string; back: () => void }) {
  const alerts = useAlerts();
  const cams = useCameras();
  const rules = useRules();
  const policies = usePolicies();
  const now = useNow(1000);
  const alert = alerts.find((a) => a.id === id);
  const cam = cams.find((c) => c.id === alert?.cameraId);
  const rule = rules.find((r) => r.id === alert?.ruleId);
  const policy = policies.find((p) => p.priority === alert?.priority);
  const [reporting, setReporting] = useState(false);
  const [sure, setSure] = useState(false);
  const [toast, setToast] = useState('');
  const say = (t: string) => {
    setToast(t);
    window.setTimeout(() => setToast(''), 2400);
  };

  if (!alert || !cam)
    return (
      <div className="phone__scroll">
        <Empty icon="warning" title="Alert not found" text="It may have been removed." />
        <Link to="/m/alerts" className="pbtn pbtn--primary">Back to alerts</Link>
      </div>
    );

  const open = isOpen(alert);
  const total = policy ? policy.reviewWithinSec * 1000 : 0;
  const due = policy ? alert.at + total - now : 0;
  const u = urgency(alert, policies, now);
  const frac = alert.state === 'new' && total > 0 ? Math.max(0, Math.min(1, due / total)) : 0;
  const reviewer = USERS.find((u2) => u2.id === alert.ackBy)?.name ?? alert.ackBy;
  const needs = needsReport(alert, rules);

  return (
    <>
      <div className="phone__scroll phone__scroll--detail">
        <div className="pdhero">
          <CameraView cam={cam} still alert={alert} zones={cam.zones.filter((z) => z.id === alert.zoneId)} caption={false} />
          <span className="pdhero__shade" />
          <button type="button" className="pcircle pdhero__back" onClick={back} aria-label="Go back"><Icon name="arrow-left" size={20} stroke={2.2} /></button>
          <span className={`pdhero__p pdhero__p--${alert.priority}`}>{alert.priority} · {PRIORITY_NAME[alert.priority]}</span>
        </div>
        <div className="psheet">
          <span className="psheet__grab" />
          <h1 className="psheet__title">{alert.title}</h1>
          <p className="psheet__meta">{cam.name} · {ago(alert.at, now)}</p>

          {u && (
            <div className={`ptimer${u.hot ? ' is-hot' : ''}`}>
              <span className="ptimer__row"><Icon name="clock" size={16} stroke={2} />{u.text}</span>
              {frac > 0 && <span className="ptimer__bar"><i style={{ width: `${frac * 100}%` }} /></span>}
            </div>
          )}

          <ul className="pfacts">
            <li><Icon name="info" size={18} stroke={1.8} /><span><small>What happened</small>{alert.detail}</span></li>
            <li><Icon name="location" size={18} stroke={1.8} /><span><small>Where</small>{cam.id} · {AREAS_BY_ID[cam.areaId]?.name}</span></li>
            <li><Icon name="rule" size={18} stroke={1.8} /><span><small>Rule</small>{rule?.name ?? alert.ruleId}</span></li>
          </ul>

          <div className="psection"><h2>Activity</h2></div>
          <ol className="ptl">
            <li className="is-done"><b>Raised</b><span>{hm(alert.at)} · by {cam.id}</span></li>
            {alert.ackBy ? (
              <li className="is-done"><b>Reviewed</b><span>{reviewer} · {alert.ackVia === 'mobile' ? 'on the phone' : alert.ackVia === 'wall' ? 'on the wall' : 'in the console'} · {hm(alert.ackAt!)}</span></li>
            ) : (
              <li><b>Review</b><span>Waiting for you</span></li>
            )}
            {alert.report ? (
              <li className="is-done"><b>Reported</b><span><span className="mono">{alert.report.ref}</span> · snapshot and clip attached</span></li>
            ) : (
              rule && rule.report !== 'none' && <li><b>Report</b><span>After you review</span></li>
            )}
          </ol>
        </div>
      </div>

      <div className="pdock">
        {open ? (
          <>
            <button
              type="button"
              className="pbtn pbtn--primary pbtn--lg"
              onClick={() => {
                acknowledge(alert.id, userId, 'mobile');
                say('Marked as reviewed');
                if (rule && rule.report !== 'none') setReporting(true);
              }}
            >
              <Icon name="check" size={20} stroke={2.4} />
              Review
            </button>
            <a className="pcircle pcircle--lg" href="tel:+910000000000" aria-label="Call control room"><Icon name="phone" size={22} stroke={1.9} /></a>
            <button
              type="button"
              className={`pdock__false${sure ? ' is-sure' : ''}`}
              onClick={() => {
                if (!sure) return setSure(true);
                markFalse(alert.id, userId, 'From the phone');
                say('Marked as a false alarm');
                setSure(false);
              }}
              onBlur={() => setSure(false)}
            >
              {sure ? 'Tap again to confirm false alarm' : 'Not a real alert'}
            </button>
          </>
        ) : needs ? (
          <button type="button" className="pbtn pbtn--primary pbtn--lg" onClick={() => setReporting(true)}>
            <Icon name="send" size={18} stroke={2} />
            Write report
          </button>
        ) : (
          <button type="button" className="pbtn pbtn--lg" onClick={back}>
            <Icon name="check" size={18} stroke={2.2} />
            {alert.report ? 'Reported · back' : 'Done · back'}
          </button>
        )}
      </div>

      {reporting && <PhoneReport alert={alert} userId={userId} onClose={() => setReporting(false)} onSent={() => { setReporting(false); say('Report sent'); }} />}
      {toast && <div className="ptoast" role="status"><Icon name="check" size={16} stroke={2.4} />{toast}</div>}
    </>
  );
}

/** The report, as a sheet that slides up over the alert. */
function PhoneReport({ alert, userId, onClose, onSent }: { alert: Alert; userId: string; onClose: () => void; onSent: () => void }) {
  const cams = useCameras();
  const rules = useRules();
  const cam = cams.find((c) => c.id === alert.cameraId)!;
  const rule = rules.find((r) => r.id === alert.ruleId);
  const d = draftRecord(alert, cam, rule, AREAS_BY_ID[cam.areaId], hm(alert.at));
  const [type, setType] = useState<ReportType>(d.type);
  const [cls, setCls] = useState<Classification>(d.classification);
  const [note, setNote] = useState(d.immediateAction);
  return (
    <div className="psheetwrap" role="dialog" aria-label="Report">
      <button type="button" className="psheetwrap__scrim" onClick={onClose} aria-label="Close" />
      <div className="preport">
        <span className="psheet__grab" />
        <div className="preport__head">
          <h2>Report</h2>
          <button type="button" className="pcircle pcircle--sm" onClick={onClose} aria-label="Close"><Icon name="close" size={16} stroke={2.2} /></button>
        </div>
        <span className="preport__label">Type</span>
        <div className="pchips">
          {(['Incident', 'Near miss', 'Observation'] as ReportType[]).map((t) => (
            <button key={t} type="button" className="pchip" aria-selected={type === t} onClick={() => setType(t)}>{t}</button>
          ))}
        </div>
        <span className="preport__label">What was it</span>
        <div className="pchips">
          {(['Unsafe act', 'Unsafe condition'] as Classification[]).map((t) => (
            <button key={t} type="button" className="pchip" aria-selected={cls === t} onClick={() => setCls(t)}>{t}</button>
          ))}
        </div>
        <label className="preport__label" htmlFor="phone-note">What you did</label>
        <textarea id="phone-note" className="ptextarea" rows={3} value={note} onChange={(e) => setNote(e.target.value)} />
        <div className="pattach">
          <span className="pattach__thumb"><CameraView cam={cam} still alert={alert} caption={false} /></span>
          <span><strong>Snapshot and 20s clip</strong><small>From {cam.id}, attached automatically</small></span>
        </div>
        <button
          type="button"
          className="pbtn pbtn--primary pbtn--lg"
          onClick={() => {
            raiseReport(alert.id, { ...d, type, classification: cls, immediateAction: note, createdBy: userId, source: 'mobile' });
            onSent();
          }}
        >
          <Icon name="send" size={18} stroke={2} />
          Send report
        </button>
      </div>
    </div>
  );
}
