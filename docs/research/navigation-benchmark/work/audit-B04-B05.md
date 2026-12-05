# 审计：B04 全局路径规划 / B05 局部规划与动态避障

- 审计对象：worktree `/home/liang/Projects/D1_Max/navigation_research`，HEAD `61adc848`（分支 `research/navigation-benchmark`）；对照现场 build 39 = `7ef68c0e`（2026-11-27，`docs/定位回放基线报告.md:13`）。
- 审计日期：2026-12-05。
- 方法：只读代码、配置、测试和 git 历史。没有运行 ROS、Gazebo、bench、构建或 pytest。所有结论都以代码、配置为准，文档只作对照。每条结论附 `文件:行` 或测试名。
- 结论分级：**【已证实】**＝代码或配置直接可见；**【推测】**＝由代码路径推出，没有运行验证。
- 证据边界：仿真原始结果（`runs/` 被 gitignore）不在本 worktree。第 3 节里 K1/N1/F2 的数字，是子任务只读查看主检出 `/home/liang/Projects/D1_Max/d1max-patrol/runs/navpatrol-real/` 得到的。我只独立核对了对应提交的元数据（日期、祖先关系），没有重算。

---

## 0. 一页结论

1. **生产真正在用的是 Nav2，不是自研栈**。现场 env 是 `NAV=nav2`、`OBSTACLES=bridge`、`GUARD_BAND=legacy`（`docs/2026-12-03-POC故障复现与H1-H5验证.md:15`，build 39）。
   - 全局规划：Smac Lattice（diff 基元，最小转弯半径 0.5 m，允许倒车展开）。
   - 局部控制：MPPI（DiffDrive），走不动时由行为树换 RPP。走「查过的路」时用 FollowTight（MPPI 变体）。
   - 自研 `planned`（8 邻接 A* + 纯跟踪）只在 Nav2 未就绪时**按段兜底**，膨胀圆半径还被缩到 0.40 m。
   - 代码缺省值是 `straight`（直线桥），不是 planned（`main.py:162`、`assembly.py:56`）。
2. **没有 collision_monitor，没有 costmap filter（keepout / speed）**；也不起 velocity_smoother、smoother_server、waypoint_follower（`deploy/nav2/nexwar_nav2.launch.py:8-12,63-66`）。
   - 禁行区是转接节点烧进 `/map` 的致命格（`nav2bridge.py:250-251`）。
   - 限速由代理每拍算出来，经 `/speed_limit` 发给控制器。
   - 独立安全层是代理侧的「守卫」（`obstacles.py` ObstacleGuard）加禁行区回退检查。
3. **出发前路线检查（Route Validator）只看地图墙**：不看禁行区、路沿、动态障碍。
   - 规划器说「没路」时，结果记为 `unchecked`，照样交给 Nav2（`nav2_nav.py:826-828`）。
   - 紧急任务（报警出动、跟人，优先级 ≥ 80）完全跳过检查，也不受巡逻限速（`nav2_nav.py:610-611`、`hal_nav.py:315-333`）。
   - 所以「对不可行目标的正确拒绝」只覆盖「地图墙太窄 / 目标贴墙」这一类。
4. **示教路线网络并不存在**，现有的是网页手画的点-线图（W48）。
   - 没有关键帧、雷达特征，没有边的通行状态，没有被堵记忆和替代路线。
   - Nav2 后端下，沿路网的检查被拒就直接终局失败，没有绕过路网的兜底（`nav2_nav.py:648-656`）。planned 后端有兜底（`planned_nav.py:453-459`）。
5. **动态安全余量是占位数，现场又放宽了**：
   - 守卫按 `v·0.2 + v²/(2·0.5) + 0.3` 前推，延迟、减速度都注明「待真机量」（`obstacles.py:516-518`）。真机项 F24 被用户 11-24 豁免（`docs/真机验证.md:165`）。
   - 现场盲带策略是 `legacy`：两侧看不见的当没人，降速放行（`obstacles.py:59-64,702-703`）。
   - Nav2 costmap 又是 `track_unknown_space: false`（`params.yaml:324,370`），没有任何一层把两侧盲带当障碍。
   - 11-23~11-25 现场日志里遮挡限速是关的（`NEXWAR_NAV_OCC=off`，`runs/field-logs/2026-11-23-c40221/0-install/a04-boot-journal.txt:3-5`）。
6. **「仿真 1000 例整趟 88.5%」是被取代的 K1 跑次**（提交 `71ee5a95`，11-17 侧支，不在 HEAD 祖先链上），不是锁定基线。
   - 锁定基线是 N1：865/1000 = 86.5%（`CHANGELOG.md:9`，代码 `0c3ed9aa`）。
   - 两次都在 2D 栅格世界里跑，巡逻限速 0.6 m/s。现场 11-23 起是 1.0 m/s（`7c25c4e1`）。
   - 两次都没有「该拒」用例，没有几何判定器，没有真实场地地图。
7. **规划冻结（规范 §10）得到遵守**：`git diff 7ef68c0e..61adc848` 里规划相关文件只多了定位会话切换的钩子（`on_loc_session`、`loc_ack_why`）和 `floor_bounds`，算法和参数没动。
   - 但 HEAD 新增了运动仲裁（`MotionArbiter` + `Uncalibrated` 误差界）：**HEAD 上生产自主运动一律签不出许可**（`motion_permit.py:10-14`、`runtime.py:269-275`）。真机基线只能用 build 39。
8. **12-03 POC 的现场运动是厂家 App 手动下发的**（提交 `da852974`、`63d82486` 说明），没有我方规划器的现场数据。最近的我方 Nav2 现场数据是 11-20~11-25 C40221 商场。真机验证表里导航项 F01–F03、F05–F17、F24–F29 都被标「不用做」（`docs/真机验证.md:142-170`）。

---

## 1. 实际导航栈

### 1.1 后端选择：代码缺省、部署缺省、现场实际

| 层 | 值 | 证据 |
|---|---|---|
| 代理 CLI 缺省 | `--nav straight`（直线桥，不规划） | `packages/robot-agent/src/nexwar_agent/main.py:162`；`assembly.py:56,70-72` |
| 启动脚本 | `NEXWAR_NAV` 空 = straight；`planned` / `nav2` 需要显式写 | `deploy/nexwar_agent_start:24-26,51` |
| 装机模板 | 模板里 `NEXWAR_NAV=planned` 是注释；写了 `NEXWAR_NAV=nav2` 才 enable `nexwar_nav2` 单元 | `deploy/install.sh:522-524,882-893` |
| 约束 | `--nav nav2` 必须配 `--obstacles bridge` | `main.py:405-408` |
| Nav2 未就绪时 | 这一段退回 `PlannedNavBackend`，发 `nav_fallback`；`NEXWAR_NAV2_FALLBACK=0` 时改为直接失败 | `nav2_nav.py:428-430,574-584` |
| 现场实际（build 39，12-04 查机） | `LOCALIZER=bridge`、`NAV=nav2`、`OBSTACLES=bridge`、`GUARD_BAND=legacy` | `docs/2026-12-03-POC故障复现与H1-H5验证.md:15` |
| 现场 11-23~11-25 | `NAV=nav2` 自启；`legacy`（env 显式）；遮挡限速被 env 关掉 | `runs/field-logs/2026-11-23-c40221/0-install/one-click.txt:36`；`a04-boot-journal.txt:3,5`；`a10-switch-journal.txt:65,67` |
| 仿真 | `navbench.py` 缺省 `planned`，可选 `--backend nav2`；`navbench_patrol.py`、Gazebo bench 都是 Nav2 | `tools/navbench.py:338`；见第 3 节 |

