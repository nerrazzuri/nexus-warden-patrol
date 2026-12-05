#!/usr/bin/env bash
# 数据传输完整性**只读**快照(用户 12-05 P0:周一现场卡;只检查、记录,不改 sysctl / DDS / QoS,不重启、不部署)。
#
# 在笔记本上跑:笔记本本机、Orin、厂家板各拍一份,同一个目录。每组**开始前**拍一次 ``before``、**结束后**拍一次
# ``after``,再用 ``tools/field_transport_delta.py`` 算两次之间的增量(UDP 缓冲区错误、网卡丢包等)。
#
#   tools/field_transport_snapshot.sh before L1-A-P3-1-CAL
#   tools/field_transport_snapshot.sh after  L1-A-P3-1-CAL
#   tools/field_transport_snapshot.sh before L1-A-P3-1-CAL --hz   # 额外:Orin 上 10 s 测雷达 / IMU 频率
#
# 记什么:内核收发缓冲(rmem/wmem)、nstat 全部计数、ip -s link、ss -u -a -m、/dev/shm、CPU / 内存 / 盘 IO /
# 压力、相关进程(建图、定位、录包、zenoh、雷达)的 ROS 域 / RMW / localhost-only / DDS 或 zenoh 配置文件
# (路径 + sha256 + 内容)/ Super-LIO 参数文件(路径 + sha256 + 内容)、话题 QoS(``ros2 topic info -v``,不订阅)。
#
# 不做的:不 sudo;不导出完整环境变量(只取白名单里的几个键);命令行和配置里的 rtsp 地址、URL 里的账号密码、
# password / token / secret / key 等值一律打码。``--hz`` 会订一会儿点云(2.2 MB 一帧)加负载:**只在机器人
# 静止、安全、资源够的时候**加,10 秒。没有现成计数器的项写 UNKNOWN。
#
# 单机快照不是丢帧证据:DDS 配置值、UDP 全机计数都不能直接算成哪个进程丢了帧(用户 12-05)。逐帧的结论
# 用录包 + tools/lio_frame_match.py。
set -uo pipefail
LABEL=${1:?用法: field_transport_snapshot.sh before|after <组号> [--hz]}
GROUP=${2:?缺组号}
HZ=${3:-}
ORIN=${ORIN:-robot@192.168.168.100}
VENDOR=${VENDOR:-robot@192.168.234.1}
OUT=${OUT:-runs/field-logs/transport-$GROUP}
mkdir -p "$OUT"
STAMP=$(date +%m%d-%H%M%S)
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=5)

redact() {
  sed -E -e 's#rtsps?://[^[:space:]"'"'"']+#rtsp://<打码>#g' \
         -e 's#([a-zA-Z][a-zA-Z0-9+.-]*://)[^/@[:space:]]+@#\1<打码>@#g' \
         -e 's#((password|passwd|pass|pwd|token|secret|api[_-]?key|private[_-]?key)[^=:[:space:]]*[=:][[:space:]]*)[^[:space:],"'"'"']+#\1<打码>#Ig' \
         -e 's#(--?(password|passwd|pass|pwd|token|secret|api[_-]?key|private[_-]?key)[[:space:]]+)[^-[:space:]][^[:space:]]*#\1<打码>#Ig'
}

