// 地图编辑器第一版(W44 第四期,设计 §6;「高级 → 地图」每一版的「编辑…」打开)。
// - 橡皮擦、画障碍:画笔(点几下连成一笔)/ 直线 / 方框,粗细 0.1–1 m;改的是机器人「哪里能走」的平面图,另存成新的一版。
// - 区域命名、特殊地面(楼梯、台阶、斜坡默认放慢,草地、碎石路只标出来)、摆正(只转显示)、底图(只是显示):跟着版本存。
// - 禁行区、虚拟墙、限速区、不可通行、人员忽略区(11-10 从「布置 → 禁行区」搬进来,用户:「所有动作都要在编辑器中
//   完成」):画、点选、改名、删,跟着版本存;确认此版本、带过来的建议也在这里。
// - 撤销、重做一起管;「保存」一次存全部:先擦(另存新版本,没发布过的编辑草稿站点直接替换,不越存越多),再存禁行区、显示。
// 清噪点在「地图」页每一版的「清噪点…」里(那一页外审过,自己另存一版)。
import { mapName } from "./data";
import { useUnsaved } from "./unsaved";
import type { FunctionComponent } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { api, apiUpload, ApiError, enc } from "./api";
import { ConfirmPassword } from "./confirmpw";
import { t, type Key } from "./i18n";
import { type Draw, NogoForm, nogoLine, NogoStatus, newZone, RenameNogo, zoneLegend, zoneName, zoneShape } from "./layoutnogo";

/** UIUX-E021:名字已经说了种类(「禁行区 2」)就不再在后面重复「禁行区」,只留硬 / 临时这些。 */
export function zoneSub(name: string, line: string): string {
  const [kind, ...rest] = line.split(" · ");
  return name.startsWith(kind) ? rest.join(" · ") : line;
}
import { closesLoop, type NavZones, polyPx, toMap, type OwnLayer } from "./layoutpage";
import { MapCanvas } from "./mapcanvas";
import { DiffDialog } from "./mapmgmt";
import { apply, checkShape, closedLoop, type Display, type GridOp, type History, insertPoint, isLine, midpoints, minPoints, movePoint, newTerrain, openRing,
  otherVertices, redo, removePoint, screenRect, type ShapeRef, shapePoints, snap, start, summary, type TerrainKind, translate, undo, withPoints,
  type ZoneDraft } from "./mapeditops";
import { clientToMap } from "./routes";
import { clickGuard, startDrag, swallowClick } from "./dragpt";
import { pointInPolygon, type PreviewMeta, type Pt, toPx } from "./mapview";
import { siteKnown } from "./sitetext";

type Say = (s: string) => void;
type ZoneTool = "nogo" | "wall" | "slow" | "nzErase" | "ignore";
type Tool = "erase" | "obstacle" | "noise" | ZoneTool | "region" | "terrain" | "rotate" | "basemap";
/** 清噪点(用户 11-15:做成编辑器里的一个工具,不另开窗)—— 站点找出来的小黑点候选。 */
interface Speck { id: number; x: number; y: number; px: number }
interface NoiseList { digest: string; res: number; max_m2: number; ring_m: number; specks: Speck[] }
type Shape = GridOp["shape"];
const TERRAIN: TerrainKind[] = ["stairs", "step", "slope", "grass", "gravel"];
const TOOL_KEY: Record<Tool, Key> = {
  erase: "meErase", obstacle: "meObstacle", noise: "meNoise", nogo: "drawNoGo", wall: "drawVWall", slow: "drawSlow", nzErase: "drawErase", ignore: "drawIgnore",
  region: "meRegion", terrain: "meTerrain", rotate: "meRotate", basemap: "meBasemap",
};
const GROUPS: [Key, Tool[]][] = [
  ["meGroupMap", ["erase", "obstacle", "noise"]], ["meGroupMove", ["nogo", "wall", "slow", "nzErase"]], ["meGroupPeople", ["ignore"]],
  ["meGroupShow", ["region", "terrain", "rotate", "basemap"]],
];
const ZONE_DRAW: Record<ZoneTool, Draw> = { nogo: "nogo", wall: "wall", slow: "slow", nzErase: "erase", ignore: "ignore" };
const isZone = (k: Tool | null): k is ZoneTool => !!k && k in ZONE_DRAW;
/** 禁行区那一份改了几处(按 id 比:新加、删掉、改了的各算一处)。 */
function zoneChanges(a: ZoneDraft[], b: ZoneDraft[]): number {
  const m = new Map(a.map((z) => [z.id, JSON.stringify(z)]));
  let n = 0;
  for (const z of b) { const o = m.get(z.id); if (o !== JSON.stringify(z)) n++; m.delete(z.id); }
  return n + m.size;
}
const EMPTY: Display = { rotate_deg: null, basemap: null, regions: [], terrain: [] };

/** 地址里带 ``tool=nogo``(布置 → 禁行区「在地图编辑器里画」跳来的):打开就选好禁行区。 */
function startTool(): Tool | null {
  if (typeof location === "undefined") return null;
  return new URLSearchParams(location.hash.split("?")[1] ?? "").get("tool") === "nogo" ? "nogo" : null;
}

export function editTarget(hash: string): { map_id: string; version: string; from?: string } | null {
  const q = new URLSearchParams(hash.split("?")[1] ?? "");
  const m = q.get("map");
  const v = q.get("version");
  const from = q.get("from");
  return m && v ? { map_id: m, version: v, ...(from ? { from } : {}) } : null;
}

/** 1.1-11:松手检查不合格的原因 → 界面上的话。 */
const WHY_KEY = { crossed: "meVtxCrossed", tiny: "meVtxTiny", outside: "meVtxOutside" } as const;

