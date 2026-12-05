# 技术调研 B04（全局路径规划）/ B05（局部规划与动态避障）

- 检查日期：2026-12-05
- 适用对象：商用安防巡逻机器人（轮足四足，矩形 footprint 约 0.7 m × 0.5 m，厂商步态；速度指令 vx、wz，vy 可能被禁止；NVIDIA Orin ARM64；ROS 2 Humble；Nav2 1.1.x）
- 对照基线：自研 “planned” 导航器（costmap 上的 A* + 路线预检 + C-space 局部搜索 + 滚动障碍记忆 + 近场守卫）
- 约定：
  - “已核实”= 本次直接查过主来源（rosdistro `distribution.yaml`、packages.ros.org arm64 索引、GitHub API/源码、Nav2 文档源码、论文页）。
  - “未核实”= 来自二手来源、社区帖子或厂商自述，或者本次没能直接确认。
  - 不编造版本号；查不到的一律写“未核实”。
  - 网络查询只用了通用技术关键词，没有带入任何项目私有信息。

---

## 0. 结论摘要（TL;DR）

1. **重要事实更新：Nav2 Route Server（`nav2_route`）已经回移植到 Humble。**
   - 源码在 2025-07-21 合入 humble 分支（PR #5359），随 1.1.19 发布（2025-09-19）。
   - 1.1.20（2025-11-17）是专门修复 Route Server 二进制构建的热修复版本。
   - packages.ros.org 的 jammy arm64 仓库现有 `ros-humble-nav2-route 1.1.20-1`（已核实）。
   - 因此设备上的 Nav2 必须 **≥ 1.1.20** 才能直接用 apt 装到 route server。
   - 同时 `nav2_graceful_controller` 也已回移植到 Humble（2024-02，PR #4119），有 arm64 二进制。
2. **矩形 footprint + vy 受限，这两点决定全局规划必须做 SE(2) 位姿级碰撞检查。**
   - 0.7×0.5 m 的内切半径是 0.25 m，外接半径约 0.43 m。
   - 纯 2D 规划器（NavFn、Smac 2D、Theta*、普通 A*）只按点或圆检查，宽度落在 ≈0.5–0.86 m（再加安全余量）的通道必然出错：
     - 按内切半径膨胀：会误放行实际过不去的姿态。
     - 按外接半径膨胀：会误拒绝对齐后能通过的门洞。
   - 这正是“正确拒绝率（correct rejection）”指标必须引入独立几何 oracle 的原因。
3. **全局候选短名单（3+1）**：
   - Smac State Lattice（`diff` 原语 + 可选倒车）
   - Smac Hybrid-A*（Reeds-Shepp / Dubins，小转弯半径）
   - Smac 2D（或 NavFn）作为“无朝向检查”的对照组
   - Nav2 Route Server + 示教路线图（巡逻 / 回家 / 告警响应的路网层），与上面任一 SE(2) 规划器组合
4. **局部候选短名单（3+1）**：
   - Nav2 MPPI（DiffDrive 模型，vy=0）
   - Regulated Pure Pursuit（+ Rotation Shim）
   - DWB（经典采样基线，含 footprint critic）
   - 可选第 4 个：Graceful 或 Vector Pursuit
   - TEB 淘汰：ROS 2 分支最后提交在 2024-11，任何 ROS 2 发行版都没有 rosdistro 二进制。
   - 现成 NMPC 插件暂不入选：Humble 上没有成熟可用的。
5. **Humble 版本的功能缺口**（Jazzy/Kilted/Lyrical 才有，基准时要当作“已知劣势”或“需自行补齐”）：
   - Smac：`max_traversal_cost`（Lyrical）、OMNI lattice 解析扩展（Kilted→Lyrical）。
   - MPPI：Eigen 重写（Jazzy，+40–45%）、逐轴执行延迟补偿 `model_delay_*`（Lyrical）、open-loop 模式（Kilted）。
   - RPP：Dynamic Window Pure Pursuit（Kilted→Lyrical）。
   - 另有：Graceful 迭代目标选择（Jazzy）、Docking 并入主仓（Jazzy）、loopback 仿真器（Jazzy）。
6. **基准必须有独立几何 oracle**（与被测规划器不共享 costmap 膨胀和碰撞检查代码），作用有两个：
   - 给每个 start–goal 打 should-pass / should-reject / borderline 标签；
   - 逐条验证输出路径（致密插值后的扫掠 footprint 与原始占据栅格求交、vy=0 约束、keep-out 区）。
   - 补充一点：Smac Lattice 在 Humble 中只对原语上相隔 >1 格的中间位姿做检查（源码 `node_lattice.cpp` 已核实），不是严格的扫掠体检查。所以 oracle 需要更致密的扫掠检查。

---

## 1. Nav2 发行版与 Humble 可用性矩阵（已核实）

| 发行版 | navigation2 最新版本（rosdistro） | GitHub release 日期 | 备注 |
|---|---|---|---|
| Humble | 1.1.20-1 | 2025-11-17（“Humble hot-fix for Route Server binary builds”） | humble 分支此后仍有提交（最新 2026-06-03 `3c3db59d69`），**未发布成新 tag** |
| Jazzy | 1.3.14-1 | 2026-10-17 | MPPI 已是 Eigen 实现；有 docking、loopback sim |
| Kilted | 1.4.2-1 | 2025-09-20 | |
| Lyrical | 1.5.3-1 | 2026-10-17 | 新增 `nav2_ros_common`、MPPI 延迟补偿、Smac `max_traversal_cost` 等 |

Humble 1.1.20 中 navigation2 仓库包含的包（rosdistro 已核实）：

- 包括 `nav2_route`、`nav2_graceful_controller`、`nav2_mppi_controller`、`nav2_smac_planner`、`nav2_theta_star_planner`、`nav2_navfn_planner`、`nav2_dwb_controller`、`nav2_regulated_pure_pursuit_controller`、`nav2_rotation_shim_controller`、`nav2_collision_monitor`、`nav2_velocity_smoother`、`nav2_waypoint_follower`、`nav2_constrained_smoother` 等。
- **不包括**：`opennav_docking*`（Humble 上是独立仓库 0.0.2）、`nav2_loopback_sim`、`opennav_following`。

jammy **arm64** 二进制（packages.ros.org `binary-arm64/Packages.gz`，本次下载核对）：

- 均为 1.1.20-1：
  - 规划器：`ros-humble-nav2-route`、`nav2-smac-planner`、`nav2-theta-star-planner`、`nav2-navfn-planner`
  - 控制器：`nav2-mppi-controller`、`nav2-graceful-controller`、`nav2-regulated-pure-pursuit-controller`、`nav2-rotation-shim-controller`、`nav2-dwb-controller`
  - 配套：`nav2-collision-monitor`、`nav2-velocity-smoother`、`nav2-waypoint-follower`、`nav2-constrained-smoother`
- 其他：
  - `ros-humble-vector-pursuit-controller 1.0.2-2`
  - `ros-humble-opennav-docking 0.0.2-4`
  - `ros-humble-ompl 1.7.0-4`
  - `ros-humble-rmf-traffic 3.0.3-1`
  - `ros-humble-lanelet2 1.2.3-1`
  - `ros-humble-spatio-temporal-voxel-layer 2.3.4-1`
  - `ros-humble-social-nav-msgs/-util 0.1.0-1`
  - `ros-humble-easynav-*` 0.5.x
- **没有**：`teb_local_planner`（Humble、Jazzy、Kilted、Lyrical 的 rosdistro 中都没有条目）、`hunav_*`、`nav2_social_costmap_plugin`、`navigation2_dynamic`、`prox_mpc`（只有 Jazzy）。

Humble 本身的 EOL 是 2027-05（ROS 2 官方发行计划；本次未重新打开 REP-2000 核对，视为常识级信息）。

> 注意：docs.nav2.org 现已按版本分站（`/rolling/`、`/jazzy/`、`/lyrical/`），**没有 humble 分站**。Humble 的准确参数要以 navigation2 仓库 humble 分支源码和 README 为准。下文凡说“Humble 有/无某参数”，都是直接读 humble 分支源码得出的。

---

## 2. 机器人约束对选型的影响

