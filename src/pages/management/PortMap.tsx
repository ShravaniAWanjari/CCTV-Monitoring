import { memo, useMemo, useRef, useState, type PointerEvent as RPointerEvent, useLayoutEffect } from 'react';
import { Icon } from '../../components/Icon';
import type { Camera } from '../../data/types';
import { AREAS_MAP, areaKeyOf, MAP_H, MAP_W, pointsOf, project, spotOf, unproject, type AreaKey, type Health, type Pt } from './model';

// The aerial map of the terminal: a vector drawing, with a dot for every camera coloured by its health. It zooms and pans, and
// can also be drawn on (the polygon tool of the group dialog).

const R = (x: number, y: number, w: number, h: number): Pt[] => [[x, y], [x + w, y], [x + w, y + h], [x, y + h]];
const BOX = ['pm-a', 'pm-b', 'pm-c'];

/** Everything that never changes: water, land, the island, ships, cranes, blocks and roads. */
const Scenery = memo(function Scenery() {
  const ships = [0, 1, 2].map((i) => 70 + i * 320);
  return (
    <g aria-hidden="true">
      <rect className="pm-water" width={MAP_W} height={MAP_H} />
      <defs>
        <pattern id="pm-tri" width="12" height="11" patternUnits="userSpaceOnUse">
          <path d="M1 9 5 2.5 9 9z" className="pm-tri" />
        </pattern>
      </defs>
      {[
        [[320, 0], [940, 0], [940, 150], [560, 128], [320, 74]],
        [[0, 360], [250, 318], [300, 430], [160, 620], [0, 620]],
        [[360, 536], [540, 512], [590, 620], [360, 620]],
        [[930, 0], [1000, 0], [1000, 240], [950, 160]],
      ].map((pts, i) => (
        <g key={i}>
          <polygon className="pm-land" points={pts.map((p) => p.join(',')).join(' ')} />
          <polygon fill="url(#pm-tri)" points={pts.map((p) => p.join(',')).join(' ')} />
        </g>
      ))}
      <text className="pm-sea" x="610" y="74" transform="rotate(7 610 74)">HARBOUR CHANNEL</text>
      <text className="pm-sea" x="470" y="560">NORTH QUAY TERMINAL</text>
      <g transform="translate(900 64)">
        <path d="M0 -20 6 0 0 -5 -6 0z" className="pm-north" />
        <text className="pm-n" y="14" textAnchor="middle">N</text>
      </g>

      {/* The island, its apron road and the areas' ground */}
      <polygon className="pm-island" points={pointsOf([[-8, -8], [1006, -8], [1006, 426], [790, 430], [300, 378], [-8, 304]])} />
      <polygon className="pm-road" points={pointsOf(R(14, 112, 972, 12))} />
      <polygon className="pm-road" points={pointsOf(R(160, 124, 620, 228))} />
      <polygon className="pm-road" points={pointsOf(R(792, 246, 194, 162))} />

      {/* Yard blocks: five rows of nine, each two stripes */}
      {Array.from({ length: 5 }, (_, r) =>
        Array.from({ length: 9 }, (_, c) => {
          const x = 178 + c * 66, y = 138 + r * 42;
          return (
            <g key={`${r}-${c}`}>
              <polygon className={`pm-box ${BOX[(r + c) % 2]}`} points={pointsOf(R(x, y, 50, 14))} />
              <polygon className={`pm-box ${BOX[(r + c) % 2 ? 0 : 1]}`} points={pointsOf(R(x, y + 15, 50, 14))} />
            </g>
          );
        }),
      )}

      {/* Workshop buildings */}
      {Array.from({ length: 6 }, (_, i) => (
        <polygon key={i} className="pm-bldg" points={pointsOf(R(24 + (i % 2) * 58, 136 + Math.floor(i / 2) * 70, 50, 56))} />
      ))}

      {/* Reefer racks */}
      {Array.from({ length: 18 }, (_, i) => (
        <polygon key={i} className="pm-rack" points={pointsOf(R(806 + (i % 6) * 29, 138 + Math.floor(i / 6) * 32, 24, 26))} />
      ))}

      {/* Gate lanes and canopies */}
      {[826, 866, 906, 946].map((x) => (
        <polyline key={x} className="pm-lane" points={pointsOf([[x, 250], [x, 404]])} />
      ))}
      <polygon className="pm-canopy" points={pointsOf(R(806, 308, 164, 14))} />
      <polygon className="pm-canopy" points={pointsOf(R(940, 262, 40, 40))} />

      {/* Ships, with their containers, and the quay cranes working them */}
      {ships.map((x0, i) => (
        <g key={x0}>
          <polygon className="pm-ship" points={pointsOf([[x0, -6], [x0 + 236, -6], [x0 + 268, -26], [x0 + 236, -52], [x0, -52]])} />
          {Array.from({ length: 8 }, (_, j) => (
            <polygon key={j} className={`pm-box ${BOX[(i + j) % 3]}`} points={pointsOf(R(x0 + 10 + j * 28, -46, 24, 34))} />
          ))}
          {[0, 1, 2].map((k) => {
            const cx = x0 + 46 + k * 78;
            return (
              <g key={k} className="pm-crane">
                <polyline points={pointsOf([[cx, -14], [cx, 96]])} />
                <polyline points={pointsOf([[cx - 10, -14], [cx + 10, -14]])} />
                <polyline points={pointsOf([[cx - 8, 96], [cx + 8, 96]])} />
              </g>
            );
          })}
        </g>
      ))}

      {/* Area outlines */}
      {AREAS_MAP.map((a) => (
        <polygon key={a.key} className="pm-bound" points={pointsOf(a.poly)} />
      ))}
    </g>
  );
});

