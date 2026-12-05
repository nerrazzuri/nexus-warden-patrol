#!/usr/bin/env bash
# Orin 磁盘**只读**盘点(用户 12-05 决定「Orin 磁盘 99%」:P0,先只读盘点,不自动清理)。
#
# 在笔记本上跑,经 ssh 对 Orin 只读:不 sudo、不删、不改。按用户的六类分好,每一项标「可清候选 /
# 禁止」;**候选也不删** —— 清哪些、删之前怎么备份核哈希,由用户看清单逐项批准。
# 输出 runs/field-logs/disk-inventory-<时刻>.txt(人看)和同名 .raw(远端原始输出)。
#
#   tools/robot_disk_inventory.sh                  # 默认 robot@192.168.168.100
#   ORIN=robot@<ip> tools/robot_disk_inventory.sh
set -uo pipefail
ORIN=${ORIN:-robot@192.168.168.100}
STAMP=$(date +%m%d-%H%M%S)
OUT=${OUT:-runs/field-logs/disk-inventory-$STAMP.txt}
mkdir -p "$(dirname "$OUT")"
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=5 "$ORIN")
exec > >(tee "$OUT") 2>&1
echo "##### Orin 磁盘只读盘点 $(date -Is) 笔记本=$(hostname) 目标=$ORIN"
"${SSH[@]}" true || { echo "FAIL ssh 连不上 $ORIN"; exit 2; }

"${SSH[@]}" 'bash -s' <<'REMOTE' | tee "${OUT%.txt}.raw"
sec() { echo; echo "===== $* ====="; }
# du 读不到的(没权限)照记,不 sudo
d() { du -sxB1M "$@" 2>/dev/null; }
sec "总览"; df -h --output=target,size,used,avail,pcent / /opt /var /home /tmp 2>/dev/null | sort -u
sec "根下一级(MB)"; d /* | sort -n | tail -15
sec "/opt/nexwar(版本槽:current 和上一版禁止)"
  echo "current -> $(readlink -f /opt/nexwar/current 2>/dev/null)"
  echo "previous -> $(readlink -f /opt/nexwar/previous 2>/dev/null)"
  for x in /opt/nexwar/releases/* /opt/nexwar/superlio/*; do [ -e "$x" ] && echo "$(d "$x" | cut -f1)	$x"; done
sec "/var/lib/nexwar(数据根:地图、数据库、证书禁止，录包看有没有备份)"
  d /var/lib/nexwar/* /var/lib/nexwar/agent/* 2>/dev/null | sort -n | tail -25
sec "录包(找所有 rosbag2 目录:metadata.yaml 所在目录)"
  find / -xdev -name metadata.yaml -path "*" 2>/dev/null | while read -r m; do
    b=$(dirname "$m"); echo "$(d "$b" | cut -f1)	$(stat -c %y "$b" | cut -c1-16)	$b"; done | sort -n | tail -40
sec "家目录(MB)"
  for h in /home/*; do d "$h"/* "$h"/.[!.]* 2>/dev/null; done | sort -n | tail -30
sec "可再生缓存(候选)"
  d /home/*/.cache /root/.cache /var/cache/apt /var/cache/* /home/*/.ros/log /root/.ros/log \
    /home/*/.colcon /tmp /var/tmp 2>/dev/null | sort -n | tail -20
sec "系统日志"
  journalctl --disk-usage 2>/dev/null; d /var/log/* | sort -n | tail -8
sec "核心转储、旧内核、snap"
  d /var/crash /var/lib/systemd/coredump /var/lib/snapd 2>/dev/null
  ls /boot 2>/dev/null | grep -E "^(vmlinuz|Image|initrd)" | head
sec "大文件(>500 MB,任意位置)"
  find / -xdev -type f -size +500M -printf "%s\t%TY-%Tm-%Td\t%p\n" 2>/dev/null \
    | awk -F'\t' '{printf "%d\t%s\t%s\n", $1/1048576, $2, $3}' | sort -n | tail -30
sec "机器人本地 sha256 清单(核备份用，只算 >500 MB 的录包文件太慢,不算,只列)"
  echo "(按需在笔记本上对单个候选算:ssh … sha256sum <文件>)"
REMOTE

echo
echo "===== 分类规则(用户 12-05)====="
cat <<'RULES'
| 类别 | 处理 |
|---|---|
| 可再生缓存(~/.cache、apt 缓存、~/.ros/log、colcon 中间产物、/tmp) | 候选,确认后可清 |
| 已备份并核过 sha256 的历史录包 | 候选:先在笔记本 / OneDrive 核哈希 0 差异,用户批准后才删 |
| 确认无用的临时测试文件 | 候选,逐个确认 |
| 无关旧构建产物(旧 releases 槽,除 current 与上一版;旧 superlio 槽,除 current) | 候选 |
| 12-03 POC 原始证据(录包、日志、导出) | **禁止直接删** |
| 当前 build 39 及有效回滚版本 | **禁止** |
| 当前地图及原始建图数据 | **禁止直接删** |
| 配置、证书、数据库(/etc/nexwar、/var/lib/nexwar 下 *.db、keys、certs) | **禁止** |
| 认不出的文件 | **不动**,列出来问 |
目标:清后 ≥ 20% 空余,且 ≥ 实测新旧双槽安装所需(preflight 给出槽大小)。
RULES
echo "清单:$OUT;原始输出:${OUT%.txt}.raw。本脚本没有删任何东西。"
