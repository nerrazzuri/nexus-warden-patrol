#!/usr/bin/env bash
# 12-05 17:1x 修:PYTHONPATH 要接上 ROS 的(上一版覆盖了,读结果时找不到 rosbag2_py)。
# 复用 v2.work 里这次已经跑完的回放输出(shm-64MB,4612/4619),不再重放。
set +u; source /opt/ros/humble/setup.bash; set -u
W=/home/liang/Projects/D1_Max/wt-locimpl; cd $W
BAG=/media/liang/E/rebuild-src/plaza-163427/lidar; WK=/media/liang/E/rebuild-work/plaza
MB=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build; L=$WK/runs.txt
LIO=$WK/v2.work/lio_bag
echo "--- retry code=$(git rev-parse HEAD) start=$(date -Is) load=$(cut -d' ' -f1 /proc/loadavg) reuse=$LIO" >> $L
ENV=(env ROS_DOMAIN_ID=94 RMW_IMPLEMENTATION=rmw_fastrtps_cpp ROS_LOCALHOST_ONLY=1
     NEXWAR_SUPERLIO_ROOT=/home/liang/d1max-superlio/current
     PYTHONPATH=$W/packages/localizer/src:$W/packages/contract/src:$PYTHONPATH PYTHONDONTWRITEBYTECODE=1)
RUN='import sys; from pathlib import Path; from nexwar_localizer import superlio as S, tools; L = Path(sys.argv[1]); S.run_offline = lambda bag, work, **kw: L; sys.exit(tools.main(sys.argv[2:]))'
for v in v2b v1; do rm -rf $WK/$v.work; mkdir -p $WK/$v.work; cp $WK/v2.work/lio_transport.json $WK/$v.work/; done
"${ENV[@]}" /usr/bin/time -v /usr/bin/python3 -c "$RUN" $LIO build --bag $BAG --out $MB/plaza-c40221-v2-shm --work $WK/v2b.work \
   --lidar-topic /front_lidar --prior-pack none --front superlio --replay --loop-closure /opt/ros/humble/bin/mola-sm-lc-cli > $WK/v2-shm.build.log 2>&1
echo "v2-shm rc=$? $(date -Is)" >> $L
"${ENV[@]}" /usr/bin/time -v /usr/bin/python3 -c "$RUN" $LIO build --bag $BAG --out $MB/plaza-c40221-v1-shm --work $WK/v1.work \
   --lidar-topic /front_lidar --prior-pack none --front superlio --replay > $WK/v1-shm.build.log 2>&1
echo "v1-shm rc=$? $(date -Is)" >> $L
touch $WK/done2