const RADIUS: Record<Health, number> = { normal: 2.3, offline: 5.2, observation: 4.2, warning: 4.6, critical: 6.6 };
const ORDER: Health[] = ['normal', 'offline', 'observation', 'warning', 'critical'];

export interface PortMapProps {
  cams: Camera[];
  health: Map<string, Health>;
  /** Show only cameras of this health. */
  filter?: Health | 'all' | 'live';
  /** Dim every camera outside this area, and mark the area. */
  focus?: AreaKey;
  /** Cameras with an alert that has just arrived: they pulse. */
  fresh?: Set<string>;
  /** Cameras to ring (group dialog). */
  selected?: Set<string>;
  /** A click on a camera. */
  onPick?: (c: Camera) => void;
  /** The pointer is over a camera (or has left it: null). */
  onHover?: (c: Camera | null, at?: { x: number; y: number }) => void;
  /** Where the active camera's dot is inside the map box (follows pan and zoom), or null. */
  onAnchor?: (at: { x: number; y: number } | null) => void;
  /** A click on empty map (not a drag, not a camera). */
  onBlank?: () => void;
  /** A click on an area's label. */
  onArea?: (key: AreaKey) => void;
  callouts?: boolean;
  /** Polygon drawing: clicks add corners. */
  draw?: { points: Pt[]; closed: boolean; onPoint: (p: Pt) => void };
  /** The camera a card is open for. */
  active?: string;
  className?: string;
  /** Hide the count label and zoom buttons' hint text (small maps). */
  compact?: boolean;
}

