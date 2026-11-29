// 地图编辑器的操作栈(W44 第四期,设计 §6):橡皮擦、画障碍(栅格那一半,存成新的一版),区域名、特殊地面、摆正、底图
// (显示那一半,跟着版本存),禁行区、虚拟墙、限速区等(11-10 搬进编辑器,跟着版本存)。撤销、重做一起管;
// 另存之前估一下擦了多少、画了多少。不碰 DOM,好测。
import type { NavZone, Pt } from "./mapview";

export type GridOp = { op: "erase" | "obstacle"; shape: "stroke" | "line" | "rect"; points: Pt[]; width_m: number };
export type TerrainKind = "stairs" | "step" | "slope" | "grass" | "gravel";
export interface Terrain { id: string; kind: TerrainKind; polygon: Pt[]; slow_mps: number | null }
export interface Basemap { file: string; x: number; y: number; scale: number; rotate_deg: number; opacity: number }
export interface Display { rotate_deg: number | null; basemap: Basemap | null; regions: { name: string; polygon: Pt[] }[]; terrain: Terrain[] }
/** 禁行区等(布置那一套的格式;新画的临时区带 ``for_s``)。 */
export type ZoneDraft = NavZone & { for_s?: number };
export interface EditState { ops: GridOp[]; display: Display; zones: ZoneDraft[] }

/** 楼梯、台阶、斜坡默认放慢 0.3 m/s,草地、碎石路默认不放慢(设计 §11 第 16 条)。 */
export const SLOW_DEFAULT: Record<TerrainKind, number | null> = { stairs: 0.3, step: 0.3, slope: 0.3, grass: null, gravel: null };

export interface History { past: EditState[]; now: EditState; future: EditState[] }

export function start(display: Display, zones: ZoneDraft[] = []): History {
  return { past: [], now: { ops: [], display, zones }, future: [] };
}

export function apply(h: History, f: (s: EditState) => EditState): History {
  return { past: [...h.past, h.now].slice(-200), now: f(h.now), future: [] };
}

export function undo(h: History): History {
  if (!h.past.length) return h;
  return { past: h.past.slice(0, -1), now: h.past[h.past.length - 1], future: [h.now, ...h.future] };
}

export function redo(h: History): History {
  if (!h.future.length) return h;
  return { past: [...h.past, h.now], now: h.future[0], future: h.future.slice(1) };
}

/** 画笔终点离起点不超过这么远(米;跟 3 倍粗细取大的)就算圈(W61;站点 map_edit.CLOSE_M 同一个数)。 */
export const CLOSE_M = 0.5;

/** 画笔首尾接上了(至少 3 个点,终点回到起点附近):圈里面整块一起擦 / 一起画(W61,用户 2026-11-01)。 */
export function closedLoop(o: GridOp): boolean {
  if (o.shape !== "stroke" || o.points.length < 3) return false;
  const [ax, ay] = o.points[0];
  const [bx, by] = o.points[o.points.length - 1];
  return Math.hypot(bx - ax, by - ay) <= Math.max(CLOSE_M, 3 * o.width_m);
}

/** 一个操作大概盖了多少平方米(给人确认用,不是精确值;站点回的才准)。 */
export function areaOf(o: GridOp): number {
  if (closedLoop(o)) {
    let a = 0;
    const p = o.points;
    for (let i = 0; i < p.length; i++) {
      const [x1, y1] = p[i];
      const [x2, y2] = p[(i + 1) % p.length];
      a += x1 * y2 - x2 * y1;
    }
    return Math.abs(a) / 2;
  }
  if (o.shape === "rect") {
    const [[x0, y0], [x1, y1]] = o.points;
    return Math.abs(x1 - x0) * Math.abs(y1 - y0);
  }
  let len = 0;
  for (let i = 1; i < o.points.length; i++) len += Math.hypot(o.points[i][0] - o.points[i - 1][0], o.points[i][1] - o.points[i - 1][1]);
  return len * o.width_m + Math.PI * (o.width_m / 2) ** 2;
}

export function summary(s: EditState): { erased: number; obstacle: number } {
  const sum = (k: GridOp["op"]) => Math.round(s.ops.filter((o) => o.op === k).reduce((a, o) => a + areaOf(o), 0) * 10) / 10;
  return { erased: sum("erase"), obstacle: sum("obstacle") };
}

