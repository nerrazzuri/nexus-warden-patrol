# 审计：B02 定位与建图、B03 环境适应（现状，证据驱动）

- 审计对象：worktree `navigation_research`，分支 `research/navigation-benchmark` = `61adc848`（来自 `nav-localization-impl`）。
- 方法：只读代码、配置、测试和工具源码，逐条给出 `file:line`（相对仓库根目录）或测试名。README、完工报告、关闭记录、实施计划**不作为证据**，只用来对照：两边不一致时两边都写。
- 未做：没有跑 ROS、回放、构建，也没跑 pytest（同机另有实验在跑）。凡是写「测试有」的，只说明测试**存在**、断言了什么；通过状态引自 `docs/定位实施-问题关闭记录.md` 第 512–523 行（最终 SHA 按 CI 装包全量通过），本次**未复跑**。
- 状态分级（严格）：`缺失` < `代码有` < `测试有(合成)` < `回放验证` < `真机验证` < `正式验收`。代码有 ≠ 测试过 ≠ 现场验证过。「合成」包括由现场 60 帧切片做成的单元测试；只有在真实录包上跑完整定位链、且有可追溯结论的才算`回放验证`。

---

## 0. 结论摘要

1. 本分支把**安全外壳**做得比较完整：会话（epoch）、FATAL 锁存、候选提交、绝对锚预算与降级预算、运动许可与最终仲裁、撤销直达。**但实际定位引擎（Super-LIO 重定位模式）原样未改**，规范要求的**显式状态机、地图辨识度、第 3 级局部重定位、恢复管理器、标定**都还没有。
2. **生产运动许可永远签不出来**：`motion_permit.py:91-106` 的 `Uncalibrated` 永远不给 `calibrated`，`calibration.py` 没接进运行时（`calibration.py:3-6`；生产代码里 grep 不到任何 import）。按设计这是对的（T22），后果是：这条分支在生产配置下**不会自主运动**；站点端到端测试登记为 strict xfail（关闭记录第 510 行）。
3. 所有门槛都是暂定值，**没有一个用「已知正确 / 已知错误」的真机样本标定过**；§2.4 的指标在回放和真机上都是 `NOT_RUN`（`docs/定位实施计划.md:113-126`）。
4. 离线证据（`docs/定位后端离线对照-计划.md` §3，`6b8cf1f7`）显示：在 12-03 Sime Darby B02 这一段，Super-LIO 自身的重定位接受门槛（ICP 1.5，上游默认值）放过了 0.25–0.58 的错配，之后发散或者**稳定地停在错误位置**；在两个后端都认同的位置 A 上，我们的三维贴图质量只有 0.37–0.40，低于 `SLIO_QUALITY.bad=0.4`（`core.py:165`），候选永远不提交。也就是说，在这个场地上质量指标**分不开对和错**，违反规范 §2.3。这些结论都没有独立真值。
5. 修复 `955ce1ff` 之前，台式机上所有 Super-LIO 回放只喂进了 30–50% 的点云帧，结果**全部作废**；修复只在「环境里没有 `ROS_DOMAIN_ID`」时生效（`superlio.py:108-119`），回放流程里也**没有自动核对帧完整性**。

19 项 P0-A 门槛：正式验收 1 项（只是设计审批）、真机验证 0、回放验证 0、测试有(合成) 8、代码有（部分）6、缺失 4（详见 §2）。

---

## 1. 实际实现的架构（数据流）

### 1.1 运行时链路（机器人上）

```
/front_lidar (Airy 点云) + /front_lidar/imu
   │  ROS_DOMAIN_ID=24, RMW=rmw_zenoh_cpp          deploy/nexwar_localizer_start(export ROS_DOMAIN_ID / RMW_IMPLEMENTATION)
   ▼
Super-LIO relocation_node(GPL-3.0, 上游 f89f48d 原样, 子进程)
   │  参数 = deploy/superlio/nexwar.yaml + 覆盖项       slioloc.py:41-46 RELOC_PARAMS(update_map=false)、158-172 reloc_config
   │  初值只认一次 → 重定位 = 换参数文件重启进程           slioback.py:110-166 (_apply/_restart/command)
   │  发 /nexwar_loc/lio/odom (IMU 位姿, nav_msgs/Odometry)  slioloc.py:33-34、175-182
   ▼
SlioRos(定位器进程, 系统 Python)                       slioros.py
   ├ 每帧点云 → core.on_scan;每 5 帧数有效点 + 留给打分     slioros.py:31, 81-93
   └ 位姿 → 乘外参得雷达位姿 → ScanScorer 套图打分(MapFit) → Estimate(stamp, p, q, quality)
                                                         slioros.py:95-102;slioloc.py:259-345
   ▼
LocalizerCore(纯 Python;σ、跳变、看门、本地 FATAL、越界)   core.py:191-738
   │  只有三态 initializing / tracking / lost             core.py:549-579;contract locbridge.py:45
   │  Pose(x,y,yaw,σ_xy,σ_yaw,jump,reloc_id,meas_age_ms,icp_quality) / State(state,reason,fatal)
   ▼  Unix socket /var/lib/nexwar/agent/loc.sock(本机定位桥, 契约 nexwar_contract/locbridge.py)
BridgeLocalizer(代理进程:会话、候选、锚、交叉校验、预算、锁存)  bridge_localizer.py:410-1781
   │  + runtime 外挂:二维在线核对 _scan_check(runtime.py:2446)、开机自动全图找 _maybe_auto_find(2113)、
   │    候选独立核对 / 预算续期 _verify_tick(1496;prior_verify.GlobalLocVerifier)、RTK 核对(rtk_check.py)
   │  on_void → 撤销许可(runtime.py:1453);on_commit → 提交事务(1454)
   ▼
PermitIssuer(每拍续签, TTL 0.5 s) → MotionArbiter(hal.set_velocity 唯一闸)
   motion_permit.py:329-481、155-327;runtime.py:272-274、1376-1415、3803
   ▼
adapter-d1max HAL 速度命令带 ttl(adapter-d1max/.../hal.py:95, 358-360)→ 旁路 motion/vel_gate.hpp(ttl 50–1000 ms, 行 76-91)
```

要点（都有代码依据）：

- **Super-LIO 只用前雷达 + 它自带的 IMU**（`superlio.py:8-9`、`slioros.py:38` 忽略 `lidar_topic`）。后雷达、腿式里程**不进**定位引擎；腿式里程只在代理里做交叉校验和预算（`bridge_localizer.py:803-829`、`1693-1712`、`923-959`）。
- **质量分是我们自己算的**：Super-LIO 不报每帧匹配质量，`MapFit` 拿 0.1 m 占用体素加 26 邻域数命中比例（`slioloc.py:47-56`、`259-291`）；每 5 帧点云才打一次分（`slioros.py:31`），分数最多沿用 `SCORE_STALE_S=2.0 s`（`slioloc.py:298`、`342-344`）。Super-LIO 自己的协方差、ICP fitness、重定位成败**一概不读**（`slioros.py:95-102` 只取 pose）。
- **初值只有 2D**：人给 x、y、yaw；高度取建图时的平均雷达高度，横滚、俯仰给 0（`slioloc.py:73-91`；`frames.py:171-178`、`284`）。`initprior.py` 的局部地面高度、IMU 姿态接口**没接进运行路径**（仓库里只有 `packages/localizer/tests/test_loc_initprior.py` 引用它）。
- **MOLA** 只在 `--engine mola` 时用（`main.py:43-44`）：订 `/lidar_odometry/pose` 加单独的 ICP 质量话题（`mola.py:3-7`、`34`），重定位走 `RelocalizeNearPose` 服务，质量尺度用 `MOLA_QUALITY`（`core.py:160`）。

