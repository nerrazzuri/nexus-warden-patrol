#!/bin/bash
# 现场证据包:在被采集的机器上跑(tools/nexwar_evidence.py 经 ssh 或本机喂进来)。
# 参数:角色名、开始、结束(这台机器自己的钟,Unix 秒)、要不要点云(0/1)、服务列表(空格分)。
# 打一个 tar.gz 到标准输出。ROOT 环境变量给测试用(假的文件树),真跑时为空。
set -u
ROLE="$1"; SINCE="$2"; UNTIL="$3"; WANT_PCD="$4"; UNITS="$5"
ROOT="${ROOT:-}"
command -v ionice >/dev/null 2>&1 && ionice -c3 -p $$ >/dev/null 2>&1
S=$(mktemp -d "${TMPDIR:-/tmp}/nexwar-evidence.XXXXXX") || exit 3
trap 'rm -rf "$S"' EXIT
L="logs/$ROLE"; C="config/$ROLE"; V="versions/$ROLE"; N="network/$ROLE"; M="maps/$ROLE"
mkdir -p "$S/$L" "$S/$C" "$S/$V" "$S/$N" "$S/$M" "$S/raw_bags/$ROLE" "$S/clock"
miss() { printf '%s\t%s\n' "$1" "$(printf '%s' "$2" | tr '\n\t' '  ' | cut -c1-300)" >> "$S/missing.tsv"; }
# run 输出文件 命令…:命令不在、退出非 0、或者什么都没输出却报了错 → 记缺
run() {
  out="$1"; shift
  if ! command -v "$1" >/dev/null 2>&1; then miss "$out" "没有命令 $1"; return; fi
  "$@" > "$S/$out" 2> "$S/$out.err"; rc=$?
  if [ $rc -ne 0 ]; then miss "$out" "退出 $rc:$(head -c 300 "$S/$out.err")"
  elif grep -q -i -E "not seeing messages|insufficient permissions|permission denied" "$S/$out.err"; then miss "$out" "权限不够:$(head -c 300 "$S/$out.err")"
  elif [ ! -s "$S/$out" ] && [ -s "$S/$out.err" ]; then miss "$out" "没有输出:$(head -c 300 "$S/$out.err")"; fi
  rm -f "$S/$out.err"
}
# 文件拷进来(不在就记缺)
take() { src="$ROOT$1"; dst="$S/$2"; if [ -r "$src" ]; then mkdir -p "$(dirname "$dst")"; cp -p "$src" "$dst"; else miss "$2" "读不到 $1"; fi; }

# ---- 钟
date +%s.%N > "$S/clock/$ROLE.epoch"
run "clock/$ROLE.chrony.txt" chronyc tracking
run "clock/$ROLE.timedatectl.txt" timedatectl

# ---- 日志(按这台机器自己的钟)
for u in $UNITS; do
  run "$L/$u.log" journalctl -u "$u.service" --since "@$SINCE" --until "@$UNTIL" --no-pager -o short-iso-precise
  # SF7(开发阶段 4):一条日志都没有(空、或只有 journal 的「-- No entries --」这类说明行)不算拿到 ——
  # 服务没跑、日志被轮转掉、或者 journal 丢了(12-03 重启后就是这样),都要记缺,不能报「齐」
  if [ -f "$S/$L/$u.log" ] && ! grep -q -v -E '^(-- |$)' "$S/$L/$u.log"; then
    miss "$L/$u.log" "这段时间一条日志都没有(服务没跑、日志被轮转掉或丢了)"
  fi
done
run "$L/kernel.log" journalctl -k --since "@$SINCE" --until "@$UNTIL" --no-pager -o short-iso-precise
run "$L/boots.txt" journalctl --list-boots --no-pager

# ---- 版本、服务状态、机器
run "$V/uname.txt" uname -a
run "$V/uptime.txt" uptime
run "$V/df.txt" df -h
run "$V/free.txt" free -m
run "$V/units.txt" systemctl list-units --all --no-pager --plain "nexwar*"
for u in $UNITS; do
  run "$V/unit-$u.txt" systemctl show "$u.service" -p ActiveState -p SubState -p NRestarts -p ActiveEnterTimestamp -p ExecMainStartTimestamp -p ExecMainStatus -p FragmentPath
done
if [ -e "$ROOT/opt/nexwar/current" ]; then readlink -f "$ROOT/opt/nexwar/current" > "$S/$V/current.txt"; fi
if [ -e "$ROOT/opt/nexwar/superlio/current" ]; then readlink -f "$ROOT/opt/nexwar/superlio/current" > "$S/$V/superlio.txt"; fi
for f in "$ROOT"/opt/nexwar/current/VERSION* "$ROOT"/opt/nexwar/current/BUILD* "$ROOT"/opt/nexwar_site/VERSION*; do
  [ -f "$f" ] && cp -p "$f" "$S/$V/$(basename "$f")"