| 约束 | 对全局规划（B04）的影响 | 对局部规划（B05）的影响 |
|---|---|---|
| 矩形 0.7×0.5 m（内切 0.25 m / 外接 ≈0.43 m） | 需要 SE(2) footprint 检查；inflation 半径要 ≥ 外接半径，Smac 的“可能碰撞”快速判定才有效（Humble `collision_checker.cpp` 会告警：“inflation radius to be at MINIMUM half of the robot's largest cross-section”） | 控制器的碰撞评估应使用 footprint（MPPI `consider_footprint`、DWB `ObstacleFootprintCritic`、RPP/VP/Graceful 的 footprint 碰撞前瞻） |
| vy 禁止（非完整约束） | 不能用 Lattice `omni` 原语；用 `diff`（前进弧 + 原地旋转一个角度 bin），或 Hybrid-A* Dubins/Reeds-Shepp | MPPI 用 `DiffDrive` 模型；DWB 把 `max_vel_y=0` |
| 允许/禁止倒车 | Lattice `allow_reverse_expansion`；Hybrid `REEDS_SHEPP` vs `DUBIN` | RPP `allow_reversing`；MPPI `vx_min<0` + PreferForwardCritic；Graceful `allow_backward`；倒车需要后向感知覆盖（安全前提） |
| 原地转向（四足通常可以） | 原地转时扫掠圆直径 ≈0.86 m（加余量后更大），窄走廊 90° 拐角与掉头是重点用例 | Rotation Shim 先对齐朝向；要防原地转引起的振荡 |
| 厂商步态：速度跟踪有延迟、死区、量化（**需实测系统辨识**） | — | MPPI 的 `model_delay_*` 只有 Lyrical 才有，Humble 没有；需要通过 `model_dt` 和速度平滑器补偿，或在仿真中加入延迟模型来公平评估 |
| Orin ARM64 CPU 预算 | 长距离 SE(2) 搜索的耗时要在 Orin 上实测 | MPPI 的 CPU 占用要实测（见 §4.1 的算力证据） |

---

## 3. B04 全局路径规划候选（逐项）

> 每张候选卡的字段依次为：类别、职责与局限、URL、版本/日期、Humble 二进制、维护、ARM64、算力证据、许可证、公平测试要点、淘汰理由。

### 3.1 A*（经典图搜索，作为算法参考）
- **类别**：全局栅格规划器（算法）。
- **职责与局限**：在 4/8 邻接栅格上做最优搜索。点机器人假设，不处理朝向，矩形 footprint 只能靠膨胀近似（见 §0 第 2 条的误判区间）。自研 planned 的核心也是这一类。
- **URL**：Hart, Nilsson, Raphael 1968（IEEE TSSC）；Nav2 中的工程实现是 Smac 2D（`nav2_smac_planner`）。
- **版本、许可证、维护**：随具体实现。
- **淘汰理由**：不单独作为候选。基准中以 Smac 2D 作为“优化过的 A* 代表”，与 planned 的 A* 对照。

### 3.2 Theta*（任意角 A*）与 Nav2 Theta* Planner
- **类别**：全局栅格规划器（any-angle）。
- **职责与局限**：沿视线做父节点捷径，路径是折线、更短。同样是点机器人模型，Nav2 文档标注 drivetrain 为 “Differential, Omnidirectional”，不做 footprint 朝向检查。
- **URL**：
  - Nash, Daniel, Koenig, Felner, AAAI 2007
  - 源码 https://github.com/ros-navigation/navigation2/tree/humble/nav2_theta_star_planner
- **版本**：Humble 1.1.20，有 arm64 二进制（已核实）。
- **算力证据**：Nav2 文档示例为 87.5 m 路径约 46 ms（文档自述，硬件未说明，未核实）。
- **许可证**：Apache-2.0（humble `package.xml` 已核实）。
- **淘汰理由**：没有 SE(2) footprint 检查，不能区分“对齐后能过”和“转不过来”的情形；折线拐角对非完整机器人不友好。只作可选对照，不进短名单。

### 3.3 D* Lite / LPA*（增量重规划）
- **类别**：全局栅格规划器（增量式）。
- **职责与局限**：地图局部变化时复用上一次的搜索结果，在未知或变化环境中重规划快。
  - 论文：Koenig & Likhachev, AAAI 2002（D* Lite）；Koenig, Likhachev, Furcy, AIJ 2004（LPA*）。
  - 局限：在 SE(2)、带朝向和 footprint 的情形下实现复杂、内存大。Nav2 的工作方式是行为树按频率**整次重规划**，Smac Hybrid 有 `cache_obstacle_heuristic`（README 称在静态地图上重规划可快约 40×）。
- **ROS 2 / Nav2**：Nav2 官方插件列表里没有 D* Lite / LPA* 插件（已核实 `navigation_plugins.md`）。第三方实现是否成熟未核实。
- **淘汰理由**：没有维护中的 Nav2 插件；收益可以被 Smac 的启发式缓存和路线图层部分替代。不进短名单。若 planned 的重规划耗时在 Orin 上成为瓶颈，再作为优化方向。

### 3.4 Nav2 NavFn
- **类别**：全局栅格规划器（Dijkstra/A* 势场导航函数）。
- **职责与局限**：经典 ROS 1 移植，假设 2D 完整点机器人。Smac README 指出它的路径有不连续伪影（“nasty path discontinuity artifacts”）。
- **URL**：https://github.com/ros-navigation/navigation2/tree/humble/nav2_navfn_planner
- **版本**：Humble 1.1.20，arm64 二进制已核实。
- **算力证据**：约 75 m 路径 146 ms（Smac README 对比数据，硬件未说明，未核实）。
- **许可证**：`package.xml` 同时声明 Apache-2.0 与 BSD-3-Clause。
- **淘汰理由**：与 Smac 2D 定位重复且质量更低。可作为 Smac 2D 的替补对照。

### 3.5 Nav2 Smac 2D（`SmacPlanner2D`）
- **类别**：全局栅格规划器（代价感知 A*）。
- **职责与局限**：4/8 邻接的 cost-aware A*，带平滑器和 costmap 降采样。文档定位是 “circular differential-drive and omni-directional”，即圆形机器人。矩形机器人只能靠膨胀近似。
- **URL**：
  - https://github.com/ros-navigation/navigation2/tree/humble/nav2_smac_planner
  - 论文 Macenski et al., “Open-Source, Cost-Aware Kinematically Feasible Planning for Mobile and Surface Robotics”, arXiv:2401.13078（v1 2024-01，v2 2025-05；期刊版本 IEEE RA-P 2026 未核实）
- **版本**：Humble 1.1.20，arm64 二进制已核实。humble 分支 2025-11-24 还有“重复位姿处理”回移植，但未发版。
- **算力证据**：README 给出约 75 m 路径 243 ms（硬件未说明）。
- **许可证**：Apache-2.0。
- **在基准中的角色**：**对照组**。用来量化“没有 SE(2) 检查”在真实站点地图上会带来多少误放行和误拒绝；其算法与 planned 的 A* 同类，可以和 planned 正面对比。

### 3.6 Nav2 Smac Hybrid-A*（`SmacPlannerHybrid`）
- **类别**：运动学可行规划器（SE(2) Hybrid-A*）。
- **职责与局限**：
  - Dubins（只前进）或 Reeds-Shepp（可倒车）运动模型，72 角度 bin 时做 SE(2) footprint 检查，带解析扩展和平滑。
  - 对差速或四足机器人，`minimum_turning_radius` 不是物理量，而是“希望生成什么样转弯”的调参量。README 警告设得过小会让路径不够顺直。
  - **不显式生成原地旋转原语**，所以“原地掉头”只能用很小的半径或 Reeds-Shepp 来近似。
- **URL**：同 §3.5；Dolgov et al. 2008/IJRR 2010（原始 Hybrid-A*）。
- **Humble 参数**（源码已核实）：`minimum_turning_radius`、`motion_model_for_search`、`angle_quantization_bins`、`reverse_penalty`、`downsample_costmap`、`cache_obstacle_heuristic`、`max_planning_time` 等。
  - Humble **没有** `max_traversal_cost`（Lyrical 才有）。
  - Humble 没有 Kilted 的 goal heading 模式、`allow_primitive_interpolation` 等（以 Kilted/Lyrical 迁移指南为准）。
- **算力证据**：
  - README：72 bin 下 147,456 格地图 2–20 ms，344,128 格地图 30–200 ms；约 75 m 路径 144 ms。
  - Smac 在 Jazzy+ 有约 20–25% 提速（Discourse 2025-01-21），Humble 没有。
  - 以上都不是 Orin 数据，**未核实**。
- **许可证**：Apache-2.0。
- **失败模式（与“正确拒绝”直接相关）**：README 举例，SLAM 留下的“差一点能过”的缝隙会让搜索耗尽 `max_iterations`（默认 1,000,000）。
  - 后果：should-reject 用例的**拒绝耗时**可能很长。这是必测指标。
  - Lyrical 引入 `max_traversal_cost` 就是为了解决这个问题，Humble 只能靠调 footprint 余量或预处理地图。
- **在基准中的角色**：短名单（SE(2) 第二候选）。

### 3.7 Nav2 Smac State Lattice（`SmacPlannerLattice`）
- **类别**：运动学可行规划器（状态格 / 最小控制集）。
- **职责与局限**：使用离线生成的最小控制集（Pivtoraiko & Kelly 2005），文档定位是 “non-circular, arbitrary shaped, any model vehicles”。
  - 原语可以包含原地旋转（`rotation_penalty`）和倒车展开（`allow_reverse_expansion`，分支因子翻倍）。
  - 没有 costmap 降采样，因为原语与分辨率绑定。转弯半径在生成阶段确定，不是运行参数。
  - Humble 源码：只对终点位姿和“相隔 >1 格”的中间位姿做碰撞检查，**不是严格扫掠体检查**（`node_lattice.cpp` 已核实）。
