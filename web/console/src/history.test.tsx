// @vitest-environment happy-dom
// liang-d5 第 5 轮前:全站活动日志(按日期、人、类别查,翻页,导出)、往天的巡逻。
import { cleanup, fireEvent, render, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { activityCsv, ActivityPage, activityQuery } from "./activitypage";
import type { AuditRow } from "./userspage";
import { setFetch } from "./api";
import { lang } from "./i18n";
import { TodayPatrols } from "./todaypatrols";
import { PatrolsPage } from "./patrolspage";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
let calls: string[] = [];
let total = 3;

beforeEach(() => {
  lang.value = "zh";
  calls = [];
  total = 3;
  setFetch(((url: string) => {
    calls.push(url);
    if (url.startsWith("/api/audit?")) {
      const q = new URLSearchParams(url.split("?")[1]);
      const off = Number(q.get("offset") ?? 0);
      return Promise.resolve(json({ total, audit: [
        { id: 10 + off, at: Date.now(), actor: "gina", action: "POST /api/mode", target: "disarmed", status: 200 },
        { id: 11 + off, at: Date.now(), actor: "olga", action: "POST /api/robots/A/goto", target: "A", status: 200 },
      ] }));
    }
    if (url === "/api/patrols/today") return Promise.resolve(json({ date: "2026-11-08", utc_offset_min: 480, items: [] }));
    if (url.startsWith("/api/patrols/day?date=")) return Promise.resolve(json({ date: url.slice(-10), utc_offset_min: 480, items: [
      { at_ms: Date.UTC(2026, 10, 5, 14, 0), kind: "schedule", label: "夜巡", robot: "A", by: "", state: "aborted", reason: "", end_ms: null, adhoc_id: "", stopped_by: "gina" },
    ] }));
    return Promise.resolve(json({}));
  }) as typeof fetch);
});
afterEach(() => { cleanup(); lang.value = "en"; });

describe("全站活动日志", () => {
  it("查询串:日期范围、人、类别;结束早于开始回 null", () => {
    const q = activityQuery({ from: "2026-11-05", to: "2026-11-05", actor: " gina ", group: "arming" })!;
    expect(q).toContain("actor=gina");
    expect(q).toContain("group=arming");
    expect(activityQuery({ from: "2026-11-06", to: "2026-11-05", actor: "", group: "" })).toBeNull();
  });

  it("每行写是谁、做了什么;按类别筛去站点查;导出链接带同样的条件", async () => {
    const { container: c } = render(<ActivityPage now={Date.now()} />);
    await waitFor(() => expect(c.querySelectorAll("[data-audit]").length).toBe(2));
    expect(c.querySelector("[data-audit]")!.textContent).toContain("gina");
    fireEvent.change(c.querySelector("select")!, { target: { value: "arming" } });
    await waitFor(() => expect(calls.at(-1)).toContain("group=arming"));
    // 1.1-14 H7:导出在网页里拼表(用页面上的说法),去站点拿的是同样的条件
    fireEvent.click(c.querySelector("[data-export]")!);
    await waitFor(() => expect(calls.at(-1)).toMatch(/group=arming&limit=2000&offset=0$/));
  });

  it("1.1-14 H7 H8:导出的表头是人话;执行人去掉 login: / apply: 前缀,站点自己写「系统」", () => {
    const csv = activityCsv([
      { id: 1, at: Date.now(), actor: "login:gina", action: "POST /api/login", target: "", status: 200, detail: {} },
      { id: 2, at: Date.now(), actor: "apply:wangxm", action: "POST /api/apply", target: "wangxm", status: 200, detail: {} },
      { id: 3, at: Date.now(), actor: "site:schedule", action: "schedule skipped", target: "e1", status: 200, detail: {} },
    ] as AuditRow[]);
    const lines = csv.replace(/^\ufeff/, "").split("\r\n");
    expect(lines[0]).toBe("时间,人,角色,做了什么,对象,结果,原始记录");
    expect(lines[1].split(",")[1]).toBe("gina");
    expect(lines[2].split(",")[1]).toBe("wangxm");
    expect(lines[3].split(",")[1]).toBe("系统");
    expect(lines[1]).toContain("login:gina | POST /api/login");
  });

  it("超过一页能翻", async () => {
    total = 450;
    const { container: c } = render(<ActivityPage now={Date.now()} />);
    await waitFor(() => expect(c.querySelector("[data-act-pages]")!.textContent).toContain("共 450 条"));
    fireEvent.click([...c.querySelectorAll("button")].find((b) => b.textContent === "下一页")!);
    await waitFor(() => expect(calls.at(-1)).toContain("offset=200"));
  });
});

describe("往天的巡逻", () => {
  it("1.1-14 H10:总览页不再是没字的日期框,是「看往天 ›」,跳到巡逻记录页的昨天", async () => {
    location.hash = "#/duty";
    const { container: c } = render(<TodayPatrols />);
    await waitFor(() => expect(c.querySelector("[data-td-past]")).not.toBeNull());
    expect(c.querySelector("input[type=date]")).toBeNull();
    expect(c.querySelector("[data-td-past]")!.textContent).toBe("看往天 ›");
    await waitFor(() => expect(calls).toContain("/api/patrols/today"));
    await new Promise((r) => setTimeout(r, 20));
    fireEvent.click(c.querySelector("[data-td-past]")!);
    expect(location.hash).toBe("#/patrols?day=2026-11-07");
  });

  it("1.1-14 H10 H12:巡逻记录页带 ?day= 就按那天去站点查,下面能跳到同一天的别的记录", async () => {
    location.hash = "#/patrols?day=2026-11-05";
    const { container: c } = render(<PatrolsPage role="admin" robots={["A"]} />);
    await waitFor(() => expect(calls.some((u) => u.startsWith("/api/runs?") && u.includes("&since=") && u.includes("&until="))).toBe(true));
    expect((c.querySelector('[data-show="day"]') as HTMLInputElement).checked).toBe(true);
    expect(c.querySelector<HTMLInputElement>('input[name="pt-day"]')!.value).toBe("2026-11-05");
    const links = [...c.querySelectorAll<HTMLAnchorElement>("[data-day-link]")].map((a) => a.getAttribute("href"));
    expect(links).toEqual(["#/alarms?day=2026-11-05", "#/ob?day=2026-11-05", "#/admin/activity?day=2026-11-05"]);
  });

  it("1.1-14 H12:保安没有操作记录的权限,同一天的链接里不列", async () => {
    location.hash = "#/patrols?day=2026-11-05";
    const { container: c } = render(<PatrolsPage role="guard" robots={["A"]} />);
    await waitFor(() => expect(c.querySelector("[data-day-links]")).not.toBeNull());
    expect(c.querySelector('[data-day-link="admin/activity"]')).toBeNull();
  });
});