### 1.2 建图链路（B02 的「建图」部分）

- 前端：Super-LIO（`superlio.py:1-19`；MOLA 保留为 `--front mola`）。在线边走边存关键帧（`superlio.py:585-771`，`LiveKeyframes`），或离线 `run_offline` 回放重算（`superlio.py:1057-1115`）。
- 打包：`build.py:186` `package()`：`prior.mm`（MOLA）、`superlio_map.pcd`（0.25 m 体素，`slioloc.py:38`）、`frames.json`、`floor.pgm/yaml`、`coverage.json`、`build.json`；可选回环 `mola-sm-lc-cli`（`build.py:84-101`、`434-535`）；手性核对（`build.py:313-392`）；按 IMU 重力摆平（`superlio.py:122-135`、`301-498`）。
- 去噪：`mapclean.py:1-27`（射线清除动态物、孤点、远处稀点；透过开口看到的点**只数不删**）。
- 建图质量把关：`map_wizard.py`（站点）`MAX_SHIFT_M=0.3`、`MIN_PATH_M=15`、`MAX_START_END_M=1.0`、`MAX_SAME_PLACE_DZ_M=0.25`（`packages/site-node/src/nexwar_site/map_wizard.py:40-46`）；场地类型只支持 `indoor`（同文件 `30-31`）。
- **风险**：建图编排自带 `ROS_DOMAIN_ID`，所以 `955ce1ff` 的共享内存传输配置**不作用**于它（`superlio.py:108-112`；提交说明原文「mapping orchestrator … untouched」）。台式机离线重建是否也丢了点云帧**未核**（`docs/定位-回放完整性与重定位评审-20261205.md`「开发机并行」第 1 条要求去核）。

### 1.3 代理侧「能不能信」的判定顺序（实际实现）

`bridge_localizer.py:880-918` `_why_not`：先看连接 → 地图 → 先验换好没有 → FATAL 锁存 → 定位器报 initializing/lost → 正在重定位 → 地图不对 → `rtk_disagree` → `scan_disagree`（二维）→ 有没有帧 → 跟锚对不上（`_off_why`）→ 稳定期 → **没有已提交会话** → 新鲜度/推算 → σ>0.5 → 预算（`budget_why`，981-1002）。
`PermitIssuer.why_not`（`motion_permit.py:397-430`）再叠加：控制权、停车确认、导航回执、T_RESUME_HOLD、误差界必须 `calibrated`（432-436）、安全余量（`safety_margin.py`）、降级时不进窄道。

---

## 2. §12 P0-A 的 19 项门槛（`docs/自主导航能力规范-V0.1.md:338-358`）