- **URL**：
  - 源码 https://github.com/ros-navigation/navigation2/tree/humble/nav2_smac_planner
  - 生成器 https://github.com/ros-navigation/navigation2/tree/humble/nav2_smac_planner/lattice_primitives
- **Humble 参数**（已核实）：`lattice_filepath`、`allow_reverse_expansion`、`rotation_penalty`、`reverse_penalty`、`change_penalty`、`non_straight_penalty`、`cost_penalty`、`retrospective_penalty`、`analytic_expansion_ratio`、`max_planning_time`、`tolerance`、`smooth_path` 等。
- **算力证据**：README 约 75 m 路径 113 ms（硬件未说明，未核实）；Orin 未核实。
- **许可证**：Apache-2.0。生成器是 Python 脚本，依赖 `requirements.txt`，只需在离线工作站运行，**不需要装到机器人上**。
- **为“无横移 + 矩形 footprint”的机器人生成 lattice**（依据生成器 README，已核实）：
  1. `motion_model: "diff"`：前进轨迹，加上一个角度 bin 的原地旋转。**不要用 `omni`**，它含横向滑移原语，违反 vy=0。若完全禁止原地转，就用 `ackermann`（只有前进和倒车）。
  2. `turning_radius`：取“希望的最小弧半径”。差速或四足没有物理下限，README 建议服务机器人一般取 0.4–1.0 m。生成器要求半径相对分辨率不能太小，否则结果不好。建议扫 0.3/0.5/0.8 m 三档做消融。
  3. `grid_resolution`：**必须等于全局 costmap 分辨率**（例如 0.05 m）。
  4. `num_of_headings`：只能是 8 的倍数，README 推荐 16。窄门对齐精度要求高时可试 32（代价是分支因子和耗时上升）。
  5. `stopping_threshold`：README 经验值 5。
  6. 生成后在 planner 参数中设 `lattice_filepath`。按需设 `allow_reverse_expansion: true`，配合较高的 `reverse_penalty`，让倒车只用于脱困或掉头。
  7. `rotation_penalty`：要足够大，防止“为省一点距离就原地转”造成路径不连续（README 原话警告）。
  8. footprint 来自 costmap 的 `footprint` 多边形（矩形加安全 padding）。inflation 半径要 ≥ 外接半径（约 0.43 m 加 padding），否则 Humble 会告警，快速判定也会失效。
  9. 对 vendor 步态：若机器人在低速弧线上跟踪差，可以只保留直线 + 原地转原语，相当于“折线 + 原地转”模式，接近 planned 的行为，便于公平对比。
- **在基准中的角色**：**短名单首选**（SE(2) 主候选）。

### 3.8 RRT* / BIT*（OMPL）
- **类别**：采样规划器。
- **职责与局限**：
  - RRT*：Karaman & Frazzoli, IJRR 2011。BIT*：Gammell, Srinivasa, Barfoot, ICRA 2015 / IJRR 2020。
  - 渐近最优、anytime、随机，适合高维。在 2D/SE(2) 栅格地图上，确定性和速度不如格搜索。
  - **采样规划无法证明“不可达”**，超时不等于不可行，所以“正确拒绝”指标天然吃亏。
- **URL**：https://github.com/ompl/ompl（最新 release 2.0.2，2026-08-14，已核实）。Humble 二进制 `ros-humble-ompl 1.7.0-4`（arm64 已核实）。
- **Nav2 集成**：Nav2 官方插件列表里**没有** OMPL 规划器插件（已核实），需要自写插件。
- **许可证**：BSD-3-Clause（LICENSE 已核实）。
- **淘汰理由**：没有官方 Nav2 插件；随机性导致可复现性差；无法给出可证明的拒绝。**可选用途**：在 oracle 的 borderline 用例上，用 OMPL 的 SE(2) / Reeds-Shepp 空间加 BIT* 跑长时间预算（例如 60 s），作为“第二意见”。

### 3.9 Nav2 Route Server（`nav2_route`）
- **类别**：路线图服务器（route graph server）。
- **职责**：
  - 在预定义导航图上做规划（README：Dijkstra，借鉴 Smac 的 A* 实现）。
  - 有向边，可表示单向车道。
  - 边打分插件：Distance、Time、Penalty、Semantic、Costmap、DynamicEdges、Start/GoalPoseOrientation。
  - 路线操作插件：AdjustSpeedLimit、CollisionMonitor（前瞻碰撞，可设 `reroute_on_collision`）、TimeMarker、ReroutingService、TriggerEvent。
  - 图文件解析只支持 GeoJSON。
  - 用 KD 树或 BFS 找最近可通行节点；支持运行时换图服务。
  - `ComputeRoute` 返回稀疏节点/边加致密 `nav_msgs/Path`；`ComputeAndTrackRoute` 负责跟踪进度并触发操作和重路由。
  - README 列出 7 种架构，其中第 6 种明确是**示教再现（Teach & Repeat）**，第 4 种是“first-mile / last-mile 自由空间规划 + 路线跟踪”。
- **局限**：
  - 一次求一条最优路线，没有 k 最短或备选路线 API。“备选路线”要靠把边标成 blocked（DynamicEdgesScorer / CostmapScorer `invalid_on_collision`）后重路由。
  - 路线本身不做 SE(2) footprint 可行性验证，图的质量由人负责。
  - Lyrical 路线图上 “Continued Route Server” 仍标注未完成（roadmaps.md）。
  - 角点平滑（`smooth_corners`）在 Kilted 迁移指南中列为新增；Humble 回移植是否包含，以 humble 源码为准（本次未逐一核对，未核实）。
- **算力证据**：README 给出 1,000 次随机实验，100 节点 0.0031 ms，10k 节点 0.232 ms，1M 节点 44.07 ms（硬件未说明，未核实）。
- **URL**：
  - https://github.com/ros-navigation/navigation2/tree/humble/nav2_route
  - 文档源码 https://github.com/ros-navigation/docs.nav2.org/blob/rolling/docs/configuration_and_development/configuration_guide/core_servers/route_server/configuring_route_server.md
  - 图生成教程（QGIS/RViz、LIF editor、SWAGGER）见 docs.nav2.org 的 `route_server_tools`
- **版本 / Humble**：1.1.19 首次包含（2025-09-19），1.1.20 修复二进制构建；arm64 `ros-humble-nav2-route 1.1.20-1` 已核实。Humble 回移植时间短（2025-07 合入），**成熟度需回归测试**。
- **许可证**：Apache-2.0。
- **与巡逻需求的对应关系**：

  | 需求 | Route Server 的对应能力 |
  |---|---|
  | 示教路线网络 | GeoJSON 图 |
  | 禁行和单向通道 | 有向边、Penalty |
  | 告警响应 | 图上最短路 + 自由空间 last-mile |
  | 回家 | 到充电站节点 + docking |
  | 堵塞绕行 | 标 blocked 后重路由 |

- **在基准中的角色**：**短名单**（路网层）。与 SE(2) 规划器组合测试，对应架构 2/4：路线 → 分段 ComputePathToPose。

### 3.10 图式路网的其他方案：OpenRMF lanes、Lanelet2、NVIDIA SWAGGER
- **OpenRMF**（`rmf_traffic`、`rmf_traffic_editor`、`rmf_ros2`、free_fleet）：
  - 类别：车队级路网与交通协商。
  - 职责：楼层图上画 lanes，调度和时空冲突协商，门禁、电梯集成。
  - Humble 版本：`rmf_traffic 3.0.3`、`rmf_ros2 2.1.8`，arm64 二进制有 rmf_traffic（已核实）。许可证 Apache-2.0。
  - 局限：面向多机器人调度，单机巡逻属于过度设计。社区帖子（2025）提到 free_fleet + Nav2 时机器人不一定严格守 lane（未核实）。
  - 淘汰理由：单机场景不需要。**多机或电梯场景再评估。**
- **Lanelet2**：
  - 类别：道路级车道拓扑与规则（自动驾驶）。
  - 版本与许可：BSD-3，Humble 1.2.3（arm64 已核实）。
  - 淘汰理由：语义面向道路交通，室内外混合巡逻用 GeoJSON 路线图更轻量。
- **NVIDIA SWAGGER**（https://github.com/nvidia-isaac/SWAGGER）：
  - 从占据栅格自动生成路线图，可导出 GeoJSON 给 `nav2_route`。
  - Apache-2.0；release `08-03-2026`（2026-08-03，已核实）。
  - 角色：**工具**。可用来从真实站点地图批量生成候选路线图，再与人工示教图对比。

