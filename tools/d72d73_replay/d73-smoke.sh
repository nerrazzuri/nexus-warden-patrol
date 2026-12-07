#!/bin/bash
set +u; . /opt/ros/humble/setup.bash; . /media/liang/E/navbench-wt/d72-ws/install/setup.bash; set -u
export ROS_DOMAIN_ID=73 ROS_LOCALHOST_ONLY=1 RMW_IMPLEMENTATION=rmw_fastrtps_cpp OPENBLAS_NUM_THREADS=1
O=/media/liang/E/navbench-wt/d73-runs/smoke
cd /media/liang/E/navbench-wt/d72-ws/src/Super-LIO
ros2 run super_lio relocation_node --ros-args --params-file $O/reloc.yaml -p lio.ros.lidar_topic:=/front_lidar -p lio.ros.imu_topic:=/front_lidar/imu -p lio.nexwar.src_ident:=true > $O/node.log 2>&1 &
NODE=$!; echo $NODE > $O/node.pid
python3 /home/liang/Projects/D1_Max/wt-7a/tools/d72d73_replay/d72-rec.py $O/rec.jsonl > $O/rec.log 2>&1 &
REC=$!; echo $REC > $O/rec.pid
sleep 4
python3 /home/liang/Projects/D1_Max/wt-7a/tools/d72d73_replay/d72-play.py /media/liang/E/navbench-wt/bagviews/nav-20261203-145355/nav-20261203-145355_0.db3 ${T0:-330} ${DUR:-60} > $O/play.log 2>&1 &
PLAY=$!; echo $PLAY > $O/play.pid
sleep $(python3 -c "print(${DUR:-60}/${RATE:-1.0}+2)")
kill -INT $PLAY; sleep 3; kill -INT $NODE; sleep 3; kill -INT $REC; sleep 2
kill -KILL $PLAY $NODE $REC 2>/dev/null
echo done > $O/done