结论：**生产 = Nav2 后端**（Nav2NavBackend 继承 PlannedNavBackend 的地图、区域、禁行区闸、定位看门；`nav2_nav.py:1-22,396-399`）。planned 只在 Nav2 掉线那一段兜底。

### 1.2 Nav2 节点：真正起了的、只配了没起的

| 组件 | 状态 | 证据 |
|---|---|---|
| controller_server（输出 → `/cmd_vel_nav`） | 起 | `nexwar_nav2.launch.py:63` |
| planner_server | 起 | `:64` |
| behavior_server（输出 → `/cmd_vel_behavior`） | 起 | `:65` |
| bt_navigator | 起 | `:66` |
| lifecycle_manager（bond_timeout 10 s） | 起 | `:67-72` |
| nav2bridge（Python 转接，respawn） | 起 | `:73-80` |
| velocity_smoother | **不起**（`params.yaml:496-524` 是死参数） | launch 文档串 `:8-12` |
| smoother_server、waypoint_follower | **不起**（`params.yaml:447-495` 是死参数） | 同上 |
| collision_monitor | **没配、没起**（开发机装了 1.1.20 包） | launch 只有上面 4 个 Nav2 节点 |
| map_server / AMCL | 不起：`/map` 由转接节点发；`map→odom` 由代理按定位器位姿算 | `nav2bridge.py:574-593`；`nav2_nav.py:349-356,1104-1111` |

### 1.3 Nav2 关键参数（`deploy/nav2/params.yaml`）

| 项 | 值 | 行 | 备注 |
|---|---|---|---|
| 全局规划器 | `nav2_smac_planner/SmacPlannerLattice` | 421 | 测试 `test_W47_Nav2参数_没有YAML别名_机身是矩形_用Lattice和MPPI` 核 |
| 运动基元 | `5cm_resolution/0.5m_turning_radius/diff/output.json` | 435 | 差速 + 原地转；**不用横移** |
| 倒车展开 / 罚 | `allow_reverse_expansion: true`，`reverse_penalty 2.0` | 438, 429 | |
| 规划容差 / 时限 | `tolerance 0.25`，`max_planning_time 5.0 s`，`max_iterations 1e6` | 423, 426, 424 | |
| 代价罚 / 旋转罚 | `cost_penalty 2.0`，`rotation_penalty 5.0` | 432-433 | |
| 内置平滑 | `smooth_path: true` | 439-446 | |
| 主控制器 FollowPath | MPPI，DiffDrive，`vx ∈ [-0.3, 1.0]`，`vy_max 0`，`wz_max 1.0`，`batch 400`，`time_steps 56 × 0.05 s`（2.8 s） | 129-146 | 可倒车（`vx_min -0.3`）；有 PreferForwardCritic（161） |
| MPPI 避障 critic | `consider_footprint true`，`collision_margin_distance 0.1`，`critical_weight 20` | 181-191 | |
| 备用控制器 RPP | `desired 0.4`，`allow_reversing false`，`use_collision_detection true`，最低速 0.15 | 103-128 | 只在行为树 Fallback 里用 |
| FollowTight | MPPI，`vx_max 0.4`，加重 PathAlign/PathFollow，`forward_preference false` | 218-297 | **不进行为树**；只由代理用 FollowPath 动作直接调（`nav2_nav.py:288,670-676`；`nav2bridge.py:744-755`） |
| 进度检查 | 15 s 内要挪出 0.3 m | 90-93 | |
| 到点检查 | xy 0.2 m，yaw 0.15 rad | 94-98 | |
| 控制频率 | 20 Hz | 78 | |
| 外形 | 矩形 `±0.515 × ±0.29`（物理 0.93×0.48 每边加 5 cm） | 323, 412 | 写死在 yaml 里，没引用 `nexwar_contract.footprint` |
| 膨胀 | `inflation_radius 0.6`，`cost_scaling_factor 4.0`（两张图都是） | 318-321, 407-410 | 外接圆 0.591 m，**只比膨胀半径小 0.9 cm**（见 R14） |
| 层 | local / global 都是 `static_layer + obstacle_layer + inflation_layer` | 314-317, 371-374 | local 也有静态层（门框教训） |
| 局部图 | rolling 10×10 m，0.05 m，odom 系，10 Hz | 305-312 | |
| 未知格 | `track_unknown_space: false`（两张图） | 324, 370 | 障碍层里没看过的格 = 空 |
| 静态层三值 | `trinary_costmap: false` → 路沿 70 换成约 177 的代价（可穿越的高代价） | 304, 363 | 转接节点发 `CURB_OCC=70`（`nav2bridge.py:205,235`） |
| 障碍源 | `/nexwar/obs_occ` 只标记、`/nexwar/obs_free` 只清除，`persistence 0`，标记最远 5 m | 325-353 | 点云由代理感知栅格转来（`nav2bridge.py:142-159,562-572`） |
| 脚下清空 | `footprint_clearing_enabled: true` | 328, 378 | |
| 限速话题 | `speed_limit_topic: speed_limit` | 298 | 代理每拍发，≥ 0.4 时按百分比发（`nav2bridge.py:270-281`） |
| 行为树 | `navigate_to_pose_d1max.xml` / `navigate_through_poses_d1max.xml` | 66-68 | |

**行为树**（两份同构）：
- `RecoveryNode` 最多 6 轮（`navigate_to_pose_d1max.xml:13`）。
- 1 Hz 重规划（`:15`）。
- 跟线 `Fallback MppiThenRpp`（`:22`）。
- 脱困是 `RoundRobin`：清代价图 → `Wait 5 s` → `BackUp 0.30 m @ 0.15 m/s`（`:31-37`）。**去掉了 Spin**。
- through_poses 版另有 `RemovePassedGoals radius 1.5`（`navigate_through_poses_d1max.xml:16`）。

**/map 的生成**（`nav2bridge.py:222-252`）：
- `load_floor` 的「可通行」= 占用概率 < free_thresh；**未知和占用都是 100**（`:231-232`；`costmap.py:134-143`）。
- 路沿格是 70；禁行区（含 erase 区、限速低于死区的「当禁行」区）多边形烧成 100（`:250-251`；`nav2_nav.py:510-511`；`planned_nav.py:384-391`）。
- 机器人脚下的残影可临时擦掉（`clear`）。
- **禁行区不按定位 σ 加宽**。planned 的代价图按 σ 加宽（`costmap.py:280-285`；`planned_nav.py:365-367,626-637`）。

### 1.4 代理在 Nav2 外面叠的层（Nav2NavBackend）