### 3.11 其他相关（简述）
- **Nav2 Waypoint Follower**：
  - Humble 已有，arm64 二进制，Apache-2.0。
  - 按顺序导航一串位姿，在航点执行任务插件（Wait、Photo、Input）。
  - 适合“固定巡逻点 + 动作”，但不含路网拓扑和重路由。可与 Route Server 架构 3 组合。
- **Nav2 Docking**：
  - Humble 用独立仓库 `opennav_docking` 0.0.2-4（arm64 二进制已核实）。该 GitHub 仓库已 **archived**，Jazzy 起并入 navigation2。Apache-2.0。
  - 支持前进或倒车入坞的版本差异见 Jazzy/Kilted 迁移指南；Humble 0.0.2 的功能集是否包含倒车入坞，**未核实**。
  - 是“回家”任务的最后一段。属于安全/任务调研范畴，这里只列出。

---

## 4. B05 局部规划与动态避障候选（逐项）

### 4.1 Nav2 MPPI Controller
- **类别**：局部控制器 / 采样式 MPC（MPPI，Williams et al. ICRA 2016，IEEE 7487277）。
- **职责**：
  - 从上一周期最优控制序列加高斯扰动采样一批轨迹，用插件化 critic 打分，softmax 加权。
  - 能同时做路径跟踪和局部绕障，critic 不要求可微。
- **运动模型**（Humble 源码已核实）：`DiffDrive`、`Omni`、`Ackermann`。本机器人用 **DiffDrive**（vy 恒为 0）。倒车由 `vx_min<0` 控制，PreferForwardCritic 惩罚倒车。
- **Critic**：
  - Humble 共 12 个：Constraint、Cost、GoalAngle、Goal、Obstacles、PathAlign、PathAlignLegacy、PathAngle、PathFollow、PreferForward、Twirling、VelocityDeadband。
  - main 分支新增 OmniConstraint、Mecanum（Lyrical），并移除了 Legacy。
  - **VelocityDeadband** critic 可以用来建模步态死区。
- **局限**：
  - 只看 costmap，**不做显式的动态障碍预测**。动态障碍靠高频重算和 costmap 刷新“被动”应对。
  - 窄通道中 repulsion 权重不当会抖动或减速（官方文档原话）。
  - 预测时域受局部 costmap 尺寸约束（文档：时域 × vx_max 不能超过 costmap 半宽）。
  - Humble 版本是 **xtensor 实现**（humble `package.xml` 依赖 xtensor、xsimd、libomp，已核实）。Jazzy 起改为 Eigen 重写（迁移指南称性能 +40–45%），Kilted/Rolling 还有额外提速，均未回移植 Humble。
  - Humble **没有** `model_delay_*` 执行延迟补偿（Lyrical）和 open-loop 模式（Kilted）。
- **URL**：
  - https://github.com/ros-navigation/navigation2/tree/humble/nav2_mppi_controller
  - 文档源码 https://github.com/ros-navigation/docs.nav2.org/blob/rolling/docs/configuration_and_development/configuration_guide/controller_plugins/mppi_controller/configuring_mppic.md
  - ROSCon 2023 “On Use of Nav2 MPPI Controller”
- **版本 / Humble**：1.1.20，arm64 二进制已核实。humble 分支 2026-01 和 2026-03 还有回移植提交（对称目标角、轨迹积分优化），**尚未发版**。
- **算力证据**：

  | 来源 | 数据 | 可信度 |
  |---|---|---|
  | humble README | 4 代 i5 上 50+ Hz | 文档自述 |
  | rolling 文档 | 100+ Hz | 文档自述 |
  | Nav2 Discourse 2025-01-21（Kilted/Rolling 优化后） | Jetson Orin 上 55–60 Hz，约半个 CPU 核 | **社区报告，未核实，且不是 Humble 版本** |
  | 第三方 `mppi_controller_cuda`（MIT，2026-08） | AGX Orin + Humble 上 stock MPPI 占 65.4% 单核，CUDA 版 18.6% | 第三方自测，未核实 |

  结论：**Humble 版在 Orin 上的 Hz 和 CPU 必须实测**。
- **许可证**：**MIT**（humble `package.xml`），与 Nav2 其他包的 Apache-2.0 不同，商用义务是保留版权声明。
- **在基准中的角色**：**短名单首选**。

### 4.2 DWB（Nav2 DWA 实现）
- **类别**：局部控制器（动态窗口采样，Fox, Burgard, Thrun 1997）。
- **职责与局限**：
  - 在 (vx, vy, wz) 速度窗口内采样，前向模拟，再用 critic 打分。critic 包括 ObstacleFootprint、Oscillation、PathAlign、PathDist、GoalAlign、GoalDist、PreferForward、RotateToGoal、Twirling、BaseObstacle。
  - 有 `OscillationCritic` 专门抑制振荡。
  - 局限：常速度弧假设，视野短，窄通道和动态障碍下容易犹豫或振荡。调参维度多。
- **URL**：https://github.com/ros-navigation/navigation2/tree/humble/nav2_dwb_controller
- **版本**：Humble 1.1.20，arm64 二进制已核实。
- **许可证**：dwb_core 为 BSD-3-Clause（已核实）。
- **算力证据**：未核实（通常比 MPPI 轻，未实测）。
- **在基准中的角色**：**短名单**（经典反应式绕障基线，代表“ROS 1 时代默认方案”）。

### 4.3 Regulated Pure Pursuit（RPP）+ Rotation Shim
- **类别**：局部控制器（几何路径跟踪）。
- **职责与局限**：
  - 纯追踪基础上，按曲率和代价调节线速度；用自适应 lookahead；用 footprint 做碰撞前瞻（`use_collision_detection`、`max_allowed_time_to_collision_up_to_carrot`）；可倒车（`allow_reversing`，Humble 已核实）；可原地转向（`use_rotate_to_heading`）。
  - **不做绕障**，遇障只会减速或停车，等待重规划。这对“等待 vs 绕行”决策是清晰的对照。
  - Humble 没有 DWPP（Dynamic Window Pure Pursuit，Kilted→Lyrical，Ohnishi & Takahashi, RAS 2027，DOI 10.1016/j.robot.2026.105839）。
  - Humble 用 `desired_linear_vel`（Lyrical 改名为 `max_linear_vel`）。
- **URL**：
  - https://github.com/ros-navigation/navigation2/tree/humble/nav2_regulated_pure_pursuit_controller
  - 论文 Macenski et al. arXiv:2305.20026
- **版本**：Humble 1.1.20，arm64 二进制已核实。
- **许可证**：Apache-2.0。
- **在基准中的角色**：**短名单**。作为跟踪精度与鲁棒性基线，配合“全局重规划绕障”策略。与 planned 的“全局绕行 + 近场守卫”思路最接近。

### 4.4 Graceful Controller
- **类别**：局部控制器（位姿跟随平滑控制律）。
- **职责与局限**：
  - 基于 Park & Kuipers, ICRA 2011 / Park 2016 博士论文的 Lyapunov 平滑控制律，在 lookahead 处取 motion target。
  - Humble 参数（已核实）：`allow_backward`、`initial_rotation`、`final_rotation`、`k_phi`、`k_delta`、`beta`、`lambda`、`motion_target_dist`、`slowdown_radius` 等。
  - Jazzy 新增“迭代目标选择”和碰撞检测参数，Humble 没有，碰撞处理较弱。
  - 不做绕障。
- **URL**：https://github.com/ros-navigation/navigation2/tree/humble/nav2_graceful_controller
- **版本**：2024-02 回移植 Humble，1.1.20 arm64 二进制已核实。
- **许可证**：Apache-2.0。
- **在基准中的角色**：可选第 4 候选。轨迹平滑，适合四足步态舒适性评估。

### 4.5 Vector Pursuit Controller（Black Coffee Robotics）
- **类别**：局部控制器（螺旋理论几何跟踪，Wit 2000 博士论文）。
- **职责与局限**：
  - 同时利用 lookahead 点的位置和朝向；有自适应 lookahead、碰撞感知限速、原地旋转、可选倒车（README 已核实）。
  - 厂商自测称 1.5 m/s 时优于纯追踪（自述，未核实）。社区反馈在某演示环境里不如 RPP（Discourse 帖子，未核实）。
  - 不做绕障。
- **URL**：https://github.com/blackcoffeerobotics/vector_pursuit_controller
- **版本**：Humble `1.0.2-2`（arm64 二进制已核实）；Jazzy `2.0.0-1`；GitHub release 最新 2.0.1（日期未核实）；仓库 2026-10 仍有推送。
- **许可证**：Apache-2.0。
- **在基准中的角色**：可选，与 Graceful 二选一。

### 4.6 TEB（teb_local_planner）
- **类别**：局部控制器（时间弹性带优化，类 MPC，Rösmann et al.）。
- **职责与局限**：
  - 基于 g2o 稀疏优化轨迹和时间，支持 Ackermann、差速、全向、多拓扑（homotopy）。
  - 依赖 costmap_converter 把障碍转为多边形，可以处理动态障碍（带速度的 obstacle msg）。
