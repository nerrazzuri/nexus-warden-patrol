#!/bin/bash
# D84 / W1 一次运行(回放构建 d84-ws;独立 ROS 域;不碰生产、不碰机器人)。**只在所有者批准的窗口里跑。**
#
# 环境变量(一组只动一个因素):
#   RUN=E1-rel-d20-1  输出子目录名(必填)
#   RATE=1.0          播放倍速(E2)
#   LIDAR_REL=false   引擎雷达订阅可靠性(E1 因素 A)
#   LIDAR_DEPTH=20    引擎雷达订阅队列深度(E1 因素 B)
#   CPUSET=           空 = 原设;例如 "20-23" = 播放器 + 引擎 + 记录器绑到这 4 个核(E3)
#   LOCKSTEP=0        1 = E4 顺序 / 时戳不变、等引擎消费完再发下一帧
#   WARM=0            1 = E5 先热身:ICP 收敛后再开始播计时窗口(T0 往前挪 WARM_S 秒先喂)
#   T0=330 DUR=60     录包窗口(秒,相对录包开头)
#   PRIOR=            先验 reloc.yaml(必填;单位要先核过:弧度)
#
# 停的方式:只按这里记下的 PID 停(先 INT,后 KILL);负载采样器写 STOP 就提前停。
set -euo pipefail
: "${RUN:?}" "${PRIOR:?}"
RATE=${RATE:-1.0} LIDAR_REL=${LIDAR_REL:-false} LIDAR_DEPTH=${LIDAR_DEPTH:-20}
CPUSET=${CPUSET:-} LOCKSTEP=${LOCKSTEP:-0} WARM=${WARM:-0} WARM_S=${WARM_S:-15}
T0=${T0:-330} DUR=${DUR:-60}
WS=/media/liang/E/navbench-wt/d84-ws
DB=/media/liang/E/navbench-wt/bagviews/nav-20261203-145355/nav-20261203-145355_0.db3
O=/media/liang/E/navbench-wt/d84-runs/$RUN
TOOLS=$(cd "$(dirname "$0")" && pwd)
[ -e "$O" ] && { echo "已有 $O,不覆盖" >&2; exit 2; }
mkdir -p "$O"
cp "$PRIOR" "$O/reloc.yaml"
# 环境 + 记录
set +u; . /opt/ros/humble/setup.bash; . $WS/install/setup.bash; set -u
export ROS_DOMAIN_ID=84 ROS_LOCALHOST_ONLY=1 RMW_IMPLEMENTATION=rmw_fastrtps_cpp OPENBLAS_NUM_THREADS=1
TS=$T0; [ "$WARM" = 1 ] && TS=$(python3 -c "print($T0-$WARM_S)")
PDUR=$(python3 -c "print($DUR+($T0-$TS))")
cat > "$O/run.json" <<J
{"run":"$RUN","rate":$RATE,"lidar_reliable":$LIDAR_REL,"lidar_depth":$LIDAR_DEPTH,
 "cpuset":"$CPUSET","lockstep":$LOCKSTEP,"warm":$WARM,"t0":$T0,"play_t0":$TS,"dur":$DUR,
 "git":"$(git -C "$TOOLS" rev-parse HEAD)","liblio_sha256":"$(sha256sum $WS/install/super_lio/lib/liblio.so | cut -c1-64)",
 "start_utc":"$(date -u +%FT%T.%NZ)"}
J
TASKSET=(); [ -n "$CPUSET" ] && TASKSET=(taskset -c "$CPUSET")
python3 "$TOOLS/../d84_load_sampler.py" "$O/load.jsonl" "$O/STOP" --disk /media/liang/E &
LOAD=$!
cd $WS/src/Super-LIO
"${TASKSET[@]}" ros2 run super_lio relocation_node --ros-args --params-file "$O/reloc.yaml" \
  -p lio.ros.lidar_topic:=/front_lidar -p lio.ros.imu_topic:=/front_lidar/imu \
  -p lio.nexwar.src_ident:=true -p lio.nexwar.lidar_reliable:=$LIDAR_REL \
  -p lio.nexwar.lidar_depth:=$LIDAR_DEPTH > "$O/node.log" 2>&1 &
NODE=$!
"${TASKSET[@]}" python3 "$TOOLS/d84-rec.py" "$O/rec.jsonl" > "$O/rec.log" 2>&1 &
REC=$!
echo "{\"load\":$LOAD,\"node\":$NODE,\"rec\":$REC}" > "$O/pids.json"
sleep 4
# 核对引擎真的加载了 d84-ws 的 liblio.so(不是 d72-ws 的)
NPID=$(pgrep -P $NODE -f relocation_node || echo $NODE)
if ! grep -q "$WS/install/super_lio/lib/liblio.so" /proc/$NPID/maps 2>/dev/null; then
  echo "引擎没加载 d84-ws 的 liblio.so:停" > "$O/ABORT"
fi
grep -o "nexwar D84 qos.*" "$O/node.log" > "$O/qos.txt" || echo "没看到 QoS 日志" > "$O/ABORT"
LS=(); [ "$LOCKSTEP" = 1 ] && LS=(--lockstep --wait 30)
if [ ! -e "$O/ABORT" ]; then
  RATE=$RATE "${TASKSET[@]}" python3 "$TOOLS/d84-play.py" "$DB" "$TS" "$PDUR" "$O/play.jsonl" "${LS[@]}" > "$O/play.log" 2>&1 &
  PLAY=$!
  echo "{\"load\":$LOAD,\"node\":$NODE,\"rec\":$REC,\"play\":$PLAY,\"node_pid\":$NPID}" > "$O/pids.json"
  LIMIT=$(python3 -c "print(int(2*($PDUR/$RATE+2))+ (120 if $LOCKSTEP else 0))")
  for _ in $(seq 1 "$LIMIT"); do
    kill -0 $PLAY 2>/dev/null || break
    [ -e "$O/STOP" ] && break
    sleep 1
  done
  kill -0 $PLAY 2>/dev/null && { echo "超时或 STOP" > "$O/play.timeout"; kill -INT $PLAY; sleep 3; }
fi
sleep 3; kill -INT $NODE 2>/dev/null || true; sleep 3; kill -INT $REC 2>/dev/null || true; sleep 2
kill -KILL ${PLAY:-} $NODE $REC 2>/dev/null || true
kill $LOAD 2>/dev/null || true
python3 "$TOOLS/../d84_count.py" --rec "$O/rec.jsonl" --db "$DB" --t0 "$TS" --dur "$PDUR" \
  --play "$O/play.jsonl" --load "$O/load.jsonl" --rate "$RATE" --out "$O/count.json" > /dev/null || true
date -u +%FT%T.%NZ > "$O/done"
