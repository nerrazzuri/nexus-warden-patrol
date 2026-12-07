# P7A R79：2D 雷达（现场 "Wheeltec M10"）定位后端 — 仓库审计 + 网络调研 + 首轮候选矩阵

- 日期：2026-12-07
- 性质：**只读研究**，不是决定。没有修改任何仓库 / worktree，没有安装软件，没有连接机器人或设备，没有跑重任务。
- 审计基线：DEV worktree `/media/liang/E/navbench-wt/p7a-dev`，提交 `fbbcaf2a`（下文 `file:line` 均指该提交；路径相对该 worktree 根）。
- 证据等级标记：`REPO`（本基线代码/文档原文）、`MFR`（厂家官方资料）、`OFFICIAL-OSS`（ROS / Nav2 / 开源项目官方仓库或文档）、`3RD`（第三方：博客、经销商页、论坛）、`UNKNOWN` / `NEED_MORE_EVIDENCE`（未核实）。
- 产品目标（任务原文）：现场实际雷达是 "Wheeltec M10" 2D 雷达；产品要**自动识别**实际雷达，在**同一个导航核心**下选 2D 或 3D 定位后端；不是手动开关，也不是 3D 失败后的回退。

---

## 第 1 部分：仓库审计（DEV 基线 fbbcaf2a）

### 1.1 M10 / LSLiDAR / Wheeltec / 2D 雷达驱动

| 检索 | 结果 |
|---|---|
| `m10` / `m10p` / `lslidar` / `wheeltec` / `镭神` / `轮趣`（排除 design/mobile/打包 js） | **0 处与雷达有关的命中**。所有 `M10` 命中都是测试突变编号或 SVG 路径（如 `docs/W00-完工报告.md:74`、`docs/W00b-完工报告.md:81`、`web/console/src/robotctl.tsx:408`）。 |
| 2D 雷达驱动 / 串口雷达 | 无。`packages/adapter-d1max/src/nexwar_adapter_d1max/hal.py:464-465` `lidar()` 直接抛 `HalUnsupported("W00d 不接 lidar(走 ROS,归后面的工单)")`；同文件 `:686` HAL 能力报 `sensing={"lidar": False, ...}`。串口相关代码只用于 RTK / 上装（`packages/robot-agent/src/nexwar_agent/rtk.py`、`packages/adapter-d1max/src/nexwar_adapter_d1max/payload.py`）。 |
| 现有雷达型号假设 | 全部是 3D RoboSense RS-Airy（双雷达头尾对称）：`packages/localizer/src/nexwar_localizer/lidars.py:1-8,22-23`（基线 2×0.4043 m）、`frames.py:3`、`build.py:61,74-75`（`SCAN_TOPIC = "/front_lidar"`）、`replay.py:92`（帧 `rslidar_head`）。 |

**结论（REPO）**：基线里**没有任何** M10 / LSLiDAR / Wheeltec 驱动、配置、话题名或测试数据；也没有对 `sensor_msgs/LaserScan` 的生产消费者。

### 1.2 历史上的 2D 路线（LaserScan / slam_toolbox / AMCL）—— 全部来自「3D 点云拍扁」，已退役

| 证据 | 内容 |
|---|---|
| `docs/R阶段-ROS2与建图手册.md:255-275` | `pointcloud_to_laserscan` 把 `/front_lidar`（3D）切一层成 `/scan`（`min_height -0.20`、`max_height 0.60`、`angle_increment 0.0087`、`range 0.3–30 m`），再 `slam_toolbox online_async` 建图。 |
| `config/params/mapper_tuned.yaml:1,16`、`live_localize_params.yaml:1-5,19`、`loc3d_params.yaml:19`、`mapper_3d.yaml:16` | slam_toolbox 参数（`mode: localization`、`scan_topic: /laser_scan` 或 `/scan_3d`、`scan_buffer_size 10`、`max_laser_range 20`、`do_loop_closing true`、`CeresSolver`）。 |
| `config/params/amcl.yaml:1-15` | AMCL + map_server 参数（`scan_topic /laser_scan`、`max_particles 3000`、`set_initial_pose true`）。**归档**：`docs/归档/真机验证/真机验证-旧总表-到2026-11-14.md:1427` 写明「zenoh 传不了 latched 话题 → AMCL 那条路直接死了 … `config/params/amcl.yaml` 留着只是存档，别照着跑」。 |
| `docs/建图定位与巡检管线.md:146-148` | 2D 建图在家具密集区 scan 匹配差；`map_server` latched `/map` 经 zenoh 传不出 → AMCL 走不通，改 slam_toolbox 从文件读 `.posegraph`。 |
| `docs/W08-导航架构决策记录.md:32-34` | 「实时定位只跑通过 2D（slam_toolbox 定位 + `/laser_scan`），而那个 `/laser_scan` 是上装感知的输出、已判定不能用」。 |
| `docs/W08-导航架构决策记录.md:105` | 决定：「2D slam_toolbox 那一路不再往下走」。 |
| `docs/自建SLAM可行性.md:78-90` | 路线 A（拍扁成 2D + slam_toolbox + AMCL）缺点：依赖 odom TF（腿式里程会漂）；四足机身俯仰晃动，把 3D 点云拍成单层会切到地面/漏掉障碍。 |
| `docs/W09-系列-外审交接.md:25`、`docs/superpowers/specs/2026-09-27-W09c-prior-in-map-version-design.md:48` | W09c1 起建图换 MOLA，slam_toolbox 退役。 |
| `packages/contract/src/nexwar_contract/maps.py:3-4` | 老地图版本是 slam_toolbox 的 `.pgm/.yaml/.posegraph/.data`；新版本 `GEOMETRY_FILES`（`maps.py:36-37`）= `prior.mm, frames.json, floor.pgm, floor.yaml, coverage.json, build.json, superlio_map.pcd`，**没有任何 2D 定位后端可直接用的位姿图（posegraph）文件**。 |
| `tools/nav_stability_bench/sensor_proxy.py:4-5,36` | 仅仿真台架：把 Gazebo `/scan`（LaserScan）转成生产 Nav2 吃的 PointCloud2。不是生产 2D 定位。 |

