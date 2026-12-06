// @vitest-environment happy-dom
// D52 安全联锁确认入口:没锁不显示;类别分开说;机器人说不能确认 / 离线 / 没权限 → 按钮灰着、写原因;
// 能确认 → 先弹声明再发(带世代、实例号);机器人拒了原样说。
import { cleanup, fireEvent, render, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it as test } from "vitest";
import { setFetch } from "./api";
import { lang } from "./i18n";
import { InterlockPanel } from "./interlock";
import type { Robot } from "./model";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
let posted: { url: string; body: unknown }[];
let reply: unknown;

beforeEach(() => {
  lang.value = "en";
  posted = [];
  reply = { ack: { result: "accepted", data: { cleared: true } } };
  setFetch(((url: string, init?: RequestInit) => {
    posted.push({ url, body: JSON.parse(String(init?.body ?? "{}")) });
    return Promise.resolve(json(reply));
  }) as typeof fetch);
});
afterEach(cleanup);

function robot(fa: Record<string, unknown> | null, fresh = true): Robot {
  return { robot_id: "A", fresh, capabilities: { tasks: fa ? { fault_ack: fa } : {} } } as unknown as Robot;
}
const READY = { latched: true, gen: 4, instance: "abc", category: "first_install", ack_ready: true, blockers: [] };
const btnOf = (c: Element) => Array.from(c.querySelectorAll("button")).find((b) => b.textContent === "Acknowledge Safety Interlock") as HTMLButtonElement;

describe("安全联锁确认", () => {
  test("没锁、老代理没这个能力:不显示", () => {
    expect(render(<InterlockPanel robot={robot({ latched: false })} role="admin" say={() => {}} />).container.innerHTML).toBe("");
    expect(render(<InterlockPanel robot={robot(null)} role="admin" say={() => {}} />).container.innerHTML).toBe("");
  });

  test.each([
    ["first_install", "First start after install"], ["fault", "fatal fault"], ["abnormal_restart", "did not shut down cleanly"],
    ["store_failure", "could not save"], ["fault_source_gap", "fault feed was lost"], ["upgrade", "after an upgrade"],
  ])("类别 %s 分开说", (cat, words) => {
    const c = render(<InterlockPanel robot={robot({ ...READY, category: cat })} role="admin" say={() => {}} />).container;
    expect(c.querySelector("[data-cat-text]")!.textContent).toContain(words);
  });

  test.each([
    [{ ...READY, ack_ready: false, blockers: ["fault_present"] }, true, "admin", "still active"],
    [{ ...READY, ack_ready: false, blockers: ["not_stopped"] }, true, "admin", "still moving"],
    [{ ...READY, ack_ready: false, blockers: ["store_error"] }, true, "admin", "not writable"],
    [{ ...READY, ack_ready: false, blockers: ["no_fault_source"] }, true, "admin", "no fault evidence"],
    [{ ...READY, ack_ready: undefined, blockers: undefined }, true, "admin", "cannot be read"],
    [READY, false, "admin", "offline"],
    [READY, true, "guard", "admin or engineer"],
  ])("不能确认:按钮灰着、写原因 %#", (fa, fresh, role, words) => {
    const c = render(<InterlockPanel robot={robot(fa, fresh)} role={role} say={() => {}} />).container;
    expect(btnOf(c).disabled).toBe(true);
    expect(c.querySelector("[data-blockers]")!.textContent).toContain(words);
  });

  test("能确认:先弹声明(不是位置证明、不恢复旧任务),再发世代和实例号", async () => {
    const said: string[] = [];
    const c = render(<InterlockPanel robot={robot(READY)} role="engineer" say={(s) => said.push(s)} />).container;
    expect(c.querySelector("[data-ready]")).toBeTruthy();
    fireEvent.click(btnOf(c));
    expect(posted).toEqual([]);
    const dlg = document.querySelector(".confirm-text")!.textContent!;
    expect(dlg).toContain("not a check of its position");
    expect(dlg).toContain("will not resume");
    const yes = Array.from(document.querySelectorAll(".modal button, [role=dialog] button")).find((b) => b.textContent === "Acknowledge Safety Interlock") as HTMLButtonElement;
    fireEvent.click(yes);
    await waitFor(() => expect(said.length).toBe(1));
    expect(posted[0]).toEqual({ url: "/api/robots/A/fault-ack", body: { confirm: true, gen: 4, instance: "abc" } });
    expect(said[0]).toContain("cleared");
  });

  test("机器人拒了:原样说", async () => {
    reply = { ack: { result: "rejected", reason: "not_stopped: 机器人还在动" } };
    const said: string[] = [];
    const c = render(<InterlockPanel robot={robot(READY)} role="admin" say={(s) => said.push(s)} />).container;
    fireEvent.click(btnOf(c));
    const yes = Array.from(document.querySelectorAll(".modal button, [role=dialog] button")).find((b) => b.textContent === "Acknowledge Safety Interlock") as HTMLButtonElement;
    fireEvent.click(yes);
    await waitFor(() => expect(said.length).toBe(1));
    expect(said[0]).toContain("refused");
    expect(said[0]).toContain("not_stopped");
  });

  test("中文", () => {
    lang.value = "zh";
    const c = render(<InterlockPanel robot={robot(READY)} role="admin" say={() => {}} />).container;
    expect(c.textContent).toContain("安全联锁");
    expect(c.textContent).toContain("装好后第一次启动");
  });
});