| # | 门槛 | 状态 | 证据 | 缺口 |
|---|---|---|---|---|
| 1 | 第 1 级已知位姿初始化为默认，给定后用传感器验证 | **测试有(合成)**，只覆盖一部分 | 人给位置 = 先验加独立核对：`bridge_localizer.py:1083-1137`（`radius_m`、`_need_verify`）、`prior_verify.py:91-174`；同一次开机内读回记盘的锚：`bridge_localizer.py:1364-1437`；测试 `test_prior_verify.py`（14 个）、`test_loc_session.py::test_T05_*` | **充电桩 / 登记位姿当初值：缺失**（grep 不到 `R_DOCK`）；建图终点：只有接口（`initprior.py:1-25`，不在运行路径上）；开机仍然自动跑**全图**找位置（`runtime.py:178-188`、`2113-2199`），第 4 级仍在常规流程里 |
| 2 | 建图向导设原点改为坐标系定义，不走全局重定位 | **代码有（部分）** | 代理 `mark_home` 可以直接给坐标（关闭记录 Phase 4；`test_mark_home.py` 2 个、`test_site_mark_home.py` 1 个） | **App 向导没改**：`mobile/lib/ui/map_wizard.dart:1505-1513` 仍然调 `api.relocalize(global: true)`；「在这儿标原点」要先定位好（`1624-1628`）。网页、App 都没有按坐标设原点的入口（关闭记录 Phase 4 自己也写了） |
| 3 | §2.2 状态机落地，各状态允许的运动由状态机决定 | **代码有（部分、隐式）** | 没有 VERIFYING / DEGRADED / RELOCALIZING 枚举（全仓 grep `session_state\|recovery_phase\|VERIFYING` 生产代码 0 命中）；契约层只有三态（`contract/.../locbridge.py:45`）。实际做法是「已提交会话 + 锁存 + `why_not` 原因串 + `degraded()` + 许可」隐式组合（`bridge_localizer.py:880-1052`；`motion_permit.py:397-430`） | 设计 §4.5 的事件 × 状态表、`recovery_phase` 表没有一一对应的实现；`to_wire` 不发状态（`bridge_localizer.py:1059-1075`）；没有 `T_VERIFY_MAX`、`T_RECOVERY_MAX`、`ASK_HUMAN` |
| 4 | 人工给位姿 = 重新初始化 + 独立验证 | **测试有(合成)** | 发请求之前先作废会话（`bridge_localizer.py:1102`）；Super-LIO 按新初值重启进程，引擎状态干净（`slioback.py:110-166`）；先验范围 `HUMAN_PRIOR_M=5`（`contract/.../locbridge.py:237`）；独立核对 `prior_verify.py`；`RELOC_MISS_M` 改成按半径判（`core.py:589-609`）；测试 `test_loc_session.py::test_T16_*`、`test_prior_verify.py`、回放基线 S07 | 独立核对**跟 3D 共用同一台雷达**（`prior_verify.py:24-30`）；初值高度和姿态没修（第 1 项）；B02 回放：从人给的初值出发 3/3 发散或停在错处（计划 §3 E01–E04，无真值），只能算「回放尝试」，不算验证 |
| 5 | 跳变 / 发散 / 数值异常直接进 LOST，无需人工重启即可自动恢复 | **测试有(合成+现场切片)** | 定位器本地：非有限值（`core.py:386-395`）、越界（`644-653`）、2 s 窗口运动学（`655-701`）；代理：`bridge_localizer.py:1565-1621` 锁存并记盘；自动恢复：`reset()` 按最后可信位置重定位（`1162-1212`）+ 候选核对；测试 `test_loc_fatal.py`（29 个，含 `test_现场_*` 3 个，用 12-03 15:14:04 的 60 帧真实输出）、`test_loc_core.py::test_Phase3_*`、基线 S01–S05、S11–S16 | 自动恢复要过独立核对，在贴合度低的场地（12-03 二维只有 0.33–0.39，`TRUST_FIT=0.55`）**事实上回不来**；代理重启前留下的锁存只认人给的位置（`bridge_localizer.py:663-668`）；门槛暂定（`PROVISIONAL`，`303-304`） |
| 6 | §2.2a 六种健康检查（含故障锁存；55 万能复现就列为交付阻断） | **测试有(合成)** | 连续性 / 运动学：同上；绝对合理性：越界和非有限值（单位核对没有）；独立传感器：里程交叉校验 `_mismatch`（`1693-1712`）、RTK `rtk_check.py:1-34`；锁存：`_latch`（`1610-1621`）；恢复有效性：候选提交 `_commit_wait`（`1446-1481`） | **55 万没复现**：录包里最大约 16 km，来源在 15:06 之后的日志里，目前缺（计划 §1.2 第 32 行）；RTK 没有硬件，只在仿真里测过 |
| 7 | §2.2b 统一可信度：一个权威定位状态，详细设计答完六个问题 | **代码有（部分）** | 设计答完了（V0.2.1，最终评审 9.2）；`BridgeLocalizer.why_not` 是唯一入口，二维、RTK、核对的结论都写进它的字段（`bridge_localizer.py:493-506`） | 二维核对、RTK、自动找位置、「位置可疑」（`unconfirmed`）仍然散在 `runtime.py` 各处各自定门槛；证据之间的相关性只**按类记误差**，没有做相关性推理（`bridge_localizer.py:243-257`） |
| 8 | 详细设计审批通过（B1–B6 关闭）后才开始新状态机的生产实现 | **正式验收（只是设计审批）** | `docs/定位架构-详细设计-V0.2.1-最终评审.md:8`「批准设计收口」；用户在 `docs/定位实施立即启动指令.md:5` 撤销了「先等 H1–H5」的串行限制 | 只是文档审批；实施本身没有验收 |
| 9 | 位姿、可信度、许可三层分开；仲裁拒绝过期 / epoch 不符 / 地图版本不符的许可 | **测试有(合成)** | `MotionArbiter.accept/check`（`motion_permit.py:197-221`、`275-327`：`permit_expired`、`permit_session`、`permit_map`、`permit_speed`、`permit_turn`、`permit_value`、`permit_lease`、`permit_obs`）；装在 `runtime.py:1376-1415`；测试 `test_motion_permit.py::test_T10_*`、`test_T17_*`（35 个） | I01 真机停车没测；Nav2 只用「切换后收到新路线」当回执（关闭记录 Phase 6 残留第 3 条） |
| 10 | 详细设计 §11.2 的 T01–T22 全部有契约测试 | **测试有(合成)，部分** | 见 §3：直接用 T 编号命名的有 9 条（T01–T05、T10、T16、T17、T22） | T08、T18、T19 缺失；T07、T11、T14 只覆盖了一部分或没接运行路径 |
| 11 | V0.2.1 五项契约 C1–C5 落地 | **代码有（部分）** | 见 §4 | C3 只有在线那一半；C4 没做（主动观测默认关）；C5 没有显式状态表 |
| 12 | 最坏停车时延与距离真机实测；运控 SDK 指令超时停机已确认 | **缺失** | 软件层 TTL：`adapter-d1max/.../hal.py:95, 358-360`、`motion/vel_gate.hpp:76-91`；C++ `test_vel_gate` 只在台式机跑过（关闭记录 Phase 3） | 四种故障的真机实测全是 NOT_RUN（`定位实施计划.md:126`；关闭记录 Phase 3 残留第 1 条） |
| 13 | 生产许可只认 `calibrated` 且在适用域内的误差界 | **测试有(合成)** | `motion_permit.py:91-106`、`432-436`；测试 `test_motion_permit.py::test_T22_*` 4 个 | 后果：生产永远签不出许可；标定读取 `calibration.py` 没接 |
| 14 | 第 3 级局部重定位 | **代码有（部分）** | 只有「按最后可信位置 + 里程推算重定位一次」（`bridge_localizer.py:1162-1212`）和后端重启时按最后可信位置起（`core.py:520-529`）；测试 `test_runtime_localizer.py::test_定位器自信地跳错_抓住停下_请它在推算的位置附近重定位_对回来接着走` | 没有有界扩大搜索、多候选、恢复会话、超时策略（设计 §7.5）；恢复时间指标 NOT_RUN |
| 15 | 第 4 级全局重定位降为最后手段，多候选验证 | **代码有（部分；没有降级）** | 全图 2D FFT 搜索 Top-K=6、NMS、竞争解（`globalloc.py:31-54`、`238-273`）；验证 `prior_verify.py` | 开机自动找位置仍是常规流程（`runtime.py:2113-2199`，不可信 3 s 就找）；建图向导也调它（第 2 项）；没有 SE(3) / 楼层聚类，没有 Recall@K |
| 16 | 可信度至少两个独立来源；门槛用真机正确 / 错误样本标定并能分开 | **缺失**（标定部分） | 来源：3D MapFit、2D 套图（同一台雷达，**不独立**）、腿式里程（独立）、RTK（没硬件）；实验 A 工具 `tools/loc_score.py` 有了 | 没有标定数据：A01/A02 没有数据（`tools/loc_baseline_cases.json` 的 A01/A02 `scans=[]`）；B02 证据显示 3D 分在疑似正确的位置只有 0.37–0.40（计划 §3）——在这个场地**分不开对错** |
| 17 | 地图辨识度：建图后算出「长得像」的区域并标在图上 | **缺失** | 代码 grep「辨识度 / distinctiv」只在 `prior_verify.py:29` 的注释里写着「还没有」 | — |
| 18 | 多源融合接口（有 RTK 时参与，没有不影响） | **测试有(合成)，只有核对** | `rtk_check.py`（核对，`STD_MAX_M=0.10`，`DIFF_M=1.0`）、`rtk` 证据种类（`bridge_localizer.py:243-257`）；测试 `test_rtk_check.py`、`test_runtime_rtk_check.py` | 没有融合；RTK 朝向用定位器的（`rtk_check.py:4`）；没有硬件，没有现场数据 |
| 19 | §2.4 指标在 L1 回放和 L4 真机上达标，FAR=0，FRR 分开统计 | **缺失** | 合成基线 16 PASS / 5 NOT_RUN（关闭记录 499 行） | 回放、真机都是 NOT_RUN（`定位实施计划.md:117-126`）；没有真值方案；B01、B03 的录包路径为空（`loc_baseline_cases.json`） |

**计数**：正式验收 1（第 8 项，只是设计）、真机验证 0、回放验证 0、测试有(合成) 8（第 1、4、5、6、9、10、13、18 项）、代码有（部分）6（第 2、3、7、11、14、15 项）、缺失 4（第 12、16、17、19 项）。

---

## 3. T01–T22 契约测试对照

路径缩写：`RA` = `packages/robot-agent/tests/`，`LZ` = `packages/localizer/tests/`，`BL` = `tools/loc_baseline.py` 合成用例（`tests/test_loc_baseline.py::test_合成用例的结果与登记一致` 在 CI 的 core 组跑）。