/** 新的特殊地面:id 不重,按种类给默认的放慢。 */
export function newTerrain(have: Terrain[], kind: TerrainKind, polygon: Pt[]): Terrain {
  let n = have.length + 1;
  while (have.some((t) => t.id === `t${n}`)) n++;
  return { id: `t${n}`, kind, polygon, slow_mps: SLOW_DEFAULT[kind] };
}

/** 网页易用性 P2-19:画面转了 ``deg`` 度(摆正)时,两个对角点在**屏幕上**围出的方框,换回地图坐标
 *  (首尾相接 5 个点)。画布把图转 +deg(像素坐标 y 朝下);地图坐标 y 朝上,所以屏幕方向 = 地图转 −deg。 */
export function screenRect(a: Pt, b: Pt, deg: number): Pt[] {
  const r = (deg * Math.PI) / 180;
  const c = Math.cos(r), s = Math.sin(r);
  const to = ([x, y]: Pt): Pt => [c * x + s * y, -s * x + c * y];
  const from = ([x, y]: Pt): Pt => [c * x - s * y, s * x + c * y];
  const qa = to(a), qb = to(b);
  const round = (v: number) => Math.round(v * 1000) / 1000;
  const pts = [qa, [qb[0], qa[1]] as Pt, qb, [qa[0], qb[1]] as Pt].map((q) => from(q).map(round) as Pt);
  return [...pts, pts[0]];
}

// ------------------------------------------------------------ 1.1-11 拖顶点

/** 能拖的形状在编辑状态里的位置:禁行区等(``zones``,虚拟墙是 ``wall``)、区域名(``regions``)、特殊地面(``terrain``)。 */
export type ShapeRef = { kind: "zone" | "region" | "terrain"; index: number };

/** 吸附半径(米):靠近别的形状的顶点这么近就吸过去,两块接缝不留缝(设计 §3)。 */
export const SNAP_M = 0.2;
/** 多边形最小面积(平方米,设计 §4)。 */
export const MIN_AREA_M2 = 0.05;

/** 这个形状的点(多边形的顶点;虚拟墙是那条线的点)。没有是 ``null``。 */
export function shapePoints(s: EditState, r: ShapeRef): Pt[] | null {
  if (r.kind === "zone") {
    const z = s.zones[r.index];
    if (!z) return null;
    return Array.isArray(z.wall) ? z.wall : z.polygon;
  }
  if (r.kind === "region") return s.display.regions[r.index]?.polygon ?? null;
  return s.display.terrain[r.index]?.polygon ?? null;
}

/** 是线(虚拟墙,最少 2 个点)还是多边形(最少 3 个)。 */
export function isLine(s: EditState, r: ShapeRef): boolean {
  return r.kind === "zone" && Array.isArray(s.zones[r.index]?.wall);
}

export function minPoints(s: EditState, r: ShapeRef): number {
  return isLine(s, r) ? 2 : 3;
}

/** 换掉这个形状的点(其余不动)。 */
export function withPoints(s: EditState, r: ShapeRef, pts: Pt[]): EditState {
  if (r.kind === "zone") {
    return { ...s, zones: s.zones.map((z, i) => i !== r.index ? z
      : Array.isArray(z.wall) ? { ...z, wall: pts } : { ...z, polygon: pts }) };
  }
  if (r.kind === "region") {
    return { ...s, display: { ...s.display, regions: s.display.regions.map((g, i) => i === r.index ? { ...g, polygon: pts } : g) } };
  }
  return { ...s, display: { ...s.display, terrain: s.display.terrain.map((t, i) => i === r.index ? { ...t, polygon: pts } : t) } };
}

/** 存的多边形有时首尾重复一个点(画框的 5 个点):拖之前去掉,存的时候不补(站点两种都认)。 */
export function openRing(pts: Pt[]): Pt[] {
  if (pts.length > 3 && pts[0][0] === pts[pts.length - 1][0] && pts[0][1] === pts[pts.length - 1][1]) return pts.slice(0, -1);
  return pts;
}