- **ROS 2 状态**（已核实）：
  - `ros2-master` 分支最后提交 2024-11-10（“g2o jazzy compatibility” 等）。
  - `humble-devel` 分支最后提交 2022-09-12。
  - **Humble、Jazzy、Kilted、Lyrical 的 rosdistro 都没有 TEB 条目**，必须源码编译 TEB、costmap_converter、libg2o。
- **许可证**：TEB 为 BSD-3-Clause。costmap_converter 的 GitHub 许可证字段为空（未核实）。g2o 的部分可选求解器模块（如 CSparse/CHOLMOD）可能带 LGPL/GPL，**商用前须逐项审计**（未核实）。
- **淘汰理由**：没有二进制；维护停滞；参数多、CPU 占用高（未核实）；Nav2 文档定位 MPPI 为 “a successor to TEB”。

### 4.7 MPC / NMPC（acados、CasADi、Nav2 MPC 变体）
- **acados**（https://github.com/acados/acados）：
  - v0.6.1，2026-11-19（已核实）。BSD-2-Clause（LICENSE 已核实）。
  - 嵌入式实时 NMPC 求解器，生成 C 代码，ARM 上可行（求解器本身跨平台；Orin 上的性能未核实）。
- **CasADi**（https://github.com/casadi/casadi）：
  - LGPL-3.0（已核实）。商用分发须满足 LGPL 动态链接和可替换义务。
  - 常配 IPOPT（EPL-2.0）；HSL 线性求解器是专有许可（未核实具体条款）。
  - 正式版本号本次未从 release 列表取到（只看到 nightly），**未核实**。
- **Nav2 MPC 变体**：
  - `boschresearch/acados_nav2_plugins`：Apache-2.0，最后推送 2023-07-14，基本停滞。
  - `prox_mpc`（simone-contorno）：ProxQP SQP 的 NMPC Nav2 插件，Apache-2.0，**只有 Jazzy rosdistro 2.0.0-1**，没有 Humble。
  - `easynav_mpc_controller`：EasyNav 框架内的插件，不是 Nav2 插件；Humble arm64 二进制 0.5.1 已核实；求解器未核实。
  - `rst-tu-dortmund/mpc_local_planner`：**GPL-3.0**，ROS 1，2022 年后停更。**商用直接排除**。
- **淘汰理由（现阶段）**：Humble 上没有维护中的 Nav2 NMPC 插件；自研需要建立步态的动力学或延迟模型，并处理障碍约束凸化，工作量大。MPPI 已覆盖“预测式”需求。**保留为二期方向**：当系统辨识表明步态延迟显著、MPPI 跟踪误差不达标时，用 acados 做带延迟模型的路径跟踪 NMPC。

### 4.8 ORCA / RVO2
- **类别**：动态障碍或多智能体避碰（速度障碍法，van den Berg et al. ISRR 2009）。
- **职责与局限**：互惠避碰假设对方同样遵守 ORCA。行人和车辆不满足这个假设，只能退化为非互惠 VO。没有 Nav2 插件。
- **URL**：https://github.com/snape/RVO2。最新 release v2.0.2（2016-05-11），仓库 2026-12 仍有推送（已核实）。Apache-2.0。
- **角色**：**仿真中行人模型**（CrowdNav 类框架常用），或作为“速度空间可行性”参考。不作为机器人局部规划器入选。

### 4.9 EasyNavigation（2025–2026 新框架，观察项）
- https://github.com/EasyNavigation/EasyNavigation，Apache-2.0。
- Humble、Jazzy、Kilted、Lyrical 都有 rosdistro 二进制 0.5.x，Humble arm64 已核实。
- 自带 MPPI、MPC、RPP、VFF、SeReST 控制器，routes maps manager，以及 Nav2 bridge。
- 是替代 Nav2 的轻量框架，成熟度和生产案例未核实。**只观察，不入选**。

---

## 5. 动态障碍预测与社交导航

| 方案 | 类别 | 状态（已核实部分） | 许可证 | 结论 |
|---|---|---|---|---|
| 常速度（CV）外推 | 预测基线 | 算法简单，任何跟踪器的输出都可用 | — | **必备基线**：把 t+Δ 的占据区写入局部 costmap，或作为 MPPI critic 输入 |
| Kalman + 匈牙利（`ros-navigation/navigation2_dynamic` 的 `kf_hungarian_tracker`） | 多目标跟踪 + CV-KF | 2026-10/11 重新活跃（新增 `confirmation_frames`、按检测时间戳变换 TF 等）；Python + scipy + OpenCV KF；**没有 rosdistro 发布，需源码**；只有 master 分支 | Apache-2.0 | 可作为闭环实验中“预测模块”的开关因子；Orin 上 Python 性能未核实 |
| Nav2 social costmap layer（`robotics-upo/nav2_social_costmap_plugin`） | 社交代价层（距离 + 朝向的 proxemics） | humble 分支，最后推送 2024-11；依赖 people_msgs | MIT | 可选：对行人加 proxemics 代价；维护一般 |
| `MetroRobots/social_nav_ros` | 行人消息、工具、指标 | Humble 二进制 0.1.0（msgs/util）；`social_nav_metrics` 只有源码 | BSD-3 | 可复用其行人消息和指标定义 |
| Social Force（Helbing & Molnár 1995）/ pedsim_ros | 行人仿真模型 | pedsim_ros 只有 ROS 1，最后推送 2023-08 | BSD-2 | 不入选。HuNavSim 内部使用 social-force 类模型（未逐行核实） |
| ORCA/RVO2 | 行人模型或避碰 | 见 §4.8 | Apache-2.0 | 仿真用 |

**关于“等待 vs 绕行”决策**：Nav2 本身没有显式的等待/绕行决策器，靠行为树组合实现（Wait 行为、`PathLongerOnApproach` 装饰器、`IsStuck`、`WouldAControllerRecoveryHelp` 等，Humble 是否都有需以 humble 的 BT 插件列表为准，部分未核实）。

建议在基准中把“决策策略”当作独立因子，不要混进控制器对比。例如：
- 策略 A：遇阻先等 T 秒再全局重规划；
- 策略 B：立即局部绕行；
- 策略 C：基于 CV 预测，判断阻挡物是否会在 T 内离开。

---

## 6. 配套组件（简述，安全调研另行覆盖）

- **Nav2 Collision Monitor**：
  - Humble 1.1.20，arm64 二进制，Apache-2.0。
  - 独立于规划器的多边形 stop / slowdown / approach 安全层，对应 planned 的“近场守卫”。
  - 基准中**对所有候选统一开启同一配置**，或统一关闭并单独统计。否则会掩盖规划器差异。
  - Kilted/Lyrical 新增 CostmapSource、exclusion zones、debounce、toggle 服务等，Humble 没有。
- **Nav2 Velocity Smoother**：
  - Humble 有，Apache-2.0。
  - 对控制器输出做速度和加速度限幅。须与控制器限幅一致（Lyrical RPP 文档专门提醒）。
  - 对四足步态死区和量化可以加 deadband 设置（Humble 参数名以源码为准）。
- **Keep-out / Speed filter**：
  - Humble 有 costmap filters。
  - Lyrical 起 keepout 检查整个 footprint，Humble 只看中心点（迁移指南已核实）。**这是 Humble 的已知缺陷**：机器人边缘可能压进禁区。oracle 必须独立检查。

---

## 7. 基准与仿真工具