| ID | 场景 | 测试 | 判断 |
|---|---|---|---|
| T01 | 相似位置、里程一致，不解除歧义 | `RA/test_loc_session.py::test_T01_没有锚_机器人在走_定位与里程一致_也不提交`、`test_T01_人给A处_定位器锁在3点5米外很像的B处_里程一致_不提交`、`test_T01_人给A处_定位器锁在先验范围外的B处_…` | 有（用核对替身） |
| T02 | 巨大跳变后连续错误输出 | `RA/test_loc_fatal.py::test_T02_同一连接里瞬间跳了_…`、`test_T02_跳变那一帧自己标了jump_也锁存`；BL S01–S05、S11–S16 | 有 |
| T03 | 迟到的旧 epoch 报文 | `RA/test_loc_session.py::test_T03_*`（3 个） | 有 |
| T04 | 代理 / 定位器重启 | `RA/test_loc_session.py::test_T04_*`（4 个） | 有 |
| T05 | 候选验证成功 / 失败 | `RA/test_loc_session.py::test_T05_*`（2 个） | 有 |
| T06 | RTK / 里程质量不足或时间错位，不当冲突依据 | 没有 T06 命名的测试；相关：BL S15（里程打滑 20%，只测不误拒）、`RA/test_runtime_rtk_check.py::test_RTK的解太旧_不拿来比` | **部分**（时间错位、冲突前提四条没有专门测试） |
| T07 | 真实位置不在 Top-K，或多候选同属一簇 | 没有 T07 命名；相关：`RA/test_prior_verify.py::test_两个高分候选_…`、`test_搜索不充分_前K名都没拉开_不提交`、`test_转了180度的同一处也算另一个假设` | **部分**（「真值不在 Top-K」「同簇不制造假歧义」没测） |
| T08 | 验证要运动但没有安全空间 | — | **缺失**（主动观测没实现） |
| T09 | DEGRADED 预算耗尽 → 停 | `RA/test_bridge_localizer.py::test_P5_I6_降级预算_推算的时间累计_来回变好变差不补满` | 有（没用 T 编号） |
| T10 | loc 过期、断流、地图版本不符 → 零速 | `RA/test_motion_permit.py::test_T10_*`（4 个） | 有 |
| T11 | 被搬动但里程没变，不直接采用建图终点 | `LZ/test_loc_initprior.py::test_建图终点_任一条不满足或拿不到_降为人点的` | **只有接口**（不在运行路径上） |
| T12 | 证据长期冻结或过期 | BL S09；`LZ/test_slioloc.py::test_W68_外审_套图分过期_一直配不上就归零_换图清零` | 有（合成） |
| T13 | 人给偏 1.7 m，引擎收敛到真位置 | BL S07（runner v2.2 用真值**模拟**核对）；`RA/test_loc_fatal.py::test_人给的位置在8米外_…`；`RA/test_runtime_globalloc.py` 工单 10 | 有（合成）；B02 真实回放**没收敛**（计划 §3） |
| T14 | 坡地 / 多层，高度按局部地面 | `LZ/test_loc_initprior.py::test_地面高度_正常格_空洞_路沿_多层_出图_没有层`、`test_初值高度_*` | **只有接口**（运行时初值仍按平均高度，`slioloc.py:73-83`） |
| T15 | 3D 分高、无跳变，缓慢漂移 | BL S06；`RA/test_bridge_localizer.py::test_S06_缓慢漂移_…`、`test_P5_I3_*`；`RA/test_runtime_localizer.py::test_绝对锚预算_*` | 有 |
| T16 | 跟踪中人工初始化或换图 | `RA/test_loc_session.py::test_T16_*`（3 个） | 有（「确认停车后才开候选」这一步：会话先作废，许可当拍撤销；停车确认在 `motion_permit.py` P5-I5） |
| T17 | 健康管理卡死、仲裁器崩溃、旧指令积压、时钟回拨 | `RA/test_motion_permit.py::test_T17_*`（5 个） | 部分：仲裁器**崩溃**只有 C++ vel_gate 单元测试；「在实测时限内停止」没测 |
| T18 | 覆盖率 100% 但正确簇不在 Top-K；上下楼层同 XY | — | **缺失**（没有楼层聚类、覆盖率、Recall@K） |
| T19 | 主动观测中遇到动态障碍、盲区、负障碍 | — | **缺失** |
| T20 | DEGRADED / TRACKING 抖动、重启、重复观测，预算不重置 | `RA/test_bridge_localizer.py::test_P5_I6_*`（2 个，含代理重启） | 有（「重复观测」没有，因为没有观测） |
| T21 | 分数恒定但新鲜 / 旧数据重新盖时间戳 | BL S08（不误拒）、S13（里程冻结）；`core.py:399-400` 拒收时间戳不前进的帧 | **部分**：「旧数据换新时间戳」没有专门测试；没有源端帧号 / 内容哈希判断（§2.4、I04） |
| T22 | provisional / 域外误差界 → 不签生产许可 | `RA/test_motion_permit.py::test_T22_*`（4 个） | 有 |

小计：有 13 条（T01–T05、T09、T10、T12、T13、T15、T16、T20、T22，其中 T09、T12、T13、T15、T20 没用 T 编号）；部分 / 只有接口 6 条（T06、T07、T11、T14、T17、T21）；缺失 3 条（T08、T18、T19）。**全部是合成或单元层**。

---

## 4. C1–C5 契约

| 契约 | 实现在哪 | 测在哪 | 缺口 |
|---|---|---|---|
| C1 绝对锚预算 | `bridge_localizer.py:212-231`（3%、0.3 m、0.1 rad）、`923-1033`（`_budget_note`、`_abs_reset`、`budget_why`、`renew_absolute` 绑定单帧票据）；运行时停稳后用点云核一次再续（`runtime.py:1496-1560`） | `test_bridge_localizer.py::test_S06_*`、`test_P5_I2_*`、`test_P5_I3_*`；`test_runtime_localizer.py::test_绝对锚预算_*`；BL S06 | 能刷新预算的「绝对约束事件」只有核对、RTK、提交；**没有「辨识度图层上独一无二」这一条**（没有图层）；核对本身的误差没算进预算（关闭记录 Phase 5 残留第 2 条）；没有里程时预算不算（回放 `budget=False`，`replay.py:286`）；漂移模型没标定 |
| C2 最终仲裁 9 项 + 独立撤销 | epoch / 地图 / 序号 / 有效期 / 速度 / 转向 / 撤销：`motion_permit.py:197-327`；源端截止取更早（I02）：`accept` 197-221；撤销直达：`bridge_localizer.py:1551-1561` → `runtime.py:1453`；急停 / 受力锁：`runtime.py:1389-1398`；I01 软件层：`vel_gate.hpp` | `test_motion_permit.py`（35 个） | 「普通许可与观测许可分开」只有 `kind` 字段（`accept` 第一条），**观测许可不存在**；「运控 / 硬件状态允许执行」只有受力锁这一项；I01 真机没测；软件防线 ≠ 功能安全 |
| C3 覆盖率 / 召回率 / 充分性分开 | 在线：没出错、没截断、15 s 超时、前 K 名拉开、扇区覆盖 ≥3/8、近邻退化（`prior_verify.py:46-56`、`97-174`） | `test_prior_verify.py` P5_I4 ×6 | **覆盖率数值、Recall@K（离线）、SE(3) / 楼层聚类、`MARGIN_TAIL`、`RECALL_MIN` 全部没有**；A02 Recall@K 工具在 `tools/loc_score.py`，但没有数据 |
| C4 主动观测是安全运动 | 不存在（按指令默认关，关闭记录 Phase 4 残留第 8 条） | — | 全缺；`safety_margin.Space` 可以复用作近场空间证据（`safety_margin.py:39-60`） |
| C5 状态机、误差界、预算可验收 | 误差界三态：`motion_permit.py:64-106`；预算不可重置、记盘：`bridge_localizer.py:268-273`、`1364-1397`；UNAVAILABLE 后不凭连续输出恢复：`on_state` 作废会话（`596-602`） | `test_loc_session.py::test_T04_*`、`test_P5_I6_*`、`test_T22_*` | **没有显式事件 × 状态表**；冻结检测只看时间戳单调（`core.py:399-400`、`bridge_localizer.py:625-629`），没有源端帧号、源端会话；没有精度 / 完整性 / 可用性 / 连续性的运行时统计（`loc_stats.py` 只计许可原因和核对耗时） |

