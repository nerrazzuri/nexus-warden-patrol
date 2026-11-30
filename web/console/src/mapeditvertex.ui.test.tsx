// @vitest-environment happy-dom
// 1.1-11 地图编辑器拖顶点:选中一块禁行区 → 拖角点、拖边中点加点、双击删点、拖成交叉弹回去;能撤销;保存带上新的点。
import { cleanup, fireEvent, render, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setFetch } from "./api";
import { lang } from "./i18n";
import type { OwnLayer } from "./layoutpage";
import { MapEditPage } from "./mapedit";

// 测试里没有屏幕矩阵:屏上坐标就当地图坐标
vi.mock("./routes", async (orig) => ({ ...(await orig<typeof import("./routes")>()), clientToMap: (_r: unknown, _m: unknown, cx: number, cy: number) => [cx, cy] }));

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const META = { width: 100, height: 100, m_per_px: 0.1, left_x: 0, top_y: 10, zones: [], rotation_deg: 0 };
const SQ = { id: "n1", kind: "nogo", label: "Pond", polygon: [[3, 6], [5, 6], [5, 8], [3, 8]] };
let posted: { url: string; body: Record<string, unknown> }[];

beforeEach(() => {
  lang.value = "en";
  posted = [];
  location.hash = "#/admin/mapedit?map=home&version=3";
  setFetch(((url: string, init?: RequestInit) => {
    if (init?.method === "POST") {
      const body = JSON.parse(String(init.body ?? "{}"));
      posted.push({ url, body });
      return Promise.resolve(json(url.endsWith("/edit") ? { version: "4", from: "3", draft: true } : body));
    }
    if (url.endsWith("/draft")) return Promise.resolve(json({ draft: true, from: "2" }));
    if (url.endsWith("/zones")) return Promise.resolve(json({ revision: 2, zones: [SQ], confirmed: null, held: [] }));
    if (url.endsWith("/preview")) return Promise.resolve(json(META));
    if (url.endsWith("/noise")) return Promise.resolve(json({ digest: "abc", res: 0.05, max_m2: 0.2, ring_m: 0.6, specks: [] }));
    if (url.endsWith("/display")) return Promise.resolve(json({ rotate_deg: null, basemap: null, regions: [], terrain: [] }));
    return Promise.resolve(json({}, 404));
  }) as typeof fetch);
});
afterEach(cleanup);

// 点 (40, 30) 像素 = 地图 (4, 7),落在 SQ 里
const Fake = (o: OwnLayer) => <div class="fakemap"><button type="button" class="pick" onClick={() => o.onPick?.(40, 30)}>pick</button>
  <svg>{o.world}{o.marks?.({ map: (x, y) => [x, y], px: (x, y) => [x, y], k: 1 })}</svg></div>;

function dragTo(el: Element, x: number, y: number, opts: PointerEventInit = {}) {
  fireEvent.pointerDown(el, { button: 0, clientX: 0, clientY: 0, ...opts });
  window.dispatchEvent(new PointerEvent("pointermove", { clientX: x, clientY: y }));
  window.dispatchEvent(new PointerEvent("pointerup", { clientX: x, clientY: y }));
}

describe("1.1-11 拖顶点", () => {
  it("选中一块出角点和边中点;拖角点、拖中点加点、双击删点,每次一步能撤销;保存带新的点", async () => {
    const said: string[] = [];
    const { container: c } = render(<MapEditPage say={(m: string) => said.push(m)} target={{ map_id: "home", version: "3" }} Canvas={Fake} />);
    await waitFor(() => expect(c.querySelector(".mapedit[data-ready]")).not.toBeNull());
    fireEvent.click(c.querySelector(".pick")!);
    await waitFor(() => expect(c.querySelectorAll("[data-vtx]")).toHaveLength(4));
    expect(c.querySelectorAll("[data-mid]")).toHaveLength(4);
    dragTo(c.querySelector('[data-vtx="2"]')!, 6, 9);
    await waitFor(() => expect(c.querySelector('[data-vtx="2"]')!.getAttribute("cx")).toBe("6"));
    dragTo(c.querySelector('[data-mid="0"]')!, 4, 5);              // 底边中点往下拖:加一个点
    await waitFor(() => expect(c.querySelectorAll("[data-vtx]")).toHaveLength(5));
    fireEvent.dblClick(c.querySelector('[data-vtx="1"]')!);          // 删掉刚加的那个
    await waitFor(() => expect(c.querySelectorAll("[data-vtx]")).toHaveLength(4));
    // 拖成交叉:弹回去,说原因
    dragTo(c.querySelector('[data-vtx="0"]')!, 6, 10);
    await waitFor(() => expect(said.some((m) => m.includes("edges would cross"))).toBe(true));
    expect(c.querySelector('[data-vtx="0"]')!.getAttribute("cx")).toBe("3");
    // 删到不够数:说最少几个点
    fireEvent.dblClick(c.querySelector('[data-vtx="0"]')!);
    await waitFor(() => expect(c.querySelectorAll("[data-vtx]")).toHaveLength(3));
    fireEvent.dblClick(c.querySelector('[data-vtx="0"]')!);
    await waitFor(() => expect(said.some((m) => m.includes("at least 3 points"))).toBe(true));
    // 撤销一步:回到 4 个点
    fireEvent.click(Array.from(c.querySelectorAll("button")).find((b) => b.textContent === "Undo")!);
    await waitFor(() => expect(c.querySelectorAll("[data-vtx]")).toHaveLength(4));
    fireEvent.click(c.querySelector(".me-save")!);
    await waitFor(() => expect(posted.some((p) => p.url.endsWith("/zones"))).toBe(true));
    const z = posted.find((p) => p.url.endsWith("/zones"))!.body as { zones: { polygon: number[][] }[]; base_revision: number };
    expect(z.base_revision).toBe(2);
    expect(z.zones[0].polygon).toEqual([[3, 6], [5, 6], [6, 9], [3, 8]]);
  });

  it("Shift 拖:整块平移", async () => {
    const { container: c } = render(<MapEditPage say={() => {}} target={{ map_id: "home", version: "3" }} Canvas={Fake} />);
    await waitFor(() => expect(c.querySelector(".mapedit[data-ready]")).not.toBeNull());
    fireEvent.click(c.querySelector(".pick")!);
    await waitFor(() => expect(c.querySelectorAll("[data-vtx]")).toHaveLength(4));
    // 按下处离终点要超过 4 像素才算拖;测试替身里屏上坐标 = 地图坐标,整块跟着角点 0 从 (3, 6) 挪到 (4, 7)
    fireEvent.pointerDown(c.querySelector('[data-vtx="0"]')!, { button: 0, clientX: 0, clientY: 0, shiftKey: true });
    window.dispatchEvent(new PointerEvent("pointermove", { clientX: 4, clientY: 7 }));
    window.dispatchEvent(new PointerEvent("pointerup", { clientX: 4, clientY: 7 }));
    await waitFor(() => expect(c.querySelector('[data-vtx="2"]')!.getAttribute("cx")).toBe("6"));
    expect(c.querySelector('[data-vtx="2"]')!.getAttribute("cy")).toBe("9");
  });
});