**要点**：仓库里所有 2D 经验（slam_toolbox、AMCL）的输入都是**3D 雷达切片投影**，从未接过真正的 2D 单线雷达；而且它们因 zenoh latched 问题和「拍扁」几何问题被放弃，不是因为 2D 单线雷达本身。这些历史结论**不能直接外推到 M10**（见第 3(c) 部分）。

### 1.3 现有 2D「套图 / Matcher」（W41 全局重定位 + Phase 4 候选核对）

**实现**：`packages/robot-agent/src/nexwar_agent/globalloc.py`（406 行），调用方 `prior_verify.py`、`runtime.py`、`bridge_localizer.py`。

**输入（REPO）**：不是真 2D 扫描，而是**3D 点云的「墙那一层」投影位图**：
- 感知节点 `packages/localizer/src/nexwar_localizer/obstacles.py:73-78`：`WALL_RES=0.1 m`、`WALL_SIZE=200`（20×20 m 位图）、`WALL_EVERY_S=1.0`、`WALL_MIN_R=0.7 m`（去机身）；`:617-638` `_feed_wall` 把前雷达（+ 标过的后雷达）的点按离地高度带累积 1 s，发 `wall` 报文。
- 高度带：`packages/contract/src/nexwar_contract/obsbridge.py:45` `WALL_BAND = (0.4, 1.8)` 米；报文结构 `obsbridge.py:149-176`（`seq, res, size, bits(base64 位图), frames`；`points()` 返回狗身系格子中心）。
- 代理侧新鲜度/静止条件：`packages/robot-agent/src/nexwar_agent/obstacles.py:106-111`（`WALL_SPAN_S=1.2`、`WALL_STILL_M=0.05`、`WALL_STILL_RAD=0.035`、`WALL_MAX_AGE_S=2.5`），`:323-328` 只在狗静止时取用。
- 地图侧：地图版本里的 `floor.pgm/floor.yaml`（由 3D 建图结果画出的占据栅格，`globalloc.py:138-150`）。

**算法与输出（REPO，`globalloc.py:1-19`）**：
- 贴近度场 `exp(−(d/σ)²)`；粗找 `COARSE_RES=0.2 m`、`YAW_STEP_DEG=3`、每档 FFT 相关（`:182-212`），只取狗身中心落在可通行格的位置；细调 ±0.2 m、±4°（`:214-225`）；NMS 1 m / 25°。
- 输出 `Candidate{x, y, yaw, fit}`（`:61-70`）、`decide()`（`:238-251`）、`judge()` → `Verdict{ok, fit, reloc, reason}`（`:284-312`）、`rival()`（`:262-270`）、`resolve_conflict()`（`:315-322`）。
- 结论绑定地图：`GlobalLoc.map_key`（`:343-346`）；点云绑定采集时里程位姿 `scan_ref()`（`:366-369`），`still_valid()`（`:371-388`）。

**门槛（REPO 原样报告，不提修改）**：

| 常量 | 值 | 位置 | 原文说明 |
|---|---|---|---|
| `MAX_RANGE_M` | 10.0 | `globalloc.py:36` | 只用 10 m 内的点 |
| `TOP_K` / `PER_YAW` | 6 / 3 | `:37-38` | |
| `NMS_M` / `NMS_DEG` | 1.0 / 25° | `:39-40` | |
| `MIN_FIT` | 0.5 | `:41` | 第一名不到不认 |
| `MIN_GAP` | 0.1 | `:42` | 与第二名差不到不认 |
| `SOFT_FIT` | 0.4 | `:47` | 自动找位置先交定位器精配 |
| `REFINE_FIT` | 0.4 | `:52` | 精配后复核门槛（11-25 放宽） |
| `MIN_POINTS` | 30 | `:54` | 点太少不找 |
| `RIVAL_FAR_M` / `RIVAL_GAP` | 3.0 / 0.2 | `:258-259` | 「位置可疑」 |
| `TRUST_FIT` | 0.55 | `:276` | 定位器位姿算对得上 |
| `WRONG_GAP` | 0.15 | `:279` | 判定位器锁错 |
| `GLOBAL_SIGMA_M` | 0.3 | `:281` | 请重定位时给的偏差 |
| `VERIFY_TIMEOUT_S` | 15.0 | `prior_verify.py:48` | 超时 = 搜索不充分 |
| `SECTORS`/`MIN_SECTORS`/`SECTOR_MIN_PTS` | 8 / 3 / 3 | `prior_verify.py:50-52` | 覆盖 |
| `DEGEN_M`/`DEGEN_RAD`/`DEGEN_GAP` | 0.5 m / 8° / 0.05 | `prior_verify.py:54-56` | 近邻退化 |

`globalloc.py:18` 原文：「门槛是按现场那一次的数定的(0.72 对 0.44),**待真机标**」；`prior_verify.py:24-31` 原文：「**这不是独立传感器证据** … 2D 套图跟 3D 定位共用同一台雷达 … 门槛都是**暂定**、未标定」。

**在架构里的角色**：V0.2.1 设计 `docs/定位架构-详细设计-V0.2.md:44`（Evidence Providers：代理侧「2D 套图」）与 `:79`（Q 类证据「2D 墙体套图分」）、`:104`（来源依赖表：2D 套图分 原始数据 = 雷达 0.4–1.8 m 切片，与 3D 匹配分、LIO **不独立**）。运行时挂接：`runtime.py:401-404`（`GlobalLoc(self.obs_view)`）、`:406-409`（`prior_verify.PRODUCTION`）、`:417-419`（`_soft_check` → `REFINE_FIT`）；`bridge_localizer.py:495-505`（`scan_disagree`、`unconfirmed`、`rival`）。冻结约束：`docs/定位架构-详细设计-V0.2.1-最终评审.md:68` 与 `docs/自主导航能力规范-V0.1.md:308`「删二维核对、降低阈值 … 冻结/暂缓，等待实证」。

> 注：任务中提到的「T1」在本基线源码里未检索到作为 2D 检查名称的标识（`\bT1\b` 只命中数学变量）；本文按 W41 `globalloc` + Phase 4 `prior_verify` 理解「2D 检查」。若「T1」指别处的定义，NEED_MORE_EVIDENCE。

**对 M10 的含义**：这个 Matcher 的**接口**（狗身系 2D 点集 + 占据栅格 → 候选/判定）在形式上可以吃真 2D 扫描点；但其输入约定（1 s 累积、0.4–1.8 m 高度带、前后双雷达合并、静止才取、20×20 m 位图）和所有门槛都是在 3D 投影数据上定的。M10 单线扫描只在**一个安装高度**上，`WALL_BAND` 不适用；在 M10 上的效果是 `UNKNOWN`。