done
if command -v dpkg-query >/dev/null 2>&1; then dpkg-query -W -f '${Package}\t${Version}\n' 'ros-humble-*' 'mosquitto*' 'tailscale*' > "$S/$V/packages.tsv" 2>/dev/null || true; fi

# ---- 配置(不拿 tls/、*.key、令牌、bind/;值在这里打码)
for f in "$ROOT"/etc/nexwar/*.json "$ROOT"/etc/nexwar/*.yaml "$ROOT"/etc/nexwar/env "$ROOT"/etc/nexwar_ops.json; do
  [ -f "$f" ] || continue
  b=$(basename "$f")
  case "$b" in *.key|*token*|*secret*|*.pem) continue;; esac
  cp -p "$f" "$S/$C/$b"
done
for d in "$ROOT/tmp/nexwar_localizer" "$ROOT/run/nexwar_localizer"; do
  for f in "$d"/*.yaml; do [ -f "$f" ] && mkdir -p "$S/$C/localizer" && cp -p "$f" "$S/$C/localizer/"; done
done
for f in "$ROOT"/var/lib/nexwar/agent/*.json; do [ -f "$f" ] && mkdir -p "$S/$C/agent-state" && cp -p "$f" "$S/$C/agent-state/"; done
for f in "$ROOT"/var/lib/nexwar_site/site.json "$ROOT"/var/lib/nexwar_site/settings.json; do [ -f "$f" ] && cp -p "$f" "$S/$C/"; done

# ---- 网络
run "$N/ip-addr.txt" ip -s addr
run "$N/ip-route.txt" ip route
if [ -d /sys/class/net/wlan0 ]; then run "$N/wlan0.txt" iw dev wlan0 link; fi
run "$N/tailscale-status.json" tailscale status --json
run "$N/tailscale-netcheck.txt" tailscale netcheck
if command -v nmcli >/dev/null 2>&1; then nmcli -t dev > "$S/$N/nmcli.txt" 2>/dev/null || true; fi

# ---- 地图(机器人):小文件;要点云才带 pcd
MAPS="$ROOT/var/lib/nexwar/agent/maps"
if [ -d "$MAPS" ]; then
  ( cd "$MAPS" && find . -type f \( -name '*.json' -o -name '*.yaml' -o -name '*.pgm' -o -name '*.pbm' -o -name '*.txt' \) -size -64M ) |
  while read -r f; do mkdir -p "$S/$M/$(dirname "$f")"; cp -p "$MAPS/$f" "$S/$M/$f"; done
  if [ "$WANT_PCD" = "1" ]; then
    ( cd "$MAPS" && find . -type f -name '*.pcd' ) | while read -r f; do mkdir -p "$S/$M/$(dirname "$f")"; cp -p "$MAPS/$f" "$S/$M/$f"; done
  fi
fi
SMAPS="$ROOT/var/lib/nexwar_site/maps"
if [ -d "$SMAPS" ]; then
  ( cd "$SMAPS" && find . -type f \( -name 'build.json' -o -name 'coverage.json' -o -name 'frames.json' -o -name 'manifest.json' -o -name 'geo.json' \) ) |
  while read -r f; do mkdir -p "$S/$M/$(dirname "$f")"; cp -p "$SMAPS/$f" "$S/$M/$f"; done
fi

# ---- 录包清单(拷包另外做)
for d in "$ROOT/var/lib/nexwar/agent/mapbags" "$ROOT/var/lib/nexwar/outbox/bags"; do
  [ -d "$d" ] || continue
  for b in "$d"/*; do
    [ -e "$b" ] || continue
    printf '%s\t%s\t%s\n' "${b#$ROOT}" "$(du -sb "$b" | cut -f1)" "$(stat -c %Y "$b")" >> "$S/raw_bags/$ROLE/bags.tsv"
    [ -f "$b/metadata.yaml" ] && mkdir -p "$S/raw_bags/$ROLE/$(basename "$b")" && cp -p "$b/metadata.yaml" "$S/raw_bags/$ROLE/$(basename "$b")/"
  done
done

# ---- 打码(机密不离开这台机器)。只认「整段」的键名(api_key、token、wifi_psk),不碰 keyframes 这种
K='(pin|pass|passwd|password|key|token|secret|psk)'
LOGV='s/(^|[^[:alnum:]])(bearer[[:space:]]+|authorization:[[:space:]]*basic[[:space:]]+|token[=:][[:space:]]*|password[=:][[:space:]]*|passwd[=:][[:space:]]*|pwd[=:][[:space:]]*|pass[=:][[:space:]]*|secret[=:][[:space:]]*|psk[=:][[:space:]]*|pin[=:][[:space:]]*)[^[:space:]"&]+/\1\2***/Ig'
# SF7(开发阶段 4):URL 里带的账号密码(rtsp://用户:口令@主机,热像 RTSP 就是这样)在哪种文件里都打码
URLC='s#([[:alpha:]][[:alnum:]+.-]*://)[^/@[:space:]"'"'"':]+:[^/@[:space:]"'"'"']+@#\1***:***@#g'
# DEV-42:JSON 转义了斜杠的(rtsp:\/\/用户:口令@)、百分号编码的(rtsp%3A%2F%2F用户%3A口令%40)也打
URLE='s#(:\\/\\/)[^/@[:space:]"'"'"'\\:]+:[^/@[:space:]"'"'"'\\]+@#\1***:***@#g'
URLP='s#(%3A%2F%2F)[^%[:space:]"'"'"'&/]+%3A[^[:space:]"'"'"'&/]+%40#\1***%3A***%40#Ig'
# 日志里夹着的 JSON(「"password": "…"」)跟 JSON 文件一样打
JSTR="s/(\"([[:alnum:]]*[_.-])?$K([_.-][[:alnum:]_.-]*)?\"[[:space:]]*:[[:space:]]*)\"[^\"]*\"/\1\"***\"/Ig"
red() { find "$S" -type f \( "$@" \) -print0 | xargs -0 -r sed -i -E "${SEDARGS[@]}"; }
# D58 SF7:所有文本文件都打 —— Basic / Bearer 认证、PEM 私钥块(整块)、自由文本里的 PIN
BASIC='s/\b(basic|bearer)[[:space:]]+[A-Za-z0-9+\/=._~-]{4,}/\1 ***/Ig'
PINF='s/\b(pin|passcode)([[:space:]]+(code|is|number))?[[:space:]]*[:=]?[[:space:]]+[^[:space:]"&,;]+/\1\2 ***/Ig'
PEMB='/-----BEGIN [A-Z ]*PRIVATE KEY-----/,/-----END [A-Z ]*PRIVATE KEY-----/{/-----(BEGIN|END) /!s/.*/***/}'
SEDARGS=(-e "$BASIC" -e "$PINF" -e "$PEMB"); red -name '*.log' -o -name '*.txt' -o -name '*.json' -o -name '*.yaml' -o -name '*.yml' -o -name 'env*'
# 收集范围之外的文本(按名字分不到上面任何一类的,如 .conf / .ini / env2):也按通用的「键 = 值」、URL 打
SEDARGS=(-e "$URLC" -e "$URLE" -e "$URLP" -e "$BASIC" -e "$PINF" -e "$PEMB" -e "$LOGV" -e "s/^([[:space:]]*([[:alnum:]]*[_.-])?$K([_.-][[:alnum:]_.-]*)?[[:space:]]*[=:][[:space:]]*).+/\1***/I")
red ! -name '*.log' ! -name '*.txt' ! -name '*.json' ! -name '*.yaml' ! -name '*.yml' ! -name 'env' ! -name '*.pcd' ! -name '*.pgm' ! -name '*.pbm' ! -name '*.mm' ! -name '*.db3' ! -name '*.mcap' ! -name '*.gz'
# 按结构再打一遍(JSON:秘密键下任何类型的值、下一行的值、数组;中性键 value 旁边 type 是秘密类的;
# YAML:秘密键下的列表 / 块)。没有 python3 或解析不了:记一条残留 → 整包不可外发(不靠猜)
mkdir -p "$S/redaction"
if command -v python3 >/dev/null 2>&1; then
  python3 - "$S" "$K" <<'PY' >> "$S/redaction/${ROLE:-x}.structural.residue.tsv" 2>/dev/null || printf '%s\t0\tstructural_failed\n' "-" >> "$S/redaction/${ROLE:-x}.structural.residue.tsv"