---

## 5. 四级定位（§2.1）与状态机（§2.2）在代码里的实际样子

### 5.1 四级

| 级 | 规范 | 代码 |
|---|---|---|
| 1 已知位姿初始化 | 默认 | 人给位置（先验 5 m + 独立核对）；同一次开机内代理重启读回锚（`bridge_localizer.py:1398-1437`，只拿来核）；定位器后端重启按最后可信位置起（`core.py:520-529`）。**充电桩没有；建图终点只有接口；开机还会自动全图找（第 4 级）** |
| 2 连续跟踪 | 主机制 | Super-LIO 重定位模式（`update_map=false`）+ MapFit 质量 + σ + 跳变 + 代理里程交叉校验 + 预算 |
| 3 局部重定位 | 短暂失锁找回 | 只有「按最后可信位置（里程推过）请一次」：`bridge_localizer.py:1162-1212`；`RESET_GRACE_S=8`（171）。没有局部扩大搜索 |
| 4 全局重定位 | 最后手段 | `globalloc.GlobalLoc`（2D FFT，`globalloc.py:325-406`）。**在常规流程里**：开机 / 不可信 3 s 自动找（`runtime.py:178-188`、`2113-2199`）、建图向导、二维核对锁错时自动请重定位（`SCAN_RELOC_MAX=2`，`runtime.py:174`、`2509-2511`） |

### 5.2 状态机

- **定位器进程**：只有三态 `initializing / tracking / lost`（`core.py:549-579`）。`tracking` 只表示「先验载好、有初值、雷达在来、没在来回跳」，**跟可信无关**；可信靠 σ（`core.py:714-738`）。
- **契约**：`STATES = ("initializing","tracking","lost")`（`contract/.../locbridge.py:45`），`State.fatal` 表示锁存。
- **代理**：没有状态枚举。规范状态到代码的对应关系（我的映射，不是代码里的名字）：

| 规范状态 | 代码里的等价条件 | 位置 |
|---|---|---|
| INIT | `_session is None` 且没有候选在稳（`_void_why` = 「代理刚起来…」） | `bridge_localizer.py:547-548` |
| VERIFYING | `_settle>0`，或在 `_commit_wait` 里等时间 / 等独立核对 | `1446-1481`、`1714-1724` |
| TRACKING | `why_not()==""` 且 `degraded()==""` 且有会话 | `880-918` |
| DEGRADED | `degraded()` 非空（推算超过 1 s 或 σ>0.25；保持 3 s） | `1035-1052`；限速 0.3 m/s `bridges/hal_nav.py:57`、`motion_permit.py:466-473` |
| LOST | 锁存（`_fatal`），或定位器报 lost / initializing → 会话作废 | `1610-1621`、`596-602` |
| RELOCALIZING | `_reloc is not None`（请求在途）到第一帧回来 | `893-894`、`630-673` |

- **转换方式**：事件驱动，各分支直接改字段（`on_pose` 630-709、`on_state`、`relocalize`、`_latch`、`_settled`）。会话提交在 `_settled`（1726-1781）：分配持久化编号 → `on_commit`（提交事务）→ 预算从这一帧起算。作废在 `_void`（1551-1561）→ `on_void` → 仲裁撤销。
- **回滞**：`DEGRADED_HOLD_S=3.0`（`bridge_localizer.py:123`）、`SETTLE_FIXES=5` 加 `confirm_s=2.0`（`125`、`298`）、`T_RESUME_HOLD_S=3.0`（`motion_permit.py:57`）。
- **跟设计 §4.5 的差别**：没有 `recovery_phase`；LOST 之后由谁发起恢复、超时多久，散在 `reset()`、运行时自动找位置、引擎「等 30 秒叫人」三处（`bridge_localizer.py:412-413` 注释）；`T_VERIFY_MAX`、`T_WAIT_CAUSE`、`GAP_MAX_S`、`CONFLICT_HOLD_S` 都不存在。CONFLICT 不是先进 VERIFYING 计时，而是直接进稳定期等对上（`_mismatch` → `_jumped`，681-684）。

---

## 6. 关键门槛与常数（全部未标定，除非另说）

