#!/usr/bin/env bash
cd /home/liang/Projects/D1_Max/wt-locimpl
until [ -e runs/loc-backend/20261205-mapping/done-m04 ] && [ "$(systemctl --user is-active pxd-slice-lo)" != active ]; do sleep 20; done
set +u; source /opt/ros/humble/setup.bash; set -u
unset ROS_DOMAIN_ID
echo "start $(date -Is) load=$(cut -d' ' -f1 /proc/loadavg)" > runs/loc-backend/20261205-e05-lo-chain.txt
python3 $0.py >> runs/loc-backend/20261205-e05-lo-chain.txt 2>&1
echo "end $(date -Is) rc=$?" >> runs/loc-backend/20261205-e05-lo-chain.txt
