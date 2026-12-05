#!/usr/bin/env bash
# D01 #2 HALL-OUT(11-27 室外 map-20261127-1):拉 → check → 门槛 → 回放重算(带回环)
S="od:D1Max/现场录包/2026-11-27/bags/map-20261127-1-20261127T031611Z"
SRC=/media/liang/E/rebuild-src/hallout-1127; WK=/media/liang/E/rebuild-work/hallout; L=$WK/runs.txt
OUT=/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/outdoor-lc-shm
mkdir -p $SRC $WK
echo "pull start $(date -Is) free=$(df -B1 --output=avail /media/liang/E | tail -1)" >> $L
rclone copy "$S" $SRC --exclude "*.pid" --transfers 2 >> $WK/pull.log 2>&1; echo "copy rc=$?" >> $L
rclone check "$S" $SRC --exclude "*.pid" >> $WK/pull.log 2>&1; rc=$?; echo "check rc=$rc $(date -Is)" >> $L
[ $rc -eq 0 ] || exit 1
set +u; source /opt/ros/humble/setup.bash; set -u
W=/home/liang/Projects/D1_Max/wt-locimpl; cd $W
ok=0; while [ $ok -lt 3 ]; do l=$(cut -d' ' -f2 /proc/loadavg); m=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo); if awk "BEGIN{exit !($l < 12 && $m >= 10)}"; then ok=$((ok+1)); else ok=0; fi; sleep 60; done
echo "code=$(git rev-parse HEAD) superlio=$(readlink -f /home/liang/d1max-superlio/current) cfg_sha=$(sha256sum deploy/superlio/nexwar.yaml|cut -c1-16) start=$(date -Is) load=$(cut -d' ' -f1 /proc/loadavg)" >> $L
env ROS_DOMAIN_ID=94 RMW_IMPLEMENTATION=rmw_fastrtps_cpp ROS_LOCALHOST_ONLY=1 \
    NEXWAR_SUPERLIO_ROOT=/home/liang/d1max-superlio/current \
    PYTHONPATH=$W/packages/localizer/src:$W/packages/contract/src:$PYTHONPATH PYTHONDONTWRITEBYTECODE=1 \
  /usr/bin/time -v /usr/bin/python3 -m nexwar_localizer.tools build --bag $SRC --out $OUT --work $WK/lc.work \
   --lidar-topic /front_lidar --prior-pack none --front superlio --replay --loop-closure /opt/ros/humble/bin/mola-sm-lc-cli > $WK/build.log 2>&1
echo "build rc=$? $(date -Is)" >> $L
touch $WK/done
