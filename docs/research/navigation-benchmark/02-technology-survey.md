# 02 技术调研汇总（B01–B10）

> 四份分项调研的汇总，细节和来源在 `work/survey-*.md`。版本、日期、许可证均于 2026-12-05 从官方仓库、ROS Humble 索引、源码核对。没核实的标「未核实」。
>
> **汇总时的更正**：`survey-B04-B05.md` 假设车身 0.7 × 0.5 m。本项目实际车身 0.93 × 0.48 m，Nav2 足迹 1.03 × 0.58 m，路线检查下限 1.23 × 0.78 m（`nexwar_contract/footprint.py`）。结论方向不变，而且实际车更长，「纯 2D 规划器在窄通道必然出错」的问题更严重。
>
> 调研只给**候选和测试方法**。选型由用户定。规范 §10 冻结了全局 / 局部规划与避障的生产改动。

## 1. 平台约束（贯穿所有选型）

| 约束 | 影响 |
|---|---|
| ROS 2 Humble + Orin（JetPack 6） | 只看有 Humble arm64 二进制或能在 Humble 上源码编译的候选。Jazzy 及以后的特性（MPPI Eigen 重写、Smac `max_traversal_cost`、Graceful 迭代目标等）算已知劣势 |
| 商业分发 | GPL 组件随机器分发时有源码提供和传染义务，需法务确认。非商用、无 LICENSE 的直接淘汰 |
| 矩形长车身、不能横移（导航禁 vy） | 全局规划要做 SE(2) 位姿级碰撞检查；纯 2D 规划器只能当对照组 |
| 厂家控制步态 | B06 的核心是**能力档案 + 地形代价**，不是落足点规划 |
| 前雷达 Airy 朝下安装 + 后雷达 | 非规则扫描假设的组件（nvblox 的 `lidar_width/height`）需核实；是否支持多回波决定玻璃检测的上限（未核实） |
| Orin 算力与盘 | 在 x86 上测的耗时**不能**直接当 Orin 结论；GPU 候选必须上 Orin 测（需上机，要批准） |

## 2. 分能力短名单

### B01 感知

| 子领域 | 基线（现有） | 候选 | 许可 / 可用性 |
|---|---|---|---|
| 地面分割 | 单平面 RANSAC（`obstacles.py`） | Patchwork++、GSeg3D、GroundGrid | Patchwork++ BSD-2、原生 ROS 2；GSeg3D BSD-3；GroundGrid BSD-3，只有 Jazzy 分支。TRAVEL 是 GPL-3，只作参照 |
| 局部障碍层 | 自研高度带栅格 + Nav2 obstacle 层 | STVL、DFKI ground_consistency 层、Nav2 voxel_layer | STVL LGPL-2.1，Humble 2.3.4；DFKI BSD-3。nvblox 只能锁在 Isaac ROS v3.2-15，扫描模式需核实 |
| 动态目标 | 无（只当此刻占据） | Autoware euclidean_cluster + multi_object_tracker；lidar_obstacle_detector（CPU 模式） | Apache-2.0 / MIT。AB3DMOT、M-detector 不可商用，淘汰 |
| 离线去动态 | 建图期去动态点 | DUFOMap；ERASOR2（GPL-3，只在内部离线用） | Removert、BeautyMap 淘汰 |
| 负障碍、路沿、玻璃 | 近 3 m 落差；路沿代价层；玻璃靠人画虚拟墙 | 规则加地图：CMU `considerDrop` / `noDataObstacle`；「期望地面回波缺失」射线检测；多回波 / 强度峰；视角记忆 | 没有成熟 ROS 2 包；玻璃**不能只靠 LiDAR 解决** |

### B02 定位与建图 / B03 环境适应

| 子领域 | 基线 | 候选 | 关键事实 |
|---|---|---|---|
| 连续跟踪 | Super-LIO（GPL-3） | MOLA-LO 定位模式（≥ 3.6，Humble arm64 有二进制）；lidar_localization_ros2 v1.14 + RKO-LIO（BSD-2 / MIT）；Autoware ndt_scan_matcher 1.9（Apache-2.0） | 本机 MOLA 是 3.2，没有 Mahalanobis 门和 `global_search`；升到 3.6 要连带 MRPT 3.x 依赖链 |
| 初值验证 | Super-LIO 重定位：NDT 后接 ICP，`fitness ≤ 1.5 m²`、对应距离 4 m（上游 `c13c5de` 源码） | Autoware ndt_align（TPE 多起点）+ NVTL + 协方差；MOLA reloc 3.4+（mode 聚类、`min_quality_margin`、`unambiguous`）；自研 small_gicp 多指标验证器 | **F2（错配被接受）在源码层面得到解释**：门限判别力弱，没有多假设、歧义检测、退化检测 |
| 全局候选与歧义 | 自研 2D FFT Top-6 + NMS | 3D-BBS；lidar_localization_ros2 BBS_2D；SOLiD | Scan Context、FAST-LIO-Localization-QN、STD 不可商用；DCReg 无许可证；GLIL 闭源 |
| 退化检测 | 无 | 特征值 / 条件数；drpm；X-ICP 风格 localizability | 本研究 E-B02-AMB 已用 Hessian 条件数做首版 |
| 地图辨识度 | 无 | 自相关歧义图（本研究 E-B02-DIST 原型） | 规范 A17 要求 |
| 多源融合 | 只有 RTK 核对 | robot_localization、GTSAM | 无 RTK 硬件；先确认两台 LiDAR IMU 是 6 轴还是 9 轴（6 轴就排除 LIO-SAM） |
| B03 环境适应 | 无 | 按场景切证据权重（室内外、空旷、夜间）；退化感知降级 | 没有成熟的「环境适应」包，主要是架构和标定问题 |