### 1.4 2D 后端必须满足的现有契约

**A. 定位桥报文（定位器 → 代理）** `packages/contract/src/nexwar_contract/locbridge.py`
- `PROTO = 2`（`:44`）；`SOURCES = ("scan_match","rtk","fused")`（`:46`）；`STATES = ("initializing","tracking","lost")`（`:47`）；`WAIT_INIT_REASON`、`LIDAR_BLOCKED_REASON`（`:50-53`）。
- `Pose`（`:89-118`）：`seq, stamp_ns`（**测量时刻**、定位器自己的钟、严格递增，`:14-18`）、`map_id, map_version`、`x, y, yaw, sigma_xy, sigma_yaw, source, jump, reloc_id, meas_age_ms, icp_quality`，以及 D53 源端采样身份 `src_epoch / src_seq`（`:109-114`；「对不上雷达帧的估计不给 … 代理按新鲜度没有源端证明处理」）。
- `State`（`:144-160`）含 `fatal`（V0.2.1 §3 FATAL；`fatal` 非空不得为 tracking）。
- 代理 → 定位器：`set_prior{req,map_id,map_version,dir}`、`relocalize{req,map_id,map_version,x,y,yaw,sigma_xy}`（`:25-29`, `:187-226`）。
- **2D 后端要能接入，至少需要**：按 `map_id/map_version` 载入属于该地图版本的 2D 先验；每帧位姿带测量时刻 `stamp_ns`（建议取自扫描帧时间）和 `src_epoch/src_seq`（对应到一帧 LaserScan）；能报 `lost / fatal`；支持带初值的 `relocalize`。

**B. 导航接口 `loc` 与会话（设计，`docs/定位架构-详细设计-V0.2.md`）**
- `§8 :520-568`：`session_state, recovery_phase, epoch, sequence, map_id, map_version, frame_id, pose_stamp, valid_until, pose|null, uncertainty{position_bound_m, yaw_bound_rad, coverage_probability, source: unknown|provisional|calibrated, calibration_id, applicable_conditions}, absolute_anchor, allowed{...}, latched, reason_codes, evidence_summary`；消费方 fail-closed（发布者失联、过期、epoch 非已知提交、地图版本不符）。
- `§4 :190-238`：epoch 单调持久化、候选会话隔离、原子提交 6 步（导航桥 ack、TF ack、仲裁器 ack…）、拒绝规则（地图 id/版本不符拒、换图作废会话、时钟用单调钟）。
- `§2.1-2.2 :74-117`：五类证据 A/R/Q/O/P；只有原始数据不重叠、未被同一估计器融合的证据才算独立。**含义**：若 2D 后端用 M10 做定位，则基于同一台 M10 的 2D 套图不能再作为独立 Q 类验证（与 3D 情形同理，`prior_verify.py:24-26`）。
- `误差界 applicable_conditions`：越出即 unknown —— 换成 2D 后端/不同雷达，显然属于新的适用条件，原有标定不迁移（推论，依据 §8 原文）。

**C. 能力规范** `docs/自主导航能力规范-V0.1.md`
- `:51-61` 四级定位（已知位姿初始化 / 连续跟踪「雷达 + IMU + 地图匹配 + RTK」/ 局部重定位 / 全局重定位不进常规流程）。
- `:103-127` 统一可信度架构；`:110`「2D 套图与 3D 匹配可能用同一个雷达，不能当成两个独立证据」。
- `:129-134` 可信度门槛必须真机数据标定。
- `:168-187` 机器人能力档案：「按机型 + 上装配置各一份」—— 这是文档层面最接近「传感器配置档」的概念，但条目只覆盖运动能力，**没有雷达类型/定位后端条目**。

**D. 地图身份** `packages/contract/src/nexwar_contract/maps.py:1-12,24-37`：一张图 = 地图号 + 版本 + 文件组，每个文件带大小与 sha256，下载后逐个核对。当前 `GEOMETRY_FILES` 只有 3D 先验 + `floor.*`；**2D 后端的地图产物（如 slam_toolbox `.posegraph/.data`，或 AMCL 用的 `.pgm/.yaml`）如何进入同一地图版本、与 3D 先验共用坐标系，基线中没有定义**（NEED_MORE_EVIDENCE / 设计空白）。

**E. 设备身份 W63** `docs/W63-设备身份-设计.md:1-82`：只是**上装板（主控）防仿冒**身份（Ed25519 设备钥匙 + 芯片 `hw_id` + 出厂证书，`:10-22`、站点挑战应答 `:30-42`）。**不涉及传感器型号、雷达序列号或能力识别**。所以「自动识别实际雷达」在 W63 中没有现成依托。

**F. 能力上报代码**
- `packages/contract/src/nexwar_contract/hal.py:179-200` `HalCapabilities.sensing: dict[str,bool]`；`packages/contract/src/nexwar_contract/messages.py:364-392` 代理合成的 `Capabilities.sensing`；`packages/robot-agent/src/nexwar_agent/status.py:62-67` 只有 `lidar: bool`、`depth`、`thermal`、`imu_hz`、`joint_effort`、`foot_force`。
- **没有**雷达类型（2D/3D）、型号、固件、话题、扫描频率等字段；没有任何运行时雷达探测 / 后端选择逻辑。
- 雷达外参只有 3D 双雷达的 `/etc/nexwar/lidars.json`（`lidars.py:1-8,21`）。

### 1.5 Nav2 适配（`deploy/nav2/`）

