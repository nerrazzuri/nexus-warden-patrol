#!/usr/bin/env bash
# 实验 A/B 双版本回放(Phase 6 P0):同一份用例清单、同一个录包库,先跑现场版本(build 39),再跑开发
# 分支,出对比报告。被测代码由 tools/loc_baseline.py 用 git archive 导出、子进程显式 PYTHONPATH 加载,
# 跑完核对加载的模块全在导出目录里(不会悄悄用到本机可编辑安装的那份)。
#
# **顺序跑,不并行**:Super-LIO 1 倍速回放,缺 CPU 会跑飞;别跟仿真、全量测试一起跑。
#
#   tools/loc_ab.sh runs/loc-ab/20261205            # A = 7ef68c0e(build 39),B = 当前 HEAD
#   A_REV=7ef68c0e B_REV=01a866a4 tools/loc_ab.sh runs/loc-ab/X
#
# 环境:PY = 装好依赖的 python(默认 python3);NEXWAR_BAG_STORE = 录包库(默认 ~/nexwar-bags)。
# NEXWAR_LOCBL_LIO_FROM=<另一次基线的 work 目录>:两版都复用那份 Super-LIO 输出(只比代码;Super-LIO
# 自己不确定,12-05 同一初值 8 遍落点有 4 种)。
set -euo pipefail
OUT=${1:?用法: tools/loc_ab.sh <输出目录>}
A_REV=${A_REV:-7ef68c0e}
B_REV=${B_REV:-$(git rev-parse --short=8 HEAD)}
PY=${PY:-python3}
HERE=$(cd "$(dirname "$0")" && pwd)
[ -e "$OUT" ] && { echo "$OUT 已存在:不覆盖" >&2; exit 2; }
# 实验 B 读写录包要 ROS(rosbag2_py);loc_baseline 只把 /opt/ros 那几段带进被测子进程
ROS_SETUP=${ROS_SETUP:-/opt/ros/humble/setup.bash}
# shellcheck disable=SC1090
[ -f "$ROS_SETUP" ] && { set +u; source "$ROS_SETUP"; set -u; }
mkdir -p "$OUT"
{
  echo "A_REV=$A_REV B_REV=$B_REV started=$(date -Is) host=$(hostname)"
  echo "manifest_sha256=$(sha256sum "$HERE/loc_baseline_cases.json" | cut -d' ' -f1)"
} > "$OUT/ab.txt"
"$PY" "$HERE/loc_baseline.py" run --rev "$A_REV" --label "A-build39-$A_REV" --out "$OUT/A" \
  --gate none --deployed-note "12-04 L0:Orin 上部署 7ef68c0e(VERSION 文件缺,按部署记录)" \
  | tee -a "$OUT/ab.txt"
"$PY" "$HERE/loc_baseline.py" run --rev "$B_REV" --label "B-dev-$B_REV" --out "$OUT/B" \
  --gate none | tee -a "$OUT/ab.txt"
"$PY" "$HERE/loc_baseline.py" report "$OUT/A" "$OUT/B" --out "$OUT/report.md" | tee -a "$OUT/ab.txt"
echo "finished=$(date -Is)" >> "$OUT/ab.txt"