| 层 | 做什么 | 证据 |
|---|---|---|
| 出发前路线检查（Route Validator V1.0） | 向转接节点要 Smac 路线（`plan` → `ComputePathToPose`），按 5 cm 插值，查「1.03×0.58 车身四边外扩多少碰墙」；< 0.10 m 拒，0.10–0.20 m 放行但标 tight；头 0.5 m 不查；地图外当墙 | `route_check.py:1-37,56-63,115-190`；`nav2_nav.py:800-835`；`nav2bridge.py:837-877` |
| 余量不够时的局部搜索 | (x, y, 72 档朝向) 闵可夫斯基和 + 前进 / 后退 / 原地转，按 0.20 → 0.15 → 0.10 递减搜；拼回后整条复查；放行的整条路交给 FollowTight 照走（Smac 不再另规划） | `route_check.py:166-171,215-256`；`route_cspace.py:1-70` |
| 绕开重查 | 拒的那一处半径 0.5 m 临时当禁行区，重新要路线（只在**没有路网**时） | `nav2_nav.py:648-657,873-901` |
| 终点放宽朝向 | 引擎说朝向无所谓时，改成开进去的方向 | `nav2_nav.py:837-871` |
| 窄处先倒出 | 站在转不开的地方、下一段在身后 → 沿来路倒退最多 8 m 再查 | `nav2_nav.py:297-307,714-765` |
| 速度上限 | min(看得清就快, 遮挡限速 E2, 任务/巡逻/定位, 禁行区刹车, 限速区) → 同时送 Nav2 和截代理命令 | `nav2_nav.py:1258-1267,1095-1111` |
| 看得清就快（近人降速） | 地图之外的东西一律当人：1 m 内 0.3，2 m 内 0.6，否则 1.0 | `nav2_nav.py:127-136,2227-2272` |
| 遮挡限速 | E2：视野锥里的阴影按「反应 0.5 s + 刹停」限速；环境变量可关；没有视野表时也关 | `nav2_nav.py:99-125,413-426`；`runtime.py:342-362` |
| 禁行区回退检查 | 机身矩形 + σ + 刹车距离：压上 → FAILED；快碰到 → 这一拍刹住 | `nav2_nav.py:1143-1152`；`planned_nav.py:567-612` |
| 原地转查地图墙 | vx < 0.05 当原地转，扫到地图墙不转 | `nav2_nav.py:313-316,1268-1272,2391-2406` |
| 守卫（独立安全层） | 每条命令按「延迟 + 刹停 + 0.3 m」前推机身矩形，查感知记忆；hit / blind / data 一律停，unknown 降到 0.3 m/s 再查 | `nav2_nav.py:1273-1288`；`obstacles.py:512-711` |
| 恢复链 | 20 s 没进展，或 10 s 内转向反号 ≥ 4 次（打转）→ ① 重发目标 → ② 沿原路倒退 1.5 m → ③ K 字挪 → 停，报 `controller_stalled` | `nav2_nav.py:212-226,1396-1436` |
| Nav2 失败分类 | 照查过的路走时先换 RPP（带倒车段的不换），再重查 2 次；目标被占 / 被困 / 起点致命 / 没路，分别报码 | `nav2_nav.py:1956-2036` |
| 走廊掉头接管、台阶打滑脱困、到点只差朝向时自己转、近终点 15 s 停滞算到 | — | `nav2_nav.py:247-265,197-211,146-148,167-172` |

### 1.5 自研 planned 栈（只在 Nav2 掉线时兜底；`--nav planned` 时是主栈）

- 代价图：0.1 m 栅格，硬挡 = 占用 + 未知 + 禁行区（按 σ 加宽）；致命区 = 硬挡按圆膨胀（缺省外接圆 0.52 + 0.05 m）；外加 0.3 m 软代价带（`contract/planning/costmap.py:1-33,277-294`）。
- 规划：8 邻接 A*，视线剪枝，子进程里跑，20 s 超时（`contract/planning/astar.py:1-30`；`planning/planner.py:21-87`）。
- 跟踪：前视 0.6 m 纯跟踪；偏离 > 0.3 m 重规划，最多 3 次；被挡 2 s 后记临时障碍再绕，20 s 放弃；前方 3 m 路上有新障碍时提前绕（`planned_nav.py:72-175,966-1066,1070-1110`）。
- **作为 Nav2 兜底时膨胀半径是 0.35 + 0.05 = 0.40 m**（`nav2_nav.py:359-363,398`），比车身半长 0.515 m 还小。窄处原地转「靠守卫兜底」，见 R8。

### 1.6 HEAD 和 build 39 的差别

- 规划、控制相关文件（`bridges/*.py`、`route_check.py`、`route_cspace.py`、`obstacles.py`、`contract/planning`、`nav2bridge.py`、`routenet.py`、`deploy/nav2/*`）在 `7ef68c0e..61adc848` 之间：
  - 只多了定位会话切换后作废旧路线、旧速度的逻辑（`nav2_nav.py:1048-1072,1210-1213,1234-1243`；`planned_nav.py:284-307`）；
  - 加了 `ObstacleView.space`；
  - 加了 `costmap.floor_bounds`。
  
  **规划冻结得到遵守。**
- `motion_permit.py` 在 build 39 中**不存在**，HEAD 有：
  - `AgentRuntime` 在唯一的 `hal.set_velocity` 闸上装了仲裁器（`runtime.py:269-275,292`）；
  - 生产误差界只有 `Uncalibrated`，「生产自主运动默认不许动」（`motion_permit.py:10-14`），安全余量也全是未标定（`safety_margin.py:1-23`）。
  - **HEAD 不能在真机上做自主导航基线**。仿真 bench 不经过 AgentRuntime（第 3 节），不受影响。

---

## 2. B04 / B05 逐项对照

图例：✅ 有；◐ 部分或有条件；❌ 没有。「测」列：U = 单元或接口测试（假转接、纯函数）；S2D = pytest/navbench 的 2D 闭环台；SNav2 = 真 Nav2 + 2D 世界（navbench `--backend nav2` / navbench_patrol）；GZ = Gazebo bench；F = 真机。

### 2.1 B04 全局路径规划