| 项 | 基线事实 |
|---|---|
| 启动 | `deploy/nav2/nexwar_nav2.launch.py:55-80`：只起 `controller_server`、`planner_server`、`behavior_server`、`bt_navigator`、`lifecycle_manager` 和 `nexwar_localizer.nav2bridge`。**没有 AMCL、没有 map_server、没有 slam_toolbox**。 |
| 定位输入 | `packages/localizer/src/nexwar_localizer/nav2bridge.py:1-20,315-326`：代理每拍 → `/clock`、TF `odom→base_link`、`/odom`；**只有定位可信时才发 TF `map→odom`**；`/map` 由转接节点读地图目录 `floor.pgm/.yaml` 发（transient local）。即 Nav2 不自己定位，定位权威在代理。 |
| 代价地图障碍源 | `deploy/nav2/params.yaml:325-350`（局部）、`:375-400`（全局）：`observation_sources: occ free`，`/nexwar/obs_occ`、`/nexwar/obs_free`，`data_type: PointCloud2`，高度 0.05–2.0 m，`obstacle_max_range 5.0`、`raytrace_max_range 6.0`；均来自代理感知栅格转换（3D 雷达）。**没有 LaserScan 观测源**。 |
| 坐标/时间 | `params.yaml:8-13` `global_frame: map`、`robot_base_frame: base_link`、`odom_topic: /odom`，全部 `use_sim_time: true`（代理时钟）。 |
| 规划器 | `params.yaml:414-437` Smac Lattice；控制器 RPP / MPPI（`:104`, `:130`, `:219`）。 |

**含义**：现有「共同导航核心」已经是「代理是唯一定位权威 → `map→odom` TF + `/map`」的形状，Nav2 不关心定位后端是 2D 还是 3D。若加 2D 后端，Nav2 层原则上无需 AMCL 节点；但近场避障完全依赖 3D 点云（`/nexwar/obs_*`）—— 只有 M10 的机器上，障碍源要另接（LaserScan → 同样的栅格或 Nav2 `LaserScan` 观测源），基线未覆盖（设计空白）。

---

## 第 2 部分：网络调研（访问日期一律 2026-12-07）

> 调研环境说明：本次 github.com、index.ros.org、packages.ros.org、docs.nav2.org 多次 DNS 解析失败；能用的是 raw.githubusercontent.com、lslidar.com 的 PDF 和搜索引擎摘要。只看过摘要的条目标为「摘要」，可信度低于原文。

### 2.1 "Wheeltec M10" 是什么

- 轮趣科技（Wheeltec）销售的是镭神智能（LSLiDAR）的 2D 单线雷达。经销商页面写作 "Wheeltec Leishen M10/N10/N10P/M10P PHY"（`3RD`，openelab.io，见来源 S8）。**没有找到 Wheeltec 自有型号或自有规格书**，也没有找到 Wheeltec 官方 ROS 2 驱动仓库（UNKNOWN）。
- 镭神官方产品手册 EN V2.2（2024-10-23，`MFR`，S1，全文读过）列出 "M10 Series" = **M10** 和 **M10P PHY**，另列 **N10**。经销商还列出 **M10P**（串口）、**N10P**、**N10 Plus**、**M10 PHY**、M10GPS。官方 ROS 2 驱动 README（`OFFICIAL-OSS`，S4）列出的单线型号：M10、M10GPS、M10P、N10、N10Plus、N301。

**各型号规格分开列出，不能互相套用。现场是哪一型：UNKNOWN（要看机身铭牌、固件、接口）。**

| 项 | M10（`MFR` S1） | M10P PHY（`MFR` S1） | M10P 串口版（**未核实**） | N10（`MFR` S1、S2） |
|---|---|---|---|---|
| 测距原理 | TOF，360° | TOF | 摘要显示 TOF | TOF |
| 量程 | 10 m@10%、25 m@70%；最小量程手册没写 | 10 m@10%、25 m@70% | 摘要：同系列；经销商称 30 m，与官方 25 m 冲突 | 0.02–12 m@70%（同一份规格书正文又写 15 m，自相矛盾） |
| 精度 | ±3 cm | ±3 cm | UNKNOWN | ±3 cm（0–6 m）/ ±4.5 cm（≥6 m） |
| 测量频率 | 10 kHz | 20 kHz | 摘要：20 kHz | 4.5 kHz |
| 扫描频率 | 10 Hz | 12 Hz | 摘要：12 Hz | 6–12 Hz |
| 点数/秒 | 10,000 | 20,000 | 摘要：20,000 | 4,500 |
| 角分辨率 | 0.36° | 0.22° | 摘要：0.22° | 0.48°–0.96° |
| 接口 | 异步串口 460,800 bps | 以太网 | 波特率冲突：460,800（手册摘要，可能混入 M10）或 512,000（Quanser 文档 S6，`3RD`） | 异步串口 230,400 bps |
| 激光 | 905 nm，Class I | 905 nm，Class I | UNKNOWN | 905 nm，Class I |
| 防护 | IP65 | IP65 | UNKNOWN | IPX-4 |
| 供电 | 4.75–5.25 V（经串口） | 9–32 V DC | UNKNOWN | 5 V，1 W |
| 尺寸/重量 | Φ79.6×39 mm，约 200 g | UNKNOWN | UNKNOWN | 约 60 g |

- M10 用户手册 V1.1（官方文件，第三方网站托管，S3）：摘要显示 TOF、10 kHz、460800 bps；**本次没有直接读原文**。
- N10P / N10 Plus：没有读到官方规格（UNKNOWN）。一份第三方对比表（S9）称 N10P 5,400 点/秒、460800 bps、双回波，未核实。
- **结论**：M10 与 M10P 至少在测量频率（10 / 20 kHz）、扫描频率（10 / 12 Hz）、角分辨率（0.36° / 0.22°）上不同；PHY 版是以太网接口，非 PHY 版是串口。现场标为 "M10" 的单元实际是 M10、M10P、M10 PHY 还是 M10P PHY：**UNKNOWN**。

### 2.2 ROS 2 驱动