export function movePoint(pts: Pt[], i: number, to: Pt): Pt[] {
  return pts.map((p, k) => (k === i ? to : p));
}

/** 在第 ``i`` 条边(点 i 到 i+1;多边形最后一条边回到 0)的中间加一个点,放在 ``at``。 */
export function insertPoint(pts: Pt[], i: number, at: Pt): Pt[] {
  return [...pts.slice(0, i + 1), at, ...pts.slice(i + 1)];
}

/** 删掉第 ``i`` 个点;删了就不够数 → ``null``(调用方提示「最少 N 个点」)。 */
export function removePoint(pts: Pt[], i: number, min: number): Pt[] | null {
  if (pts.length - 1 < min) return null;
  return pts.filter((_, k) => k !== i);
}

export function translate(pts: Pt[], dx: number, dy: number): Pt[] {
  return pts.map(([x, y]) => [x + dx, y + dy] as Pt);
}

/** 每条边的中点(多边形含最后一条回到起点的边)。 */
export function midpoints(pts: Pt[], closed: boolean): Pt[] {
  const n = closed ? pts.length : pts.length - 1;
  const out: Pt[] = [];
  for (let i = 0; i < n; i++) {
    const a = pts[i], b = pts[(i + 1) % pts.length];
    out.push([(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]);
  }
  return out;
}

export function polyArea(pts: Pt[]): number {
  let a = 0;
  for (let i = 0; i < pts.length; i++) {
    const [x1, y1] = pts[i];
    const [x2, y2] = pts[(i + 1) % pts.length];
    a += x1 * y2 - x2 * y1;
  }
  return Math.abs(a) / 2;
}

function cross(o: Pt, a: Pt, b: Pt): number {
  return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
}

function segsCross(a: Pt, b: Pt, c: Pt, d: Pt): boolean {
  const d1 = cross(c, d, a), d2 = cross(c, d, b), d3 = cross(a, b, c), d4 = cross(a, b, d);
  return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
}

/** 边自己交叉(不相邻的两条边真的穿过去;共点、贴着不算)。 */
export function selfIntersects(pts: Pt[], closed: boolean): boolean {
  const n = pts.length;
  const edges = closed ? n : n - 1;
  for (let i = 0; i < edges; i++) {
    for (let j = i + 1; j < edges; j++) {
      if (j === i + 1 || (closed && i === 0 && j === n - 1)) continue;
      if (segsCross(pts[i], pts[(i + 1) % n], pts[j], pts[(j + 1) % n])) return true;
    }
  }
  return false;
}

/** 松手时检查(设计 §4);合格是 ``null``,不然是原因的键(界面按语言写)。 */
export function checkShape(pts: Pt[], line: boolean, bounds: { x0: number; y0: number; x1: number; y1: number }): "crossed" | "tiny" | "outside" | null {
  if (pts.some(([x, y]) => x < bounds.x0 || x > bounds.x1 || y < bounds.y0 || y > bounds.y1)) return "outside";
  if (selfIntersects(pts, !line)) return "crossed";
  if (!line && polyArea(pts) < MIN_AREA_M2) return "tiny";
  return null;
}

/** 吸附:``p`` 离 ``others`` 里最近的那个点不到 ``SNAP_M`` 就吸过去。 */
export function snap(p: Pt, others: Pt[]): Pt {
  let best: Pt | null = null, bd = SNAP_M;
  for (const q of others) {
    const d = Math.hypot(q[0] - p[0], q[1] - p[1]);
    if (d <= bd) { bd = d; best = q; }
  }
  return best ? [best[0], best[1]] : p;
}

/** 别的形状的所有顶点(吸附用;不含正在拖的那一块)。 */
export function otherVertices(s: EditState, r: ShapeRef): Pt[] {
  const out: Pt[] = [];
  s.zones.forEach((z, i) => { if (!(r.kind === "zone" && r.index === i)) out.push(...(Array.isArray(z.wall) ? z.wall : z.polygon ?? [])); });
  s.display.regions.forEach((g, i) => { if (!(r.kind === "region" && r.index === i)) out.push(...g.polygon); });
  s.display.terrain.forEach((t, i) => { if (!(r.kind === "terrain" && r.index === i)) out.push(...t.polygon); });
  return out;
}