| 子项 | 实现 | 测 | 缺口 / 备注 |
|---|---|---|---|
| 矩形外形 | ✅ Nav2 footprint 矩形（`params.yaml:323,412`）；Route Validator 按矩形逐位姿（`route_check.py:115-144`）；守卫按矩形扫（`obstacles.py:554-586`） | U：`test_route_check.py`（17 个）、`test_W47_Nav2参数_没有YAML别名_机身是矩形_用Lattice和MPPI`；GZ 的 box 模型 1.03×0.58 | 车身常数只有一套 0.93×0.48（`contract/footprint.py:16-22`），**不分上装配置**（规范 §4 要求按上装分）；Nav2 yaml 写死，没引用常数 |
| 扫掠外形（转弯、原地转） | ✅ Smac Lattice 按 footprint 查基元；Validator 插值按车身角点弧长 ≤ 5 cm（`route_check.py:96-112`）；局部搜索查旋转扫掠（`route_cspace.py:9-23`） | U：`test_外审_原地转半圈_中间转到横着时扫到墙_要查出来`、`test_外审_插值按车身角点限步_转一个大角也拆细`、`test_L弯_按车身朝向扫` | Validator 头 0.5 m 不查（`route_check.py:57`）；起步原地转由 `_start_ok` 部分补上（`:259-273`） |
| 可达性 / 可行性预判 | ◐ 墙余量 < 0.10 m 拒（`route_too_narrow` / `goal_too_close_to_wall`）；终点落在膨胀圈里挪到最近能站的点（`nav2_nav.py:932-948`） | U：`test_V1_路线检查_走廊太窄_出发前拒绝_报最窄处_不发目标`；GZ `route_gate` + 判定器（误拒 / 正拒 / 漏拒） | **规划器说没路 = unchecked，照样交给 Nav2**（`nav2_nav.py:826-828`；测试 `test_外审_规划器说没路_算没查成_守卫健康时交给Nav2报失败`）；超时 3 s（`:153`，Smac 允许 5 s）、路线超 5000 位姿（`navbridge.py:105`）也是 unchecked；禁行区、路沿、动态障碍不在检查里 |
| 窄弯 / 倒车 | ✅ Lattice 允许倒车展开；局部搜索有后退（代价 ×3）；窄处倒出、沿原路倒退；MPPI 可倒车 0.3 m/s | U：`test_route_local_search.py`（12 个）、`test_route_recover.py`（12 个）；GZ `tight_{L,S,deadend}_w090..w150`；F：F04 窄路 11-24 ✅（`docs/真机验证.md:145`） | 1.3 m 死胡同掉头真机没复测（F28 豁免）；RPP 不倒车（`params.yaml:124`）；倒车时守卫要后雷达 + 外参标过（strict），legacy 下放行 |
| 禁行区 | ✅ 烧进 `/map`（`nav2bridge.py:250-251`）；代理每拍回退检查 + 刹车减速；终点在禁行区里拒（`nav2_nav.py:588-589`）；硬禁区遥控守（`zone_guard.py`） | U：`test_地图烧禁行区`、`test_外审R6_Nav2往后退时_禁行区提前刹按后退方向查`、`test_runtime_zones.py`（14 个）、`test_teleop_zones.py`（13 个） | Nav2 那份**不按 σ 加宽**；**Validator 和局部搜索不看禁行区**（`route_check.py:23-27` 只看墙；`route_cspace` 无 zone） → 搜出来的 FollowTight 路线可能贴着或穿过禁行区，只靠 MPPI 的代价和代理闸挡住（R5） |
| 代价地图 | ✅ static + obstacle + inflation；路沿中间代价；未知 = 墙（静态层） | U：`test_路沿层_空地上的路沿格给中间代价_墙和禁行区照样是挡_没有路沿文件照旧`；`test_loc_grid.py`（38 个） | 障碍层不追踪未知（盲带当空）；没有 keepout / speed filter；没有 3D 地形层、负障碍 |
| 示教路线网络 | ❌ 示教 / ◐ 手画路网：点 + 双向线，Dijkstra，投影上下路网，离网段代价 ×3（`contract/routenet.py:1-29,131-209`）；站点只核点、线不进禁行区（`site-node/.../route_nets.py:1-5,92`） | U：`test_routenet.py`（14 个）、`test_route_net_agent.py`（4 个）、`test_W48_有路网_…`、`test_外审POC_I5_有路网的普通任务_照样查路线…`；SNav2：navbench `roadnet_L` 5/5（W48 文档 §六） | 没有关键帧、雷达特征、辨识度（规范 §5）；**保存时不查墙和宽度**；真机 F17 豁免没测；路网段数上限 500 点 / 1000 线 |
| 替代路线（被堵） | ◐ 只有临时手段：Validator 拒后半径 0.5 m 临时绕开（只这一趟，没路网时才做）；恢复链退原路后把卡点标成临时禁行；planned 路网段规划不出时这一次不走路网（`route_net_bypassed`） | U：`test_出发前卡在窄口_标成绕开重新查_走宽口那条`、`test_脱困_走着走着卡住_重新规划不管用_沿原路退回去再规划`、`test_路网上有一段规划不出来_这一次直接走_发事件` | 没有边级的「被堵」状态和记忆，没有「已验证的替代路线」（规范 §5）；**Nav2 后端有路网时被拒就终局失败**（`nav2_nav.py:648-656`），跟 W48 文档写的不一致 |
| 自主返航 | ✅ `return_to(home)` 走同一条管线（含路网）；后端不支持时引擎沿来路回（`engine/machine.py:986-1011`） | U：`test_planned_engine.py`、W70 回原点相关的 Nav2 测试 | 「经路线网络回充电桩」：路网有就用，没有专门的返航路线；自动回充不进 V1（`CHANGELOG.md:11`） |
| 告警响应 | ◐ 优先级 ≥ 80 = 紧急：**不做路线检查**、不限巡逻速度（`engine_goto.py:99-101`；`hal_nav.py:315-333`；`nav2_nav.py:610-611`）；守卫健康才走 | U：`test_两种走法_紧急任务不做路线检查_直接交给Nav2_回到普通又查`、`test_外审_紧急任务不查路线_也算没查成_要守卫健康`；真机 F10 豁免 | 规范 §5 要求「在定位和通行条件满足的区域内自由规划（需验证）」：没有区域约束，反而**少了**一道检查 |
| 规划失败可解释 | ✅ 原因码表（`contract/navcodes`）；Nav2 失败分 6 类（`nav2_nav.py:1981-2036`） | U：`test_navcodes_contract.py`、`test_W71_机器人自己四周都被判成挡_…` | Smac 规划耗时、展开数不记录 |

### 2.2 B05 局部规划与动态避障

