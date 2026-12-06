// D52 安全联锁确认入口(开发第 5 阶段):机器人锁着「致命故障 / 首次安装 / 异常重启 / 存储写不进 / 故障来源断过」时,
// 管理员、工程师在这里确认。确认是**人的声明**(故障已处理、现场安全),不是位置证明;只解锁存,不恢复旧任务。
// 能不能确认看机器人报的 fault_ack.ack_ready / blockers(机器人收到时还会再核一遍),界面不自己判断。
import { useState } from "preact/hooks";
import { api, ApiError, enc } from "./api";
import { nameOf } from "./data";
import { Confirm } from "./dialogs";
import { lang, type Lang } from "./i18n";
import { isOwnerLike, type Robot } from "./model";

export interface FaultAck {
  latched?: boolean;
  items?: string;
  gen?: number;
  instance?: string;
  store_error?: string;
  source?: string;
  category?: string;
  ack_ready?: boolean;
  blockers?: string[];
}

const en = {
  title: "Safety interlock",
  btn: "Acknowledge Safety Interlock",
  first_install: "First start after install: no record that the robot was ever checked.",
  fault: "A fatal fault was reported. It has cleared, but a person must confirm it was dealt with.",
  abnormal_restart: "The robot software did not shut down cleanly last time (crash, power loss or kill).",
  upgrade: "First start after an upgrade: the interlock record is in the old format.",
  store_failure: "The robot could not save its interlock record to disk.",
  fault_source_gap: "The fault feed was lost (or the software just started); one-off faults in that gap may have been missed.",
  continuity_pending: "The robot restarted cleanly, but it cannot prove on its own that no other run happened in between. Waiting for the site's start-up record; if the site cannot confirm it, a person must acknowledge.",
  unknown: "The robot is locked for a reason this console does not know.",
  ready: "Ready to acknowledge.",
  fault_present: "The fault is still active.",
  fault_unknown: "Current fault status cannot be read.",
  no_fault_source: "This robot has no fault interface: there is no fault evidence to acknowledge.",
  store_error: "The robot's disk is not writable.",
  not_stopped: "The robot is still moving. Wait until it has stopped.",
  motion_unknown: "Cannot tell whether the robot has stopped.",
  offline: "The robot is offline.",
  noRole: "Only an admin or engineer can acknowledge.",
  ask: "Acknowledge the safety interlock on {id}? You are declaring that the fault was dealt with and the robot is safe where it stands. This is not a check of its position. Earlier tasks will not resume; send new ones after this.",
  done: "{id}: interlock cleared.",
  rejected: "{id} refused: {why}",
  failed: "Could not acknowledge: {why}",
  locked: "Autonomous motion is blocked until this is acknowledged. Remote control still works, except while a fatal fault is active (slow only if the fault status is unknown).",
};
type K = keyof typeof en;
const zh: Record<K, string> = {
  title: "安全联锁",
  btn: "确认安全联锁",
  first_install: "装好后第一次启动：没有任何检查过的记录。",
  fault: "报过致命故障，现在已经消了，要人确认处理过。",
  abnormal_restart: "机器人软件上次没有正常退出（崩溃、掉电或被杀）。",
  upgrade: "升级后第一次启动：联锁记录是旧格式。",
  store_failure: "机器人存不了联锁记录（写不进磁盘）。",
  fault_source_gap: "故障来源断过（或软件刚启动），那段时间里只报一次的故障可能漏了。",
  continuity_pending: "机器人上次正常退出，但它自己证明不了中间没有别的运行。等站点的启动记录证明；站点证明不了就要人确认。",
  unknown: "机器人锁着，原因这个页面不认识。",
  ready: "可以确认。",
  fault_present: "故障还在。",
  fault_unknown: "读不到当前故障状态。",
  no_fault_source: "这台机器人没有故障接口，没有故障证据可以确认。",
  store_error: "机器人的磁盘写不进。",
  not_stopped: "机器人还在动，等它停稳。",
  motion_unknown: "不知道机器人停了没有。",
  offline: "机器人离线。",
  noRole: "只有管理员、工程师能确认。",
  ask: "确认 {id} 的安全联锁？你在声明：故障已经处理、机器人在原地是安全的。这不是对它位置的核对。之前的任务不会自己接着走，确认后重新派。",
  done: "{id}：联锁已解除。",
  rejected: "{id} 拒绝了：{why}",
  failed: "确认没成：{why}",
  locked: "确认之前不能自主运动。遥控照常可用；有致命故障时不能遥控，故障状态不明时只能慢速。",
};
const DICTS: Record<Lang, Record<K, string>> = { en, zh } as Record<Lang, Record<K, string>>;

