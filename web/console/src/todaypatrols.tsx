// 今天的巡逻(W53):日程的每一轮和临时巡逻按时间排,一行一趟。值班页左下角。站点 GET /api/patrols/today。
import { addDays } from "./datefield";
import { byText, siteKnown, siteStr, siteText } from "./sitetext";
import { useEffect, useState } from "preact/hooks";
import { missingReason, plainReason } from "./alertinfo";
import { api } from "./api";
import { hm } from "./data";
import { t, type Key } from "./i18n";
import { lapText } from "./loops";
import { runText, type Status as GuardStatus } from "./armguard";
import { robotNames } from "./data";

/** 第 9 轮 W9-05:机器人没就绪的哪一样 → 说法。 */
const NOT_READY: Record<string, Key> = { motion: "tdNrMotion", estop_clear: "tdNrEstop", loc_ok: "tdNrLoc", control: "tdNrControl" };

export interface TodayItem {
  at_ms: number;
  kind: "schedule" | "adhoc";
  label: string;
  robot: string;
  stopped_by?: string;
  by: string;
  state: string;
  reason: string;
  end_ms: number | null;
  adhoc_id: string;
  /** W71:跑完了、跳过了几个点(到了一部分算完成)。老站点没有。 */
  skipped?: number;
  /** 易用性第 7 轮:路线画在哪一版、排给的那台用的哪一版(对不上才有)。 */
  map?: { route: string; robot: string };
  /** 第 8 轮:一直巡逻、在跑的第几圈、被谁接替(老站点没有)。 */
  forever?: boolean;
  /** 第 8 轮 W8-11:路线的显示名(没起是空)。 */
  title?: string;
  lap?: { n: number; of: number };
  /** 第 9 轮 W9-05:「下一次」那一趟排给的机器人现在哪几样没就绪(motion、estop_clear……)。 */
  not_ready?: string[];
  handover?: { by: "schedule" | "teleop" | "task"; name: string; laps: number };
}

const ver = (v: string) => (/^\d+$/.test(v) ? `v${v}` : v);

const STATE: Record<string, [Key, string]> = {
  done: ["tdDone", "ok"], failed: ["tdFailed", "bad"], aborted: ["tdAborted", ""], running: ["tdRunning", "info"],
  waiting: ["tdWaiting", "warn"], missed: ["tdMissed", "bad"], next: ["tdNext", ""], later: ["tdLater", ""],
  queued: ["tdQueued", "warn"], cancelled: ["tdCancelled", ""], expired: ["tdExpired", ""],
  blocked: ["tdBlocked", "warn"], handed_over: ["tdHandedOver", ""],
};

/** 第 8 轮 W8-03:被接替的那趟 —— 跑了几圈、谁接的。 */
function handoverText(h: NonNullable<TodayItem["handover"]>): string {
  const who = h.by === "schedule" ? t("tdByScheduleName", { name: h.name }) : h.by === "teleop" ? t("tdByTeleop") : t("tdByTask");
  return h.laps > 0 ? t("tdHandoverLaps", { n: h.laps, who }) : t("tdHandover", { who });
}

/** 时刻按站点的钟(站点回的 ``utc_offset_min``);老站点没有就按浏览器的(外审 W53-1 #12)。 */
export function siteHm(ms: number, offsetMin: number | null | undefined): string {
  if (offsetMin == null) return hm(ms);
  const d = new Date(ms + offsetMin * 60_000);
  return `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}`;
}

export function stateOf(s: string, skipped = 0): [string, string] {
  if (s === "done" && skipped > 0) return [t("tdDoneSkipped", { n: skipped }), "warn"];
  const x = STATE[s];
  return x ? [t(x[0]), x[1]] : [s, ""];
}

/** 有在跑的几圈巡逻时多久刷一次。 */
export const LAP_MS = 5_000;