| 项 | 内容 | 来源 / 等级 |
|---|---|---|
| 官方仓库 | `https://github.com/Lslidar/Lslidar_ROS2_driver` | S4，`OFFICIAL-OSS`（raw README 读过） |
| 版本 | README 标题 "LSLIDAR_ROS2_V5.1.3_250822"（2025-08-22）；`lslidar_driver/package.xml` `<version>5.1.1</version>`（两处版本号不一致） | S4、S5 |
| 许可证 | `lslidar_driver/package.xml`：`<license>Apache-2.0</license>`；README 本身没写许可证；仓库是否有 LICENSE 文件：UNKNOWN | S5 |
| ROS 2 发行版 | README 写测试过：Ubuntu 22.04 + Humble（另有 Dashing/Eloquent/Foxy/Galactic/Jazzy/Rolling） | S4 |
| 单线雷达启动 | `ros2 launch lslidar_driver lslidar_x10_launch.py` | S4 |
| 默认参数（`lslidar_driver/config/lslidar_x10.yaml`） | `lidar_model: "M10"`（可选 M10 M10GPS M10P N10 N10Plus N301）；`serial_port: ""`（「使用网口请将值改为空」）；`device_ip: 192.168.1.200`；`frame_id: "laser_link"`；`laserscan_topic: "scan"`；`publish_scan: true`；`use_time_service: false`（GPS/PTP/NTP 授时）；`min_range 0.15`、`max_range 50.0`；`angle_disable_min/max`（软件屏蔽角，单位 0.01°） | S5b（raw 文件读过） |
| 消息类型 | `sensor_msgs/LaserScan`（`publish_scan`）；另有点云话题；N10Plus 可发 `MultiEchoLaserScan` | S4 |
| 时间戳来源 | `use_time_service: false` 时具体用主机接收时刻还是设备时间：**UNKNOWN**（要读驱动源码或实测） | — |
| 旧版分支 | 搜索摘要显示历史上按型号分支（如 `M10/M10-PHY_V1.0`、`N10_V1.0`），当前 master 统一驱动；未直接核实 | 摘要 |
| ROS apt 二进制 | 本地保存的 rosdistro `humble/distribution.yaml` 快照（2026-12-05 下载，见 S10）**没有任何 lslidar / leishen / wheeltec 条目** → 没有 `ros-humble-lslidar*` 官方二进制，要源码编译（推断，基于快照） | S10 |
| 镜像 | Gitee 镜像（`3RD`，S7）默认分支 4.2.4、Humble 测试、`frame_id laser_link`、`publish_scan false`；疑似多线驱动，与单线无关，不采用 | S7 |
| Wheeltec 自有驱动 | 未找到官方仓库；包名、改动、许可证 UNKNOWN（轮趣通常随产品给资料包，需要向供应商要） | — |

### 2.3 SLAM Toolbox（Humble）

| 项 | 内容 | 来源 / 等级 |
|---|---|---|
| 许可证 | `humble` 分支 `package.xml`：`<license>LGPL</license>`（未写版本号），`<version>2.6.10</version>`，维护者 Steve Macenski、Michel Hidalgo | S11，`OFFICIAL-OSS` |
| 发行 | rosdistro humble 快照：`slam_toolbox` release `2.6.10-1`，`status: maintained` | S10 |
| aarch64 二进制 | REP 2000：Humble 在 Ubuntu Jammy 上 amd64 与 arm64 都是 Tier 1，带 `[d]`（提供 deb 包）（S12）。所以 `ros-humble-slam-toolbox` arm64 deb **按规则应该存在**；本次 packages.ros.org arm64 索引 DNS 失败，**没有直接核实**（NEED_MORE_EVIDENCE：在 Orin 上 `apt-cache policy ros-humble-slam-toolbox` 只读查询即可） | S12、S10 |
| 模式 | 同步 / 异步建图；lifelong（README：「真正的 lifelong（删旧节点）是 **highly** experimental」）；localization 模式 | S13（humble README） |
| 定位模式原理 | 载入序列化位姿图，「在位姿图里维护最近扫描的滚动缓冲」，扫描过期后底图不变；「自动载入位姿图，拿第一帧扫描跟局部区域匹配」；起点由 `map_start_pose` 或 `map_start_at_dock` 给；订阅 `/initialpose`，可用 RViz「2D Pose Estimate」像 AMCL 一样重定位；服务 `/slam_toolbox/deserialize_map` | S13 |
| 全局重定位 | README **没有**描述全局重定位。第三方论文（arXiv 2308.05443）称 SLAM Toolbox「不提供全局定位服务，无法评测」——`3RD`，结论方向与 README 一致 | S13、S14 |
| 地图格式 | `.posegraph` + `.data`（序列化），另可导出 `.pgm/.yaml` | REPO（`maps.py:3-4`）+ S13 |
| 资源 | README：建图 3万 ft² 约 5 倍实时、6 万 ft² 约 3 倍实时（未说明硬件）；Orin 上的 CPU / 内存：UNKNOWN | S13 |
| 已知问题 | 仓库历史经验（REPO）：家具密集区 2D 匹配差（`docs/建图定位与巡检管线.md:146`）；ROS Answers 有定位模式启动即崩溃的报告（S15，`3RD`，无确认结论） | REPO、S15 |
| LGPL 含义 | 作为独立进程（节点）运行、不静态链接时，一般认为不传染产品代码；**法务结论 UNKNOWN**，要法务确认 | — |

### 2.4 Nav2 AMCL（Humble）

| 项 | 内容 | 来源 / 等级 |
|---|---|---|
| 许可证 | `nav2_amcl/package.xml`（humble）：`<license>LGPL-2.1-or-later</license>`，`<version>1.1.20</version>`。注意：Nav2 大部分包是 Apache-2.0，**AMCL 是 LGPL** | S16，`OFFICIAL-OSS` |
| 角色 | 只定位，不建图：订阅 `map`（transient_local + reliable，即 latched 语义）、`scan`（sensor_data QoS）、`initialpose` | S17（`amcl_node.cpp` humble） |
| 服务 | `reinitialize_global_localization`（Empty，粒子撒满全图）、`set_initial_pose`、`request_nomotion_update` | S17 |
| 默认参数 | `laser_model_type "likelihood_field"`（代码只显式判 `beam`、`likelihood_field_prob`，其余走似然场）；`max_particles 2000`、`min_particles 500`；`set_initial_pose false`；`always_reset_initial_pose false`；`first_map_only false`；`tf_broadcast true`；`laser_max_range 100`；`max_beams 60`；`update_min_d 0.25`、`update_min_a 0.2`；`recovery_alpha_slow/fast 0.0`（即默认**不注入随机粒子**，绑架恢复默认关） | S17 |
| aarch64 二进制 | navigation2 在 humble rosdistro 中发行（S10）；按 REP 2000 arm64 有 deb（S12）；未直接核实 | S10、S12 |
| 已知局限（通用知识，未在本次逐条找原文） | 需要预先的占据栅格；对称/重复环境多峰；全局初始化在大图上需要大量粒子；动态障碍和玻璃影响观测模型；输出 `map→odom` TF —— 与本项目「代理是唯一定位权威、只有可信才发 `map→odom`」冲突，若采用必须关 `tf_broadcast` 由代理转述 | NEED_MORE_EVIDENCE |
| 仓库历史 | zenoh 传不了 latched `/map`，AMCL 当时没跑通（REPO，`真机验证-旧总表…md:1427`）；这是中间件问题，不是 AMCL 本身的问题，现基线 Nav2 用 FastDDS 配置（`deploy/nav2/fastdds_nav2.xml`）是否解决：UNKNOWN | REPO |

