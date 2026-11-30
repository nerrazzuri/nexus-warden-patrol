// 1.1-14 H11:历史类页面统一的日期框。原生 type=date 按浏览器语言显示(英文浏览器是 10/27/2026),
// 这里中英文都显示成 年-月-日(2026-10-27):一个文字框 + 前一天 / 后一天 + 日历按钮(点开原生的选择器)。
// 打全一个合法日期(在 min~max 里)才交出去;没打完、打错了不交,框标红,失焦时退回原来的值。
import { useEffect, useRef, useState } from "preact/hooks";
import { t } from "./i18n";

const YMD = /^(\d{4})-(\d{2})-(\d{2})$/;

/** ``s`` 是不是一个真的日期(``2026-02-30`` 不算)。 */
export function validYmd(s: string): boolean {
  const m = YMD.exec(s);
  if (!m) return false;
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
  return d.getUTCFullYear() === +m[1] && d.getUTCMonth() === +m[2] - 1 && d.getUTCDate() === +m[3];
}

/** 把 ``2026/10/27``、``2026.10.27``、``20261027``、``2026-1-7`` 都整理成 ``2026-10-27`` / ``2026-01-07``;认不出原样还回去。 */
export function tidyYmd(s: string): string {
  const v = s.trim();
  let m = /^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?$/.exec(v);
  if (!m) m = /^(\d{4})(\d{2})(\d{2})$/.exec(v);
  return m ? `${m[1]}-${m[2].padStart(2, "0")}-${m[3].padStart(2, "0")}` : v;
}

/** 加减天数(按日历,不受时区、夏令时影响)。 */
export function addDays(ymd: string, n: number): string {
  const m = YMD.exec(ymd)!;
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3] + n));
  return d.toISOString().slice(0, 10);
}

export function DateField({ value, onPick, min, max, name, label, id, invalid, step = true }: {
  value: string; onPick: (v: string) => void; min?: string; max?: string; name?: string; label?: string; id?: string;
  invalid?: boolean; step?: boolean;
}) {
  const [draft, setDraft] = useState(value);
  const native = useRef<HTMLInputElement | null>(null);
  useEffect(() => setDraft(value), [value]);
  const inRange = (v: string) => validYmd(v) && (!min || v >= min) && (!max || v <= max);
  const bad = draft !== value && !(YMD.test(draft) && inRange(draft));
  // 边打边交只认写全了的 年-月-日(打 2026-10-2 时还在往 27 打,不能先去查 2 号);
  // 2026/10/27、20261027 这类在失焦或回车时整理好再交
  const take = (raw: string) => {
    setDraft(raw);
    if (YMD.test(raw) && inRange(raw) && raw !== value) onPick(raw);
  };
  const settle = () => {
    const v = tidyYmd(draft);
    if (!inRange(v)) { setDraft(value); return; }
    setDraft(v);
    if (v !== value) onPick(v);
  };
  const prev = value && validYmd(value) ? addDays(value, -1) : "";
  const next = value && validYmd(value) ? addDays(value, 1) : "";
  return (
    <span class="datefield" data-datefield="1">
      {step && <button type="button" class="btn sm df-step" aria-label={t("dfPrev")} title={t("dfPrev")} data-df-prev="1"
        disabled={!prev || !inRange(prev)} onClick={() => onPick(prev)}>‹</button>}
      <input type="text" inputMode="numeric" class="df-text" name={name} id={id} aria-label={label} placeholder="YYYY-MM-DD" maxLength={10}
        size={10} value={draft} aria-invalid={bad || invalid || undefined}
        onInput={(e) => take(e.currentTarget.value)}
        onBlur={settle} onKeyDown={(e) => { if (e.key === "Enter") settle(); }} />
      {step && <button type="button" class="btn sm df-step" aria-label={t("dfNext")} title={t("dfNext")} data-df-next="1"
        disabled={!next || !inRange(next)} onClick={() => onPick(next)}>›</button>}
      <button type="button" class="btn sm df-cal" aria-label={t("dfCalendar")} title={t("dfCalendar")} data-df-cal="1"
        onClick={() => { const el = native.current; if (!el) return; try { el.showPicker(); } catch { el.focus(); } }}>
        <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><rect x="2" y="3" width="12" height="11" rx="1.5" fill="none" stroke="currentColor" stroke-width="1.5" /><path d="M2 6.5h12M5 1.5v3M11 1.5v3" stroke="currentColor" stroke-width="1.5" /></svg>
      </button>
      {/* 原生选择器只用来点选日子,不显示 */}
      <input ref={native} type="date" class="df-native" tabIndex={-1} aria-hidden="true" value={validYmd(value) ? value : ""} min={min} max={max}
        onInput={(e) => { const v = e.currentTarget.value; if (inRange(v)) onPick(v); }} />
    </span>
  );
}