export function TodayPatrols({ retryMs = 5_000, canFix = false, onItems, title, guard = false }: { retryMs?: number; canFix?: boolean;
  /** 值班页拿今天的这几趟画时间轴、写最近活动(只给今天的,看往天时不给)。 */
  onItems?: (items: TodayItem[]) => void;
  /** 标题(值班页写「今晚巡逻」)。 */
  title?: string;
  /** 易用性 37 场景测试:值班页也列在跑的值守巡逻(布防后按防区一圈圈巡,不在日程里)—— 以前写「今天没有巡逻」。 */
  guard?: boolean } = {}) {
  const [items, setItems] = useState<TodayItem[] | null>(null);
  const [off, setOff] = useState<number | null>(null);
  // liang-d5 第 5 轮前:往天的每一趟也能查(选个日期;空 = 今天)
  const [day, setDay] = useState("");
  const [today, setToday] = useState("");
  // 第 2 轮:拉不到不能当成「今天没有巡逻」;拉不到的时候按 retryMs 重拉,拉到了回到 30 秒一次
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    let timer = 0;
    setItems(null);
    const load = () => api<{ items: TodayItem[]; utc_offset_min?: number; date?: string }>("GET", day ? `/api/patrols/day?date=${day}` : "/api/patrols/today")
      .then((d) => {
        if (live) { setItems(d.items ?? []); setOff(d.utc_offset_min ?? null); setFailed(false); if (!day && d.date) setToday(d.date); if (!day) onItems?.(d.items ?? []); }
        // 第 9 轮 W8-04:有在跑的几圈巡逻时 5 秒一刷(跟实时画面的第几圈对得上),平时 30 秒
        return (d.items ?? []).some((x) => x.state === "running" && x.lap) ? LAP_MS : 30_000;
      })
      .catch(() => { if (live) setFailed(true); return retryMs; })
      .then((ms) => { if (live) timer = window.setTimeout(load, ms); });
    void load();
    return () => { live = false; window.clearTimeout(timer); };
  }, [day]);
  const [guardSt, setGuardSt] = useState<GuardStatus | null>(null);
  useEffect(() => {
    if (!guard) return;
    let live = true;
    let timer = 0;
    const load = () => api<GuardStatus>("GET", "/api/guard/status")
      .then((g) => { if (live) setGuardSt(g); }, () => { if (live) setGuardSt(null); })
      .then(() => { if (live) timer = window.setTimeout(load, 15_000); });
    void load();
    return () => { live = false; window.clearTimeout(timer); };
  }, [guard]);
  const past = day !== "" && day !== today;
  const duty = !past && guardSt?.duty ? guardSt : null;
  return (
    <section class="today" aria-label={t("tdTitle")}>
      <h3 class="today-h row">
        <span>{past ? t("tdTitleDay", { d: day }) : title ?? t("tdTitle")}</span>
        {/* 1.1-14 H10:原来这里是个没字的日期框;往天的去「巡逻记录」页按天看 */}
        <a class="push small" href="#/patrols?day=" data-td-past="1" onClick={(e) => {
          e.preventDefault();
          const y = today ? addDays(today, -1) : "";
          location.hash = y ? `#/patrols?day=${y}` : "#/patrols";
        }}>{t("tdPastLink")}</a>
        {past && <button type="button" class="btn sm" onClick={() => setDay("")}>{t("alToday")}</button>}
      </h3>
      {failed && <p class="warn small" role="status">{t("loadRetry")}</p>}
      {!failed && items != null && items.length === 0 && !duty && <p class="muted small">{t(past ? "tdNoneDay" : "tdNone")}</p>}
      <ul class="today-list">
        {duty && (duty.runs.length ? duty.runs : [null]).map((r, i) => (
          <li key={`g${i}`} class="today-row" data-guard-run="1">
            <span class="mono">{siteHm(duty.duty!.started_ms, off)}</span>
            <span class="today-what">
              {[t("tdGuard"), r ? robotNames.value[r.robot_id] || r.robot_id : ""].filter(Boolean).join(" · ")}
              {r && <span class="muted small"> · {runText(r, false)}</span>}
            </span>
            <span class="tdchip info">{t("tdRunning")}</span>
          </li>
        ))}
        {(items ?? []).map((x, i) => {
          const [label, tone] = stateOf(x.state, x.skipped ?? 0);
          return (
            <li key={i} class="today-row" title={x.reason ? (siteText(x.reason).raw ?? siteStr(x.reason)) : undefined}>
              <span class="mono">{siteHm(x.at_ms, off)}</span>
              <span class="today-what">
                {/* 第 3 轮 zh N11:名字本身就是「临时路线…」时不再加「临时 ·」;叫停的那趟原因 halt 跟右边「被叫停」重复,不写 */}
                {[x.kind === "adhoc" && !/^(临时|One-off)/.test(siteKnown(x.label)) ? t("tdAdhoc") : "", x.title || siteKnown(x.label), x.robot, x.kind === "adhoc" && x.by ? t("tdSentBy", { who: x.by }) : ""].filter(Boolean).join(" · ")}
                {/* 第 4 轮 admin N7:写清是谁叫停的(派单的人不一定是叫停的人) */}
                {x.state === "aborted" && x.stopped_by && <span class="muted small" data-stopped-by="1"> · {t("tdStoppedBy", { who: byText(x.stopped_by) || x.stopped_by })}</span>}
                {/* 易用性第 6 轮 W6-02:到了也不会跑(排给的那台只许手动派):写原因,管理员给去改的入口 */}
                {(x.state === "blocked" || x.state === "missed") && x.reason === "manual_only" ? (
                  <span class="muted small" data-blocked="1"> · {t("tdManualOnly", { id: x.robot })}
                    {canFix && x.robot && <> <a href={`#/admin/robots?robot=${encodeURIComponent(x.robot)}`}>{t("tdFixRobot")}</a></>}
                  </span>
                ) : x.reason === "map_mismatch" && x.map ? null
                  : x.reason && !(x.state === "aborted" && /^(halt|stop|stopped)$/i.test(x.reason.trim())) ? <span class="muted small"> · {plainReason(x.reason)}</span>
                  : (x.state === "failed" || x.state === "missed") && <span class="muted small"> · {missingReason()}</span>}
                {x.state === "running" && x.lap && <span class="muted small" data-lap="1"> · {lapText(x.lap)}</span>}
                {x.state === "next" && x.not_ready && x.not_ready.length > 0 && (
                  <span class="warn small" data-not-ready="1"> · {t("tdNotReady", { id: x.robot, why: x.not_ready.map((k) => t(NOT_READY[k] ?? "tdNrOther")).join(t("tdNrSep")) })}</span>
                )}
                {x.state === "handed_over" && x.handover && <span class="muted small" data-handover="1"> · {handoverText(x.handover)}</span>}
                {x.map && <span class="muted small" data-map-gap="1"> · {t("tdMapGap", { a: ver(x.map.route), id: x.robot, b: ver(x.map.robot) })}</span>}
              </span>
              <span class={`tdchip ${tone}`}>{label}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