import json, os, re, sys
root, k = sys.argv[1], sys.argv[2]
KEY = re.compile(r"(^|[_.-])" + k + r"s?($|[_.-])", re.I)
WORD = re.compile(r"^" + k + r"$", re.I)
def walk(o):
    if isinstance(o, dict):
        sens = any(isinstance(v, str) and WORD.match(v) for v in o.values())
        return {kk: ("***" if KEY.search(kk) or (sens and kk.lower() in ("value", "data", "val"))
                     else walk(v)) for kk, v in o.items()}
    if isinstance(o, list):
        return [walk(v) for v in o]
    return o
for d, _, fs in os.walk(root):
    if os.path.basename(d) == "redaction":
        continue
    for f in fs:
        p = os.path.join(d, f)
        rel = os.path.relpath(p, root)
        if f.endswith(".json"):
            raw = ""
            try:
                with open(p, encoding="utf-8", errors="replace") as fh:
                    raw = fh.read()
                if not raw.strip():
                    continue
                o = json.loads(raw)
            except (OSError, ValueError):
                # 不是 JSON(命令失败的说明之类):里面有秘密类字样才算没法可靠打码
                if not raw or re.search(k, raw, re.I):
                    print(f"{rel}\t0\tjson_unparsed")
                continue
            with open(p, "w", encoding="utf-8") as fh:
                json.dump(walk(o), fh, ensure_ascii=False, indent=1)
        elif f.endswith((".yaml", ".yml")):
            try:
                lines = open(p, encoding="utf-8").read().split("\n")
            except (OSError, ValueError):
                print(f"{rel}\t0\tyaml_unreadable")
                continue
            out, ind = [], None
            for ln in lines:
                cur = len(ln) - len(ln.lstrip(" "))
                if ind is not None and ln.strip() and (cur > ind or (cur == ind and ln.lstrip().startswith("- "))):
                    out.append(" " * cur + ("- ***" if ln.lstrip().startswith("- ") else "***"))
                    continue
                ind = None
                m = re.match(r"^(\s*)([^#:\s][^:]*):\s*$", ln)
                if m and KEY.search(m.group(2).strip().strip("\"'")):
                    ind = len(m.group(1))
                out.append(ln)
            open(p, "w", encoding="utf-8").write("\n".join(out))
