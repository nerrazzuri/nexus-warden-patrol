// 1.1-14 H12:「某一天」在报警记录、巡逻记录、活动日志、值班簿之间带过去:放在地址的 ?day= 上,
// 复制链接给别人打开也是那一天;每页下面一行「同一天的 …」直接跳过去。
import { validYmd } from "./datefield";
import { t } from "./i18n";
import { pageAllowed } from "./shell";

/** 地址里的 ``?day=``(合法的 年-月-日 才算)。 */
export function readDay(hash: string = typeof location === "undefined" ? "" : location.hash): string | null {
  const v = new URLSearchParams(hash.split("?")[1] ?? "").get("day");
  return v && validYmd(v) ? v : null;
}

/** 把选的那天写回地址(不新增历史、不跳页);``null`` 去掉。 */
export function writeDay(day: string | null): void {
  if (typeof location === "undefined") return;
  const [path, query = ""] = location.hash.split("?");
  const q = new URLSearchParams(query);
  if (day) q.set("day", day); else q.delete("day");
  const s = q.toString();
  const next = s ? `${path}?${s}` : path;
  if (next === location.hash) return;
  try { history.replaceState(history.state, "", next || "#"); } catch { /* 测试环境 */ }
}

type DayPage = "alarms" | "patrols" | "ob" | "admin/activity";
const PAGES: [DayPage, Parameters<typeof t>[0]][] = [["alarms", "subEvents"], ["patrols", "subPatrols"], ["ob", "subOb"], ["admin/activity", "subAudit"]];

/** 「同一天的:报警记录 · 巡逻记录 · 值班簿 · 操作记录」(当前页、没权限的不列)。 */
export function DayLinks({ day, here, role }: { day: string; here: DayPage; role: string }) {
  const go = PAGES.filter(([p]) => p !== here && pageAllowed(p, role));
  if (!go.length) return null;
  return (
    <p class="small muted day-links" data-day-links={day}>
      {t("dayLinksLead", { d: day })}{" "}
      {go.map(([p, k], i) => <span key={p}>{i > 0 && " · "}<a href={`#/${p}?day=${day}`} data-day-link={p}>{t(k)}</a></span>)}
    </p>
  );
}