REMOTE=$(cat <<'REMOTE'
HZ="$1"
sec() { echo; echo "===== $* ====="; }
echo "##### $(hostname) $(date -Is) mono=$(cut -d' ' -f1 /proc/uptime)"
sec "sysctl"
for k in net.core.rmem_max net.core.rmem_default net.core.wmem_max net.core.wmem_default \
         net.core.netdev_max_backlog net.ipv4.udp_mem net.ipv4.udp_rmem_min net.ipv4.udp_wmem_min \
         net.ipv4.ipfrag_high_thresh net.ipv4.ipfrag_time; do
  echo "$k = $(cat /proc/sys/$(echo $k | tr . /) 2>/dev/null || echo UNKNOWN)"; done
sec "nstat"; nstat -az 2>/dev/null || echo "UNKNOWN(没有 nstat)"
sec "ip-json"; ip -j -s link 2>/dev/null || echo "[]"
sec "ip-s-link"; ip -s link 2>/dev/null
sec "ss-udp"; ss -u -a -m -n 2>/dev/null
sec "shm"; df -h /dev/shm 2>/dev/null; echo "条目 $(ls /dev/shm 2>/dev/null | wc -l)  合计 $(du -sh /dev/shm 2>/dev/null | cut -f1)"
  ls /dev/shm 2>/dev/null | sed -E 's/[0-9a-f]{8,}/#/g' | sort | uniq -c | sort -rn | head -10
sec "资源"
  uptime; free -m; nproc
  for p in cpu io memory; do echo "pressure.$p: $(head -1 /proc/pressure/$p 2>/dev/null || echo UNKNOWN)"; done
  vmstat 1 3 2>/dev/null | tail -3
  (command -v iostat >/dev/null && iostat -dx 1 2 | tail -n +4) || { echo "(没有 iostat,原始 diskstats)"; grep -E " (nvme|mmcblk|sd)[a-z0-9]+ " /proc/diskstats; }
  command -v tegrastats >/dev/null && timeout 3 tegrastats --interval 1000 2>/dev/null | tail -2
  top -bn1 -o %CPU 2>/dev/null | sed -n 7,22p
sec "进程"
PAT='super_lio|relocation_node|nexwar_localizer|nexwar_loc|superlio|mola|ros2 bag|rosbag2|livemap|nexwar_agent|zenohd|rmw_zenohd|lidar|rslidar|airy|imu_driver|robot_remote|nexwar_nav2'
KEYS='ROS_DOMAIN_ID|RMW_IMPLEMENTATION|ROS_LOCALHOST_ONLY|ROS_AUTOMATIC_DISCOVERY_RANGE|FASTRTPS_DEFAULT_PROFILES_FILE|FASTDDS_DEFAULT_PROFILES_FILE|RMW_FASTRTPS_USE_QOS_FROM_XML|CYCLONEDDS_URI|ZENOH_ROUTER_CONFIG_URI|ZENOH_SESSION_CONFIG_URI|ZENOH_CONFIG_OVERRIDE|NEXWAR_LOC_ARGS|NEXWAR_SUPERLIO_ROOT|NEXWAR_LOC_ROS_DOMAIN|NEXWAR_LOC_RMW'
CFGS=""  # 只在内存里攒(Orin 盘 99%,不往盘上写)
while read -r pid user ni cpu mem et args; do
  [ -n "$pid" ] || continue
  echo "--- pid=$pid user=$user ni=$ni cpu=$cpu% mem=$mem% 已跑=${et}s"
  echo "    命令: ${args:0:400}"
  if [ -r /proc/$pid/environ ]; then
    tr '\0' '\n' < /proc/$pid/environ | grep -E "^($KEYS)=" | sed 's/^/    env: /'
    CFGS="$CFGS $(tr '\0' '\n' < /proc/$pid/environ | grep -E "^(FASTRTPS_DEFAULT_PROFILES_FILE|FASTDDS_DEFAULT_PROFILES_FILE|CYCLONEDDS_URI|ZENOH_ROUTER_CONFIG_URI|ZENOH_SESSION_CONFIG_URI)=" | cut -d= -f2- | tr '\n' ' ')"
  else
    echo "    env: UNKNOWN(读不到 /proc/$pid/environ,不 sudo)"
  fi
  CFGS="$CFGS $(echo "$args" | grep -oE -- "--params-file[= ][^ ]+|params_file:=[^ ]+|-c [^ ]+\.ya?ml|--config[= ][^ ]+" | sed -E 's/^(--params-file[= ]|params_file:=|-c |--config[= ])//' | tr '\n' ' ')"
done < <(ps -eo pid=,user=,ni=,pcpu=,pmem=,etimes=,args= | grep -E "$PAT" | grep -v -E "grep|ps -eo")
sec "配置文件(DDS / zenoh / Super-LIO 参数，路径 + sha256 + 内容)"
for f in $(echo $CFGS | tr ' ' '\n' | sed 's#^file://##' | sort -u) /etc/nexwar/superlio.yaml /etc/nexwar/env; do
  [ -f "$f" ] || { echo "$f: 不存在"; continue; }
  echo "--- $f sha256=$(sha256sum "$f" 2>/dev/null | cut -c1-16) 大小=$(stat -c %s "$f")"
  if [ "$f" = /etc/nexwar/env ]; then grep -E "^(NEXWAR_LOC_|LOCALIZER|NAV|OBSTACLES|GUARD_BAND|NEXWAR_NAV2_DDS|ROS_|RMW_)" "$f"
  elif [ "$(stat -c %s "$f")" -le 20000 ]; then cat "$f"; else echo "(太大,只记哈希)"; fi
done
sec "话题 QoS(ros2 topic info -v,不订阅，用定位器的域和 RMW)"
if [ -f /opt/ros/humble/setup.bash ]; then
  E=$(ps -eo pid=,args= | grep -E "nexwar_localizer.main|relocation_node|super_lio" | grep -v grep | head -1 | awk '{print $1}')
  DOM=$(tr '\0' '\n' < /proc/$E/environ 2>/dev/null | grep ^ROS_DOMAIN_ID= | cut -d= -f2); RMW=$(tr '\0' '\n' < /proc/$E/environ 2>/dev/null | grep ^RMW_IMPLEMENTATION= | cut -d= -f2)
  if [ -n "$DOM" ]; then
    echo "域=$DOM RMW=${RMW:-默认}"
    ( set +u; . /opt/ros/humble/setup.bash; export ROS_DOMAIN_ID=$DOM; [ -n "$RMW" ] && export RMW_IMPLEMENTATION=$RMW
      for t in /front_lidar /front_lidar/imu /rear_lidar /nexwar_loc/lio/odom; do
        echo "-- $t"; timeout 20 ros2 topic info -v --no-daemon "$t" 2>&1 | grep -E "Node name|Topic type|Endpoint type|Reliability|History|Durability|Count|Publisher count|Subscription count" | head -40; done
      if [ "$HZ" = "--hz" ]; then
        for t in /front_lidar /front_lidar/imu; do echo "-- hz $t(10 s)"; timeout 12 ros2 topic hz --window 100 "$t" 2>&1 | tail -4; done
      fi )
  else echo "UNKNOWN(找不到定位器进程或读不到它的环境)"; fi
else echo "UNKNOWN(这台没有 ROS)"; fi
sec "发布 / 接收 / 处理计数"
echo "UNKNOWN:build 39 没有现成的逐帧计数器。逐帧用录包 + tools/lio_frame_match.py(雷达帧 ↔ Super-LIO 位姿)。"
REMOTE
)

snap() { # 名字 命令...
  local name=$1; shift
  echo "拍 $name …"
  "$@" bash -s -- "$HZ" <<<"$REMOTE" 2>&1 | redact > "$OUT/$LABEL-$STAMP-$name.txt"
  echo "  → $OUT/$LABEL-$STAMP-$name.txt ($(wc -l < "$OUT/$LABEL-$STAMP-$name.txt") 行)"
}
snap laptop env
[ -n "${ONLY_LOCAL:-}" ] && { echo "ONLY_LOCAL:只拍本机(台式机自测用,不连机器人)"; exit 0; }
"${SSH[@]}" "$ORIN" true 2>/dev/null && snap orin "${SSH[@]}" "$ORIN" || echo "Orin 连不上:UNKNOWN" | tee "$OUT/$LABEL-$STAMP-orin.txt"
"${SSH[@]}" "$VENDOR" true 2>/dev/null && snap vendor "${SSH[@]}" "$VENDOR" || echo "厂家板连不上:UNKNOWN" | tee "$OUT/$LABEL-$STAMP-vendor.txt"
echo "完成。没有改任何设置。增量:python3 tools/field_transport_delta.py $OUT"
