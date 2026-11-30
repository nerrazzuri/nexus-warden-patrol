// @vitest-environment happy-dom
// 1.1-14 H1 / H11:统一日期框(中英文都是 年-月-日)、按人筛选打字不被清掉
import { cleanup, fireEvent, render, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ActivityPage } from "./activitypage";
import { setFetch } from "./api";
import { addDays, DateField, tidyYmd, validYmd } from "./datefield";
import { lang } from "./i18n";

afterEach(cleanup);

describe("H11 日期框", () => {
  it("整理、校验、加减天", () => {
    expect(tidyYmd("2026/10/27")).toBe("2026-10-27");
    expect(tidyYmd("2026.1.7")).toBe("2026-01-07");
    expect(tidyYmd("20261027")).toBe("2026-10-27");
    expect(tidyYmd("2026年10月27日")).toBe("2026-10-27");
    expect(validYmd("2026-02-30")).toBe(false);
    expect(validYmd("2028-02-29")).toBe(true);
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
  });

  it("英文界面也显示 年-月-日;打完合法日期才交;超出最大值不交;前后一天", () => {
    lang.value = "en";
    const got: string[] = [];
    const { container: c } = render(<DateField name="d" value="2026-10-27" max="2026-10-28" onPick={(v) => got.push(v)} />);
    const box = c.querySelector<HTMLInputElement>('input[name="d"]')!;
    expect(box.value).toBe("2026-10-27");
    fireEvent.input(box, { target: { value: "2026-10-2" } });
    expect(got).toEqual([]);
    expect(box.getAttribute("aria-invalid")).toBe("true");
    fireEvent.input(box, { target: { value: "2026/10/20" } });
    expect(got).toEqual([]);                                     // 别的写法失焦时整理好再交
    fireEvent.blur(box);
    expect(got).toEqual(["2026-10-20"]);
    expect(box.value).toBe("2026-10-20");
    fireEvent.input(box, { target: { value: "2026-11-01" } });     // 比 max 晚
    expect(got).toEqual(["2026-10-20"]);
    fireEvent.click(c.querySelector("[data-df-prev]")!);
    expect(got.at(-1)).toBe("2026-10-26");
    fireEvent.click(c.querySelector("[data-df-next]")!);
    expect(got.at(-1)).toBe("2026-10-28");
  });
});

describe("H1 活动日志按人筛选", () => {
  let calls: string[];
  beforeEach(() => {
    lang.value = "zh";
    calls = [];
    location.hash = "#/admin/activity";
    setFetch(((url: string) => {
      calls.push(url);
      const body = url.startsWith("/api/accounts") ? { accounts: [{ name: "wangxm" }, { name: "demo" }] } : { audit: [], total: 0 };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
    }) as typeof fetch);
  });

  it("打字不被清掉;停一下才查;下拉里有站点账号", async () => {
    const { container: c } = render(<ActivityPage now={Date.now()} />);
    const box = c.querySelector<HTMLInputElement>('input[name="actor"]')!;
    fireEvent.input(box, { target: { value: "wan" } });
    expect(box.value).toBe("wan");
    fireEvent.input(box, { target: { value: "wangxm" } });
    expect(box.value).toBe("wangxm");
    await waitFor(() => expect(calls.some((u) => u.includes("actor=wangxm"))).toBe(true));
    expect(calls.some((u) => u.includes("actor=wan&"))).toBe(false);
    await waitFor(() => expect(c.querySelectorAll("#act-people option")).toHaveLength(2));
  });
});