### 2.5 其他 2D 方案（可选，简述）

| 方案 | 内容 | 等级 |
|---|---|---|
| Cartographer（ROS 2） | rosdistro humble 快照：`cartographer` 2.0.9004-1、`cartographer_ros` 2.0.9002-1，源码在 `ros2/cartographer(_ros)`（OSRF 托管，`status: maintained`）(S10)。搜索摘要称原 Google 项目已不再积极维护、ROS 2 版因原组织缺维护者转到 ros2 组织托管（S18，摘要）。纯定位模式（pure localization / trimmer）在官方文档中存在，**本次未直接核读**。 | S10 `OFFICIAL-OSS`；维护状态为摘要 |
| iris_lama、其他 2D 全局定位包 | 快照里没有 `iris_lama` 的 humble 发行条目（S10）；其他候选未调研 | UNKNOWN |
| 本项目 2D FFT Matcher | 见 1.3；`02-technology-survey.md:38` 已列为全局候选现状 | REPO |

### 2.6 来源清单（全部 2026-12-07 访问）

| 编号 | URL | 类型 | 读法 |
|---|---|---|---|
| S1 | https://www.lslidar.com/wp-content/uploads/2024/12/LSLiDAR-Product-Brochure%EF%BC%88EN-V2.2-24.10.23%E7%89%88%EF%BC%89.pdf | MFR | 全文（经子代理） |
| S2 | https://www.lslidar.com/wp-content/uploads/2024/09/N10.pdf | MFR | 全文（经子代理） |
| S3 | https://globalgpssystems.com/wp-content/uploads/2022/07/1.-LSLIDAR_M10_User-Manual_V1.1.pdf | MFR 文件，第三方托管 | 仅摘要 |
| S4 | https://raw.githubusercontent.com/Lslidar/Lslidar_ROS2_driver/master/README.md | OFFICIAL-OSS（厂家仓库） | 原文 |
| S5 | https://raw.githubusercontent.com/Lslidar/Lslidar_ROS2_driver/master/lslidar_driver/package.xml | OFFICIAL-OSS | 原文 |
| S5b | https://raw.githubusercontent.com/Lslidar/Lslidar_ROS2_driver/master/lslidar_driver/config/lslidar_x10.yaml | OFFICIAL-OSS | 原文 |
| S6 | https://docs.quanser.com/quarc/documentation/python/devices/Devices/leishenm10p.html | 3RD | 摘要 |
| S7 | https://gitee.com/libaos/lslidar-ros2-driver | 3RD 镜像 | 摘要 |
| S8 | https://openelab.io/products/wheeltec-m10p-phy-lidar-industrial 、https://openelab.io/products/wheeltec-leishen-n10-lidar-ethernet | 3RD 经销商 | 摘要 |
| S9 | https://shop.lucsysrobotics.com/products/m10-n10-2d-tof-lidar-ros-robotics | 3RD | 摘要 |
| S10 | rosdistro `humble/distribution.yaml` 本地快照（研究线 scratchpad，2026-12-05 下载；上游 https://github.com/ros/rosdistro/blob/master/humble/distribution.yaml） | OFFICIAL-OSS | 本地 grep；**快照日期早于本文 2 天** |
| S11 | https://raw.githubusercontent.com/SteveMacenski/slam_toolbox/humble/package.xml | OFFICIAL-OSS | 原文 |
| S12 | https://raw.githubusercontent.com/ros-infrastructure/rep/master/rep-2000.rst | OFFICIAL（REP） | 原文 |
| S13 | https://raw.githubusercontent.com/SteveMacenski/slam_toolbox/humble/README.md | OFFICIAL-OSS | 原文 |
| S14 | https://arxiv.org/pdf/2308.05443 | 3RD（论文） | 摘要 |
| S15 | https://answers.ros.org/question/395174/how-to-properly-use-the-localization-mode-of-slam_toolbox/ | 3RD（论坛） | 摘要 |
| S16 | https://raw.githubusercontent.com/ros-navigation/navigation2/humble/nav2_amcl/package.xml | OFFICIAL-OSS | 原文 |
| S17 | https://raw.githubusercontent.com/ros-navigation/navigation2/humble/nav2_amcl/src/amcl_node.cpp | OFFICIAL-OSS | 原文 |
| S18 | https://index.ros.org/r/cartographer_ros/ 、https://discourse.openrobotics.org/t/rolling-and-soon-humble-release-of-both-cartographer-and-cartographer-ros-v2-and-call-for-testing/25137 | OFFICIAL 索引 / 社区 | 仅摘要 |

---

## 第 3 部分：首轮候选矩阵、缺口、采集卡

### 3(a) 候选矩阵（证据矩阵，不是选型决定）

「可绑定的原生消费身份」= 能否自然地产出 `locbridge.Pose` 所需的 `map_id/map_version`、测量时刻 `stamp_ns`、`src_epoch/src_seq`（对应到某一帧扫描）、`reloc_id`、`status/fatal`，以及 `loc` 契约里的 epoch / 误差界（见 1.4）。现有任何第三方节点都**不会**原生输出这些字段，都需要一层包装（wrapper）去绑定。