| 子项 | 实现 | 测 | 缺口 / 备注 |
|---|---|---|---|
| 静态障碍绕行 | ✅ 障碍层 + 1 Hz 重规划 + MPPI 避障 critic；FollowTight 照查过的路走时只能局部偏，偏不过去 → 换 RPP → 重查 ≤ 2 次（`nav2_nav.py:1963-1974`） | U：`test_obstacle_avoid.py`（78 个，planned）；SNav2：navbench `c1_box`、`sudden_box` 等；GZ；F：F05 半做（11-02 人站路上 4 次都绕开，`docs/真机验证.md:146`） | 走 FollowPath 动作（照查过的路）**不经过行为树**：没有 1 Hz 重规划和 BT 脱困，全靠代理逻辑 |
| 让行行人 / 车辆 | ◐ 不分类：地图之外的东西都当人，按距离降速（0.3 / 0.6 / 1.0）；遮挡限速 E2；守卫按刹停距离停 | U：`test_W70_看得清就快_人2米内降到0点6_1米内0点3_别的到1点0`、`test_V1_遮挡限速_*`（7 个）；GZ 的 actor 场景；F：F18 ✅（11-04） | **没有行人跟踪、速度预测、让行策略**；人员检测（`persons.py`）只用于事件、跟人、保持距离，不进导航；锥形视野下停车场人/车侧面撞擦 8/200、14/200（`docs/导航V1-设计.md:166-178`）；现场关了遮挡限速 |
| 倒车 | ✅ MPPI `vx_min -0.3`，代理按限速同比例缩（`nav2_nav.py:143-145`）；BT BackUp 0.3 m；退原路 1.5 m；窄处倒出 ≤ 8 m | U：`test_外审复查P3_MPPI倒车被限速压到死区以下_照最小能走的倒车执行`、`test_外审POC_C2_沿原路倒退_*`（4 个）、`test_工单21_终点就在身后06米_…` | 倒车看得少；legacy 下后方未知也降速放行；倒车速度只有 0.15–0.3，接近死区 0.13 |
| 窄道 | ✅ 见 B04；守卫 `BODY_EDGE_TOL_M` 两侧 2 cm 不查（`obstacles.py:107-109`） | 见 B04；F04 ✅ | 1.10–1.25 m 窄道里点偏离中线时 MPPI、RPP 都 aborted（`docs/真机验证.md:145`，11-20 记录） |
| 振荡 | ◐ 运行时检测：10 s 内转向反号 ≥ 4 次 → 恢复链（`nav2_nav.py:222-226,1372-1387,1407`）；30 s 没进展报 `nav_blocked`（`:173-180`） | U：没有单独测打转判据，只在 `test_脱困_走着走着卡住_重新规划不管用_沿原路退回去再规划` 里用「左右扭」间接触发；`test_W72_离终点还远_原地打转30秒没进展_报被挡_走起来了报恢复` | **没有任何 bench 统计振荡率**（规范 §9 要 ≤ 2%） |
| 等待 vs 绕行 | ◐ 没有显式策略：Nav2 下守卫停车，Nav2 自己按障碍层重规划绕；planned 下被挡 2 s 后绕、20 s 放弃（`planned_nav.py:82-86`）；Nav2 下 20 s 没进展进恢复链 | U：`test_守卫只拦真看到的挡_拦久了报被挡`；F06（拿走箱子后马上走）Nav2 没测 | 不区分动态和静态障碍；不判「人会走开」 |
| 路径跟踪 | ✅ MPPI FollowPath / FollowTight，RPP 兜底；planned 用纯跟踪 | 仿真 T2：53 个照路走场景，偏离 P95 中位 0.079 m（只有注释，`params.yaml:215-217`，原始数据不在库里） | **没有跟踪误差指标**：Gazebo bench 写了 `paths.jsonl`，没人读（第 5 节） |
| 动态安全余量 | ◐ 守卫按速度前推（`obstacles.py:529-535`）；看得清就快、遮挡限速随速度变；定位变差限 0.3 m/s（`hal_nav.py:57`）；`safety_margin.py` 框架（横向、纵向、σ）已写但生产参数全未标定，HEAD 上直接拒签 | U：`test_guard_transition.py`、`test_guard_unknown_rules.py`（23 个）、`test_safety_margin_space.py` | 延迟 0.2 s、减速度 0.5 m/s² 是占位数；F24 刹停实测豁免；感知延迟、定位误差、障碍速度都不进守卫余量（规范 §3 要求都进） |

---

## 3. 现有仿真 / bench 基础设施

### 3.1 总表

| Bench | 仿真类型 | 被测对象 | 场景 | 真实地图 | 判定器 | 指标 |
|---|---|---|---|---|---|---|
| pytest 闭环台（`packages/robot-agent/tests/obs_world.py`、`test_obstacle_avoid.台子`） | 2D 栅格运动学；真值障碍、锥形视野、感知延迟、链路延迟、起步切步态 | planned / Nav2NavBackend（假转接） | 单元测试里写死 | 否 | 否 | 断言 |
| `tools/navbench.py` + `navbench_scenarios.json` | 同上 2D 台 | `--backend planned`（缺省）或 `nav2`（拉起 `deploy/nav2/nexwar_nav2.launch.py` 真 Nav2） | 15 个，只有 `dead_end` 是 expect fail | 否 | 否 | ok、crashed、time_s、stops、blocked、replans（`:255`，不进汇总表）、must_pass |
| `tools/navbench_patrol.py` + `navpatrol_real.py` | 同上 2D 台，墙钟按 0.1 s 拍子走；Gazebo 格式的 `case.json` | 正式 `MissionEngine` + `Nav2NavBackend` + `ObstacleGuard` + 区域 + 真 Nav2 | `navpatrol_real.py` 生成 10 类「真实布局」× N 种子，全部 expect arrive；门槛是 0.44 m 各向同性 BFS（不是 geom_oracle） | 否（合成） | 否（结果里 `oracle` 为 None） | engine_state、到点数、撞静态 / 地图外 / actor、min_body_clear、recovery_steps、事件计数 |
| `tools/nav_stability_bench/` | Ignition Gazebo Fortress；无重力 box + VelocityControl（理想运动学）+ gpu_lidar 720 线 10 Hz；`faulted_tf` 给真值加噪 / 跳变 / 掉线 | 真 Nav2（生产 params + 行为树）+ `goal_driver`（**重写**的代理重试逻辑，不是正式后端） | 21 个 | 否 | 否 | success、碰撞、最小间距、TTC 等 |
| `tools/nav_stability_bench_dev/` | 同上，加 actor（人 / 车）、`exec_model`（滞后、增益误差、死区）、`sensor_proxy`（延迟、丢帧、盲带） | 真 Nav2 + 可选正式守卫（`agent_guard.py` 引 `nexwar_agent.obstacles`）+ 可选正式 Validator（`route_gate.py` 调 `route_check.check_route`） | `scenarios.yaml` 46（4 个 blocked，2 个 plaza 现场图）、`scenarios_p0.yaml` 93（38 个 blocked）、`scenarios_ab.yaml` 33 | 只有 `plaza-c40221-v2`（`runs/field-c40221/maps-build/…`，**本 worktree 没有**） | **有**：`geom_oracle.py`（独立实现） | success、goals_reached、collision、min LiDAR / 车身间距、min TTC、odom 距离、route_checks / rechecks / retreats / detours；`sweep_report.py` 出误拒 / 正拒 / 漏拒 |
| `tools/w10_plan_bench.py` | 离线，无仿真 | 自研代价图构建 + A* | 对 `floor.pgm` 随机抽 N 对 | 是（任意地图目录） | 否 | 代价图耗时、规划耗时、点数 |
| `tools/goal_margin.py` | 诊断 | `route_check.pose_margins` 单点解释 | — | 是 | — | — |
| `experimental/` | 只有 `motion-experiment/`（运动实验许可） | — | — | — | — | 跟规划无关 |

### 3.2 独立几何判定器（该过 / 该拒）

- `tools/nav_stability_bench_dev/geom_oracle.py:1-25`：在整张图上做 (x, y, 72 档朝向) 全搜索。
  - 闵可夫斯基和，档间原地转按 5 个角度取扫掠并集。
  - `diff` 模式只能沿车头前后走（跟正式控制器一致）；`omni` 只做探索。
  - 用 scipy 连通块。
- `oracle_label.py:28-46`：逐段标 `feasible`（每边 0.10 m）、`feasible_want`（0.20 m）、`feasible_omni`。**只看地图墙**，不看地图外的箱子和 actor。
- `sweep_report.py:251-287`：按判定器出误拒率、正确拒绝、漏拒、漏拒里真撞。
- 跟 Validator 的独立性：共享 `load_walls` 和车身常数，搜索算法独立。`route_cspace.py:24-26` 自己也说两套是独立实现。
- **只有 Gazebo dev bench 接了判定器**。navbench / navbench_patrol 没有该拒用例，也没有判定器。

### 3.3 「1000 例 88.5%」的出处