| 工具 | 类别 | 状态（已核实部分） | 许可证 | 用途和局限 |
|---|---|---|---|---|
| Nav2 `tools/planner_benchmarking` | 规划离线基准脚本 | humble、jazzy、kilted、main 都有。随机 100×100 地图，指标为规划耗时、路径长度、平均/最大代价（`process_data.py`） | Apache-2.0（随仓库） | **可直接改造**：换成真实站点地图和指定 start-goal，加 oracle 判定。没有可行性 oracle，也没有 footprint 检查 |
| Nav2 `tools/smoother_benchmarking` | 平滑器基准 | 同上 | 同上 | 次要 |
| Nav2 控制器基准脚本 | — | humble、jazzy、kilted、main 的 `tools/` 下**都没有** controller_benchmarking（已核实）；Nav2 M-Turtle 路线图把“Global Planner benchmark evaluation testing framework”列为待做 | — | 需自建 |
| `nav2_loopback_sim` | 无物理的运动学回环仿真 | 只在 Jazzy+（Kilted 迁移指南写着已转为 C++）；Humble 没有 | Apache-2.0 | 若要用，需在 Jazzy 容器中只跑仿真端；或自写等效节点 |
| BARN Challenge | 狭窄约束导航竞赛和数据集 | 300 个 5×5 m 元胞自动机世界；Jackal，2D LiDAR，2 m/s；2026 年加入 DynaBARN 动态障碍；物理赛算力限 i3 + 16 GB、无 GPU；评分 s = 1^success × OT / clip(AT, 2·OT, 8·OT)（2026 年上界改为 2·OT）；评测代码 ROS 1 用 https://github.com/Daffan/the-barn-challenge（MIT），ROS 2 有社区移植（未核实） | MIT | **可借用世界生成器和评分思路**，把 footprint 换成本机器人。原 Jackal 的尺寸和运动学不同，结果不可直接比较 |
| MRPB 1.0（ICRA 2021，arXiv:2011.00491） | 局部规划基准 | 代码 https://github.com/NKU-MobFly-Robotics/local-planning-benchmark ，ROS Noetic；许可 CC0-1.0（来自检索摘要，未核实） | CC0（未核实） | 借用安全、效率、平滑三类指标定义；不直接运行 |
| Arena-Rosnav / Arena 4.0（ICRA 2025，arXiv:2409.12471） | 社交导航开发和基准平台 | https://github.com/Arena-Rosnav/arena-rosnav（MIT，最后推送 2025-10，有 `humble` 和 `ros2` 分支）；文中称有 25+ 规划器、生成式场景；SocialNav2025 竞赛平台。旧仓库 ignc-research 为 GPL-2.0 | MIT | 集成重。可参考其场景和指标，不建议作为主平台 |
| HuNavSim / HuNavSim 2.0（RA-L 2023；arXiv:2507.17317，2025-07） | 人群行为仿真（ROS 2） | https://github.com/robotics-upo/hunav_sim（MIT，默认分支 v2.0，2026-12-04 仍有推送）；README 写 “Tested in ROS2 Humble”；有 Gazebo Classic、Gazebo Fortress、Isaac Sim、Webots wrapper；行为树驱动的人类行为；内置可扩展指标 | MIT | **推荐作为闭环动态行人源**（Humble 加 Gazebo Fortress） |
| Gazebo（gz-sim） | 物理仿真 | Apache-2.0；Humble 官方配对 Fortress（常识级，本次未重新核实）；仓库活跃 | Apache-2.0 | 主仿真器。腿式步态建议用“速度跟踪模型”替代真实腿部动力学 |
| NVIDIA Isaac Sim | 高保真 GPU 仿真 | https://github.com/isaac-sim/IsaacSim；v6.2.0（2026-10-14），v7.0.0a1 预发布；仓库代码 Apache-2.0，但构建或使用需要 Omniverse Kit SDK 等 NVIDIA 附加许可 | Apache-2.0 + NVIDIA 附加许可 | 需要 RTX 工作站（x86）；在 Orin 上运行未核实，也没有必要。适合传感器真实性实验，非首选 |

---

## 8. 2024–2026 主要进展（与本课题相关）

- **2024**：
  - Smac Planner 论文 arXiv:2401.13078。
  - Graceful 回移植 Humble（2024-02）。
  - Vector Pursuit 插件发布（Humble 1.0.x）。
  - Jazzy 发布：MPPI Eigen 重写（+40–45%）、Docking 并入、loopback sim、route 工具链起步。
  - Arena 4.0（arXiv 2024-09）。
- **2025**：
  - Kilted 1.4.0（2025-06-02）：Route Server 正式发布（Kilted 路线图打勾）、MPPI 轨迹校验插件和 open-loop、Following server、部分路径输出、规划器原生 viapoints、Collision Monitor exclusion zones 等。
  - Discourse（2025-01）报告 Smac 提速 20–25%，Orin 上 MPPI 55–60 Hz（社区报告，未核实）。
  - **Route Server 回移植 Humble**（2025-07 合入，1.1.19 于 2025-09 发布，1.1.20 于 2025-11 发布）。
  - HuNavSim 2.0（2025-07）。
  - SWAGGER 首个 release（2025-08-29）。
  - BARN 2025 第四届（IEEE RAM 33(1)）。
- **2026**：
  - Lyrical 1.5.0（2026-08-04）到 1.5.3（2026-10-17）：MPPI 逐轴延迟补偿、OmniConstraint 和 Mecanum critic、CostCritic OpenMP（8 线程约 5.9×）；Smac `max_traversal_cost`；keepout 整 footprint 检查；GetCosts `footprint_fill`（0.70×0.70 m footprint 的轮廓检查 0.28 µs、填充检查 3.57 µs）；DWPP；Vector Object Server；`nav2_ros_common`。
  - BARN 2026 加入 DynaBARN 动态障碍。
  - `navigation2_dynamic` 重新活跃。
  - 第三方 `mppi_controller_cuda`（2026-08）。
  - `prox_mpc` NMPC 插件进入 Jazzy rosdistro。
  - RESONATE 真实社交导航测试平台（arXiv 2611.02937，未细读）。
- **对 Humble 用户的含义**：大量改进停在 Jazzy+，Humble 只拿到了 Route Server、Graceful 和部分修复。建议基准**额外跑一组 Jazzy 或 Lyrical 版本**（只在 x86 仿真或离线规划中跑），量化“升级发行版”的收益，为后续升级决策提供数据。这一组不阻塞 Humble 主线。

---

## 9. 公平测试方法（通用部分）

### 9.1 公平性控制变量
1. **同一地图**：真实站点占据栅格（原始 SLAM 图加人工标注的 keep-out），分辨率统一 0.05 m。若 planned 内部用其他分辨率，需要记录，并在 oracle 层用同一原始图判定。
2. **同一 footprint**：0.7×0.5 m 矩形加统一安全 padding δ（例如 0.05 m，以项目安全要求为准）。所有候选用同一多边形；inflation 统一，且 ≥ 外接半径 + δ。
3. **同一 start–goal 集**：由 oracle 生成和标注，并公开随机种子。
4. **同一算力预算**：
   - 在 Orin 上固定 nvpmodel 功耗模式并锁频；被测节点用 `taskset` 绑定相同核数（建议全局规划 1 核、控制器 1 核）。
   - 同一超时：全局 1 s / 5 s 两档；控制器周期 20 Hz。
   - 对 Smac Hybrid，冷、热启动分别报告（`cache_obstacle_heuristic`）。
5. **同一安全层**：collision monitor 统一配置，或统一关闭。
6. **同一调参预算**：每个候选给相同的人工调参时长或贝叶斯优化迭代数，在**调参集**上调好，在**独立测试集**上报告。防止过拟合。
7. **版本冻结**：记录 apt 包版本（Humble 1.1.20-1）或 commit SHA、参数 YAML 和地图哈希。

### 9.2 独立几何可行性 oracle（必须）
- **原则**：不复用 Nav2 costmap 和膨胀，不复用任何被测规划器的碰撞检查代码。
- **输入**：
  - 原始占据栅格（未膨胀），加 keep-out 多边形；
  - 矩形 footprint（加 δ）；
  - 运动学约束：vy=0；是否允许倒车；是否允许原地转；最小转弯半径（如有）；最大单段倒车距离（如有）。
- **可行性判定（should-pass / should-reject）**：
  - 用**分辨率更细的 SE(2) 搜索**：2.5 cm × 72 或 144 个航向，原语含前进、倒车（可选）、原地转；碰撞检查用**连续扫掠多边形**（原地转按 ≤1° 步长，平移按 ≤1 cm 步长求并集），与原始栅格求交。
  - 用两档余量 δ−ε 与 δ+ε（例如 ε=2 cm）分别求解：
    - 两档都可行，标 should-pass；
    - 两档都不可行，标 should-reject；
    - 结论不同，标 **borderline**，单独统计，不计入正确率。
  - 对 should-reject，再用 OMPL BIT*（SE(2) / Reeds-Shepp）长时预算交叉验证，降低 oracle 自身漏解的风险。
- **路径验证器**（对每条输出路径）：
  - 致密插值后做扫掠 footprint 碰撞，与原始图加 keep-out 求交，得到 invalid 标记；
  - 最小间隙：footprint 边界到最近障碍的欧氏距离，用 EDT 计算；
  - 运动学一致性：|atan2(dy,dx) − θ| 与 0 或 π 的偏差（检测“偷偷横移”）；
  - 倒车段长度和尖点（cusp）数；
  - 原地转次数和总角度。
- **为什么必须独立**：
  - Smac Lattice 在 Humble 中不是严格扫掠检查；
  - Humble 的 keepout 只看中心点；
  - planned 自带“路线预检”，如果用它自己的检查判定自己，会循环论证。

### 9.3 指标定义
- **离线（单次规划）**：

  | 指标 | 定义 |
  |---|---|
  | success | 有输出，且路径验证器判定 valid |
  | false-accept | 输出了 oracle 判定 invalid 的路径（**最严重**） |
  | correct rejection | 对 should-reject 用例返回失败 |
  | false-reject | 对 should-pass 用例返回失败 |
  | time-to-reject | 从请求到返回失败的耗时 |
  | 路径质量 | 最小间隙、路径长度（相对 oracle 最优的比值）、尖点数、原地转总角度、曲率积分 |
  | 资源 | 规划耗时（p50/p95/max）、峰值内存 |

