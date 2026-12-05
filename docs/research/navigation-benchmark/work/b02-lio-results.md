# R08 / E-B02-LIO-01 LIO 候选：一致性代理结果（2026-12-05）

> 状态：**PROVISIONAL（只有一致性代理，没有独立真值）**。
>
> - 参考轨迹是机上生产的 Super-LIO（录包里的 `/nexwar_loc/lio/odom`）。它**不是真值**；
> - FAST-LIO 和 Super-LIO 同属迭代 EKF + 增量地图一类算法，两者吻合可能来自共同的结构，**不代表精度**；
> - 本文不报任何绝对定位精度。

## 1. 设置

| 项 | 内容 |
|---|---|
| 录包（只读） | ROUTE2 `bags-1105/avoid-route2-150512/lidar`（215 s，闭环）<br>NARROW1120 `1120/bags/narrow-1120-175638`（546 s）<br>PLAZAV4 `bags-1105/plaza-v4-152945-cut/lidar`（303 s） |
| FAST-LIO | ROS2 分支 `cc3c9e8`，研究工作区 `/media/liang/E/navbench-wt/ws-lio`（colcon，Release）<br>配置：`research/navbench/b02/lio/fastlio_rslidar96_ext.yaml`，即上游 velodyne 配置 + 96 线、时间单位秒 + **生产的雷达→IMU 外参（只读拷贝）**，其他不调<br>回放：`play_fl.py`（rosbags 只读解码，转成 Velodyne 点格式，0.5 倍速，隔离 ROS 域 93，Fast DDS 只用共享内存） |
| KISS-ICP | 1.3.0（PyPI，MIT），只用雷达，默认参数 + `min_range` 0.5 m，2 线程，离线（`run_kissicp.py`） |
| 评估 | `eval_traj.py`：<br>- 按时间戳关联（≤ 20 ms）；<br>- 刚体 Umeyama 对齐（不估尺度）；<br>- 对齐后位置差；<br>- 每 10 m 参考路程的相对位移差；<br>- 首尾距离；<br>- 1 s 降采样路程 |

## 2. 结果

| 录包 | 候选 | 对齐后位置差 RMS / 最大 (m) | 每 10 m 相对位移差 中位 / p95 | 首尾距离 候选 / 参考 (m) | 路程（1 s）候选 / 参考 (m) | 资源 |
|---|---|---|---|---|---|---|
| ROUTE2 | FAST-LIO | **0.039 / 0.091** | 0.37% / 0.73% | 0.107 / 0.12（闭环） | 80.66 / 80.58 | 峰值 RSS 236 MB |
| ROUTE2 | KISS-ICP | 0.262 / 0.901 | 1.28% / 2.65% | 0.901 / 0.12 | 85.96 / 80.76 | 单帧配准中位 6.8 ms |
| NARROW1120 | FAST-LIO | **0.061 / 0.158** | 0.80% / 1.32% | 11.11 / 11.16 | 124.8 / 122.5 | 236 MB |
| NARROW1120 | KISS-ICP | 0.255 / **2.134** | 1.81% / 6.36% | 11.18 / 11.10 | 159.1 / 122.1 | 6.1 ms |
| PLAZAV4 | FAST-LIO | **0.027 / 0.103** | 0.57% / 0.73% | 32.45 / 32.43 | 46.2 / 46.6 | 234 MB |
| PLAZAV4 | KISS-ICP | 0.146 / 0.544 | 1.20% / 3.23% | 32.23 / 32.43 | 50.8 / 46.5 | 11.4 ms |

补充说明：

- FAST-LIO 三条录包都没有出现 "No Effective Points"。播放器的发布延迟最大约 0.1 s，没有丢帧（输出的唯一时间戳数等于发布帧数）。
- KISS-ICP 的 1 s 降采样路程**一致偏长**（4–30%），对齐后的偏差也大一个量级。只用雷达、没有 IMU 预测，在狭窄场景（NARROW）里漂移最明显。
- NARROW 和 PLAZA 不是闭环路线，「首尾距离」只是两条轨迹各自的首尾位移，用来互相比较。

## 3. 过程中的问题（已处理，保留记录）

| 问题 | 处理 | 证据 |
|---|---|---|
| UDP 分片导致 1.4 MB 点云被丢，FAST-LIO 有 5–6 s 的空洞 | 改用 Fast DDS 只走共享内存（`fastdds_shm.xml`） | `runs/.../b02-lio/smoke*/INVALID.txt` |
| 冒烟后残留的 `fastlio_mapping` 进程（`ros2 run` 包装进程被杀，子进程还在）在同一个域上发 `/Odometry`，轨迹交错 | 改为直接启动二进制、退出时一定杀掉；启动前检查有没有同名进程；播放器检查 `/Odometry` 的发布者数必须为 1 | `fastlio-ROUTE2-INVALID/INVALID.txt` |
| **单位外参是错的**：内置 IMU 和点云的 `frame_id` 都是 `rslidar_head`，但坐标轴相差约 180°，导致 FAST-LIO 从约 55 s 开始发散 | 用 KISS-ICP 逐帧旋转和陀螺仪积分反推出 IMU→雷达旋转，与生产外参只差 4.8°，确认了这一点；改用生产外参（只读拷贝）。**生产配置注释里早已记录这个 180°，生产侧不受影响** | `fastlio-ROUTE2/INVALID.txt`（接入错误） |

## 4. 结论（供 R11 选型，不替用户决定）

1. **FAST-LIO2**：
   - 用正确外参、不调参，在三条录包上和生产 Super-LIO 的一致性都在厘米级（RMS 3–6 cm），资源占用低（约 235 MB）。
   - 可以作为 Super-LIO 的**同类备选或交叉核对**。
   - 但它们是同类算法，一致不代表正确。要判断谁更准，需要独立真值（RES-REQ：全站仪 / RTK 固定解 / 标定场）。
   - **许可证**：LICENSE 文件是 GPL-2.0，package.xml 写的是 BSD，两者不一致，要法务确认。
2. **KISS-ICP**：
   - 只用雷达，偏差明显更大。
   - 不适合替代 LIO，但可以作为**独立于 IMU 的健康证据**（例如检测 LIO 发散）。
   - 本轮正好用它反推出了 IMU 外参，说明它在接入核查上有用。
   - 许可证 MIT。
3. **没有做的**（**NOT_RUN**）：
   - Point-LIO、faster-lio：只支持 ROS1；
   - LIO-SAM ROS2：需要 9 轴 IMU，但内置 IMU 的姿态四元数恒为单位四元数，要额外的姿态滤波（`imu_filter_madgwick` 没装，属系统 apt 安装，要先申请）；
   - Orin 上的资源实测。