| 名称 | 值 | 位置 | 来历 / 标定状态 |
|---|---|---|---|
| `SLIO_QUALITY` good/bad/match/lowq/drop | 0.7 / 0.4 / 0.4 / 0.6 / 0.1；`turn_tail_s=1.5`；连续信用 `credit_m=2.0`、`credit_rad=π` | `core.py:165-166` | 11-02 商场一次录包。12-03 疑似正确位置的分数是 0.37–0.40（低于 bad）。**未标定** |
| `MOLA_QUALITY` | 0.8 / 0.5 / 0.5 / 0.9 / 0.03 | `core.py:48-69`、`160` | 09-27 一次。审计 F2 写的「0.9、20%」其实是 MOLA 的尺度，不是 Super-LIO 的 |
| σ 映射 | `SIGMA_MIN_M=0.1`、`SIGMA_BAD_M=1.5`；`LOWQ_WINDOW_S=3`、`LOWQ_SHARE=0.2` | `core.py:51-69` | 估计值 |
| 跳变（σ 放大，不锁存） | 1.5 m/s + 0.3 m；2 rad/s + 0.3 rad；5 s 内 3 次判丢 | `core.py:71-75`、`89-90` | 估计值 |
| 本地 FATAL | 窗口 2 s，1.5×(1+1) m/s·dt + 0.8 m；越界余量 5 m | `core.py:82-88` | 暂定 |
| 重定位 | `RELOC_SETTLE_S=30`、`RELOC_CONFIRM_MIN_S=5`、`RELOC_CONFIRM_FRAMES=20`、`RELOC_MISS_M=1.5`、`RELOC_APPLY_S=1` | `core.py:91-128` | 09-27 MOLA；换 Super-LIO 后没重标 |
| 转身沿用分数 | `TURN_RPS=0.3`、`TURN_HOLD_MAX_S=8` | `core.py:100-103` | 10-28 一次 |
| 雷达被挡 | `LIDAR_MIN_POINTS=5000`，持续 1 s | `core.py:114-116` | 10-08 一次 |
| MapFit | 体素 0.1 m、2000 点、地面以下 0.2 m 不算、≥100 点才打分 | `slioloc.py:50-56` | 11-02 商场 44 帧 |
| 打分节奏 | 每 5 帧一次；分数沿用 ≤ 2 s；配对窗口 0.05–0.25 s | `slioros.py:31`、`slioloc.py:296-298` | 工程值 |
| Super-LIO 重定位 ICP 接受门槛 | 1.5（上游默认，不在我们的配置里） | 证据：`docs/定位后端离线对照-计划.md` §3 | 放过了 0.25–0.58 的错配；评审决定**不改**（`定位-回放完整性与重定位评审-20261205.md`） |
| Super-LIO 重定位参数 | 局部图分辨率 0.5、容量 1e6、`update_map=false`；地图体素 0.25 | `slioloc.py:38-46`；`deploy/superlio/nexwar.yaml:46` | 取自上游示例 |
| 代理 σ 线 | 不可信 0.5，变差 0.25，变差保持 3 s | `bridge_localizer.py:116-123` | 现场几次 |
| 新鲜度 / 推算 | 0.5 s；推算 ≤ 2 s 且 ≤ 1 m | `bridge_localizer.py:107-113` | W08 |
| 里程交叉校验 | 0.3 m + 20%·路程 + 转身放宽 0.1 m/rad（≤ 0.5）；朝向 0.3 rad；窗口 5 s | `bridge_localizer.py:127-135` | 现场几次 |
| 锚 | 人给 / 机器 3 m、90°；可信锚 1 m、0.5 rad；人给先验 `HUMAN_PRIOR_M=5` | `bridge_localizer.py:139-147`；`contract/.../locbridge.py:237` | 暂定 |
| 能力档案（代理 FATAL） | 1.5 m/s、2 rad/s、×1、+0.8 m / 0.5 rad、越界余量 5 m、窗口 2 s，`calibrated=False` | `bridge_localizer.py:303-304` | 暂定。S05 余量只有 0.05 m（关闭记录 Phase 1 残留第 2 条） |
| 候选确认 | 5 帧 + 2 s | `bridge_localizer.py:125`、`298` | 暂定 |
| 绝对锚预算 | 里程漂 3%；朝向 0.02/rad + 0.002/m；上限 0.3 m / 0.1 rad | `bridge_localizer.py:226-230` | 诊断值；按现值大约每 10 m 停下核一次（关闭记录 Phase 5 残留第 1 条） |
| 证据误差 | 核对 / RTK / 先验 0.10 m；搜索 0.15 m | `bridge_localizer.py:243-250` | 暂定 |
| 降级预算 | 20 s / 3 m | `bridge_localizer.py:272-273` | 暂定 |
| 二维全图搜索 | 粗栅格 0.2 m、3°、Top-K=6、NMS 1 m / 25°、`MIN_FIT=0.5`、`MIN_GAP=0.1`、`SOFT_FIT=REFINE_FIT=0.4`、范围 10 m | `globalloc.py:31-54` | 10-26 一次，11-24/25 现场放宽 |
| 二维在线核对 / 候选核对 | `TRUST_FIT=0.55`、`WRONG_GAP=0.15`、`RIVAL_FAR_M=3`、`RIVAL_GAP=0.2` | `globalloc.py:258-279` | 「现场对的 0.71–0.78」。**跟 `REFINE_FIT` 注释（`globalloc.py:48-51`：C40221 那张图对的位置只有 0.41–0.42）矛盾**；12-03 只有 0.33–0.39 |
| 候选核对（P5-I4） | 3 s 重试、15 s 超时、扇区 3/8、近邻 0.5 m / 8° 至少掉 0.05 | `prior_verify.py:46-56` | 暂定 |
| 自动全图找 | 不可信 3 s 就找；人给过位置后等 30 s；每轮 3 次，间隔 60 s，轮间 120 s | `runtime.py:178-188` | 现场经验 |
| 二维核对触发重定位 | 最多 2 次；等狗停稳最多 10 s | `runtime.py:170-174` | 现场经验 |
| 许可 | TTL 0.5 s；停车确认 0.2 s / 2 s；`T_RESUME_HOLD=3 s`；窄道 0.4 m；跟人观测 ≤ 1000 ms | `motion_permit.py:48-70` | 暂定 |
| 降级限速 | 0.3 m/s | `bridges/hal_nav.py:57` | 经验 |
| 空间证据有效期 | 0.5 s | `safety_margin.py:39` | 暂定 |
| RTK 核对 | std ≤ 0.10 m、龄期 ≤ 5 s、差 > 1.0 m 持续 3 s 判冲突、≤ 0.5 m 解除 | `rtk_check.py:18-34` | 没硬件，没标 |
| 建图终点 / 地面层 | `D_MOVED_M=0.3`、`R_MAPEND_M=1.0`、扫描一致 0.7、坡面 0.15 m、倾斜 25° | `initprior.py:38-56` | 没接运行路径 |
| 回放「错位」定义 | 0.5 m / 0.1 rad | `tools/loc_baseline.py:73-74` | 暂定（§12.2 的 TOL 待定） |
| 稳定性「发散」 | 离中位数 5 m；停顿 0.3 s | `tools/loc_run_stability.py:22-24` | 工具约定 |

---

## 7. B03 环境适应：有什么、没什么

| 能力 | 现状 | 证据 |
|---|---|---|
| **退化检测（几何约束不足）** | **只有二维、只在提交 / 续期核对时做**：近邻 ±0.5 m / ±8° 贴合度掉不到 0.05 就判「这个方向没约束」；点云方向覆盖少于 3/8 扇区就拒。**跟踪过程中没有任何 3D 退化 / 可观测性分析**（没有 Hessian / 特征值，没有读 Super-LIO 的内部量） | `prior_verify.py:13-17`、`54-56`、`134-172` |
| 传感器劣化 | 雷达被挡：有效点 < 5000 持续 1 s → 停引擎，恢复后按最后可信位置重起 | `core.py:110-116`、`355-381`；`slioback.py:122-125` |
| 运动畸变 / 转身 | 转身时沿用转身前的分数，最多 8 s；连续信用：最近一次「好」之后 2 m 内，0.4–0.7 的分按「好」算 | `core.py:96-103`、`152-156`、`611-629` |
| **地图辨识度图层** | **缺失**（P0-A 第 17 项）；「独一无二」只靠当次全图搜索的竞争解 | `prior_verify.py:29`；`globalloc.py:258-273` |
| **按环境给证据定适用性** | **缺失**：证据误差只按**种类**记（`bridge_localizer.py:243-257`），不分环境；标定的适用域键里有 `surface`、`zone`、`slope_deg` 等，但没有环境类别（A–F），而且模块没接进运行时 | `calibration.py:3-6`、`39-41` |
| 二维核对的环境偏向 | 二维切片靠墙。在「哪儿都不像」的地方（户外没有墙、被围住），在线核对 `judge` **不下结论 = 放行**（fail-open），候选核对则**一律不提交**（fail-closed） | `globalloc.py:297-305`；`prior_verify.py:131-142` |
| **室内 / 室外切换** | **缺失**：没有环境识别和切换。站点建图向导只支持 `indoor`，`outdoor`、`glass` 写着「即将支持」；RTK 只在图带 `geo.json` 时核对 | `site-node/.../map_wizard.py:29-31`；`rtk_check.py:3-7` |
| **动态地图** | 建图时：射线清除人和临时物、孤点（`mapclean.py:1-27`）。运行时：**不更新地图**（`update_map=false`，`slioloc.py:45`），靠低质量窗口、连续信用、二维核对兜底；没有长期地图更新和变化检测 | `slioloc.py:39-46`；`core.py:58-69` |
| 玻璃 | 「透过开口看到的点」只数不删；交给套图打分兜底 | `mapclean.py:18-21` |
| 多楼层 / 坡地 | 初值高度 = 建图平均高度（`frames.py:284`）；地面层多高度候选只有接口（`initprior.py:15-25`）。E03 / E04 显示：高度差 0.3 m、俯仰差 3° 就会改变收敛结果（无真值） | `slioloc.py:73-91`；计划 §3 |
| ODD 按类别分开统计 | 只有清单格式（`loc_baseline_cases.json` 的 about 字段写了 `environment: indoor / outdoor_no_wall / slope / glass / similar`），没有数据，也没有按类别出报告的代码 | `tools/loc_baseline_cases.json` |