- **闭环（仿真）**：

  | 指标 | 定义 |
  |---|---|
  | success | 在时限内到达目标容差 |
  | collision | footprint 接触，任何一次即失败 |
  | 间隙 | 对静态和动态障碍的最小间隙（时间序列的最小值和 p5）；侵入行人个人空间的时长（如 <0.5 m 或 <1.2 m 两档） |
  | 效率 | time-to-goal、路径长度 |
  | 跟踪误差 | 相对当前全局路径的横向误差 RMS 和最大值 |
  | 振荡 | wz 每米符号翻转次数、前进与倒车切换次数、停走次数 |
  | 稳定性 | 重规划次数、恢复行为触发次数 |
  | 资源 | 控制周期超时比例、CPU% |
  | 等待 vs 绕行正确率 | 由场景脚本给出期望决策：阻挡物在 T 内离开时，期望等待；静止阻挡时，期望绕行 |

---

## 10. 短名单与基准计划

### 10.1 全局（B04）短名单：与 planned 对比
| # | 候选 | 理由 | 关键配置 |
|---|---|---|---|
| G1 | **Smac State Lattice** | 原生任意形状 footprint，可显式控制原地转和倒车原语 | 自生成 `diff` 原语（0.05 m、16 航向；半径 0.3/0.5/0.8 m 消融）；`allow_reverse_expansion` 开、关两组 |
| G2 | **Smac Hybrid-A*** | 成熟的 SE(2) 搜索，有启发式缓存 | `DUBIN` 与 `REEDS_SHEPP` 两组；`minimum_turning_radius` 同 G1 |
| G3 | **Smac 2D（对照）** | 量化“没有朝向检查”的误判，和 planned 的 A* 同类 | 内切、外接两种膨胀各一组 |
| G4 | **Route Server + G1 或 G2** | 巡逻路线网络、回家、告警响应、堵塞重路由 | 示教 GeoJSON 图，加 SWAGGER 自动图作对照；架构 2/4 |

淘汰：NavFn（与 G3 重复且质量差）、Theta*（点模型）、D* Lite/LPA*（没有 Nav2 插件）、OMPL RRT*/BIT*（没有插件、不能证明拒绝，只作 oracle 辅助）、OpenRMF/Lanelet2（单机过度设计）。

### 10.2 局部（B05）短名单
| # | 候选 | 理由 | 关键配置 |
|---|---|---|---|
| L1 | **MPPI** | 预测式、插件化，可局部绕障 | `DiffDrive`；`vx_min` 取 0 或负值两组；CostCritic `consider_footprint: true`；VelocityDeadband 按步态死区设置 |
| L2 | **RPP + Rotation Shim** | 跟踪精度基线，不局部绕障（遇阻停或等，靠全局重规划），与 planned 思路接近 | `use_collision_detection`；`allow_reversing` 视后向感知而定 |
| L3 | **DWB** | 经典反应式绕障基线 | `max_vel_y=0`；ObstacleFootprint 与 Oscillation critic |
| L4（可选） | Graceful 或 Vector Pursuit | 平滑性、舒适性 | 二选一 |

淘汰：TEB（没有二进制、停更、依赖许可证复杂）、mpc_local_planner（GPL-3）、acados 或 CasADi 自研 NMPC（二期）、prox_mpc（只有 Jazzy）、ORCA（假设不适用）、EasyNav（观察）。

### 10.3 （a）离线单次规划：真实站点占据图
1. **数据**：N 张真实站点地图（建议 ≥3 类场景：室内走廊、地下车库、室外园区）。人工标注 keep-out 和单向通道。
2. **用例生成**：
   - 随机 start–goal：按距离分层（<10 m、10–50 m、50–200 m、>200 m）。
   - 定向困难用例：
     - 门洞宽度从 W 到 L+0.4 m 按 5 cm 步进；
     - 90° 和 T 形拐角，走廊宽 0.7–1.5 m；
     - 死胡同掉头（考察倒车和原地转）；
     - 起点或终点贴墙（在膨胀区内）；
     - 目标落在 keep-out 内或紧邻 keep-out；
     - SLAM 缝隙（“差一点能过”）；
     - 回家（到坞前位姿，朝向严格）。
3. **标注**：用 oracle 打 should-pass、should-reject、borderline 标签。目标规模每类 ≥200 个，困难用例占比 ≥30%。
4. **执行**：
   - 在 Orin 上通过 `ComputePathToPose` action 逐个请求（改造 `tools/planner_benchmarking/metrics.py`）；
   - planned 通过同一接口适配层调用；
   - 每个用例冷启动、热启动各一次；
   - 超时 1 s / 5 s 两档。
5. **路线层（G4）**：
   - 在示教图上随机抽“告警点”，比较：
     - 纯自由空间规划；
     - 路线 + last-mile；
     - planned。
   - 随机封闭 1–3 条边，测重路由成功率和耗时。
6. **报告**：每个候选的混淆矩阵（pass/reject × 输出/失败）、false-accept 明细（必须逐条人工复核）、耗时分布、间隙分布。

### 10.4 （b）闭环仿真：含动态障碍
1. **平台**：Humble + Gazebo Fortress + HuNavSim（行人），再加脚本化车辆或小车（常速度或变速）。被测导航栈在 Orin 上运行（硬件在环，仿真在 x86），或在 x86 上用 cgroup 限 CPU 来模拟 Orin，并在 Orin 上抽样复核。
2. **机器人模型**：不建议仿真真实腿部动力学。用“步态速度跟踪模型”：vx、wz 一阶滞后，加纯延迟、死区、量化、最大加速度。参数**来自真机系统辨识**（阶跃和正弦扫频日志）。vy 恒为 0。
3. **感知**：
   - 两层：T1 用真值障碍直接注入 costmap，隔离规划能力；
   - T2 用仿真 LiDAR 和深度，加 STVL 或 obstacle layer，考察衰减和清除。
   - 动态障碍预测作为开关因子：无预测 / CV / KF（`kf_hungarian_tracker`）。
4. **场景**（每个 ×20 种子）：
   - 走廊对向行人；
   - 横穿行人；
   - 同向慢行行人（超车 vs 跟随）；
   - 门口站立行人（等待 vs 绕行，离开时间分 T<5 s 与静止两组）；
   - 遮挡后突然出现；
   - 车辆横穿（1.5–3 m/s）；
   - 2–5 人群组；
   - 窄通道会车（是否需要倒车让行）；
   - 静态临时障碍（纸箱）绕行；
   - 告警响应长距离导航中途插入障碍。
5. **组合**：全局固定为 G1 或 planned 的全局部分，局部在 L1–L4 和 planned 局部之间切换。另外跑 G4+L1 作为端到端组合。
6. **指标**：见 §9.3；每项报告均值、置信区间和最差 5%。

### 10.5 需要的 oracle 与工具（需自建）
1. **SE(2) 可行性 oracle**：离线 Python 或 C++，扫掠多边形，双余量判定。可用 Shapely 或自写栅格多边形光栅化；用 OMPL BIT* 做交叉验证。
2. **路径验证器**：同一代码库，离线和闭环共用。
3. **场景生成器**：基于真实地图和 oracle，生成困难用例集和 HuNavSim 场景 YAML。
4. **统一接口适配层**：让 planned 暴露 `ComputePathToPose` 和 `FollowPath` 等价接口，或用 rosbag 回放加离线调用。
5. **指标计算与报告脚本**：借用 MRPB 和 BARN 的指标定义，加入 `social_nav_metrics` 的行人指标（可选）。
6. **步态系统辨识**：真机日志采集脚本和参数拟合。

### 10.6 阻断条件（出现即判定该候选不进入下一阶段，或基准结论无效）
- **候选级阻断**：
  1. 在 should-reject 集上出现**任何未经人工复核排除的 false-accept**（路径扫掠碰撞或侵入 keep-out）。
  2. 闭环中出现任意 footprint 碰撞（T1 真值感知下）。
  3. 在 Orin 指定核数预算下，控制器不能稳定维持目标频率：控制周期超时 >1%，或 MPPI 在 20 Hz 下单核 CPU >80%（阈值待项目定）。
  4. 依赖 vy≠0 才能达成指标（运动学一致性检查不通过）。
  5. 需要 Humble 没有的功能才能工作，且无法通过参数或预处理替代（例如必须依赖 `max_traversal_cost` 才能在合理时间内拒绝）。这种情况转入“Jazzy+ 升级评估”。
  6. 许可证不可接受：GPL-3（如 mpc_local_planner）或许可链不清（TEB 的 g2o 可选模块、CasADi 的 LGPL 加 HSL）未经法务确认。
  7. 倒车行为在没有后向感知覆盖时被启用，这是安全前提不满足。
- **基准级阻断（基准本身无效，需要先修复）**：
  1. oracle 与人工抽检不一致率 >1%。
  2. 步态延迟和死区模型未经真机辨识（闭环结论不可外推）。
  3. 各候选的 footprint、padding、膨胀、collision monitor 配置不一致。
  4. Route Server 在 Humble 1.1.20 上的回归测试未通过（回移植时间短）。
  5. 设备上 Nav2 版本 <1.1.20，没有 `ros-humble-nav2-route` 二进制，需要先升级到 1.1.20。

