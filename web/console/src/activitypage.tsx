// 全站活动日志(liang-d5 第 5 轮前):「11 月 5 日晚上谁撤的防、谁派的机器人」—— 按日期范围、人、操作类别
// 在站点查,能翻页,能导出 CSV。原来只能在用户页按人看最近 200 条。
import { DayLinks, readDay, writeDay } from "./dayparam";
import { DateField } from "./datefield";
import { useEffect, useState } from "preact/hooks";
import { api } from "./api";
import { t, type Key } from "./i18n";
import { roleLabel, SubTabs } from "./shell";
import { dateInput, dayRange } from "./recordings";
import { actorText, AuditLine, changeText, mergeAudit, rowActionText, rowTargetText, type AuditRow } from "./userspage";

const PAGE = 200;
/** 跟站点 audit.AUDIT_GROUPS 一一对应。 */
const GROUPS: { v: string; key: Key }[] = [
  { v: "", key: "actAll" }, { v: "dispatch", key: "actGrpDispatch" }, { v: "stop", key: "actGrpStop" },
  { v: "arming", key: "actGrpArming" }, { v: "alarms", key: "actGrpAlarms" }, { v: "accounts", key: "actGrpAccounts" },
  { v: "setup", key: "actGrpSetup" }, { v: "robots", key: "actGrpRobots" }, { v: "views", key: "actGrpViews" },
  { v: "system", key: "actGrpSystem" },
];

/** 查询串(列表和导出共用)。日期看不懂的回 null。 */
export function activityQuery(f: { from: string; to: string; actor: string; group: string }): string | null {
  const a = dayRange(f.from), b = dayRange(f.to);
  if (!a || !b || b.until <= a.since) return null;
  const q = new URLSearchParams({ since: String(a.since), until: String(b.until) });
  if (f.actor.trim()) q.set("actor", f.actor.trim());
  if (f.group) q.set("group", f.group);
  return q.toString();
}

const EXPORT_PAGE = 2000;
const EXPORT_MAX = 20_000;