**无真值时的测试协议**：

- 主指标是「人为扰动初值下的错误接受」。
- 辅助指标：前后雷达分别跑的互相一致性、静止漂移、同一地点重复访问的离散度。
- 方法之间是否一致**只用来找分歧段，不当真值**（规范 §2.2b 相关性条款）。

### B04 全局规划 / B05 局部规划

| 层 | 基线（现场） | 候选 | 关键事实 |
|---|---|---|---|
| 全局 | Smac Lattice（diff、0.5 m、允许倒车） | Smac Hybrid-A*（Reeds-Shepp）；Smac 2D / NavFn / Theta*（无朝向对照组） | Humble Lattice 只对原语中相距超过 1 格的中间位姿做碰撞检查，**不是严格扫掠**（`node_lattice.cpp`），所以必须用独立 oracle 致密复核 |
| 路网 | 网页手画点线图（W48）；没有示教路线网络 | **Nav2 Route Server**（`nav2_route`，Humble 1.1.19 起回移植，arm64 1.1.20） | 设备 Nav2 需 ≥ 1.1.20；可作「示教路线网络」的载体（规范 §5、P1-P2） |
| 局部 | MPPI → RPP；FollowTight | RPP + Rotation Shim；DWB；Graceful（已回移植 Humble）；Vector Pursuit | TEB 无 ROS 2 二进制，淘汰；Humble 没有成熟 NMPC 插件 |
| 动态预测 | 无 | 恒速 / 社交力预测，代价层形式 | 没有生产级 Humble 包，低优先级（规范 P2 冻结） |

### B06 轮足运动与地形

| 项 | 建议 |
|---|---|
| 能力档案 | 一份「模式 × 地形 × 负载 → 正常 / 极限 / 禁止」的数据文件，规划、守卫、恢复共用（规范 §4）。数据只能来自真机测量 |
| 地形代价 | grid_map 加几何滤波（坡度、台阶、粗糙度）对照 elevation_mapping_cupy（MIT；Humble 只有 v2.0.0 或社区分叉）、CMU terrain_analysis（package.xml 写 BSD，但没有 LICENSE 文件，需书面确认） |
| 研究参照 | ArtPlanner；ViPlanner、TRG-planner 有许可证问题 |

### B07–B10

| 能力 | 关键结论 |
|---|---|
| B07 恢复 | Nav2 BT Navigator（Humble 1.1.20）。恢复要**按原因选策略**，配跨目标的尝试记忆和重试预算。这是模式问题，不靠某个包；BT 重试、lifecycle 自动重启、respawn **不等于重新授权运动** |
| B08 安全 | Nav2 collision_monitor：Humble 版本里传感器过期时**放行**（fail-open），开关必须设成运行时改不了。velocity_smoother 和 collision_monitor 停止后**停发**而不是发 0。架构不变式：单一运动出口、过滤器只缩放不转向、沉默即停、锁存与复位分离、控制权纪元（参照 Spot lease） |
| B09 鲁棒性 | Humble `respawn` 没有次数上限；lifecycle_manager 在 bond 失败后会自动重新激活。需要 systemd `WatchdogSec` + 事件循环滞后监测 + 故障注入 / 长跑 |
| B10 可观测 | Humble 已有 `ros2 bag record --snapshot-mode`，但**没有** max-cache-duration，按大小循环。Humble 二进制没开 tracetools。Jetson rootfs A/B 只保证板子能启动，不保证应用能用。黑匣子的 Orin 开销必须上机测 |

## 3. 许可证总表（商用视角，需法务最终确认）

| 类别 | 组件 |
|---|---|
| 宽松（MIT / BSD / Apache） | Patchwork++、GSeg3D、GroundGrid、DFKI 层、Autoware（NDT、聚类、跟踪）、lidar_localization_ros2、small_gicp、KISS-ICP、KISS-Matcher、TEASER++、3D-BBS、SOLiD、RKO-LIO、drpm、mp2p_icp、robot_localization、GTSAM、DUFOMap、elevation_mapping_cupy、Nav2 全家 |
| LGPL | STVL |
| GPL（分发有义务） | **Super-LIO（生产在用）**、FAST-LIO 家族、MOLA-LO、mola_relocalization（作者提供商业许可）、TRAVEL、ERASOR2 |
| 不可商用 / 无许可 / 闭源 | Scan Context、FAST-LIO-Localization-QN、STD、AB3DMOT、M-detector、Removert、BeautyMap、DCReg、STEPP、ViPlanner、TRG-planner（Commons Clause）、GLIL |

**提示**：生产定位引擎 Super-LIO 是 GPL-3.0。随机器向客户分发时的义务需要法务确认。这和技术选型无关，但影响商业化。

## 4. 本研究已经或正在实测的候选

| 编号 | 候选 | 状态 |
|---|---|---|
| E-B02-AMB | 自研多带 BEV 相关 + small_gicp（候选生成 + 歧义） | DONE |
| E-B02-DIST | 自相关歧义图（地图辨识度原型） | DONE |
| E-B04-PLAN | Smac Lattice（生产）、Lattice 禁倒车、Smac Hybrid、Smac 2D、NavFn A*、Theta* | DONE |
| E-B01-BAND | 生产守卫三种盲带策略 | DONE |
| 其余 | MOLA 3.6、Autoware NDT、Patchwork++、STVL、Route Server、collision_monitor | NOT_RUN：要装依赖（独立环境、几百 MB 级），下一批 |