/** 1.1-11:地图的范围(米;拖到外面不行)。 */
function bounds(m: PreviewMeta): { x0: number; y0: number; x1: number; y1: number } {
  return { x0: m.left_x, x1: m.left_x + m.width * m.m_per_px, y1: m.top_y, y0: m.top_y - m.height * m.m_per_px };
}

/** 点离折线不到 ``d`` 米。 */
function nearLine([x, y]: Pt, pts: Pt[], d: number): boolean {
  for (let i = 1; i < pts.length; i++) {
    const [ax, ay] = pts[i - 1], [bx, by] = pts[i];
    const dx = bx - ax, dy = by - ay, L = dx * dx + dy * dy;
    const u = L ? Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / L)) : 0;
    if (Math.hypot(ax + u * dx - x, ay + u * dy - y) <= d) return true;
  }
  return false;
}

function errText(e: unknown): string {
  return t("failed", { why: e instanceof ApiError ? e.message : String(e) });
}

type Target = { map_id: string; version: string; from?: string };

/** 外审 R5:编辑器跟「哪张图哪一版」绑死 —— 换了就按 key 整个重建(草稿、选的点、确认框、文件全清掉),
 *  旧的回包、旧的另存回来不碰新的那个。 */
/** 第 10 轮 W10-06:笔刷圆在屏幕上至少这么大(半径,像素)。 */
const BRUSH_MIN_PX = 5;

export function MapEditPage({ say, target, Canvas }: { say: Say; target: Target | null; Canvas?: FunctionComponent<OwnLayer> }) {
  if (!target) return <p class="empty">{t("meNoTarget")}</p>;
  return <Editor key={`${target.map_id}\u0000${target.version}`} say={say} target={target} Canvas={Canvas} />;
}