/** 1.1-14 H7:活动日志导出(Excel 能开,带 BOM)。 */
export function activityCsv(rows: AuditRow[]): string {
  const q = (s: string) => (/[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s);
  const head = [t("actColTime"), t("actColWho"), t("actColRole"), t("actColWhat"), t("actColTarget"), t("actColResult"), t("actColRaw")];
  const lines = rows.map((r) => {
    const d = new Date(r.at);
    const result = r.status >= 400 ? t("auditRefused") : r.detail?.ack ? t("auditNotAccepted") : t("auditOk");
    const what = [rowActionText(r), r.status < 400 ? changeText(r.detail, r.target) : ""].filter(Boolean).join(" · ");
    const raw = [r.actor, r.action, r.target, String(r.status), JSON.stringify(r.detail ?? {})].join(" | ");
    return [`${dateInput(r.at)} ${d.toTimeString().slice(0, 8)}`, actorText(r.actor), r.actor_role ? t(roleLabel(r.actor_role)) : "",
      what, r.target ? rowTargetText(r) : "", result, raw].map(q).join(",");
  });
  return "\ufeff" + [head.map(q).join(","), ...lines].join("\r\n");
}

export function ActivityPage({ now, role = "admin" }: { now: number; role?: string }) {
  const today = dateInput(now);
  // 1.1-14 H12:地址里带 ?day= 就看那天;起止是同一天时写回地址
  const [from, setFrom] = useState(() => readDay() ?? today);
  const [to, setTo] = useState(() => readDay() ?? today);
  useEffect(() => { writeDay(from === to && from !== today ? from : null); }, [from, to]);
  // 外审 1 #11:从人员页「去操作记录看全部」带着 ?actor= 进来
  const [actor, setActor] = useState(() => new URLSearchParams((typeof location === "undefined" ? "" : location.hash).split("?")[1] ?? "").get("actor") ?? "");
  // 1.1-14 H1:原来是 onChange(打字时被受控值盖回去、打的字没了);现在边打边存草稿,停 0.4 秒才去查;
  // 下拉列出站点账号(读不到账号列表就只能打字)
  const [actorDraft, setActorDraft] = useState(actor);
  useEffect(() => { const h = setTimeout(() => setActor(actorDraft), 400); return () => clearTimeout(h); }, [actorDraft]);
  const [people, setPeople] = useState<string[]>([]);
  useEffect(() => {
    let live = true;
    api<{ accounts: { name: string }[] }>("GET", "/api/accounts")
      .then((d) => { if (live) setPeople((p) => [...new Set([...p, ...(d.accounts ?? []).map((a) => a.name)])].sort()); }).catch(() => {});
    return () => { live = false; };
  }, []);
  const [group, setGroup] = useState("");
  const [page, setPage] = useState(0);
  const [got, setGot] = useState<{ audit: AuditRow[]; total: number } | null>(null);
  const [failed, setFailed] = useState(false);
  const qs = activityQuery({ from, to, actor, group });
  useEffect(() => { setPage(0); }, [qs]);
  useEffect(() => {
    if (qs == null) return;
    let live = true;
    setGot(null);
    setFailed(false);
    api<{ audit: AuditRow[]; total: number; actors?: string[] }>("GET", `/api/audit?${qs}&limit=${PAGE}&offset=${page * PAGE}`)
      .then((d) => {
        if (!live) return;
        setGot({ audit: d.audit ?? [], total: d.total ?? 0 });
        // 经理没有账号列表的权限:用站点回的「这段时间出现过的人」
        if (d.actors?.length) setPeople((p) => [...new Set([...p, ...d.actors!])].sort());
      })
      .catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [qs, page]);
  // 1.1-14 H7:导出的表用页面上的说法(时间、人、角色、做了什么、对象、结果),原始记录放最后一列;
  // 站点一页最多 2000 条,一次最多导 2 万条
  const [exporting, setExporting] = useState(false);
  async function exportCsv(q: string) {
    setExporting(true);
    try {
      const rows: AuditRow[] = [];
      for (let off = 0; off < EXPORT_MAX; off += EXPORT_PAGE) {
        const d = await api<{ audit: AuditRow[]; total: number }>("GET", `/api/audit?${q}&limit=${EXPORT_PAGE}&offset=${off}`);
        rows.push(...(d.audit ?? []));
        if (off + EXPORT_PAGE >= (d.total ?? 0)) break;
      }
      const blob = new Blob([activityCsv(rows)], { type: "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `activity-${from}${to !== from ? `-${to}` : ""}.csv`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setFailed(true);
    } finally {
      setExporting(false);
    }
  }
  return (
    // 第六期 S-log:页头一句话 + 报告 / 操作记录切换;一行筛选(起止、人、类别、导出);列表;底下翻页
    <section class="activity sp rp al">
      <header class="sp-head">
        <h1>{t("rpTitle")}</h1>
        <p class="sp-status">{got ? t("alStatus", { n: got.total, a: from.slice(5), b: to.slice(5) }) : t("actLead")}</p>
        <SubTabs page="admin/activity" role={role} rail />
      </header>
      <div class="rp-bar filters">
        <label class="rp-field"><span class="lbl">{t("actFrom")}</span><DateField name="from" label={t("actFrom")} value={from} max={today} onPick={setFrom} /></label>
        <label class="rp-field"><span class="lbl">{t("actTo")}</span><DateField name="to" label={t("actTo")} value={to} max={today} onPick={setTo} /></label>
        <label class="rp-field"><span class="lbl">{t("alUser")}</span><input type="text" name="actor" list="act-people" value={actorDraft} placeholder={t("alAllUsers")} autoComplete="off"
          onInput={(e) => setActorDraft(e.currentTarget.value)} />
          <datalist id="act-people">{people.map((p) => <option key={p} value={p} />)}</datalist></label>
        <label class="rp-field"><span class="lbl">{t("alOperate")}</span><select value={group} onChange={(e) => setGroup(e.currentTarget.value)}>
          {GROUPS.map((g) => <option key={g.v} value={g.v}>{t(g.key)}</option>)}
        </select></label>
        <span class="rp-acts">{qs != null && <button type="button" class="btn" data-export="1" disabled={exporting}
          onClick={() => void exportCsv(qs)}>{t("actExport")}</button>}</span>
      </div>
      {qs == null && <p class="error small sp-pad">{t("actBadRange")}</p>}
      {failed && <p class="empty warn sp-pad" data-load-failed="1">{t("loadRetry")}</p>}
      {qs != null && !failed && got == null && <p class="muted sp-pad">{t("loading")}</p>}
      {got && got.total === 0 && <p class="empty sp-pad">{t("actNone")}</p>}
      {got && got.total > 0 && (
        <>
          <ul class="plain user-audit al-list">{mergeAudit(got.audit).map((r) => <AuditLine key={r.id} r={r} who />)}</ul>
          <p class="al-pager small" data-act-pages="1">
            <span class="muted">{t("actPageOf", { a: page * PAGE + 1, b: Math.min((page + 1) * PAGE, got.total), n: got.total })}</span>
            {got.total > PAGE && <span class="rb-row">
              <button type="button" class="btn" disabled={page === 0} onClick={() => setPage(page - 1)}>{t("alPagePrev")}</button>
              <button type="button" class="btn" disabled={(page + 1) * PAGE >= got.total} onClick={() => setPage(page + 1)}>{t("alPageNext")}</button>
            </span>}
          </p>
        </>
      )}
      {from === to && <div class="sp-pad"><DayLinks day={from} here="admin/activity" role={role} /></div>}
    </section>
  );
}
