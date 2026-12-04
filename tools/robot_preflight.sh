#!/usr/bin/env bash
# 新版本上机**之前**的只读检查(Phase 6 P0「部署、备份、回滚工具:只准备,不执行」)。
#
# 在笔记本上跑,经 ssh 对 Orin 只读:不 sudo、不写盘、不停服务、不装任何东西。输出存
# runs/field-logs/preflight-<时刻>.txt,末尾给出「能不能装」的判断和要照抄的装 / 切 / 回滚命令
# (**本脚本不执行它们**;装新版本要用户另行批准)。
#
#   tools/robot_preflight.sh                       # 默认 robot@192.168.168.100
#   ORIN=robot@<ip> MIN_FREE_GB=4 tools/robot_preflight.sh
set -uo pipefail
ORIN=${ORIN:-robot@192.168.168.100}
MIN_FREE_GB=${MIN_FREE_GB:-4}          # 一个发布槽(代码 + 独立 venv)约 1–2 GB,留余量
OUT=${OUT:-runs/field-logs/preflight-$(date +%m%d-%H%M%S).txt}
mkdir -p "$(dirname "$OUT")"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=5 "$ORIN")
exec > >(tee "$OUT") 2>&1
echo "##### 上机前只读检查 $(date -Is) 笔记本=$(hostname) 目标=$ORIN"
"${SSH[@]}" true || { echo "FAIL ssh 连不上 $ORIN(免密?网络?)"; exit 2; }

# 远端只读脚本。任何一项读不到都照写,不中断。
"${SSH[@]}" 'bash -s' <<'REMOTE'
sec() { echo; echo "===== $* ====="; }
sec 时钟;           date -Is; timedatectl 2>/dev/null | grep -E "synchronized|NTP service"
sec 当前版本;       readlink -f /opt/nexwar/current; cat /opt/nexwar/current/release.json 2>/dev/null | head -20
sec 已有发布槽;     for d in /opt/nexwar/releases/*/; do printf "%s  " "$(du -sh "$d" 2>/dev/null | cut -f1)"; echo "$d"; done
sec 磁盘;           df -BG --output=target,size,used,avail,pcent / /opt /var /var/lib/nexwar 2>/dev/null | sort -u
sec 数据根大头;     du -sh /var/lib/nexwar/* 2>/dev/null | sort -h | tail -8
sec 日志是否落盘;   ls -d /var/log/journal 2>/dev/null || echo "没有 /var/log/journal → journald 只在内存,重启就没(12-03 就是这样)"
                    grep -h "^Storage" /etc/systemd/journald.conf /etc/systemd/journald.conf.d/*.conf 2>/dev/null
sec 服务;           for u in nexwar_agent nexwar_sidecar nexwar_localizer nexwar_nav2 nexwar_obstacles nexwar_ops; do
                      printf "%-20s %s\n" "$u" "$(systemctl is-active $u 2>/dev/null)"; done
sec 开关;           grep -hoE "^NEXWAR_(LOCALIZER|NAV|OBSTACLES|GUARD_BAND|AUTONOMY)=[A-Za-z0-9_]+" /etc/nexwar/env 2>/dev/null
sec 地图与状态;     ls /var/lib/nexwar/agent/maps/main/ 2>/dev/null; ls -l /var/lib/nexwar/agent/*.json 2>/dev/null | awk '{print $5, $6, $7, $8, $9}'
sec 控制权(旁路最后一次心跳); journalctl -u nexwar_sidecar -n 400 --no-pager -o cat 2>/dev/null | grep "心跳" | tail -1
REMOTE

echo
echo "===== 判断 ====="
FREE=$("${SSH[@]}" "df -BG --output=avail /opt | tail -1 | tr -dc 0-9")
CUR=$("${SSH[@]}" "basename \"\$(readlink -f /opt/nexwar/current)\"")
NSLOT=$("${SSH[@]}" "ls -d /opt/nexwar/releases/*/ 2>/dev/null | wc -l")
ok=1
if [ -z "$FREE" ] || [ "$FREE" -lt "$MIN_FREE_GB" ]; then
  echo "FAIL /opt 只剩 ${FREE:-?} GB(要 ≥ ${MIN_FREE_GB}):先清理(清哪些用户定),现在不能装"; ok=0
else
  echo "ok   /opt 剩 ${FREE} GB"
fi
echo "当前槽(回滚目标)= $CUR;共 $NSLOT 个槽"
[ "$ok" = 1 ] && echo "RESULT 可以装(仍要用户批准)" || echo "RESULT 不能装"
cat <<EOF

===== 照抄用的命令(本脚本不执行;每一步都要用户批准,装之前先跑 tools/robot_backup_pull.sh) =====
# 1 装到新槽(不切换,不影响正在跑的 $CUR):
#   scp -r <签名发布包目录> $ORIN:/tmp/rel && ssh $ORIN 'sudo bash /tmp/rel/deploy/install.sh /tmp/rel'
# 0 看局面(装着哪几版、跑的哪版、有没有在途升级):
#   ssh $ORIN 'sudo /opt/nexwar/current/venv/bin/python -m nexwar_patrol.cli release list'
# 2 切换(停代理 → 改 current 链 → 起代理;静止、机器人趴下时做):
#   ssh $ORIN 'sudo -u robot /opt/nexwar/current/venv/bin/python -m nexwar_patrol.cli release activate <新槽名>'
# 3 回滚(切回 $CUR;数据根 /var/lib/nexwar 升级回滚都不碰),然后重启代理才生效(装机清单 §五):
#   ssh $ORIN 'sudo -u robot /opt/nexwar/current/venv/bin/python -m nexwar_patrol.cli release rollback \
#              && sudo systemctl restart nexwar_agent'
#   新版起不来时开机守卫数够次数也会自己退回上一版(站点出告警)。
# 4 回滚后核对:再跑一遍本脚本,「当前版本」应回到 $CUR;tools/field_control_watch.py 控制权 OK;
#   备份目录里的 SHA256SUMS 对一遍地图和状态文件。
EOF
echo "(结果存 $OUT)"