| 候选 | 角色 | 输入 | 输出（可绑定的身份） | Humble / aarch64 | 许可证 | 资源 | 已知失效模式 | 证据等级 |
|---|---|---|---|---|---|---|---|---|
| **C1 现有 2D Matcher**（`globalloc.py` + `prior_verify.py`） | 全局重定位 + 候选核对（Q/O 类证据）；**不是**连续跟踪器 | 狗身系 2D 点集（现为 3D 点云 0.4–1.8 m 切片、1 s 累积、静止时）+ 地图版本的 `floor.pgm/.yaml` | `Candidate{x,y,yaw,fit}`、`Verdict`；绑定 `map_key`、`scan_ref`（里程位姿）；无扫描帧号 | 纯 Python + numpy，已在基线；无 ROS 依赖 | 自有代码 | 建 Matcher 读图「一两秒」（`globalloc.py:115`）；搜索超时上限 15 s（`prior_verify.py:48`）；M10 上 UNKNOWN | 门槛为单次现场数定（0.72 vs 0.44），「待真机标」；长走廊/对称房间分不开（`globalloc.py:14-16`）；与主定位同雷达不独立（`prior_verify.py:24-31`）；M10 单线高度与 `WALL_BAND` 不符 | REPO（3D 投影数据）；**M10 = UNKNOWN** |
| **C2 SLAM Toolbox** | 建图（同步/异步）+ localization 模式（连续跟踪）；可从 `/initialpose`、`map_start_pose` 起步 | `sensor_msgs/LaserScan` + `odom→base_link` TF | `map→odom` TF、`/pose`（具体话题/协方差本次未核实）；地图 `.posegraph/.data`；无 epoch/扫描帧号 → 需包装 | rosdistro humble 2.6.10-1 maintained；arm64 deb 按 REP 2000 应有，未直接核实 | LGPL（S11） | README 有建图速度说明；Orin 上 UNKNOWN | **无全局重定位**（S13、S14）；依赖里程（`docs/自建SLAM可行性.md:84`）；家具密集区匹配差（REPO）；定位模式启动崩溃报告（S15，3RD）；lifelong 高度实验性 | OFFICIAL-OSS + REPO（历史上只在 3D 投影 /laser_scan 上跑过） |
| **C3 Nav2 AMCL** | 只定位（粒子滤波，连续跟踪）；`reinitialize_global_localization` 提供粗全局初始化 | `LaserScan` + latched `map`（占据栅格）+ `odom` TF + `initialpose` | `map→odom` TF（`tf_broadcast` 可关）、`amcl_pose`（带协方差）；无 epoch/帧号 → 需包装 | navigation2 humble 已发行；arm64 deb 按 REP 2000 应有，未直接核实 | **LGPL-2.1-or-later**（S16） | 默认 500–2000 粒子；Orin 上 UNKNOWN | 默认 `recovery_alpha_*=0` 不做绑架恢复；对称环境多峰；全局初始化在大图上收敛性 UNKNOWN；历史上被 zenoh latched 问题挡住（REPO） | OFFICIAL-OSS；本项目真机**从未跑通** |
| **C4 2D 扫描匹配全局重定位**（如 C1 改吃真扫描、或 Cartographer 纯定位、或其他 BBS/相关性匹配） | 全局重定位 / 候选生成 | 真 `LaserScan` + 占据栅格或子图 | 候选位姿 + 分数；需包装 | Cartographer humble 有发行（2.0.900x），上游维护减少（摘要）；其他包 UNKNOWN | Cartographer Apache-2.0（**本次未核实**）；其他 UNKNOWN | UNKNOWN | 与 C1 同类：重复结构多解；Cartographer 维护风险 | 低（主要是摘要与推断） |

**同一核心下的共性前提（基于 REPO 推断）**：不论选哪一个，2D 后端都只作为 `Localization Engine` 的一种实现，输出要经 `locbridge` 进代理健康管理；Nav2 侧维持「代理发 `map→odom`」，第三方节点自己的 TF 广播要关掉或隔离（AMCL `tf_broadcast`；SLAM Toolbox 的 TF 发布开关本次未核实）。在只有 M10 的机器上，若 2D 后端与 2D 核对都用 M10，则按 V0.2.1 §2.2 两者**不独立**。

### 3(b) 关于现场 M10 的缺口 / 未知项

| 未知项 | 为什么要紧 | 状态 |
|---|---|---|
| 确切型号（M10 / M10P / M10 PHY / M10P PHY / N10 被叫成 M10） | 扫描频率、角分辨率、接口、波特率全不同 | UNKNOWN（要铭牌照片 + 驱动启动日志） |
| 固件版本、驱动来源（镭神官方 V5.1.x 还是轮趣改版） | 话题名、frame、时间戳语义、角度屏蔽参数 | UNKNOWN |
| 接口与连线（USB 转串口芯片型号 / 以太网 IP）、设备节点名、udev 规则 | 自动识别的依据（USB VID/PID、串口握手、IP 探测）| UNKNOWN |
| 数量（1 台还是前后 2 台）、是否与 3D 雷达共存 | 后端选择逻辑的输入组合 | UNKNOWN |
| 安装高度、俯仰角、相对 `base_link` 外参 | 四足机身俯仰晃动 → 单线扫描切到地面/漏障碍（`docs/自建SLAM可行性.md:84-87` 对投影扫描的同类担忧） | UNKNOWN |
| 视场遮挡（机身、上装、支架挡住的扇区） | 需要 `angle_disable_*`；影响 Matcher 扇区覆盖（`MIN_SECTORS`） | UNKNOWN |
| 真实扫描频率与抖动、单帧点数、丢帧率 | 规格书 10 / 12 Hz 只是标称 | UNKNOWN |
| 时间戳：主机接收时刻还是设备时间；与里程/IMU 的时钟关系、延迟 | `stamp_ns` 必须是测量时刻（`locbridge.py:14-18`）；四足运动中畸变 | UNKNOWN |
| 环境：玻璃、镜面、黑色低反射物（M10 官方 10 m@10%）、阳光 | 量程与假点 | UNKNOWN |
| 现场是否已有用 M10 建好的 2D 图、格式、坐标系 | 地图身份与版本（`maps.py`）如何纳入 | UNKNOWN |
| 腿式里程在该现场的漂移 | AMCL / SLAM Toolbox 都依赖 odom；仓库历史值「约 9 m 漂 2 m」（`docs/W08-导航架构决策记录.md:34`）只是另一场地 | UNKNOWN |

### 3(b') 真机数据采集卡（草稿）

**目的**：给 M10 2D 后端的候选比较提供第一份真数据。只采集、不改产品；采集期间机器人由人遥控或手推，不跑自主导航。