结论：B03 基本**还没开始**。仅有的环境相关机制是零散的启发式规则（被挡、转身、新放的箱子、去噪），都是单次现场定的，没有一个按 §1 ODD 类别做过验证。

---

## 8. 换后端需要满足的接口（为后端对照做准备）

### 8.1 定位器内部接口（换后端不动代理）

1. **后端协议**（`packages/localizer/src/nexwar_localizer/client.py:45-53`）：`async load_prior(map_ref, dir) -> str`、`async relocalize(x, y, yaw, sigma, *, req, human) -> str`。另外 `Node` 还会调 `backend.check()`、`on_up()`、`on_down(why)`、`mola_output()`（`backend.py:151-225`；`main.py:115-118`）；看管器要 `command(prior)` 返回 argv（`slioback.py:152-166`）。
2. **每帧估计**：`core.on_estimate(Estimate(stamp, p, q, quality))`（`core.py:169-175`）：
   - `p, q` = **雷达**在后端地图系里的位姿（Super-LIO 发的是 IMU 位姿，要乘外参，`slioloc.py:94-97`）；后端地图系必须跟 `frames.json` 是同一个系（`to_map2d`，`frames.py:161`）；
   - `stamp` = 扫描时刻，严格递增（不递增就丢，`core.py:396-400`）；
   - `quality` ∈ [0,1]，**每个后端都要有自己的 `QualityScale`**（`core.py:135-166`）。MOLA 用自己的 ICP 质量，Super-LIO 用我们的 MapFit：**两种尺度不能直接比**。
3. **点云心跳**：`core.on_scan(valid)`（`core.py:355-376`），用来看门（`NO_SCAN_S=1`、`STALL_S=1`、`START_TIMEOUT_S=60`）和判雷达被挡。
4. **重定位语义**：MOLA 有服务（`RelocalizeNearPose`，`mola.py`）；Super-LIO 是「换初值重启进程」（`slioback.py:7-11`），起来后后端调 `core.relocalized(...)`（`slioback.py:170-178`）。先验半径 `radius_m` **只用在我们自己的检查里**（`core.expect_radius`，`core.py:306-310`），**不传给引擎**。初值只有 2D（x, y, yaw；z 和姿态由 `frames` 和外参推，`slioloc.py:73-91`）。
5. **地图文件**：MOLA 用 `prior.mm`，Super-LIO 用 `superlio_map.pcd`，两者出自同一次建图、同一个坐标系（`build.py:1-24`；计划 §2）。新后端要么用这两种之一，要么在 `build.package` 里加一种。
6. **进程看管**：`MolaSupervisor`（`supervisor.py:56-60` 退避 1–30 s，靠 stdout 里的 `process has died` 判死）。

### 8.2 公平对照要注意的不对称（都有代码或文档依据）

- **传输不同**：机器人上是 `rmw_zenoh_cpp`、domain 24（`deploy/nexwar_localizer_start` 的 export 行）；离线 Super-LIO 回放是 FastDDS 加 64 MB SHM（`superlio.py:83-119`）；离线 MOLA 是命令行直接读包，**不经 DDS、不按实时节奏**（`replay.py:47-88`；计划 §3「离线快放，不可直接比」）。CPU / 时延只有在同一种节奏下才能比。
- **质量尺度不同**：要可比，建议对所有后端的输出**统一离线跑同一个 `MapFit`**（`replay.slio_frames` 已经这么做，`replay.py:128-148`），而不是用各自内部的分数。
- **代理「可信时间」不是质量指标**：它取决于初值离收敛点多远（计划 §3 第 3 行）；应该改用 `loc_run_stability.py` 和独立真值误差。
- **初值敏感性**：Super-LIO 对 z ±0.3 m、俯仰 ±3° 很敏感（E03 / E04）；对照时所有后端要用同一份初值，并单独报告「初值来源」。
- **重定位接受门槛**：Super-LIO 内部 ICP 1.5 我们读不到、也没改；新后端如果能吐出匹配残差和退化信息，代理目前也接不住（`Pose` 契约没有协方差字段，`contract/.../locbridge.py:88-106`）。

---

## 9. 现有离线工具

| 工具 | 输入 | 输出 | 怎么跑 | 已知局限 |
|---|---|---|---|---|
| `packages/localizer/src/nexwar_localizer/replay.py`（CLI：`nexwar_loc replay`，`tools.py:6`、`416-440`） | 录包、地图目录（`frames.json` + 先验）、初值 x,y,yaw；可选 `--odom-tum`、`--reference` | `traj.tum` / `lio_bag/`、`metrics.json`、报告 md | MOLA：`run_mola`；Super-LIO：`run_superlio`（1 倍速，可选 `--init-delta`）→ `simulate`（狗上同一份 `LocalizerCore`）→ `agent_view`（代理同一份 `BridgeLocalizer`）→ `metrics` | 不含二维在线核对、运行时核对（候选核对默认**按核过算**，`replay.py:274-277`）、站点派单；没里程时预算**不模拟**（`286`）；Super-LIO 回放依赖 DDS（见下）；**不自动核对输入帧完整性** |
| `tools/loc_baseline.py`（runner v2.2） | `--rev` 固定被测提交（`git archive` 导出、显式 `PYTHONPATH`）；合成 S00–S16；`tools/loc_baseline_cases.json` 里的真包 B01–B03、实验 A01 / A02；录包库 `NEXWAR_BAG_STORE` | `baseline.json`、`child.json`、`work/timeline.json`、`score.json`；`report` 子命令出对比 md；六类结果 | `tools/loc_baseline.py run --rev REV --label L --out DIR [--gate diagnostic|release|none]` | 合成用例里的独立核对是**真值模拟**的（`VERIFY_MODEL_M=0.3`，`62-68`）；B01、B03 录包路径为空 → NOT_RUN；A01 / A02 没有 scans；文件头第 29 行仍写着「score 工具未完成」，实际已经接上（`774`）——文档过时；CI 只跑合成那部分（`tests/test_loc_baseline.py:24`） |
| `tools/loc_ab.sh` | `A_REV`（默认 `7ef68c0e`，即 build 39）、`B_REV`（HEAD）、同一份清单 | `OUT/A`、`OUT/B`、`report.md`、`ab.txt` | `tools/loc_ab.sh runs/loc-ab/X` | 顺序跑；修复前的 A/B 作废；B02 两遍不一致（CPU 被占）要重跑 |
| `tools/loc_forensics.py` | `--bag`（db3）、`--log`（多个，带时钟偏移）、`--from/--to`、`--magnitudes` | 时间线、候选数值（477 / 1385 / 55 万 ±10%） | 见文件头第 18-23 行 | 只列候选，不下结论；15:06 之后的日志缺，55 万来源不明 |
| `tools/loc_run_stability.py` | `replay --out` 的目录（Super-LIO 或 MOLA） | 一遍一行 TSV：收敛点、后半段漂移、是否发散、停顿 | `python3 tools/loc_run_stability.py --prior DIR RUN...` | 没有真值；「发散」阈值 5 m 偏宽；只适合静止切片 |
| `tools/bag_slice.py` | 原包（只读 sqlite）、时间窗、话题 | 新 db3 + reindex；可选导出 `/odom/mc_odom` 为 TUM（默认用**消息头**时钟）；目录 sha256 | 见文件头第 14-17 行 | 要 ROS 环境；12-03 消息头时钟比接收时刻慢 19 880 142.9 s |
| `tools/lio_frame_match.py` | 录包（雷达 + 定位器位姿） | 雷达 / IMU 帧数、断档、重复、乱序；定位器漏处理了哪几帧 | `python3 tools/lio_frame_match.py BAG --json out.json` | 只解析消息头；需要录包里同时有雷达和位姿；**没接进回放流程** |
| `tools/loc_score.py`（实验 A） | 抽帧 npy、地图目录、位姿 | 3D MapFit / 2D 墙体分、Recall@K 排名 | `extract` / `measure` 子命令 | 没有独立真值数据，只能做敏感性分析 |
| **DDS 修复 `955ce1ff`** | — | — | `superlio.offline_env`（`superlio.py:108-119`） | 只有在**环境里没有 `ROS_DOMAIN_ID`** 时才写 SHM 配置；开发者 shell 里导出过 domain，或者建图编排给了 domain，就会**悄悄退回**丢帧的 UDP。修复前的 Super-LIO 回放全部作废（计划 §3「回放本身可信吗」） |