function Editor({ say, target, Canvas }: { say: Say; target: Target; Canvas?: FunctionComponent<OwnLayer> }) {
  const base = `/api/maps/${enc(target.map_id)}/${enc(target.version)}`;
  const adm = `/api/admin/maps/${enc(target.map_id)}/${enc(target.version)}`;
  const alive = useRef(true);
  const [loadErr, setLoadErr] = useState(false);
  const [meta, setMeta] = useState<PreviewMeta | null>(null);
  const [digest, setDigest] = useState("");
  const [hist, setHist] = useState<History | null>(null);
  // P1-53:一打开不默认选橡皮擦(点图就擦掉了);先选工具
  const [tool, setTool] = useState<Tool | null>(startTool);
  const [nav, setNav] = useState<NavZones | null>(null);
  const [loadedZones, setLoadedZones] = useState<ZoneDraft[]>([]);
  const [form, setForm] = useState(false);
  const [sel, setSel] = useState<string | null>(null);
  // 1.1-11 拖顶点:选中的那一块(禁行区等、虚拟墙、区域名、特殊地面)、正在拖的那一份点(松手才进历史)
  const [vsel, setVsel] = useState<ShapeRef | null>(null);
  const [drag, setDrag] = useState<{ ref: ShapeRef; pts: Pt[] } | null>(null);
  const canvasRoot = useRef<HTMLDivElement | null>(null);
  const guard = useRef(clickGuard());
  const [renaming, setRenaming] = useState(false);
  const [result, setResult] = useState(false);
  // 易用性第 6 轮 W6-11:默认方框(画笔点几下没反应,要找「完成绘制」)
  const [shape, setShape] = useState<Shape>("rect");
  const [width, setWidth] = useState(0.3);
  const [pts, setPts] = useState<Pt[]>([]);
  // 第 2 轮 P1-53:方框按住拖着画(拖的时候先画个虚框,松手才算)
  const [rect, setRect] = useState<[Pt, Pt] | null>(null);
  const [kind, setKind] = useState<TerrainKind>("stairs");
  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  // 11-10:这一版是不是草稿(草稿:预览、再改、发布到站点;正式版本:保存就另存成草稿)
  const [drafted, setDrafted] = useState<{ draft: boolean; from: string | null; zones_removed: string[] } | null>(null);
  const [preview, setPreview] = useState(false);
  const [releasing, setReleasing] = useState(false);
  const [diffing, setDiffing] = useState(false);
  const [stale, setStale] = useState(false);
  const [busy, setBusy] = useState(false);
  const [bmSize, setBmSize] = useState<[number, number] | null>(null);

  useEffect(() => {
    // 三样(预览、栅格摘要、显示设置)都读到了才算就绪;哪样读不出来都不能存(显示设置读不出来不当成空的:
    // 存了会把区域名、特殊地面全抹掉)
    const ok = <T,>(f: (v: T) => void) => (v: T) => { if (alive.current) f(v); };
    const bad = () => { if (alive.current) setLoadErr(true); };
    api<PreviewMeta>("GET", `${base}/preview`).then(ok(setMeta)).catch(bad);
    api<{ digest: string }>("GET", `${adm}/noise`).then(ok((d) => setDigest(d.digest || ""))).catch(bad);
    // 显示设置、禁行区都读到了才有历史(哪样读不出来都不能存:存了会把那一样抹掉)
    Promise.all([api<Display>("GET", `${adm}/display`), api<NavZones>("GET", `${base}/zones`),
      api<{ draft?: boolean; from?: string | null; zones_removed?: string[] }>("GET", `${adm}/draft`)])
      .then(ok(([d, n, dr]: [Display, NavZones, { draft?: boolean; from?: string | null; zones_removed?: string[] }]) => {
        setNav(n); setLoadedZones(n.zones ?? []); setHist(start({ ...EMPTY, ...d }, n.zones ?? []));
        setDrafted({ draft: !!dr?.draft, from: dr?.from ?? null, zones_removed: dr?.zones_removed ?? [] });
      }))
      .catch(bad);
    return () => { alive.current = false; };
  }, []);
  const reloadNav = async () => {
    const n = await api<NavZones>("GET", `${base}/zones`);
    if (!alive.current) return;
    setNav(n);
    setLoadedZones(n.zones ?? []);
    setHist((h) => start(h?.now.display ?? EMPTY, n.zones ?? []));
  };

  const bmFile = hist?.now.display.basemap?.file;
  useEffect(() => {
    if (!bmFile || typeof Image === "undefined") return;
    const img = new Image();
    img.onload = () => setBmSize([img.naturalWidth, img.naturalHeight]);
    img.src = `${adm}/basemap?f=${enc(bmFile)}`;
  }, [bmFile, adm]);

  const ready = !!meta && !!digest && !!hist && !!nav && !!drafted && !loadErr;
  const isDraft = !!drafted?.draft;
  const origin = drafted?.from ?? target.from ?? target.version;
  const now = hist?.now;
  const dirty = !!hist && hist.past.length > 0;
  // 清噪点工具:选上就去站点要候选;圈点一下 = 留着;「清掉」= 站点另存新草稿,编辑器跳过去
  const [noise, setNoise] = useState<NoiseList | null>(null);
  const [noiseSkip, setNoiseSkip] = useState<Set<number>>(new Set());
  const [noiseErr, setNoiseErr] = useState("");
  const [noiseBusy, setNoiseBusy] = useState(false);
  // 外审 2 #4:预览元数据和底图都到了才许清(看不到图就挑不了「细杆子留着」);测试替身画布没有底图,按有元数据算
  const [rasterOk, setRasterOk] = useState(false);
  const canSee = ready && (Canvas ? true : rasterOk);
  useEffect(() => {
    if (tool !== "noise") return;
    let live = true;
    setNoise(null); setNoiseErr(""); setNoiseSkip(new Set());
    api<NoiseList>("GET", `${adm}/noise`).then((d) => live && setNoise(d)).catch((e) => live && setNoiseErr(errText(e)));
    return () => { live = false; };
  }, [tool, adm]);
  const noiseLeft = noise ? noise.specks.filter((x) => !noiseSkip.has(x.id)).length : 0;
  const toggleSpeck = (id: number) => setNoiseSkip((cur) => { const n = new Set(cur); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  async function denoise() {
    if (!noise || !canSee) return;
    setNoiseBusy(true);
    try {
      const r = await api<{ version: string; cleaned: number }>("POST", `${adm}/denoise`, { digest: noise.digest, skip: [...noiseSkip] });
      say(t("meNoiseDone", { n: r.cleaned, v: r.version }));
      location.hash = `#/admin/mapedit?map=${enc(target.map_id)}&version=${enc(r.version)}&from=${enc(target.version)}&tool=noise`;
    } catch (e) {
      setNoiseErr(errText(e));
    } finally {
      setNoiseBusy(false);
    }
  }
  useUnsaved("mapedit", dirty);
  const sum = now ? summary(now) : { erased: 0, obstacle: 0 };
  const change = (f: Parameters<typeof apply>[1]) => setHist((h) => (h ? apply(h, f) : h));
  const grid = tool === "erase" || tool === "obstacle";
  const need = grid ? (shape === "stroke" ? 1 : 2) : tool === "wall" ? 2 : isZone(tool) || tool === "region" || tool === "terrain" ? 3 : 0;
  // 1.1-11:拖着的时候按拖着的那一份画(松手才进历史)
  const shown = now && drag ? withPoints(now, drag.ref, drag.pts) : now;
  const zonesNow = now?.zones ?? [];
  const zonesShown = shown?.zones ?? [];
  const zoneDiff = zoneChanges(loadedZones, zonesNow);
  const first = hist ? (hist.past[0] ?? hist.now) : null;
  const displayDirty = !!first && JSON.stringify(now?.display) !== JSON.stringify(first.display);

  function finish(points = pts) {
    if (isZone(tool)) { setForm(true); return; }               // 名字、硬不硬、临时不临时在表单里填
    if (grid) {
      // P2-19:摆正转了角度时,方框按屏幕上看到的方向画(原来按地图坐标轴,屏幕上是斜的);
      // 交给站点的是首尾相接的一笔,站点把圈里整块擦 / 加(W61)
      const rot = now?.display.rotate_deg ?? meta?.rotation_deg ?? 0;
      const tilted = shape === "rect" && points.length === 2 && Math.abs(rot % 90) > 0.5;
      const op: GridOp = tilted
        ? { op: tool as GridOp["op"], shape: "stroke", points: screenRect(points[0], points[1], rot), width_m: 0.1 }
        : { op: tool as GridOp["op"], shape, points, width_m: width };
      change((s) => ({ ...s, ops: [...s.ops, op] }));
    } else if (tool === "region" && name.trim()) {
      const n = name.trim();
      change((s) => ({ ...s, display: { ...s.display, regions: [...s.display.regions.filter((r) => r.name !== n), { name: n, polygon: points }] } }));
      setName("");
    } else if (tool === "terrain") {
      change((s) => ({ ...s, display: { ...s.display, terrain: [...s.display.terrain, newTerrain(s.display.terrain, kind, points)] } }));
    }
    setPts([]);
  }

  function pick(px: number, py: number) {
    if (!meta) return;
    if (!need) {                                                // 没选画的工具:点图上的区域选中它
      const at = toMap(meta, px, py);
      const ref = hitShape(at);
      setVsel(ref);
      setSel(ref?.kind === "zone" ? zonesNow[ref.index].id : null);
      return;
    }
    if (isZone(tool) && tool !== "wall" && closesLoop(meta, pts, px, py)) { setForm(true); return; }
    const p = toMap(meta, px, py);
    const next = [...pts, p];
    if (grid && shape !== "stroke" && next.length === 2) finish(next);
    else setPts(next);
  }

  /** 1.1-11:点到的是哪一块(禁行区等 → 虚拟墙 → 特殊地面 → 区域名;虚拟墙按离线 0.5 m 以内算)。 */
  function hitShape(at: Pt): ShapeRef | null {
    if (!now) return null;
    const zi = now.zones.findIndex((z) => !z.wall && z.polygon.length >= 3 && pointInPolygon(at, z.polygon));
    if (zi >= 0) return { kind: "zone", index: zi };
    const wi = now.zones.findIndex((z) => Array.isArray(z.wall) && nearLine(at, z.wall, 0.5));
    if (wi >= 0) return { kind: "zone", index: wi };
    const ti = now.display.terrain.findIndex((tr) => tr.polygon.length >= 3 && pointInPolygon(at, tr.polygon));
    if (ti >= 0) return { kind: "terrain", index: ti };
    const ri = now.display.regions.findIndex((g) => g.polygon.length >= 3 && pointInPolygon(at, g.polygon));
    return ri >= 0 ? { kind: "region", index: ri } : null;
  }

  /** 1.1-11:按住一个顶点 / 边中点开始拖。``mid``:拖的是第 i 条边的中点(在那里加一个点)。
   *  Shift:整块平移;Alt:不吸附。松手检查,不合格弹回去、说原因;合格算一步(能撤销)。 */
  function grab(ref: ShapeRef, i: number, mid: boolean) {
    return (e: PointerEvent) => {
      if (!now || !meta) return;
      const base = openRing(shapePoints(now, ref) ?? []);
      const line = isLine(now, ref);
      const start0 = mid ? midpoints(base, !line)[i] : base[i];
      const pts0 = mid ? insertPoint(base, i, start0) : base;
      const at = mid ? i + 1 : i;
      const whole = e.shiftKey && !mid;
      const noSnap = e.altKey;
      const others = otherVertices(now, ref);
      let cur = pts0;
      startDrag(e, guard.current, (cx, cy) => {
        const m = clientToMap(canvasRoot.current, meta, cx, cy);
        if (!m) return;
        cur = whole ? translate(pts0, m[0] - start0[0], m[1] - start0[1])
          : movePoint(pts0, at, noSnap ? m : snap(m, others));
        setDrag({ ref, pts: cur });
      }, (moved) => {
        setDrag(null);
        if (!moved) return;
        const why = checkShape(cur, line, bounds(meta));
        if (why) { say(t(WHY_KEY[why])); return; }
        change((st) => withPoints(st, ref, cur));
      });
    };
  }

  /** 1.1-11:双击(手机上长按)顶点删掉它;不够数说「最少 N 个点」。 */
  function dropPoint(ref: ShapeRef, i: number) {
    if (!now || !meta) return;
    const base = openRing(shapePoints(now, ref) ?? []);
    const min = minPoints(now, ref);
    const next = removePoint(base, i, min);
    if (!next) { say(t("meVtxMin", { n: min })); return; }
    const why = checkShape(next, isLine(now, ref), bounds(meta));
    if (why) { say(t(WHY_KEY[why])); return; }
    change((st) => withPoints(st, ref, next));
  }

  async function save() {
    if (!hist || !ready) return;
    setBusy(true);
    try {
      let version = target.version;
      let from = origin;
      let got: { erased_m2?: number; obstacle_m2?: number; replaced?: string } = {};
      // 11-10:保存都是草稿 —— 正式版本先另存成草稿(只改禁行区、显示也一样,ops 空);草稿有擦改才换新的
      if (!isDraft || hist.now.ops.length) {
        const r = await api<{ version: string; from?: string; erased_m2?: number; obstacle_m2?: number; replaced?: string }>("POST", `${adm}/edit`, { digest, ops: hist.now.ops });
        version = r.version;
        from = r.from ?? target.version;
        got = r;
      }
      const vb = `/api/admin/maps/${enc(target.map_id)}/${enc(version)}`;
      if (zoneChanges(loadedZones, hist.now.zones) > 0) {
        // 另存出来的新版本上已经抄好了原来那一份:按它现在的修订号整份换成编辑器里的
        const zb = `/api/maps/${enc(target.map_id)}/${enc(version)}/zones`;
        const rev = version === target.version && nav ? nav.revision : (await api<NavZones>("GET", zb)).revision;
        await api("POST", zb, { zones: hist.now.zones, base_revision: rev });
      }
      let display = hist.now.display;
      if (display.basemap && file && version !== target.version) {
        // 底图文件跟着版本放:另存成新版本时再传一次
        const up = await apiUpload<{ file: string }>(`${vb}/basemap`, file, { "Content-Type": file.type || "image/png" });
        display = { ...display, basemap: { ...display.basemap, file: up.file } };
      }
      // 等回包的时候换了图:人确认过的这一次照样存完(显示设置跟着它的新版本),只是不跳、不碰新的那个
      await api("POST", `${vb}/display`, display);
      // 第 2 轮 P1-55:报站点实际改了的面积(原来就是空地的不算),跟版本备注一致
      say(version === target.version ? t("meDraftSaved", { v: version })
        : got.replaced ? t("meReplaced", { v: version, old: got.replaced })
        : got.erased_m2 ? t("meDraftNewArea", { v: version, from: from ?? target.version, e: got.erased_m2, o: got.obstacle_m2 ?? 0 })
        : t("meDraftNew", { v: version, from: from ?? target.version }));
      // 存好了就不算没存(P0-12 的离开提醒不该再问);另存出新版本就跳过去(P1-55)
      if (alive.current) setHist(start(display, hist.now.zones));
      if (alive.current && version === target.version) await reloadNav().catch(() => {});
      if (alive.current && version !== target.version) location.hash = `#/admin/mapedit?map=${enc(target.map_id)}&version=${enc(version)}&from=${enc(from ?? target.version)}`;
    } catch (e) {
      if (!alive.current) return;
      if (e instanceof ApiError && e.status === 409) setStale(true);
      else say(errText(e));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  async function release(pw: string) {
    const r = await api<{ version: string }>("POST", `${adm}/release`, { confirm_password: pw });
    if (!alive.current) return;
    setReleasing(false);
    say(t("meReleased", { v: r.version ?? target.version }));
    location.hash = "#/admin/maps";
  }

  async function upload(f: File) {
    try {
      const d = await apiUpload<{ file: string }>(`${adm}/basemap`, f, { "Content-Type": f.type || "image/png" });
      if (!alive.current) return;
      setFile(f);
      change((s) => ({ ...s, display: { ...s.display, basemap: { file: d.file, x: meta?.left_x ?? 0, y: meta?.top_y ?? 0, scale: meta?.m_per_px ?? 0.05, rotate_deg: 0, opacity: 0.5 } } }));
    } catch (e) {
      say(errText(e));
    }
  }

  // 第 3 轮 maps N2 / P1-53:原来每次渲染都新造一个 Map 组件 → 地图整个重挂,拖框拖到一半就丢了
  // (只剩一个 5×6 的虚线框)。现在直接渲染 MapCanvas
  const Map = (o: OwnLayer) => (Canvas ? <Canvas {...o} /> : meta ? (
    <MapCanvas meta={{ ...meta, zones: [], rotation_deg: now?.display.rotate_deg ?? meta.rotation_deg }} raster={`${base}/preview.png`} label={t("meTitle")}
      drawing={o.drawing} onPick={o.onPick} onDragRect={o.onDragRect} world={o.world} marks={o.marks} areas={o.areas} legend={o.legend}
      onRaster={setRasterOk} />
  ) : null);
  const strokeW = (w: number) => (meta ? w / meta.m_per_px : 2);
  const bm = now?.display.basemap;

  // P2-19:Ctrl+Z 撤销、Ctrl+Y / Ctrl+Shift+Z 重做(在输入框里打字时不管)
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey)) return;
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      const k = e.key.toLowerCase();
      if (k === "y" || (k === "z" && e.shiftKey)) { e.preventDefault(); setHist((h) => (h && h.future.length ? redo(h) : h)); }
      else if (k === "z") { e.preventDefault(); setHist((h) => (h && h.past.length ? undo(h) : h)); }
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, []);

  return (
    <section class="mapedit" data-ready={ready ? "1" : undefined}>
      <div class="panel-head">
        <h1>{t("meTitle")} · <span>{mapName(target.map_id)}:{target.version}</span></h1>
        <a class="btn push" href="#/admin/maps">{t("meBack")}</a>
        <button type="button" class="btn" disabled={!hist?.past.length} onClick={() => setHist((h) => (h ? undo(h) : h))}>{t("meUndo")}</button>

        <button type="button" class="btn" disabled={!hist?.future.length} onClick={() => setHist((h) => (h ? redo(h) : h))}>{t("meRedo")}</button>
        <button type="button" class="btn primary me-save" disabled={!dirty || busy || !ready || preview} onClick={() => void save()}>{t("meSaveDraft")}</button>
      </div>
      {/* W6-11:页首一行;详细的收在「怎么用」 */}
      <div class="muted small me-explain">{t("meExplainShort")} <details class="me-howto" data-me-howto="1"><summary>{t("meHowTo")}</summary><p>{t("meExplain")}</p></details></div>
      {/* 11-10 用户:保存只是草稿;预览、再改;都确认后发布(二次确认)到站点,之后才下发到机器人 */}
      {drafted && (isDraft
        ? <div class="me-draft row wrap" data-draft="1">
            <span class="small">{t("meDraftBanner", { v: target.version, from: origin })}</span>
            <span class="row wrap push">
              <button type="button" class="btn sm" data-preview="1" disabled={dirty} title={dirty ? t("meSaveFirst") : undefined}
                onClick={() => { setPreview((p) => !p); setTool(null); setPts([]); setSel(null); setVsel(null); }}>{preview ? t("meKeepEditing") : t("mePreview")}</button>
              <button type="button" class="btn sm" data-compare="1" onClick={() => setDiffing(true)}>{t("meCompare", { from: origin })}</button>
              <button type="button" class="btn sm primary" data-release="1" disabled={dirty || busy} title={dirty ? t("meSaveFirst") : undefined}
                onClick={() => setReleasing(true)}>{t("mePublishBtn")}</button>
            </span>
          </div>
        : <p class="muted small" data-published="1">{t("meEditPublished")}</p>)}
      {preview && <p class="me-preview-hint small" data-preview-hint="1">{t("mePreviewHint")}</p>}
      {dirty && (sum.erased > 0 || sum.obstacle > 0 || zoneDiff > 0 || displayDirty) && (
        <p class="warn-text small" data-unsaved="1">{t("meUnsaved", { what: [
          ...(now?.ops.length ? [t("mePartGrid", { e: sum.erased, o: sum.obstacle })] : []),
          ...(zoneDiff ? [t("mePartZones", { n: zoneDiff })] : []),
          ...(displayDirty ? [t("mePartDisplay")] : [])].join(" · ") })}</p>
      )}
      {stale && <div class="ly-conflict" role="alert">{t("meStale")}</div>}
      {loadErr && <div class="ly-conflict me-loaderr" role="alert">{t("meLoadErr")}</div>}
      <div class="ly-tab">
        <div class={result || preview ? "me-canvas result" : "me-canvas"} ref={canvasRoot} onClickCapture={(e) => swallowClick(guard.current, e)}>
          {Map({
            drawing: !preview && need > 0,
            onPick: preview ? undefined : pick,
            legend: zoneLegend(zonesNow),
            marks: (sc) => <>
              {zonesShown.map((z) => zoneName(sc, z))}
              {/* 1.1-11:选中的那一块:顶点(能拖、双击 / 长按删)、边中点(拖了在那里加一个点) */}
              {!preview && tool === null && vsel && shown && (() => {
                const pts = openRing(shapePoints(shown, vsel) ?? []);
                const line = isLine(shown, vsel);
                return <g class="me-vtx" data-vtx-of={`${vsel.kind}:${vsel.index}`}>
                  {midpoints(pts, !line).map(([x, y], i) => { const [sx, sy] = sc.map(x, y);
                    return <circle key={`m${i}`} cx={sx} cy={sy} r={5} class="me-mid" data-mid={i} pointer-events="all" onPointerDown={grab(vsel, i, true)} />; })}
                  {pts.map(([x, y], i) => { const [sx, sy] = sc.map(x, y);
                    return <circle key={`v${i}`} cx={sx} cy={sy} r={7} class="me-handle" data-vtx={i} pointer-events="all" onPointerDown={grab(vsel, i, false)}
                      onDblClick={(e) => { e.stopPropagation(); dropPoint(vsel, i); }}
                      onContextMenu={(e) => { e.preventDefault(); e.stopPropagation(); dropPoint(vsel, i); }} />; })}
                </g>;
              })()}
              {tool === "noise" && noise?.specks.map((x) => {
                const [sx, sy] = sc.map(x.x, x.y);
                const kept = noiseSkip.has(x.id);
                return <circle key={`sp-${x.id}`} data-speck={x.id} data-kept={kept ? "1" : "0"} cx={sx} cy={sy} r={Math.max(8, 0.4 * sc.k / (meta?.m_per_px ?? 0.05))}
                  class={kept ? "me-speck kept" : "me-speck"} pointer-events="all" onClick={(e) => { e.stopPropagation(); toggleSpeck(x.id); }}><title>{`#${x.id} (${x.x}, ${x.y})`}</title></circle>;
              })}
              {(isZone(tool) || tool === "region" || tool === "terrain") && pts.map(([x, y], i) => { const [sx, sy] = sc.map(x, y); return <circle key={i} cx={sx} cy={sy} r={5} class="draft-pt" />; })}
              {/* 第 9 轮 W9-13:橡皮擦 / 画障碍每点一下画一个笔刷大小的圆(第一下就看得到、看得出会擦多宽);
                  颜色跟笔画一样,描一圈对比色。第 10 轮 W10-06:画在屏幕这一层,半径至少 5 像素(默认笔刷缩小看
                  只有 6 像素直径) */}
              {meta && (tool === "erase" || tool === "obstacle") && pts.map((p, i) => {
                const q = toPx(meta, p[0], p[1]);
                const [sx, sy] = sc.px(q.px, q.py);
                return <circle key={`brush-${i}`} cx={sx} cy={sy} r={Math.max(BRUSH_MIN_PX, (strokeW(width) / 2) * sc.k)} class={`me-brush ${tool}`} />;
              })}
            </>,
            onDragRect: grid && shape === "rect" && meta ? (a: Pt, b: Pt, done: boolean) => {
              const A = toMap(meta, a[0], a[1]);
              const B = toMap(meta, b[0], b[1]);
              if (done) { setRect(null); finish([A, B]); } else setRect([A, B]);
            } : undefined,
            areas: shown?.display.regions.map((r) => ({ name: r.name, pts: r.polygon, kind: "region" as const })),
            world: meta && now ? <>
              {bm && bmSize && (() => {
                const x = (bm.x - meta.left_x) / meta.m_per_px;
                const y = (meta.top_y - bm.y) / meta.m_per_px;
                return <image class="me-basemap" href={`${adm}/basemap?f=${enc(bm.file)}`} x={x} y={y} opacity={bm.opacity}
                  width={bmSize[0] * bm.scale / meta.m_per_px} height={bmSize[1] * bm.scale / meta.m_per_px}
                  transform={`rotate(${bm.rotate_deg} ${x} ${y})`} />;
              })()}
              {zonesShown.map((z) => zoneShape(meta, z, z.id === sel))}
              {(nav?.held ?? []).map((z) => <polygon key={`held-${z.id}`} points={polyPx(meta, z.polygon)} class="nogo-area held" />)}
              {(shown ?? now).display.terrain.map((tr) => <polygon key={tr.id} class={`me-terrain ${tr.kind}`} points={polyPx(meta, tr.polygon)}><title>{t(`terr_${tr.kind}` as Key)}</title></polygon>)}
              {now.ops.map((o, i) => o.shape === "rect"
                ? <polygon key={i} class={`me-op ${o.op}`} points={polyPx(meta, [o.points[0], [o.points[1][0], o.points[0][1]], o.points[1], [o.points[0][0], o.points[1][1]]])} />
                : closedLoop(o)
                  ? <polygon key={i} class={`me-op loop ${o.op}`} points={polyPx(meta, o.points)} stroke-width={strokeW(o.width_m)} />
                  : <polyline key={i} class={`me-op ${o.op}`} points={polyPx(meta, o.points.length > 1 ? o.points : [o.points[0], o.points[0]])} stroke-width={strokeW(o.width_m)} />)}
              {pts.length > 0 && <polyline class={tool === "wall" ? "draft-line vwall" : "draft-line"} points={polyPx(meta, pts)} />}
              {/* 第 9 轮 W9-13:橡皮擦 / 画障碍每点一下画一个笔刷大小的圆(第一下就看得到、看得出会擦多宽);
                  颜色跟笔画一样,描一圈对比色,深浅底图上都看得见 */}
              {rect && <polygon class="draft-line" data-drag-rect="1" points={polyPx(meta, [rect[0], [rect[1][0], rect[0][1]], rect[1], [rect[0][0], rect[1][1]]])} />}
            </> : null })}
          {/* 易用性第 6 轮 W6-11:画着的时候「完成绘制 / 撤一点 / 取消」浮在地图上(原来在侧栏最底下,要滚才看得到) */}
          {pts.length > 0 && (
            <div class="me-drawfloat row wrap" data-draw-float="1">
              <span class="small">{t(grid ? "meStrokePts" : "drawHint", { n: pts.length })}</span>
              <button type="button" class="btn sm" onClick={() => setPts(pts.slice(0, -1))}>{t("undoPoint")}</button>
              <button type="button" class="btn sm" onClick={() => setPts([])}>{t("cancel")}</button>
              <button type="button" class="btn sm primary" disabled={pts.length < need || (tool === "region" && !name.trim())} onClick={() => finish()}>{t("lyDrawDone")}</button>
            </div>
          )}
          {/* P1-52:图例;能切到「擦完的样子」(擦的画成空地、加的画成墙) */}
          <div class="me-legend small" data-me-legend="1">
            <span><i class="me-sw erase" aria-hidden="true" />{t("meLegErase")}</span>
            <span><i class="me-sw obstacle" aria-hidden="true" />{t("meLegObstacle")}</span>
            <span><i class="me-sw terrain" aria-hidden="true" />{t("meLegTerrain")}</span>
            <label class="push"><input type="checkbox" name="me-result" checked={result} onChange={(e) => setResult(e.currentTarget.checked)} /> {t("meShowResult")}</label>
          </div>
        </div>
        <div class="ly-side">
          {/* 11-10:禁行区的状态、确认此版本、带过来的建议 —— 跟布置那一页同一个 */}
          {nav && <NogoStatus nav={nav} base={base} mapId={target.map_id} version={target.version} changed={dirty} say={say} reload={reloadNav} draft={isDraft} quiet={!isZone(tool)} />}
          {!preview && <div class="me-tools" role="toolbar" aria-label={t("meTools")}>
            {GROUPS.map(([g, ks]) => (
              <div key={g} class="me-group" data-group={g}>
                <p class="small muted">{t(g)}</p>
                <div class="row wrap">
                  {ks.map((k) => (
                    <button key={k} type="button" aria-pressed={tool === k} data-tool={k} onClick={() => { setTool(k); setPts([]); setSel(null); setVsel(null); }}>{t(TOOL_KEY[k])}</button>
                  ))}
                </div>
              </div>
            ))}
          </div>}
          {grid && (
            <>
              <div class="seg" role="group" aria-label={t("meShape")}>
                {(["stroke", "line", "rect"] as Shape[]).map((s) => (
                  <button key={s} type="button" aria-pressed={shape === s} onClick={() => { setShape(s); setPts([]); }}>{t(s === "stroke" ? "meStroke" : s === "line" ? "meLine" : "meRect")}</button>
                ))}
              </div>
              {shape !== "rect" && (
                <label class="field">{t("meWidth", { w: width.toFixed(1) })}
                  <input name="width" type="range" min={0.1} max={1} step={0.1} value={width} onInput={(e) => setWidth(Number(e.currentTarget.value))} />
                  <span class="range-ends muted small" aria-hidden="true"><span>0.1 m</span><span>1.0 m</span></span>
                </label>
              )}
              <p class="muted small">{t(shape === "stroke" ? "meStrokeHint" : shape === "line" ? "meLineHint" : "meRectHint")}</p>
            </>
          )}
          {tool === "region" && (
            <label class="field">{t("meRegionName")}<input name="region" value={name} maxLength={64} onInput={(e) => setName(e.currentTarget.value)} /></label>
          )}
          {tool === "terrain" && (
            <label class="field">{t("meTerrainKind")}
              <select name="kind" value={kind} onChange={(e) => setKind(e.currentTarget.value as TerrainKind)}>
                {TERRAIN.map((k) => <option key={k} value={k}>{t(`terr_${k}` as Key)}</option>)}
              </select>
            </label>
          )}
          {(tool === "region" || tool === "terrain") && <p class="muted small">{t("mePolyHint")}</p>}
          {isZone(tool) && <p class="muted small">{tool === "wall" ? t("vwallDrawHint", { n: pts.length, w: 0.3 })
            : tool === "nzErase" ? t("eraseDrawHint", { n: pts.length }) : t("navDrawHint", { n: pts.length })}</p>}
          {tool === "nzErase" && <p class="muted small" data-erase-tip="1">{t("drawEraseTip")}</p>}
          {tool === null && !preview && <p class="muted small">{t(vsel ? "meVtxHint" : "mePickTool")}</p>}
          {tool === "noise" && (
            <div class="me-noise" data-noise-panel="1">
              {noiseErr && <p class="error small" role="alert">{noiseErr}</p>}
              {!noise && !noiseErr && <p class="muted small">{t("meNoiseLooking")}</p>}
              {noise && (noise.specks.length === 0 ? <p class="muted small">{t("meNoiseNone")}</p>
                : <p class="muted small">{t("meNoiseHint", { a: noise.max_m2, r: noise.ring_m })}</p>)}
              {dirty && <p class="muted small" data-noise-dirty="1">{t("meNoiseDirty")}</p>}
              {noise && !canSee && <p class="error small" data-noise-blind="1">{t("meNoiseBlind")}</p>}
              <button type="button" class="btn primary" data-denoise="1" disabled={!noise || !canSee || noiseLeft === 0 || noiseBusy || dirty || busy}
                onClick={() => void denoise()}>{t("meNoiseApply", { n: noiseLeft })}</button>
            </div>
          )}
          {tool === "rotate" && now && (
            <>
              <label class="field">{t("meRotateDeg", { d: Math.round(now.display.rotate_deg ?? meta?.rotation_deg ?? 0) })}
                <input name="rotate" type="range" min={-180} max={180} step={1} value={now.display.rotate_deg ?? meta?.rotation_deg ?? 0}
                  onChange={(e) => { const v = Number(e.currentTarget.value); change((s) => ({ ...s, display: { ...s.display, rotate_deg: v } })); }} />
                <span class="range-ends muted small" aria-hidden="true"><span>-180°</span><span>0°</span><span>180°</span></span>
              </label>
              <button type="button" class="btn sm" onClick={() => change((s) => ({ ...s, display: { ...s.display, rotate_deg: null } }))}>{t("meRotateAuto")}</button>
              <p class="muted small">{t("meRotateHint")}</p>
            </>
          )}
          {tool === "basemap" && now && (
            <>
              <input type="file" name="basemap" accept="image/png,image/jpeg" onChange={(e) => { const f = e.currentTarget.files?.[0]; if (f) void upload(f); }} />
              {bm && (["x", "y", "scale", "rotate_deg", "opacity"] as const).map((k) => (
                <label key={k} class="field">{t(`meBm_${k}` as Key)}
                  <input type="number" name={`bm_${k}`} step={k === "opacity" ? 0.1 : k === "scale" ? 0.001 : 0.5}
                    value={Number(bm[k].toFixed(k === "scale" ? 4 : 2))}
                    onChange={(e) => { const v = Number(e.currentTarget.value); change((s) => ({ ...s, display: { ...s.display, basemap: s.display.basemap ? { ...s.display.basemap, [k]: v } : null } })); }} />
                </label>
              ))}
              <p class="muted small">{t("meBasemapHint")}</p>
            </>
          )}
          {zonesNow.length > 0 && (
            <ul class="plain ly-list me-zones">
              {zonesNow.map((z) => (
                <li key={z.id} class={z.id === sel ? "row on" : "row"}>
                  <span><button type="button" class={z.id === sel ? "linklike on" : "linklike"} data-pick-zone={z.id}
                    onClick={() => { const on = z.id === sel; setSel(on ? null : z.id); setVsel(on ? null : { kind: "zone", index: zonesNow.indexOf(z) }); }}><b>{siteKnown(z.label) || z.id}</b></button> <span class="muted small nowrap">{zoneSub(siteKnown(z.label) || z.id, nogoLine(z))}</span></span>
                  {z.id === sel && <button type="button" class="btn sm push" data-rename="1" onClick={() => setRenaming(true)}>{t("lyRename")}</button>}
                  <button type="button" class={z.id === sel ? "btn sm danger" : "btn sm danger push"} data-remove-zone={z.id}
                    onClick={() => { change((st) => ({ ...st, zones: st.zones.filter((o) => o.id !== z.id) })); setSel(null); setVsel(null); }}>{t("remove")}</button>
                </li>
              ))}
            </ul>
          )}
          {now && (now.display.regions.length > 0 || now.display.terrain.length > 0) && (
            <ul class="plain ly-list">
              {now.display.regions.map((r) => (
                <li key={`r-${r.name}`} class="row"><span>{r.name}</span>
                  <button type="button" class="btn sm danger push" onClick={() => change((s) => ({ ...s, display: { ...s.display, regions: s.display.regions.filter((x) => x.name !== r.name) } }))}>{t("remove")}</button></li>
              ))}
              {now.display.terrain.map((tr) => (
                <li key={tr.id} class="row me-terr-row" data-terrain={tr.id}><span class="me-tname">{t(`terr_${tr.kind}` as Key)}</span>
                  <label class="small">{t("meSlow")}<input type="number" class="me-slow" name={`slow_${tr.id}`} min={0} max={2} step={0.1} value={tr.slow_mps ?? 0}
                    onChange={(e) => { const v = Number(e.currentTarget.value); change((s) => ({ ...s, display: { ...s.display, terrain: s.display.terrain.map((x) => (x.id === tr.id ? { ...x, slow_mps: v > 0 ? v : null } : x)) } })); }} /></label>
                  <button type="button" class="btn sm danger push" onClick={() => change((s) => ({ ...s, display: { ...s.display, terrain: s.display.terrain.filter((x) => x.id !== tr.id) } }))}>{t("remove")}</button></li>
              ))}
            </ul>
          )}
        </div>
      </div>
      {releasing && (
        <ConfirmPassword title={t("meReleaseTitle", { v: target.version })}
          text={[t("meReleaseText", { v: target.version, from: origin }),
            ...(drafted?.zones_removed.length ? [t("meReleaseRemoved", { from: origin, names: drafted.zones_removed.join("、") })] : []),
            ...(zonesNow.length ? [zonesNow.length === 1 ? t("meReleaseZones1") : t("meReleaseZones", { n: zonesNow.length })] : [])].join(" ")}
          list={zonesNow.map((z) => `${siteKnown(z.label) || z.id} · ${nogoLine(z)}`)}
          ack={zonesNow.length ? t("meReleaseZonesAck") : undefined}
          onConfirm={release} onClose={() => setReleasing(false)} />
      )}
      {diffing && <DiffDialog target={{ map_id: target.map_id, a: origin, b: target.version, derived: true }} onClose={() => setDiffing(false)} />}
      {form && isZone(tool) && (
        <NogoForm kind={ZONE_DRAW[tool]} taken={zonesNow.map((z) => z.label.trim())} onClose={() => setForm(false)} onSave={(f) => {
          const draw = ZONE_DRAW[tool];
          const drawn = pts;
          change((st) => ({ ...st, zones: [...st.zones, newZone(draw, drawn, f, st.zones, nav?.revision ?? 0)] }));
          setForm(false);
          setPts([]);
        }} />
      )}
      {renaming && sel && zonesNow.some((z) => z.id === sel) && (() => {
        const cur = zonesNow.find((z) => z.id === sel)!;
        return <RenameNogo initial={cur.label} taken={zonesNow.filter((z) => z.id !== cur.id).map((z) => z.label.trim())} onClose={() => setRenaming(false)}
          onSave={(label) => { change((st) => ({ ...st, zones: st.zones.map((z) => (z.id === cur.id ? { ...z, label } : z)) })); setRenaming(false); }} />;
      })()}
    </section>
  );
}