1. **身份与安装**
   - 铭牌、接口、线缆、转接板照片（含序列号，存档时打码）。
   - 安装照片：正面、侧面、俯视，卷尺读数（离地高度、相对机身中心的前后/左右偏移、俯仰）。
   - 驱动身份：仓库地址、提交 / 版本号、launch 与 yaml 原文、`ros2 topic info -v /scan`（QoS、发布者节点名）、驱动启动日志（型号、固件、波特率/IP）。
   - 主机侧：`lsusb`、`dmesg` 中串口芯片、`/dev/serial/by-id/` 链接，或网口 IP / MAC（只读查询）。
2. **原始数据（录包，MCAP）**
   - `/scan`（LaserScan 全字段：`header.stamp`、`frame_id`、`angle_min/max/increment`、`time_increment`、`scan_time`、`range_min/max`、`ranges`、`intensities`）。
   - 驱动若有点云话题一并录。
   - `/tf`、`/tf_static`（含 `laser_link` 外参）、`/odom`（腿式里程）、IMU（若有）、3D 雷达（若同机存在，便于和 3D 投影做对照）。
   - 录包同时记主机单调时钟与系统时钟（`date +%s.%N` 起止各一次），以及 NTP/PTP 状态。
3. **派生统计（离线算，不在机器上跑重任务）**
   - 实际帧率及其抖动、每帧有效点数、0 值/inf 比例、丢帧/时间戳倒退次数。
   - `header.stamp` 与包接收时间之差的分布（判断时间戳是主机接收时刻还是设备时间）。
   - 遮挡扇区（长时间恒为近距离/无效的角度段）。
4. **地图与真值**
   - 若现场已有地图：原文件 + 坐标系说明 + 地图版本哈希。
   - 独立真值：地面标记点（≥ 5 个，含走廊两端、对称区域两侧），全站仪或卷尺测坐标；机器人停在标记上的时刻在录包里打点（按键/话题）。
5. **场景测试（每项 ≥ 3 次，静止 30 s + 慢速走过）**
   - 静止基线：开阔处、墙角处、长走廊中段。
   - 访客：1–3 人在雷达周围走动、站成一排遮挡。
   - 玻璃 / 镜面 / 不锈钢 / 黑色物体。
   - 低矮障碍（低于扫描平面：台阶、路沿、箱子），记录是否可见。
   - 四足步态：原地踏步、慢走、转弯、上下小坡时扫描平面是否扫到地面。
   - 断线/重连：拔插一次（若安全允许），记录驱动恢复行为与时间戳连续性。
6. **记录要求**：每个包写清采集人（内部代号）、时间、场景编号、真值来源；没有独立真值的片段不算 FAR/FRR（沿用 V0.2.1 评审 §3）。

### 3(c) 明确声明：3D 点云投影只是 M10 的「代理（PROXY）证据」

- 仓库里所有 2D 结果（历史 slam_toolbox / AMCL 试验、`/laser_scan`、W41 2D Matcher 的 `wall` 层、所有阈值 0.4 / 0.5 / 0.55 等）的输入**都来自 3D RS-Airy 点云的高度带切片或投影**（1.2、1.3 节）。
- 3D 投影与真 M10 单线扫描在以下方面根本不同：只有一个扫描平面（随机身俯仰摆动）、角分辨率 0.36°（M10 标称）、标称量程 25 m@70% / 10 m@10%、单台视场有遮挡、时间戳语义未知、串口带宽与帧率不同。
- 因此：**任何基于 3D 投影得到的 2D 定位/核对指标，对 M10 都只是 PROXY 证据，不能当成 M10 上的效果证据**；M10 上的可行性、门槛和失效模式在拿到 3(b') 的真数据前一律为 `UNKNOWN / NEED_MORE_EVIDENCE`。
- 用 3D 包合成「伪 M10」扫描（按 M10 规格降采样单平面）可以作为便宜的预筛，但其结论同样只到 PROXY 级。

---

## 附：R79-1 单平面二维扫描可观测性（PROXY，2026-12-07）

- **预注册**：`p7a-prereg.md` R79-1，提交 `80a43ab1`。
- **脚本**：`research/navbench/p7a/r79_observability.py`。
- **结果**：`runs/navigation-benchmark/p7a/r79/`。
- **运行方式**：在受限单元里跑，正常退出。

每张图随机 300 个自由位姿（离占用 ≥ 0.5 m），合成 360°、1000 束、σ = 0.02 m 的扫描，计算点到线 ICP 的 Fisher 信息。

| 地图（sha256 前 16 位见 summary） | 量程 | 平移退化（比 < 0.05） | 平移比 p10 | 最差位姿的比值 | 朝向信息弱（全体第 5 百分位以下） |
|---|---|---|---|---|---|
| mall3 | 12 m | 0 / 300 | 0.186 | 0.065 @ (−4.34, −10.98) | 35 |
| mall3 | 25 m | 0 / 300 | 0.227 | 0.140 | 20 |
| office1 | 12 m | 0 / 300 | 0.568 | 0.359 | 10 |
| office1 | 25 m | 0 / 300 | 0.573 | 0.354 | 17 |
| plaza-c40221-v2-shm | 12 m | 0 / 300 | 0.342 | 0.243 | 8 |
| plaza-c40221-v2-shm | 25 m | 0 / 300 | 0.414 | 0.284 | 7 |
| office2-AC-v3 | 12 m | 0 / 300 | 0.548 | 0.408 | 7 |
| office2-AC-v3 | 25 m | 0 / 300 | 0.544 | 0.412 | 16 |

**读法**（描述性）：
- 四张图在合成扫描下都没有出现平移退化。
- mall3 在 12 m 量程下最接近退化（0.065），朝向信息弱的位姿也最多。量程缩短时（深色目标、远墙打不回来），mall3 的开阔区退化风险上升。
- "朝向信息弱"是按全体第 5 百分位相对定义的，只说明分布，不是绝对判据。

**为什么偏乐观（必须一起读）**：
- 地图是三维点云切片生成的，有大量杂物结构；
- 扫描是从地图本身合成的，与地图完全吻合；
- 没有玻璃、访客遮挡、反射率不足、运动畸变，也没有安装高度与切片高度的差异。

所以这批结果**不能**说明 M10 在这些场地可以定位。它只能提示：开阔大厅（mall3 类）在短量程下是首先要实测的区域。全局歧义（相似走廊、对称房间）NOT_RUN。

**下一步**：拿到真实 M10 录包后，在同一组位姿上用真实扫描复算，做 PROXY 与真实的配对比较。采集要求见本文 3(b′) 的采集卡。