export function it(key: K, vars?: Record<string, string>): string {
  let s = (DICTS[lang.value] ?? en)[key] ?? en[key];
  if (vars) for (const [k, v] of Object.entries(vars)) s = s.split(`{${k}}`).join(v);
  return s;
}

function catText(c: string | undefined): string {
  return c && c in en ? it(c as K) : it("unknown");
}

/** 机器人报的锁存状态(老代理没有这个能力 → null)。 */
export function faultAck(r: Robot): FaultAck | null {
  const fa = r.capabilities?.tasks?.fault_ack as FaultAck | undefined;
  return fa && typeof fa === "object" ? fa : null;
}

/** 为什么现在不能点(空 = 可以)。只有机器人说 ack_ready 才可以;离线、没权限也不行。 */
export function whyNot(r: Robot, fa: FaultAck, role: string): string[] {
  const out: string[] = [];
  if (!r.fresh) out.push(it("offline"));
  if (!isOwnerLike(role)) out.push(it("noRole"));
  for (const b of fa.blockers ?? []) out.push(b in en ? it(b as K) : b);
  if (fa.ack_ready !== true && !(fa.blockers ?? []).length) out.push(it("fault_unknown"));
  return out;
}

export function InterlockPanel(props: { robot: Robot; role: string; say: (s: string) => void; onDone?: () => void }) {
  const r = props.robot;
  const fa = faultAck(r);
  const [ask, setAsk] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!fa || !fa.latched) return null;
  const id = r.robot_id;
  const no = whyNot(r, fa, props.role);
  async function send() {
    setBusy(true);
    try {
      const d = await api<{ ack?: { result?: string; reason?: string } }>(
        "POST", `/api/robots/${enc(id)}/fault-ack`, { confirm: true, gen: fa!.gen, instance: fa!.instance });
      const a = d?.ack;
      props.say(a?.result === "accepted" ? it("done", { id: nameOf(id) })
        : it("rejected", { id: nameOf(id), why: a?.reason ?? "?" }));
      props.onDone?.();
    } catch (e) {
      props.say(it("failed", { why: e instanceof ApiError ? e.message : String(e) }));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div class="interlock chk bad" data-interlock={id} data-category={fa.category ?? ""}>
      <b>{it("title")}</b>
      <p class="small" data-cat-text="1">{catText(fa.category)}</p>
      {fa.items && fa.category === "fault" && <p class="muted small mono">{fa.items}</p>}
      <p class="muted small">{it("locked")}</p>
      {no.length ? (
        <ul class="plain small" data-blockers="1">{no.map((s) => <li key={s}>{s}</li>)}</ul>
      ) : <p class="small" data-ready="1">{it("ready")}</p>}
      <button type="button" class="btn sm" disabled={no.length > 0 || busy} onClick={() => setAsk(true)}>{it("btn")}</button>
      {ask && (
        <Confirm text={it("ask", { id: nameOf(id) })} yes={it("btn")} danger
          onNo={() => setAsk(false)} onYes={() => { setAsk(false); void send(); }} />
      )}
    </div>
  );
}