---

## 10. 主要风险与缺陷

### 10.1 已确认（代码或已记录的数据能直接证明）

1. **生产许可永远不签**：`Uncalibrated`（`motion_permit.py:91-106`）加上 `calibration.py` 没接 → 自主运动在生产配置下不可能。也就是说，这条分支在现场**还没有一条能验证「定位可信之后安全地走」的生产路径**；只能做 Shadow / 实验许可（`experimental/motion-experiment`，启动器只认仿真）。
2. **质量指标在 12-03 现场分不开对错**：疑似正确位置 A 的 3D 贴图质量是 0.37–0.40，低于 0.4 → σ 1.5 → 永远不提交；二维当天只有 0.33–0.39，而 `TRUST_FIT=0.55`。在这个场地上会 100% 误拒（文档证据：计划 §3；门槛：`core.py:165`、`globalloc.py:276`）。同时 `globalloc.py:48-51` 的注释说 C40221 对的位置只有 0.41–0.42，跟 `TRUST_FIT` 0.55 的依据（「现场对的 0.71–0.78」，`globalloc.py:275`）互相矛盾 → 候选独立核对在那张图上**很可能也一直核不过**（推断，没实测）。
3. **Super-LIO 重定位会接受错配**：ICP 0.25–0.58 都过了 1.5 门槛，之后发散或者**稳定地停在错处**（E01–E04，修复后可重复）。我们的外层只能靠 FATAL（发散）和候选核对（稳定的错）兜底，而候选核对用的是同一台雷达（`prior_verify.py:24-30`）。
4. **回放可信度**：Super-LIO 离线回放修复前丢 50–70% 帧（`955ce1ff`）；修复依赖环境变量（`superlio.py:108-112`）；回放和基线**都没有自动帧完整性检查**（grep 0 命中）。建图编排是否同样丢帧还没核。
5. **规范要求的几大块缺失**：地图辨识度（第 17 项）、门槛标定（第 16 项）、§2.4 指标（第 19 项）、停车实测（第 12 项）、显式状态机和恢复管理器（第 3、14 项）、T08 / T18 / T19。
6. **全局重定位仍在常规流程**：开机自动找（`runtime.py:2113-2199`）和建图向导（`map_wizard.dart:1513`），跟规范 §2.1 第 4 级「不进常规流程」相反。

### 10.2 怀疑（要拿数据证实或推翻）

1. **连续信用可能掩盖缓慢锁错**：`SLIO_QUALITY.credit_m=2.0`（`core.py:165-166`、`611-629`）让 0.4–0.7 的分在最近一次「好」之后 2 m 内都算「好」（σ=0.1）。商场数据里「偏 1 m 中位 0.50」正好落在这个区间。代理的里程交叉校验和 0.3 m 预算应该能兜住，但没有专门的测试场景。
2. **在线二维核对 fail-open**：`judge` 在「哪儿都不像」时放行（`globalloc.py:305`），所以在户外或低贴合度场地，在线核对不提供保护；可信只剩 3D 加里程。
3. **初值只有 2D，高度用平均值**：坡地或多层上可能直接把引擎送进错的吸引域（E03 / E04 的敏感性）；`initprior` 做好了但没接。
4. **本地锁存会被自动重启放开**：`core.relocalized` 不管是人给的还是自动的都会清 `fatal`（`core.py:336-338`），后端崩溃重启时会走这一步（`slioback.py:170-178`）。代理那层锁存还在（`bridge_localizer.py:655-673`），所以按设计仍是安全的，但定位器本地那道防线**不是独立锁存**。
5. **代理重启后的接续**：同一次开机、里程连续时，`continuation` 算绝对证据（`bridge_localizer.py:1507-1509`），跟设计 §4.4「代理重启后最后可信位姿只作先验」有出入（关闭记录 Phase 2 残留第 3 条也承认）；Phase 5 预算接续部分缓解了这一点。
6. **55 万来源不明**：录包里没有，15:06 之后的日志缺。只要没找到，就不能断言「锁存已经覆盖了那种故障」。合成用例 S01 / S02 用的是假设的输入形态。

### 10.3 文档和代码对不上的地方（两边都记）

| 文档说 | 代码实际 |
|---|---|
| 审计 F2：`core.LOWQ_*` = 0.9、20% | Super-LIO 用 `lowq=0.6`、`drop=0.1`（`core.py:165`）；0.9 是 MOLA 的 |
| 审计 §2：「坐标远远越出地图也不拦」 | 现在两层都拦（`core.py:644-653`、`bridge_localizer.py:1569-1572`） |
| 设计 §8：`loc` 包含 `session_state`、`uncertainty`、`valid_until`、`absolute_anchor`、`allowed` | 遥测 `to_wire` 只有 source / anchored / sigma_m / reason / session / icp_quality / degraded / unconfirmed（`bridge_localizer.py:1059-1075`） |
| 规范 §12 第 2 项：设原点 = 坐标定义 | 只有代理接口；App 向导仍然走全局重定位（`map_wizard.dart:1505-1513`） |
| 关闭记录 Phase 3：提交事务第 1 步（导航丢旧路径）已经做了 | 当时没做；`c70dfda3` 才补上（关闭记录第 275-279 行自己更正了） |
| `loc_baseline.py:29`：「score 工具未完成」 | 已经接上（`loc_baseline.py:774`、`tools/loc_score.py`） |
| 关闭记录：`test_calibration.py` 29 条、`test_safety_margin_space.py` 16 条 | 文件里分别只有 7 个和 10 个 `def test_`，各有 2 处 `parametrize`；展开后的条数本次没跑，无法核实 |