PY
else
  printf '%s\t0\tstructural_unavailable\n' "-" >> "$S/redaction/${ROLE:-x}.structural.residue.tsv"
fi
SEDARGS=(-e "$URLC" -e "$URLE" -e "$URLP" -e "$JSTR" -e "$LOGV" -e 's/\b([0-9a-fA-F]{8})[0-9a-fA-F]{16,}\b/\1…/g'); red -name '*.log' -o -name '*.txt'
# JSON:字符串值、以及不带引号的数字值(SF7:数字 PIN)都打
SEDARGS=(-e "$URLC" -e "$URLE" -e "$URLP" -e "s/(\"([[:alnum:]]*[_.-])?$K([_.-][[:alnum:]_.-]*)?\"[[:space:]]*:[[:space:]]*)\"[^\"]*\"/\1\"***\"/Ig" -e "s/(\"([[:alnum:]]*[_.-])?$K([_.-][[:alnum:]_.-]*)?\"[[:space:]]*:[[:space:]]*)-?[0-9][^,}[:space:]]*/\1\"***\"/Ig" -e "$LOGV"); red -name '*.json'
SEDARGS=(-e "$URLC" -e "$URLE" -e "$URLP" -e "s/^([[:space:]]*([[:alnum:]]*[_.-])?$K([_.-][[:alnum:]_.-]*)?:[[:space:]]+)[^[:space:]#].*/\1***/Ig" -e "$LOGV"); red -name '*.yaml' -o -name '*.yml'
SEDARGS=(-e "$URLC" -e "$URLE" -e "$URLP" -e 's/^([^#=[:space:]]*(PIN|PASS|KEY|TOKEN|SECRET|PSK)[^=]*=).*/\1***/I'); red -name 'env'
# DEV-42 SF7:打完码再核一遍 —— 这台机器上已知的机密值(env 里 PIN/PASS/KEY/TOKEN/SECRET/PSK 的值、
# /etc/nexwar/*.json 里这类键的字符串值,4 个字以上)还出现在哪个文件哪一行。只记文件名和行号,不记值;
# 桌面那头有一条就整包标「不可外发」。值清单放在包外的临时文件,用完删
VALS=$(mktemp "${TMPDIR:-/tmp}/nexwar-ev-v.XXXXXX") || exit 3
trap 'rm -rf "$S" "$VALS"' EXIT
{
  [ -r "$ROOT/etc/nexwar/env" ] && grep -h -i -E '^[^#=[:space:]]*(PIN|PASS|KEY|TOKEN|SECRET|PSK)[^=]*=' "$ROOT/etc/nexwar/env" | cut -d= -f2- | sed -E "s/^[\"']//; s/[\"']$//"
  for j in "$ROOT"/etc/nexwar/*.json; do
    [ -r "$j" ] && grep -h -o -i -E "\"[^\"]*$K[^\"]*\"[[:space:]]*:[[:space:]]*\"[^\"]+\"" "$j" | sed -E 's/.*:[[:space:]]*"([^"]*)"$/\1/'
  done
} 2>/dev/null | awk 'length($0) >= 4' | sort -u > "$VALS"
mkdir -p "$S/redaction"
if [ -s "$VALS" ]; then
  grep -r -n -F -f "$VALS" "$S" 2>/dev/null | cut -d: -f1,2 | while IFS=: read -r f n; do
    printf '%s\t%s\tknown_secret_value\n' "${f#$S/}" "$n"
  done > "$S/redaction/$ROLE.residue.tsv"
fi
date +%s.%N > "$S/clock/$ROLE.done"
tar -C "$S" -czf - .