| 说法 | 出处 | 实际 |
|---|---|---|
| 「仿真 1000 例整趟 88.5% 是研发里程碑」 | `docs/自主导航能力规范-V0.1.md:283`（首次出现在提交 `62e5f80f`，12-03）；`导航审计-V0.1.md:74`；`自主导航能力-全量进度评估-20261204.md:122` | **都没注明来源** |
| 锁定基线 | `CHANGELOG.md:9`：「整趟巡逻 1000 个用例，865 个跑完全程，到点率 94.6%」（决策 81，11-18） | N1：代码 `0c3ed9aa`，865/1000 = **86.5%** |
| 88.5% 的来历 | 子任务核对主检出 `runs/navpatrol-real/K1`（没进 git） | K1：885/1000 = 88.5%，到点率 95.5%，`NAVPATROL_BAND=sealed`，代码 `71ee5a95`（11-17，**不是 HEAD 的祖先**）。之后 `0c3ed9aa` 修了 actor 一开始叠在车身里的问题（改了 8 个用例），N1 是修完重跑的 |
| 之后的跑次 | 同上 | F2：990/1000 = 99.0%（代码 `27a2f68c`，11-20，legacy），没有文档引用 |

它量了什么：
- 正式引擎 + Nav2NavBackend + 真 Nav2（Smac / MPPI / RPP），2D 栅格世界，10 类 × 100 种子的合成布局。
- 「整趟」= 引擎 DONE 且所有航点都到。
- 没有该拒用例，没有判定器，没有真实场地地图。
- 巡逻限速 0.6 m/s（`7c25c4e1` 11-23 才改成 1.0，N1 / K1 / F2 的代码都在它之前）。
- N1 的耗时：20 个 worker 跑约 4.6 h；每例中位墙钟 265 s，最长 923 s。

**它不能直接跟规范 §9「复杂可通行场景成功率 ≥ 95%」比**：口径不同（整趟 vs 单场景），环境是合成的，限速和盲带策略也跟现场不同。

---

## 4. 现在可以离线重跑的基线（只列命令，没执行）

公共环境（`docs/W47-导航换Nav2-设计.md:207-211`）：

```
cd /home/liang/Projects/D1_Max/navigation_research
P=packages/contract/src:packages/adapter-d1max/src:packages/adapter-sim/src:packages/robot-agent/src:packages/site-node/src:packages/localizer/src:src
```

| # | 基线 | 命令 | 依赖 | 预计耗时 / CPU | 说明 |
|---|---|---|---|---|---|
| A | 规划和避障单元回归（最便宜） | `env -u PYTHONPATH PYTHONPATH=$P .venv/bin/python -m pytest packages/robot-agent/tests/test_route_check.py packages/robot-agent/tests/test_route_local_search.py packages/robot-agent/tests/test_route_recover.py packages/robot-agent/tests/test_nav2_backend.py packages/robot-agent/tests/test_planned_nav.py packages/robot-agent/tests/test_planning.py packages/robot-agent/tests/test_obstacle_avoid.py packages/robot-agent/tests/test_guard_unknown_rules.py packages/robot-agent/tests/test_guard_transition.py packages/contract/tests/test_routenet.py packages/localizer/tests/test_nav2bridge_pure.py tests/test_deploy_files.py -q` | `.venv`（numpy、pytest-asyncio）；不要 ROS | 单核，几分钟（`test_obstacle_avoid` 闭环最重；`test_搜一次不慢` 对时延敏感，另一实验抢 CPU 时可能抖） | 回归「行为没变」；不产生指标 |
| B | navbench planned 基线 | `env -u PYTHONPATH -u AMENT_PREFIX_PATH PYTHONPATH=$P .venv/bin/python tools/navbench.py -n 10 --json runs/navbench/planned-61adc848.json` | `.venv`；不要 ROS | 单核，「几分钟」（W47 文档 `:209`） | 15 场景 × 10 次；成功率、用时、停车、撞 |
| C | navbench Nav2 基线 | 同上加 `--backend nav2 -n 5 --json runs/navbench/nav2-61adc848.json` | ROS Humble + Nav2 1.1.20（开发机已装）；会起一整套 Nav2 | 墙钟约 15 min（`:210`）；Nav2 controller / planner 占多核，**跟正在跑的实验抢 CPU** | 结果受墙钟影响，CPU 紧时会变差 |
| D | 整趟巡逻 1000 例（N1 同口径） | ① `PYTHONPATH=$P python3 tools/navpatrol_real.py --out runs/navpatrol-real/cases-1000 --seeds 100` ② 20 份并行：`NAVBENCH_DOMAIN=<n> PYTHONPATH=$P python3 tools/navbench_patrol.py --cases runs/navpatrol-real/cases-1000 --out runs/navpatrol-real/B0 --search --shard i/20` | ROS Humble + Nav2；每份一套 Nav2；不要 Gazebo、GPU | N1 是 20 worker 约 4.6 h；**重 CPU，现在不适合跑** | 用例在主检出 `runs/` 里，本 worktree 要重新生成；要跟现场对齐，还得加 `NAVPATROL_BAND=legacy`，并注意巡逻限速现在是 1.0 |
| E | Gazebo dev sweep（唯一有判定器的） | `python3 tools/nav_stability_bench_dev/run_sweep.py --scenarios tools/nav_stability_bench_dev/scenarios_p0.yaml --seeds 12 --parallel 12 --config base:guard=true,route_gate=true --out runs/nav-sweep-baseline` 然后 `python3 tools/nav_stability_bench_dev/sweep_report.py runs/nav-sweep-baseline` | Humble、navigation2、nav2-bringup、ros-gz（Fortress）、rosbag2、PyYAML、numpy、scipy、PIL；gpu_lidar（ogre2）实际要 GPU 或 EGL/Mesa；plaza 两个用例要现场图（本 worktree 没有） | 93 × 12 = 1116 趟 / 配置，12 路并行；**最重** | 能出误拒率、正确拒绝、漏拒、最小间距、TTC |
| F | Gazebo product gate | `python3 tools/nav_stability_bench_dev/run_product_gate.py --profile smoke --out runs/nav-gate-smoke` （`core` = 100 趟） | 同 E | smoke 5 趟，几分钟到十几分钟 | 历史 `nav-gate-core`（11-07）96/100、门槛 FAIL（只在主检出） |
| G | 自研 A* 规划耗时 | `PYTHONPATH=$P python3 tools/w10_plan_bench.py maps --pairs 20`（参数是含 `floor.yaml/.pgm` 的地图目录；`maps/` 下是 `newdog2_floor*.yaml`，可能要先按 `floor.*` 命名放进临时目录） | `.venv` | 秒级 | 只量自研 A*，**不量 Smac** |

建议：A、B、G 现在就能跑，CPU 占用小。C、F 等另一实验结束再跑。D、E 要整机。所有基线都应记录提交号、band 策略、巡逻限速、`NEXWAR_NAV_OCC`。

---

## 5. 指标缺口（对照任务要求的指标）

