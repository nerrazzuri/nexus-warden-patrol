#!/usr/bin/env bash
# D01 #3 MALL3(11-02 superlio-mall3):笔记本局域网拉 → sha256 对登记 → OneDrive rclone check → 门槛 → 回放重算(带回环)
set -u
LP="/home/liang/Projects/D1 Max/d1max-patrol/runs/field-c40221/superlio-mall3"
OD="od:D1Max/现场录包/2026-11-02/superlio-mall3"
SRC=/media/liang/E/rebuild-src/mall3; WK=/media/liang/E/rebuild-work/mall3; L=$WK/runs.txt
OUT=/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3-shm
mkdir -p $SRC/raw-bag $SRC/odom-bag $WK
echo "pull start $(date -Is) free=$(df -B1 --output=avail /media/liang/E | tail -1)" >> $L
for d in raw-bag odom-bag; do
  rsync -a --partial -e "ssh -o BatchMode=yes" "liang@192.168.5.21:$LP/$d/" $SRC/$d/ >> $WK/pull.log 2>&1 || { echo "rsync $d rc=$?" >> $L; exit 1; }
done
cat > $WK/sha.txt <<'SHA'
f89565db5c6a821d54b26253b5a4b6b4f7847c9206e7629fe038c3047d8cd22d  raw-bag/raw-bag_0.db3
926007eb4708c45d33de5dd3a7be5a5760bb5638a7e06372a84900a36d8dcb86  raw-bag/metadata.yaml
895d66d3d33c7b785b41ab51eb4a18d9cf102869f589e1d96cde29b889ddeb82  odom-bag/odom-bag_0.db3
5d7891210969c768ab874dede949a95e41fad341fbc20ba52139762721c11d0c  odom-bag/metadata.yaml
SHA
(cd $SRC && sha256sum -c $WK/sha.txt) >> $WK/pull.log 2>&1; rc=$?; echo "sha rc=$rc $(date -Is)" >> $L; [ $rc -eq 0 ] || exit 1
for d in raw-bag odom-bag; do rclone check "$OD/$d" $SRC/$d >> $WK/pull.log 2>&1; rc=$?; echo "od-check $d rc=$rc" >> $L; done
set +u; source /opt/ros/humble/setup.bash; set -u
W=/home/liang/Projects/D1_Max/wt-locimpl; cd $W
ok=0; while [ $ok -lt 3 ]; do l=$(cut -d' ' -f2 /proc/loadavg); m=$(awk '/MemAvailable/{print int($2/1048576)}' /proc/meminfo); if awk "BEGIN{exit !($l < 12 && $m >= 10)}"; then ok=$((ok+1)); else ok=0; fi; sleep 60; done
echo "code=$(git rev-parse HEAD) superlio=$(readlink -f /home/liang/d1max-superlio/current) cfg_sha=$(sha256sum deploy/superlio/nexwar.yaml|cut -c1-16) start=$(date -Is) load=$(cut -d' ' -f1 /proc/loadavg)" >> $L
env ROS_DOMAIN_ID=94 RMW_IMPLEMENTATION=rmw_fastrtps_cpp ROS_LOCALHOST_ONLY=1 \
    NEXWAR_SUPERLIO_ROOT=/home/liang/d1max-superlio/current \
    PYTHONPATH=$W/packages/localizer/src:$W/packages/contract/src:${PYTHONPATH:-} PYTHONDONTWRITEBYTECODE=1 \
  /usr/bin/time -v /usr/bin/python3 -m nexwar_localizer.tools build --bag $SRC/raw-bag --out $OUT --work $WK/lc.work \
   --lidar-topic /front_lidar --prior-pack none --front superlio --replay --loop-closure /opt/ros/humble/bin/mola-sm-lc-cli > $WK/build.log 2>&1
echo "build rc=$? $(date -Is)" >> $L
touch $WK/done