export function PortMap({ cams, health, filter = 'all', focus, selected, fresh, onPick, onHover, onAnchor, onBlank, onArea, callouts = true, draw, active, className, compact }: PortMapProps) {
  const svg = useRef<SVGSVGElement>(null);
  const [view, setView] = useState({ k: 1, cx: MAP_W / 2, cy: MAP_H / 2 });
  const drag = useRef<{ x: number; y: number; cx: number; cy: number; moved: boolean } | null>(null);

  const dots = useMemo(() => cams.map((c) => ({ c, h: health.get(c.id) ?? ('normal' as Health), at: project(spotOf(c)), area: areaKeyOf(c) })), [cams, health]);
  // Real cameras (running on a video or stream, with detection) are drawn last, so they sit on top of the sample ones.
  const shown = useMemo(() => dots.filter((d) => filter === 'all' || (filter === 'live' ? !!d.c.source : d.h === filter)).sort((a, b) => ORDER.indexOf(a.h) - ORDER.indexOf(b.h) || Number(!!a.c.source) - Number(!!b.c.source)), [dots, filter]);
  const counts = useMemo(() => {
    const n = {} as Record<AreaKey, number>;
    for (const a of AREAS_MAP) n[a.key] = 0;
    for (const c of cams) n[areaKeyOf(c)]++;
    return n;
  }, [cams]);

  // Keep the controls glued to the active dot as the map pans, zooms or resizes.
  const moved = useRef(false);
  useLayoutEffect(() => {
    if (!onAnchor) return;
    const place = () => {
      const d = active ? dots.find((x) => x.c.id === active) : undefined;
      const el = svg.current;
      const m = el?.getScreenCTM();
      const host = el?.parentElement?.getBoundingClientRect();
      if (!d || !el || !m || !host) return onAnchor(null);
      const p = el.createSVGPoint();
      p.x = d.at[0];
      p.y = d.at[1];
      const v = p.matrixTransform(m);
      onAnchor({ x: v.x - host.left, y: v.y - host.top });
    };
    place();
    window.addEventListener('resize', place);
    return () => window.removeEventListener('resize', place);
  }, [view, active, dots, onAnchor]);

  const w = MAP_W / view.k, h = MAP_H / view.k;
  const clamp = (cx: number, cy: number, k: number) => ({ k, cx: Math.min(MAP_W - MAP_W / k / 2, Math.max(MAP_W / k / 2, cx)), cy: Math.min(MAP_H - MAP_H / k / 2, Math.max(MAP_H / k / 2, cy)) });
  const zoom = (f: number) => setView((v) => clamp(v.cx, v.cy, Math.min(6, Math.max(1, v.k * f))));
  const scale = 1 / Math.sqrt(view.k);

  const down = (e: RPointerEvent<SVGSVGElement>) => {
    drag.current = { x: e.clientX, y: e.clientY, cx: view.cx, cy: view.cy, moved: false };
  };
  const move = (e: RPointerEvent<SVGSVGElement>) => {
    const d = drag.current;
    if (!d || !svg.current) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y;
    if (!d.moved && Math.hypot(dx, dy) < 4) return;
    d.moved = true;
    const r = svg.current.getBoundingClientRect();
    setView((v) => clamp(d.cx - (dx / r.width) * w, d.cy - (dy / r.height) * h, v.k));
  };
  const up = (e: RPointerEvent<SVGSVGElement>) => {
    const d = drag.current;
    drag.current = null;
    moved.current = !!d?.moved;
    if (d && !d.moved && onBlank && !(e.target as Element).closest('.pm-dot, .pm-callout')) onBlank();
    if (!d || d.moved || !draw || !svg.current || draw.closed) return;
    const m = svg.current.getScreenCTM();
    if (!m) return;
    const p = svg.current.createSVGPoint();
    p.x = e.clientX;
    p.y = e.clientY;
    const v = p.matrixTransform(m.inverse());
    draw.onPoint(unproject([v.x, v.y]));
  };

  const poly = draw?.points ?? [];
  const focusArea = focus ? AREAS_MAP.find((a) => a.key === focus) : undefined;

  return (
    <div className={`pm${className ? ` ${className}` : ''}${draw && !draw.closed ? ' is-draw' : ''}`}>
      <svg
        ref={svg}
        className="pm__svg"
        viewBox={`${view.cx - w / 2} ${view.cy - h / 2} ${w} ${h}`}
        role="img"
        aria-label="Aerial map of the terminal with a dot for every camera"
        onPointerDown={down}
        onPointerMove={move}
        onPointerUp={up}
        onPointerLeave={() => (drag.current = null)}
      >
        <Scenery />
        {focusArea && <polygon className="pm-focus" points={pointsOf(focusArea.poly)} />}
        <g>
          {shown.map(({ c, h: hh, at, area }) => {
            const dim = focus && area !== focus;
            const on = selected?.has(c.id);
            const r = RADIUS[hh] * scale * (filter !== 'all' && hh !== 'normal' ? 1.15 : 1);
            return (
              <g
                key={c.id}
                className={`pm-dot pm-dot--${hh}${dim ? ' is-dim' : ''}${on ? ' is-on' : ''}${active === c.id ? ' is-active' : ''}${onPick ? ' is-pick' : ''}${c.source ? ' is-live' : ''}`}
                onClick={onPick ? () => { if (moved.current) return (moved.current = false); onPick(c); } : undefined}
                onPointerEnter={
                  onHover
                    ? (e) => {
                        if (drag.current?.moved) return;
                        // Where the dot is inside the map box, so the hover controls can sit right above it.
                        const b = e.currentTarget.getBoundingClientRect();
                        const host = svg.current?.parentElement?.getBoundingClientRect();
                        onHover(c, host ? { x: b.left + b.width / 2 - host.left, y: b.top + b.height / 2 - host.top } : undefined);
                      }
                    : undefined
                }
                onPointerLeave={onHover ? () => onHover(null) : undefined}
              >
                <title>{`${c.id} · ${c.name}`}</title>
                {onPick && <circle className="pm-hit" cx={at[0]} cy={at[1]} r={Math.max(r + 2.5, 5) * 1} />}
                {on && <circle className="pm-ring" cx={at[0]} cy={at[1]} r={r + 3 * scale} />}
                {fresh?.has(c.id) && c.source && <circle className="pm-pulse" cx={at[0]} cy={at[1]} r={r + 2 * scale} />}
                {c.source && <circle className="pm-livering" cx={at[0]} cy={at[1]} r={Math.max(r, 3.2 * scale) + 3 * scale} />}
                <circle className="pm-core" cx={at[0]} cy={at[1]} r={c.source ? Math.max(r, 3.2 * scale) : r} />
                {((hh === 'critical' && c.source) || hh === 'offline') && (
                  <text className="pm-bang" x={at[0]} y={at[1] + 3.2 * scale} textAnchor="middle" fontSize={9 * scale}>
                    !
                  </text>
                )}
              </g>
            );
          })}
        </g>
        {poly.length > 0 && (
          <g className="pm-draw">
            {poly.length > 1 && <polyline className={draw?.closed ? 'pm-shape' : 'pm-trace'} points={pointsOf(draw?.closed ? [...poly, poly[0]] : poly)} />}
            {draw?.closed && <polygon className="pm-shape-fill" points={pointsOf(poly)} />}
            {poly.map((p, i) => {
              const [x, y] = project(p);
              return <circle key={i} className="pm-corner" cx={x} cy={y} r={4.2 * scale} />;
            })}
          </g>
        )}
        {callouts &&
          AREAS_MAP.map((a) => {
            const [x, y] = project(a.label);
            const wd = 132, ht = 34;
            return (
              <g
                key={a.key}
                className={`pm-call${focus === a.key ? ' is-focus' : ''}${onArea ? ' is-link' : ''}`}
                transform={`translate(${x - wd / 2} ${y - ht / 2}) scale(${scale})`}
                style={{ transformOrigin: `${wd / 2}px ${ht / 2}px`, transformBox: 'fill-box' }}
                onClick={onArea ? () => onArea(a.key) : undefined}
                role={onArea ? 'link' : undefined}
              >
                <rect width={wd} height={ht} rx="3" />
                <text className="pm-call__n" x={wd / 2} y="14" textAnchor="middle">
                  {a.name}
                </text>
                <text className="pm-call__c" x={wd / 2} y="27" textAnchor="middle">
                  {counts[a.key]} cameras{onArea ? ' ›' : ''}
                </text>
              </g>
            );
          })}
      </svg>
      {!compact && (
        <div className="pm__count">
          {filter === 'all' ? cams.length : shown.length} camera locations
        </div>
      )}
      <div className="pm__zoom" role="group" aria-label="Map zoom">
        <button type="button" onClick={() => zoom(1.5)} aria-label="Zoom in">
          <Icon name="plus" size={16} />
        </button>
        <button type="button" onClick={() => zoom(1 / 1.5)} aria-label="Zoom out">
          <Icon name="minus" size={16} />
        </button>
        <button type="button" onClick={() => setView({ k: 1, cx: MAP_W / 2, cy: MAP_H / 2 })} aria-label="Reset the map">
          <Icon name="locate" size={16} />
        </button>
      </div>
    </div>
  );
}