| 指标 | 现状 | 证据 | 缺口 |
|---|---|---|---|
| 成功率 | 所有 bench 都有 | navbench `ok`；navbench_patrol engine_state；GZ `success` | 口径不一（单场景 / 整趟 / 到点率）；仿真和真机分开报（规范 §8）没有落地；真机无系统统计 |
| 对不可行目标的正确拒绝 | 只有 GZ dev + `route_gate=true` + 判定器 | `sweep_report.py:251-287` | navbench 只有 1 个 `dead_end`；整趟 bench 没有该拒用例；判定器只看墙；「规划器说没路」不算拒绝（走 unchecked → Nav2 失败） |
| 最小间距 | 有 | GZ `min_clearance`（`goal_driver.py:109,164`）；navbench_patrol `min_body_clear` | 没有按静态 / 动态、按速度分层统计 |
| 路径长度 | **没有规划路径长度** | 只有 odom 走过的距离（`goal_driver.py:188`）和 A* 点数 | 缺规划长度、实际 / 最优比、绕行比 |
| 规划耗时 | **Smac 没量过** | 只有 `w10_plan_bench` 量自研 A* | 缺 Orin 上 Smac 耗时分布（跟 `PLAN_WAIT_S` 3 s、`max_planning_time` 5 s 的关系，见 R10） |
| 振荡 | **没有指标** | 只有运行时检测，混在 `recovery_steps` 里 | 规范 §9 的「运动振荡发生率 ≤ 2%」没法评估；缺定义（转向反号次数 / 来回位移）和统计 |
| 跟踪误差 | **没有** | GZ 写 `paths.jsonl`（`goal_driver.py:464-467`）没人读；T2 的「偏离 P95」只在注释里（`params.yaml:215-217`） | 缺横向误差、航向误差 |
| 重规划次数 | 部分 | navbench `replans`（只算 planned 的 `nav_replan` 事件，不进汇总表）；GZ rechecks / 恢复计数；patrol 事件计数 | 没统计 Nav2 BT 内部 1 Hz 的重规划和路线突变 |
| 另缺 | — | — | 人工接管 / 100 次任务；可恢复故障自主恢复率；72 h 连续运行（F03 豁免）；按 ODD 类别（规范 §1）分开统计 |

---

## 6. 主要风险与缺陷

【已证实】= 代码或配置事实；影响程度若没跑过则另注。

| # | 级别 | 风险 / 缺陷 | 证据 | 类别 |
|---|---|---|---|---|
| R1 | 高 | **两侧盲带在现场没有任何一层当障碍**：守卫 legacy（看不见的降速放行，原地转、后退也不拦）+ Nav2 `track_unknown_space: false` + 现场关掉遮挡限速。仿真锥形视野下停车场侧向撞擦 8/200、14/200 | `obstacles.py:59-64,702-703`；`params.yaml:324,370`；`docs/2026-12-03-POC故障复现与H1-H5验证.md:15`；`a04-boot-journal.txt:3-5`；`docs/导航V1-设计.md:166-178` | 已证实（配置）；碰撞率是仿真数 |
| R2 | 高 | **守卫的停车模型是占位数，现场限速又是 1.0 m/s**：延迟 0.2 s、减速度 0.5 m/s² 注明待量；F24 豁免；`safety_margin` 没接进运行时（HEAD 上反而拒签全部生产运动）。navbench 机器人模型用 decel 1.5、latency 0.1（`tools/navbench.py:33-34`），跟守卫假设不同 | `obstacles.py:516-518`；`zone_guard.py:7-9`；`hal_nav.py:58-64`；`docs/真机验证.md:165` | 已证实 |
| R3 | 高 | **紧急任务跳过路线检查和巡逻限速**，正是报警出动这类高风险场景 | `engine_goto.py:99-101`；`hal_nav.py:315-333`；`nav2_nav.py:610-611` | 已证实 |
| R4 | 中 | **不可行目标不在出发前拒绝**：规划器说没路 → unchecked → 交给 Nav2 → 失败后还先做 K 字挪和退原路，最多约 60 + 30 s，才报 `goal_unreachable` | `nav2_nav.py:826-828,2016-2031`；`test_外审_规划器说没路_算没查成_守卫健康时交给Nav2报失败` | 已证实（路径）；现场表现推测 |
| R5 | 中 | **Validator 和局部搜索不看禁行区、路沿**：搜出来的路交给 FollowTight 照走时，路线可能贴着或穿过禁行区，只能靠 MPPI 代价 + 代理回退闸刹住（表现为停住、失败，不会进去） | `route_check.py:23-27`；`route_cspace.py`（无 zone 参数）；`nav2_nav.py:670-676` | 已证实（代码）；发生频率推测 |
| R6 | 中 | **Nav2 的禁行区不按定位 σ 加宽**，代理闸按 σ + 2 cm 刹（平行走也算 near）→ Smac 贴着禁行区规划时可能反复刹停，走不过去 | `nav2_nav.py:510-511`；`planned_nav.py:567-587`；对照 `costmap.py:280-285` | 推测 |
| R7 | 中 | **路网**：保存时不查墙和宽度；没有边级被堵记忆和替代路线；Nav2 后端沿路网检查被拒就终局失败（W48 写的「这一次不用路网」只在 planned 里实现）；真机 F17 没测 | `site-node/.../route_nets.py:1-5`；`nav2_nav.py:648-656`；`planned_nav.py:436-465` | 已证实 |
| R8 | 中 | **Nav2 掉线兜底的 planned 膨胀半径 0.40 m < 车身半长 0.515 m**：窄处原地转只靠守卫；legacy 下盲带不拦 | `nav2_nav.py:359-363,398` | 推测 |
| R9 | 中 | **HEAD 不能做真机自主导航基线**：运动仲裁 + 未标定误差界 = 生产拒签；bench 不走 AgentRuntime，不受影响，但「仿真过、HEAD 真机不动」要在报告里写清 | `motion_permit.py:10-14`；`runtime.py:269-275` | 已证实 |
| R10 | 低-中 | **大图上路线检查会悄悄降级**：代理只等 3 s，Smac 允许 5 s；超过 5000 位姿回 `too_long`；两种都是 unchecked + 守卫健康照走（发 `route_unchecked` 事件） | `nav2_nav.py:152-154,819-825`；`params.yaml:426`；`navbridge.py:105` | 推测（没有 Orin 上的 Smac 耗时数据） |
| R11 | 低-中 | **照查过的路走时绕过了行为树**：FollowPath 动作没有 1 Hz 重规划和 BT 脱困；新障碍靠 MPPI 局部偏、RPP、代理重查 ≤ 2 次 | `nav2bridge.py:744-755`；`nav2_nav.py:194-196,1963-1974` | 已证实（设计如此） |
| R12 | 低-中 | **BT 脱困是机械循环**（清图 → 等 5 s → 退 0.3 m）× 最多 6 轮，叠在代理恢复链外面，跟规范 §6「不机械地转 → 退 → 重规划 → 重复」相冲突；两层恢复同时在跑 | `navigate_to_pose_d1max.xml:13,31-37`；`nav2_nav.py:1396-1436` | 已证实 |
| R13 | 低 | 振荡、跟踪误差、规划耗时、路径长度都**没有度量**，规范 §9 的振荡、复杂场景指标没法验收 | 第 5 节 | 已证实 |
| R14 | 低 | Smac 碰撞检查依赖「膨胀半径 ≥ 外接圆」：0.6 对 0.591，只差 0.9 cm；footprint 再加宽约 1 cm 就会触发不完全碰撞检查 | `params.yaml:321,410,323` | 推测（配置脆弱性） |
| R15 | 低 | 死参数和文档漂移：velocity_smoother、smoother_server、waypoint_follower 参数在、节点不起；车身常数在 yaml 里写死；RPP 测试的提示还写「巡逻上限 0.6」 | `params.yaml:447-524`；`nexwar_nav2.launch.py:8-12`；`tests/test_deploy_files.py:1945` | 已证实 |
| R16 | 信息 | 现场证据空白：12-03 运动是厂家 App 手动下发；导航真机项大多豁免；88.5% 不是锁定基线 | 第 0 节第 6、8 条；第 3.3 节 | 已证实 |