---

## 11. 淘汰与保留汇总

| 候选 | 类别 | 结论 | 主要理由 |
|---|---|---|---|
| A* | 全局栅格 | 以 Smac 2D 代表 | 点模型 |
| Theta* (Nav2) | 全局栅格 | 淘汰（可选对照） | 点模型，折线拐角 |
| D* Lite / LPA* | 全局增量 | 淘汰 | 没有 Nav2 插件，收益可被缓存和路网替代 |
| NavFn | 全局栅格 | 淘汰（替补对照） | 与 Smac 2D 重复，有伪影 |
| Smac 2D | 全局栅格 | **对照组** | 量化缺少 SE(2) 的误判 |
| Smac Hybrid-A* | 运动学可行 | **短名单** | 成熟 SE(2)，有缓存 |
| Smac State Lattice | 运动学可行 | **短名单首选** | 任意 footprint，原语可控 |
| RRT*/BIT* (OMPL) | 采样 | 淘汰（oracle 辅助） | 没有插件，不能证明不可达 |
| Nav2 Route Server | 路线图 | **短名单** | Humble 1.1.20 已有，切合巡逻需求 |
| OpenRMF lanes | 路网 / 车队 | 暂缓 | 单机过度设计 |
| Lanelet2 | 路网 / 道路 | 淘汰 | 道路语义不匹配 |
| SWAGGER | 路线图生成工具 | 保留为工具 | 自动生成对照图 |
| MPPI | 局部 / 采样 MPC | **短名单首选** | 预测式，可局部绕障 |
| DWB | 局部 / 采样 | **短名单（基线）** | 经典反应式 |
| RPP (+Shim) | 局部 / 几何 | **短名单（基线）** | 跟踪基线，不绕障 |
| Graceful | 局部 / 控制律 | 可选 | 平滑；Humble 版碰撞处理弱 |
| Vector Pursuit | 局部 / 几何 | 可选 | 有 Humble 二进制，但属第三方 |
| TEB | 局部 / 优化 | 淘汰 | 没有二进制、停更、依赖复杂 |
| acados/CasADi NMPC | MPC | 二期 | 没有现成 Humble 插件 |
| prox_mpc | NMPC 插件 | 淘汰（Humble） | 只有 Jazzy |
| mpc_local_planner | MPC | 淘汰 | GPL-3、ROS 1 |
| ORCA/RVO2 | 动态避碰 | 仿真用 | 互惠假设不成立 |
| Social layers / social_nav_ros | 社交 | 可选因子 | 维护一般，可作代价层 |
| kf_hungarian_tracker | 预测 | 闭环因子 | 源码、Python |
| BARN / MRPB / Arena / HuNavSim / Gazebo / Isaac | 基准与仿真 | HuNavSim 加 Gazebo 为主，其余借鉴 | 见 §7 |

---

## 12. 未核实事项清单（后续需补查）
1. 所有候选在 **Orin（Humble 版本）** 上的规划耗时、控制频率和 CPU。现有数据都来自 x86 或 Kilted 以后的社区报告。
2. Humble 回移植的 `nav2_route` 是否包含 `smooth_corners` 等 Kilted 新特性。
3. `opennav_docking` 0.0.2（Humble）是否支持倒车入坞。
4. costmap_converter 和 g2o 可选模块的确切许可证。
5. CasADi 当前正式版本号；HSL 和 IPOPT 的商用条款细节。
6. BARN ROS 2 评测管线（社区移植）的可用性。
7. MRPB 仓库的许可证（检索摘要称 CC0-1.0）。
8. HuNavSim 内部行人模型的具体实现，以及与 Gazebo Fortress 在 Humble 上的兼容细节。
9. Isaac Sim 6.x 的 aarch64 支持情况（仿真预计运行在 x86 上，不影响结论）。
10. Humble BT 插件中“等待 vs 绕行”相关节点的确切集合。
11. Vector Pursuit 2.0.1 的发布日期。

---

## 13. 主要来源
- rosdistro：https://github.com/ros/rosdistro （`humble|jazzy|kilted|lyrical/distribution.yaml`，2026-12-05 拉取）
- ROS 2 arm64 二进制索引：http://packages.ros.org/ros2/ubuntu/dists/jammy/main/binary-arm64/Packages.gz （2026-12-05 拉取）
- Nav2 仓库与发布：https://github.com/ros-navigation/navigation2 （releases；humble 分支源码、`package.xml`、README：`nav2_smac_planner`、`nav2_smac_planner/lattice_primitives`、`nav2_route`、`nav2_mppi_controller`、`nav2_graceful_controller`、`nav2_regulated_pure_pursuit_controller`；`tools/planner_benchmarking`）
- Nav2 文档源码：https://github.com/ros-navigation/docs.nav2.org （rolling 分支：`navigation_plugins.md`、route server、MPPI、Smac、Graceful、RPP、Theta*、迁移指南 Jazzy/Kilted/Lyrical、`roadmaps.md`）
- Smac 论文：https://arxiv.org/abs/2401.13078
- RPP 论文：https://arxiv.org/abs/2305.20026
- MPPI：https://ieeexplore.ieee.org/document/7487277 ；ROSCon 2023 https://roscon.ros.org/2023/talks/On_Use_of_Nav2_MPPI_Controller.pdf
- Nav2 提速帖（2025-01-21）：https://discourse.openrobotics.org/t/nav2-speedups-in-mppi-smac-planner/41667
- mppi_controller_cuda 帖（2026-08）：https://discourse.openrobotics.org/t/mppi-controller-cuda-cuda-accelerated-mppi-local-planner-for-ros1-ros2/57260 ；https://github.com/datledoan/mppi_controller_cuda
- Vector Pursuit：https://github.com/blackcoffeerobotics/vector_pursuit_controller ；Wit 2000 https://apps.dtic.mil/sti/pdfs/ADA468928.pdf
- TEB：https://github.com/rst-tu-dortmund/teb_local_planner ；costmap_converter：https://github.com/rst-tu-dortmund/costmap_converter ；mpc_local_planner：https://github.com/rst-tu-dortmund/mpc_local_planner
- acados：https://github.com/acados/acados ；CasADi：https://github.com/casadi/casadi ；acados_nav2_plugins：https://github.com/boschresearch/acados_nav2_plugins ；prox_mpc：https://github.com/simone-contorno/prox_mpc
- OMPL：https://github.com/ompl/ompl ；RVO2：https://github.com/snape/RVO2
- navigation2_dynamic：https://github.com/ros-navigation/navigation2_dynamic
- Social：https://github.com/robotics-upo/nav2_social_costmap_plugin ；https://github.com/MetroRobots/social_nav_ros ；pedsim_ros https://github.com/srl-freiburg/pedsim_ros
- HuNavSim：https://github.com/robotics-upo/hunav_sim ；https://arxiv.org/abs/2305.01303 ；https://arxiv.org/abs/2507.17317
- Arena 4.0：https://arxiv.org/abs/2409.12471 ；https://github.com/Arena-Rosnav/arena-rosnav
- BARN：https://people.cs.gmu.edu/~xiao/Research/BARN_Challenge/BARN_Challenge26.html ；https://people.cs.gmu.edu/~xiao/Research/BARN_Challenge/BARN_Challenge25.html ；https://github.com/Daffan/the-barn-challenge
- MRPB：https://arxiv.org/abs/2011.00491 ；https://github.com/NKU-MobFly-Robotics/local-planning-benchmark
- OpenRMF：https://github.com/open-rmf/rmf_traffic ；https://github.com/open-rmf/rmf_ros2 ；Lanelet2：https://github.com/fzi-forschungszentrum-informatik/Lanelet2
- SWAGGER：https://github.com/nvidia-isaac/SWAGGER ；EasyNav：https://github.com/EasyNavigation/EasyNavigation
- Gazebo：https://github.com/gazebosim/gz-sim ；Isaac Sim：https://github.com/isaac-sim/IsaacSim
- 经典论文：
  - A*：Hart/Nilsson/Raphael 1968
  - Theta*：Nash et al. AAAI 2007
  - D* Lite：Koenig & Likhachev AAAI 2002
  - LPA*：Koenig et al. AIJ 2004
  - Hybrid-A*：Dolgov et al. IJRR 2010
  - 状态格：Pivtoraiko & Kelly 2005
  - RRT*：Karaman & Frazzoli IJRR 2011
  - BIT*：Gammell et al. ICRA 2015
  - DWA：Fox et al. 1997
  - ORCA：van den Berg et al. ISRR 2009
  - Social Force：Helbing & Molnár 1995
  - Graceful：Park & Kuipers ICRA 2011
  - DWPP：Ohnishi & Takahashi RAS 2027