---

## 7. 文档与代码不一致

| # | 文档说 | 代码 | 证据 |
|---|---|---|---|
| D1 | 导航 V1 §2 V1.0：m* < **0.20** m 拒绝 | 底线 **0.10** 拒；0.10–0.20 放行标 tight | `docs/导航V1-设计.md:228`；`contract/footprint.py:19-20`；`route_check.py:10-13` |
| D2 | 导航 V1 §2 第 6 条：每个位姿允许横挪 ±0.15 m | 已去掉（外审 11-14）；测试名 `test_一米通道_路线偏离中心8厘米_能横向挪回去_放行` 和它的文档串还是旧说法（靠 0.10 底线才过） | `docs/导航V1-设计.md:245`；`route_check.py:15-17`；`test_route_check.py:62-66` |
| D3 | 导航 V1 §2 第 4 条：带路网途经点的目标这一版不查 | 查了（`_via_check`，沿折线 + 拐角原地转） | `docs/导航V1-设计.md:243`；`nav2_nav.py:903-918` |
| D4 | 导航 V1 §4「两种走法」：普通最快 0.6 m/s | 1.0 m/s（11-23 改） | `docs/导航V1-设计.md:304`；`hal_nav.py:58-64`；提交 `7c25c4e1` |
| D5 | W48 §三：路网某段规划不出来就这一次不用路网，发 `route_net_bypassed` | 只有 planned 这样做；Nav2 后端被拒就终局失败 | `docs/W48-路线网络-设计.md:46`；`nav2_nav.py:648-656` |
| D6 | 规范 §5：示教路线保存关键帧、雷达特征、辨识度；被堵走已验证的替代路线 | 手画点-线图，没有示教、没有替代路线 | `docs/自主导航能力规范-V0.1.md:188-200`；`contract/routenet.py:1-4` |
| D7 | 规范 §9：「仿真 1000 例整趟 88.5%」 | 锁定基线是 N1 86.5%（`CHANGELOG.md:9`）；88.5% 是被取代的 K1 | 第 3.3 节 |
| D8 | `REPORT_SPEC.md:43`：判定器用 1.43 × 0.98 | 报告用的 `feasible` 按每边 0.10（1.23 × 0.78） | `oracle_label.py:28-46` |
| D9 | W47 §三.6：MPPI Omni、可横移 | DiffDrive，`vy_max 0` | `docs/W47-导航换Nav2-设计.md:63-65`；`params.yaml:139,146` |
| D10 | W47 §三.7：脱困顺序含原地转 | 行为树去掉了 Spin（决策 76） | `docs/W47-导航换Nav2-设计.md:66`；`navigate_to_pose_d1max.xml` |
| D11 | W47 §三.8：限速区走 speed filter 掩膜 | 没有 costmap filter；代理截速 + `/speed_limit` | `docs/W47-导航换Nav2-设计.md:70`；`nav2_nav.py:1258-1267` |
| D12 | W47 §三.1：两侧看不见的由 Nav2 的代价地图管 | Nav2 不追踪未知（当空），现场守卫又是 legacy → 实际上没人管 | `docs/W47-导航换Nav2-设计.md:49`；`params.yaml:324` |
| D13 | `docs/真机验证.md:162` F21：刹车量过（减速度 1.2–2.5，填 1.0，用在旁路许可） | 代理守卫仍是 0.5、注明待量；F24 豁免 | `obstacles.py:517` |
| D14 | 规范 §6：不机械地转 → 退 → 重规划 → 重复 | BT RoundRobin 机械循环 6 轮 | R12 |
| D15 | 导航 V1 §2 V1.0 第 1 步（`docs/导航V1-设计.md:226`）：规划失败直接报 `goal_unreachable` | 改成 unchecked 照走（同一文档 `:240` 自己记了这个改动，但规范层面没收口） | `nav2_nav.py:826-828` |
| D16 | bench 文档 | dev README 的 release 规模、目录路径过时；`sweep_report.py:127` / `REPORT_SPEC.md:57` 说出发前检查「还没做」，`route_gate.py` 已经实现；`navbench.py:2` 说 Nav2 后端「做好了再比」 | 子任务核对 |

---

## 8. 对后续 benchmark 设计的直接建议（只按证据推出，不涉及改规划）

1. 基线一律写明：提交号、`band_policy`、巡逻限速、`NEXWAR_NAV_OCC`、是否 urgent、是否 `route_gate`。现场配置是 legacy + 1.0 m/s + 遮挡限速关；N1 / K1 是 sealed / strict + 0.6。
2. 「正确拒绝」只能拿 Gazebo dev 的判定器量。其他 bench 要么补判定器标签（navpatrol 用例可以直接调 `oracle_label.label`），要么在报告里写明「不含该拒」。
3. 优先补的指标（都不用改规划代码，只读日志 / 话题即可）：
   - Smac 规划耗时（`/plan` 时间戳或 `ComputePathToPose` 往返）；
   - 跟踪横向误差（`paths.jsonl` 对 odom）；
   - 振荡（转向反号计数，在 `_osc_note` 同口径离线复算）；
   - 规划路径长度 / 实际长度。
4. 盲带侧向穿越、停车场车道，要按现场配置（legacy、遮挡关）单独成组，跟 sealed / strict 对照报。

---

### 附：本次引用的主要文件

- 配置：`/home/liang/Projects/D1_Max/navigation_research/deploy/nav2/params.yaml`、`deploy/nav2/nexwar_nav2.launch.py`、`deploy/nav2/navigate_to_pose_d1max.xml`、`deploy/nav2/navigate_through_poses_d1max.xml`、`deploy/nexwar_nav2_start`、`deploy/nexwar_agent_start`、`deploy/install.sh`
- 代理：`packages/robot-agent/src/nexwar_agent/bridges/nav2_nav.py`、`bridges/planned_nav.py`、`bridges/hal_nav.py`、`route_check.py`、`route_cspace.py`、`obstacles.py`、`zone_guard.py`、`runtime.py`、`motion_permit.py`、`safety_margin.py`、`assembly.py`、`main.py`、`tasks/engine_goto.py`、`engine/machine.py`
- 契约 / 转接：`packages/contract/src/nexwar_contract/planning/costmap.py`、`planning/astar.py`、`routenet.py`、`zones.py`、`footprint.py`、`navbridge.py`；`packages/localizer/src/nexwar_localizer/nav2bridge.py`；`packages/site-node/src/nexwar_site/route_nets.py`
- 工具：`tools/navbench.py`、`tools/navbench_scenarios.json`、`tools/navbench_patrol.py`、`tools/navpatrol_real.py`、`tools/w10_plan_bench.py`、`tools/goal_margin.py`、`tools/nav_stability_bench/`、`tools/nav_stability_bench_dev/`（`geom_oracle.py`、`oracle_label.py`、`route_gate.py`、`run_sweep.py`、`sweep_report.py`、`goal_driver.py`、`REPORT_SPEC.md`）
- 证据：`docs/2026-12-03-POC故障复现与H1-H5验证.md:15`、`docs/真机验证.md:142-170`、`runs/field-logs/2026-11-23-c40221/0-install/*`、`CHANGELOG.md:9`
