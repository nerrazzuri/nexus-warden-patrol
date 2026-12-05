# 审计 B07 自主恢复 / B08 运动安全 / B09 系统鲁棒性

- 审计对象：worktree `/home/liang/Projects/D1_Max/navigation_research`，提交 `61adc848`（nav-foundation 分支线）。
- 方法：只读代码、配置、测试、文档；**没有**连接 ROS / 机器人，没有编译 C++。只跑了几组仓库自带的 pytest（见 §0）。
- 证据等级（全文统一）：
  - **代码**：实现存在，但没找到直接覆盖它的测试；
  - **单测**：pytest / C++ 测试用假件或仿真 HAL（`nexwar_adapter_sim`、测试夹具「台」「台子」）验证；
  - **合成**：用现场真实帧做的回放或注入（例如 12-03 的 15:14:04 帧）；
  - **仿真**：Gazebo / Nav2 仿真或仿真旁路做的端到端（文档里称「仿真 11-xx」的，审计**没有核对过产物**）；
  - **真机**：在 C40221 实机上做过（多数是**旧版本**，见下面的关键事实）；
  - **验收**：按验收门槛正式通过；
  - **缺失**：没有实现。
- **关键事实（影响下面每一张表的「真机」列）**：现场机器人跑的是 build 39（`releases/2026-11-29-7ef68c0e`，见 `docs/2026-12-03-POC故障复现与H1-H5验证.md` §0.1；`docs/定位实施-Phase6决定与后端对照评审-20261205.md` §4「周一（12-07）仍用 build 39……新架构真机验收仍未开始」）。Phase 3 之后的运动许可、最终仲裁、独立撤销、控制权联锁、T_RESUME_HOLD、retake_policy **都没有上过真机**。另外，本分支的生产许可**设计上签不出来**：误差界只有 `Uncalibrated`，安全余量参数全部未标定（`motion_permit.py:91-106`，`safety_margin.py:183`）。所以「仲裁放行 → 机器人真的动」这条路在生产配置下**目前不存在**，真机证据只能来自旧版本链路（旁路进程 vel_gate、halt、遥控帧有效期、守卫、Nav2 脱困）。

## 0. 本次实跑的测试

| 命令（均在仓库根目录，`env -u PYTHONPATH -u AMENT_PREFIX_PATH`，去掉 ROS 环境，否则 `launch` 插件缺 `lark` 导入失败） | 结果 |
|---|---|
| `.venv/bin/python -m pytest -p no:cacheprovider packages/robot-agent/tests/test_motion_permit.py test_control_watch.py test_route_recover.py test_supervision.py test_loc_session_nav.py test_safety_margin_space.py` | **98 passed**（74.9 s） |
| `… pytest -q packages/robot-agent/tests/test_nav2_backend.py -k "脱困 or W70 or 外审POC_C2"` | 27 个选中，**全过** |
| `… pytest packages/robot-agent/tests/test_loc_fatal.py test_teleop_drops.py test_force.py` | **85 passed** |

C++ 门（`motion/test_vel_gate.cpp`、`test_cmd_auth.cpp`、`test_take_ack.cpp`、`test_data_watch.cpp`、`test_retake_policy.cpp`）由 `tests/sim/test_agent_vel.py:160-176` 等 pytest 包装用 g++ 现编现跑，没有 g++ 就 skip。按任务要求，这次**没有编译**，只记为「单测（未本次复跑）」。

---

## 1. 实现出来的安全架构

### 1.1 一条自主速度命令走过的检查（从规划到 SDK）

```
[Nav2 进程: controller_server → /cmd_vel_nav ; behavior_server(BackUp) → /cmd_vel_behavior]
      │ ROS 话题（deploy/nav2/nexwar_nav2.launch.py:63-65）
[nav2bridge 进程: packages/localizer/src/nexwar_localizer/nav2bridge.py:341-342,490-506]
      │ Unix socket → 代理（只转发，不连旁路）
[代理进程 nexwar_agent（单进程、单 asyncio 事件循环）]
  ① Nav2NavBackend._drive 过滤          bridges/nav2_nav.py:1123-1301
  ② HalNavBackend.step 前置条件         bridges/hal_nav.py:415-468
  ③ hal.set_velocity 被替换成的闸         runtime.py:1376-1415（_guard_velocity）
       ③a 受力 / 遮挡闸 _force_gate      runtime.py:1390-1398, 1605-
       ③b MotionArbiter.check            motion_permit.py:275-326
       ③c 全狗限速                        runtime.py:1409-1413
  ④ D1MaxHal.set_velocity               packages/adapter-d1max/src/nexwar_adapter_d1max/hal.py:325-364
      │ TCP 127.0.0.1:8090，连接要令牌认证（motion/cmd_auth.hpp）
[旁路进程 patrol_agent（C++，独立进程，systemd nexwar_sidecar）]
  ⑤ velgate::Gate::Register / Live      motion/vel_gate.hpp:76-95, 132-155
  ⑥ velgate::Driver::Tick（50 ms 一拍） motion/vel_gate.hpp:375-395
      │ 厂家 SDK Move()/Gait()
[厂家 RK3588 运控（不归我们管；厂家 App 可抢占，见 POC 文档 §0.5）]
```

各层的检查明细：

| 层 | 检查 | 位置 |
|---|---|---|
| ① Nav2 过滤 | 头尾方向 / 禁行区「inside / near」→ 零速 | nav2_nav.py:1142-1152 |
| | 定位会话切换之前收到的速度作废（P3-I4） | nav2_nav.py:1209-1213 |
| | 速度不新鲜（`CMD_FRESH_S`=0.4 s）→ 零速 | nav2_nav.py:55, 1214-1217 |
| | 不是本目标的速度、控制器速度早于本目标路线、早于切换后的新路线 → 零速 | nav2_nav.py:1219-1246 |
| | 限速取最小：看得清多远、遮挡、任务 / 巡逻 / 定位降级、区域、限速区 | nav2_nav.py:1258-1267；hal_nav.py:356-365 |
| | 原地转会扫到地图墙 → 零速 | nav2_nav.py:1268-1272 |
| | 近场障碍守卫 `_guard_check`，`v.stops` → 零速；只被「看不见」挡时先降到 0.3 m/s 再查 | nav2_nav.py:1273-1288 |
| ② 导航桥 | 头尾不许走 / 半路调头 → 失败；定位 LOC_LOST → 失败（`localization_unreliable`）；许可「暂时」不签（撤销后等停稳、T_RESUME_HOLD、控制权保持、等导航回执）→ 原地零速 | hal_nav.py:436-468 |
| ③a | 翻倒 / 被抱起 / 受力处置没做完 / 被遮挡 → 拒，并补叫一次停 | runtime.py:1390-1398, 1605-1620 |
| ③b 仲裁 | 非有限数 → 拒；零速永远放行；来源不认 → 拒；遥控只核租约；无许可 / 被撤销 / 过期 / 许可会话 ≠ 当前会话 / 命令会话 ≠ 当前会话 / 跟人观测太旧 / 地图不符 / 超速（倒车用后向上限）/ 超转向 → 拒 | motion_permit.py:275-326 |
| | 许可接收端：种类、序号单调、会话对、撤销下限、在途已过期、上限非有限 → 不收；本地截止 = min(源端截止, 收到 + 0.5 s) | motion_permit.py:197-215 |
| | 拒绝时（非零命令）当场 `hal.stop()` | runtime.py:1399-1408 |
| ③c | 全狗限速按比例压 vx、vy | runtime.py:1409-1413 |
| ④ HAL | 无控制权 / 急停（软、硬任一路不是明确 RECOVER，或上装急停锁着）/ 姿态不是待命 / 档位不对 / 非有限 / 横移不支持 / 死区 → 拒；按 SDK 比例上限夹；`ttl` 夹到 [50, 1000] ms；`vel` 回执 0.5 s 超时按拒 | hal.py:329-364, 408-417, 96 |
| ⑤ 旁路门 | 范围、`ttl`、前进比例上限、控制权、本地急停闩锁、急停 / 趴着 / 锁死 / 姿态未知 → 拒（与 halt 同一把锁） | vel_gate.hpp:76-95 |
| | 每次发 Move 前现查：控制权、急停、姿态、档位、目标代次、**目标到期**；开了 `--require-clearance` 时前进分量要感知节点的净空许可（分档、按头尾） | vel_gate.hpp:132-155 |
| ⑥ 驱动 | 拿锁后、Gait 后再查一次；不该走时连发 3 次零速 | vel_gate.hpp:375-395 |

导航命令的 `ttl_ms = max(300, dt×3000)`（hal_nav.py:477），代理每拍 0.1 s → 旁路收到的有效期 300 ms；遥控帧有效期 300 ms（`tasks/teleop.py:290-294`）。

### 1.2 设计里的「9 项检查」落在哪里（V0.2 §6.3a）

| 设计检查项 | 实现位置 | 结论 |
|---|---|---|
| epoch（会话） | `MotionArbiter.check` 许可会话 + 命令会话（motion_permit.py:301-307） | 有。但导航命令带的会话号是**发命令那一刻**从锚上取的（hal_nav.py:478），不是「算这条命令时」的会话 → 这一项对 `nav` 来源基本是同义反复，真正挡旧会话指令的是 `on_loc_session` 清缓存 + 导航回执（见 §3 的 G3） |
| map_version | motion_permit.py:314-315（命令用 `runtime.loaded_map`） | 有 |
| sequence | `accept` 序号单调（motion_permit.py:202-203） | 有（只管许可，不管速度命令） |
| 有效期 | 本地单调钟 min(源端, 收到 + TTL)（motion_permit.py:212-214, 299-300） | 有 |
| 模式 | 只认 `kind == "navigate"`（motion_permit.py:200）；观测许可没实现（主动观测默认关） | 有（观测许可缺失但也不签） |
| 速度 | motion_permit.py:316-324 | 有；没有单独的横移上限（目前导航不发 vy） |
| FATAL / 撤销 | `revoke`（motion_permit.py:223-238），由 `BridgeLocalizer._latch → _void → on_void` 直达（bridge_localizer.py:1610-1621；runtime.py:1453, 1483-1494） | 有 |
| 急停 | 不在仲裁器里；在 HAL（hal.py:331, 408-417）和旁路门（vel_gate.hpp:84-86, 141） | 有（分散在下两层） |
| 运控 / 硬件 | HAL `motion_status` READY、档位（hal.py:333-336）；旁路门姿态（vel_gate.hpp:85, 141）；受力闸（runtime.py:1390） | 有（分散） |

**独立撤销**：`_loc_revoke` 在 `arbiter.revoke` 返回「刚才在动」时排一个 `_revoke_stop` 协程，跟「仲裁 + 下发」共用同一把 asyncio 锁（runtime.py:289, 1385-1387, 1568-1578），确认停稳要求叫停下发后运控连续 0.2 s 报停（motion_permit.py:246-261），2 s 没确认再叫停（runtime.py:1580-1596）。确认之前不签新许可（motion_permit.py:382-383）。

### 1.3 守卫跟规划器独立吗

| 防线 | 进程 | 跟谁共命运 | 判断 |
|---|---|---|---|
| Nav2 规划 / 控制 / 行为树 | Nav2 进程（nexwar_nav2.service） | — | 规划器本身 |
| 代理自己的规划（planned_nav）、直线桥、**所有代理侧脱困动作**（退原路、K 字挪、掉头、台阶脱困、看清再转） | 代理进程 | — | 也是规划器 |
| 近场障碍守卫 `ObstacleGuard`、地图墙扫掠、禁行区 backstop | **代理进程，同一事件循环** | 跟代理侧规划、脱困同进程 | 对 Nav2 是独立代码、独立进程；对代理自己生成的脱困动作**不独立**（同一进程、同一拍） |
| 运动许可 + 最终仲裁 | **代理进程，同一事件循环** | 同上 | 逻辑独立（不读定位器，motion_permit.py:156-157），进程不独立。V0.2.1 评审 I01 自己就说「同一进程内的看门狗也会失效」 |
| 旁路 vel_gate（TTL 自停、急停、控制权、姿态、档位） | **独立 C++ 进程** | 跟代理不共命运 | 唯一进程级独立的软件防线；但它**不看定位、不看障碍**（除非开净空许可门） |
| 旁路净空许可（第二层，`--require-clearance`） | 感知节点（nexwar_obstacles）→ 旁路 | 独立于代理 | 只管**前进**分量（vel_gate.hpp:147-153，后退、转向照放）；**默认关**，靠站点设置 `NEXWAR_OBS_PERMIT=1` 打开（deploy/nexwar_sidecar_start、deploy/nexwar_ops_runner:113,121）；`clear` 命令免令牌（cmd_auth.hpp:43-47） |
| 厂家运控（SDK 指令超时、软急停、机身急停） | RK3588 | 跟我们都独立 | SDK 指令超时**没量过**（I01，见 §6） |

结论：规范 §3「安全检查独立于规划器运行；规划器出错也能拦住危险动作」**只部分成立**——对 Nav2 成立；对代理侧的规划和脱困，守卫、仲裁跟它们同进程、同循环。进程级独立的只有旁路门，而它只防「命令停发 / 急停 / 控制权 / 姿态」，不防「签错许可」「撞东西」（第二层默认关）。

---

## 2. 逐项状态表

### 2.1 B07 自主恢复

| 子项 | 状态 | 证据 | 缺口 |
|---|---|---|---|
| 故障分类（定位 / 感知 / 路径 / 控制 / 安全） | 代码 + 单测 | 失败原因码表 `packages/contract/src/nexwar_contract/navcodes.py:26-110`（`localization_unreliable`、`sensor_lost`、`goal_unreachable`、`robot_trapped`、`controller_stalled`、`motion_not_authorized`、`robot_not_ready`、`nav_unavailable`……）；Nav2 失败时按 lethal / 被困 / 目标被占 / 没挪窝分支（nav2_nav.py:1956-2036）；引擎规则表（engine/safety.py:136-157） | 分类是**事后报码**，选策略基本不看原因：卡住检测 `_recover_check` 对所有「没进展」走同一条梯子（nav2_nav.py:1396-1436）。规范 §6「按原因选策略，不机械地 转→退→重规划→重复」**只部分满足**。SDK 致命故障没有进引擎（见 §7 D2） |
| 局部重定位（第 3 级） | 代码 + 单测 + 合成 | 丢定位后引擎 PAUSE → `reset_localization` → `BridgeLocalizer.reset`：定位器还在跟踪先等 8 s，再按最后可信位姿 σ 1 m 请重定位；RTK / 点云说锁错了就不按最后可信位姿请（bridge_localizer.py:1162-1214）；`test_relocalize.py`（18 条） | 真机只有旧版 MOLA 时代 E03 半做（docs/真机验证.md:125）；新版 Super-LIO 没测 |
| 全局重定位（第 4 级） | 代码 + 单测 + 合成 | `globalloc.py`、`_maybe_auto_find` / `_auto_find`（runtime.py:2113-2160）；12-03 现场「全图找位置」被拒多次（POC 文档 §0.2），说明有歧义检查在起作用 | 召回率、FAR 没有真值，不能算（Phase6 决定文档 §2） |
| 重新规划 | 代码 + 单测 + 仿真（文档称） | 恢复链 1 级「取消、重发目标」（nav2_nav.py:1415-1421）；Nav2 20 s 没给速度重发同一目标最多 2 次（nav2_nav.py:188-193, 1941-1955）；MPPI 放弃换 RPP、再从当前位置重查路线最多 2 次（nav2_nav.py:194-196, 1963-1974）；行为树 `RecoveryNode number_of_retries=6`（deploy/nav2/navigate_to_pose_d1max.xml）；测试 `test_W70_Nav2卡住不给速度也不回结果_过20秒重发同一个目标_最多两次` | — |
| 脱困（unsticking） | 代码 + 单测 + 仿真（文档称）+ 真机（旧版部分） | 恢复链 2 级退原路 1.5 m、3 级 K 字挪 ≤24 步 / 60 s、掉头 ≤2 回、台阶脱困 ≤2 次（nav2_nav.py:197-260, 1303-1335, 1693-1790）；每一步过守卫 + 地图墙扫掠 + 后面看不见不退（nav2_nav.py:1609-1675）；Nav2 行为树 BackUp 0.30 m @0.15 m/s、去掉 Spin；测试 `test_脱困_*`、`test_外审POC_C2_*`（nav2_backend）、`test_route_recover.py`（12 条）；真机 F22「用户挡路 4 次都停住绕开」（真机验证.md:163） | F28（1.3 m 死胡同掉头）真机没做（真机验证.md:169） |
| 恢复预算 / 尝试记忆（§6：同一动作失败 3 次、没新信息不试第 4 次） | 代码（部分）+ 单测 | 每个**目标**一套记忆：`_rec_tried`（replan / retreat / maneuver / route_retreat 各一次）、`_resends`≤2、`_edge_tries`≤2、`_uturns`≤2、`_rechecks`≤2，新目标全部清零（nav2_nav.py:689-695）；有进展就从头算（nav2_nav.py:1928；测试 `test_脱困_有进展就从头算_不往下一级走`）；定位重置 120 s 窗口内最多 3 次（engine/safety.py:36-39, 87-93）；点位重试 `waypoint_retry` 默认 1（contract mission.py:131） | **没有跨目标、跨点位重试、跨圈的「试过什么」记忆**：引擎按 `waypoint_retry` 重派同一点位时是新目标，整条恢复链重来一遍（machine.py:1282-1345）；`waypoint_retry` 只校验非负、**没有上限**（mission.py:302-306）；循环巡逻每圈重来。也没有「新的环境信息」这一判据。定位重置的窗口是 120 s 滑动窗，慢速反复丢定位可以无限次 |
| 求助 | 代码 + 单测 + 真机（旧版） | 恢复链试完 → `controller_stalled`「请遥控接管」（nav2_nav.py:1430-1436）；被挡 5 s 报 `nav_blocked`，站点 1 分钟 P2（nav2_nav.py:2407-2418；site `runviz.py:241,287`，`alerts.py:140`）；定位等不回 → 中止 → 站点 `run_abort` / `loc_lost_paused` P1（alerts.py）；12-03 现场 `nav_blocked` 事件确实上了站点（POC 文档 §0.2 15:18:59） | 控制权被厂家拿走只报 `control_changed` 事件，站点**不告警**（control_watch.py:14-15；site alerts 无此 kind；Phase6 决定文档：Console/App 显示 P1/P2 未做） |
| 任务续跑一致性 | 代码 + 单测 | 定位恢复后引擎重发当前点（machine.py:1543-1550 → `_recover_localization`）；许可层 T_RESUME_HOLD 3 s（motion_permit.py:57, 366-369, 391-394；测试 `test_T_RESUME_HOLD_端到端_*`）；控制权丢 → 本趟中止、拿回来不续（machine.py:1551-1562；测试 `test_端到端_走着被拿走控制权_*`）；叫停 / 急停后站点 hold 到人点「恢复」（site dispatcher.py:519-556）；代理重启任务不续（任务只在内存，重连发 `Reconcile` 以代理为准，runtime.py:3408-3420） | 定位恢复后**自动续走，不要人确认**（设计 §7.5 认可）；断网暂停在重连时自动解开（machine.py:1551 处注释说「暂停只有断网重连会解开」）。新版续跑逻辑零真机 |

### 2.2 B08 运动安全

| 子项 | 状态 | 证据 | 缺口 |
|---|---|---|---|
| 独立守卫 | 代码 + 单测 + 真机（旧版） | 见 §1.3。守卫：`obstacles.py`、nav2_nav.py:1273-1288、planned_nav.py:1195-1235；感知断 → `sensor_lost` / 13331（planned_nav.py:1214-1221） | 进程不独立；**现场缺省盲带策略 `legacy`=两侧看不见的当没人、原地转和后退不拦**（obstacles.py:59-64，POC 现场 env 也显式设 `GUARD_BAND=legacy`），跟规范 §3「盲区不假设安全」直接冲突，代码注释承认是取舍 |
| 运动许可 | 代码 + 单测 | `PermitIssuer`（motion_permit.py:329-481）；生产误差界 `Uncalibrated` 永不 calibrated（91-106），余量参数全未标定（safety_margin.py:183），要空间证据且 0.5 s 内（safety_margin.py:144-152）；`test_motion_permit.py` 35 条（T10/T17/T22/I02/P3/P5） | 生产签不出（预期）；没有实验许可上真机（experimental 只认 `--hal sim`，launcher.py:69-93） |
| 控制权归属 | 代码 + 单测（新）；真机只有旧版现象 | 代理：`ControlWatch` 读 HAL `held`，未知按没有（control_watch.py:45-84），丢了撤许可、拿回保持 3 s（27, 78-83）；引擎控制权丢 → 中止（machine.py:1551-1562）；准入 `no_control`（runtime.py:856-859）；旁路：TakeControl 看回执（take_ack.hpp）、状态不明不自动抢（retake_policy.hpp；runtime.py:90-94 `AUTO_RETAKE` 默认关）；`test_control_watch.py` 8 条 | **厂家 App 抢占不能阻止、不能让厂家端停下**（POC 文档 §0.5；Phase6 决定「不能保证厂家端停止」）；我方只能识别，延迟约 2 s（control_watch.py:9-10）；站点无告警；真机验证 A19「手持遥控器拿着控制权时开机」待测（真机验证.md:47） |
| 最终仲裁（9 项 + 独立撤销） | 代码 + 单测 | 见 §1.2；`test_P3_I3_*`（撤销竞态）、`test_走着走着定位严重异常_撤销直达_马上叫停_之后的命令都零速` | 会话检查对 nav 来源是自贴标签；Nav2 的 TF 不带会话号（nav2_nav.py:1057-1072 注释自承）；零真机 |
| 速度 / 间距 / 制动 | 代码 + 单测 + 真机（部分） | 余量模型：停车距离 = v·t + v²/2a，前后空距、横向扫掠、转向停车角（safety_margin.py:110-180）；守卫刹车参数 `latency 0.2 s`、`decel 0.5 m/s²`「待真机量」（obstacles.py:516-517）；planned_nav 按空距反解速度（planned_nav.py:610-612）；真机 K02：0.31 m/s 叫停 0.32 s 停稳、滑 0.06 m，11-04 量过减速度 1.2–2.5 m/s²（真机验证.md:254） | 0.6 / 1.0 m/s 下的刹停距离（F24）没做（真机验证.md:165）；余量参数一个都没标定；巡逻上限已经改到 1.0 m/s（hal_nav.py:68-71），比量过的 0.31 m/s 高三倍 |
| 急停 | 代码 + 单测 + 真机（旧版） | HAL：软 / 硬任一路不是 RECOVER 就按急停（hal.py:408-417）；上装急停按钮本地锁、按代次解锁（hal.py:556-599；runtime.py:1300-1333）；旁路：急停插队、本地闩锁（vel_gate.hpp:103-110；patrol_agent.cpp:776-777, 847-850）；`halt`/`estop` 免令牌（cmd_auth.hpp:43-47）；真机 K01 软急停 0.55 s 站住（真机验证.md:253） | K03「旁路没了时按急停」11-20 没过（站点回 502），已修待复测（真机验证.md:255） |
| 拒绝旧命令 / 旧会话 / 旧代次 / 地图不符 | 代码 + 单测 | 站点命令：`control_epoch` 小的拒、大的落盘（commands.py:188-192, 143-148）；`expires_at`（commands.py:204-205）；`command_id` 幂等（idempotency.py）；halt 永不过期、重投只停车不中止（runtime.py:3572-3601）；地图版本不符 `map_mismatch`（commands.py:366-415）；遥控帧代次 / 序号 / 在途（teleop_frames.py:37-46）；许可层见 §1.2 | 代次文件写入不 fsync、读坏了回 0（commands.py:137-148）→ 见 §7 S4；`expires_at` 按狗的墙钟判，钟只保证 ≥2026-01-01（deploy/nexwar_wait_clock:7） |
| 故障锁存 | 代码 + 单测 + 合成 | 定位 FATAL 锁存、只有新一轮重定位稳下来才取代，锁存落盘（同一次开机、同一张图）（bridge_localizer.py:1610-1640）；定位器本地 FATAL 隔离（问题关闭记录 Phase 3，12-03 15:14:04 真实帧 1.4 s 锁住 = 合成）；受力锁存（翻倒 / 抱起后停车、急停没确认做完照锁，runtime.py:1612-1620；test_force.py）；桩上危险锁（runtime.py:1706-1713）；旁路急停闩锁（vel_gate.hpp:103-110）；`test_loc_fatal.py` 29 条 | SDK 致命故障**不锁存、不中止**（§7 D2） |
| 恢复前确认 | 代码 + 单测 | 站点叫停后 hold 到管理员 / 保安点恢复（dispatcher.py:519-556，鉴权与控制权.md §六）；上装急停按代次解锁（runtime.py:1319-1333）；控制权拿回后站点自发任务等 `MANUAL_HOLD_MS`（dispatcher.py:316-324, 553-575）、代理保持 3 s | 定位恢复、断网恢复后**不要人确认**（设计接受）；受力解锁按传感器自动 |
| SDK 命令超时停车 | 代码 + 单测（软件层）；SDK 层**缺失实测** | 旁路 vel 目标到期连发 3 次零速（vel_gate.hpp:145, 388-395）；代理 vel 回执 0.5 s 超时按拒（hal.py:96, 360-362）；`test_I01_软件层_代理不再发命令_执行层按命令有效期自己停`（仿真 HAL） | 厂家 SDK 自己有没有 Move 超时停机**没确认**（V0.2 §1「要实测确认」；问题关闭记录 Phase 3「真机验收，还没做」）。旁路进程被杀时一条零速都不发（§7 D1） |

### 2.3 B09 系统鲁棒性

| 子项 | 状态 | 证据 | 缺口 |
|---|---|---|---|
| 传感器断流 | 代码 + 单测 + 合成 | 里程 1 s 不新鲜（hal.py:84, 437-439）；IMU 0.5 s（hal.py:88）；定位桥心跳 2 s 判死（locbridge.py:53-55）；障碍桥 2 s（obs_server.py:26）、障碍帧 0.3 s 不新鲜 / 2 s 断（obstacles.py:85-86）；断流当拍撤回许可（`test_T10_定位断流_当拍撤回许可`）；旁路里程 / IMU 3 s 断重订（data_watch.hpp；patrol_agent.cpp:304-305） | 真机 F20（停感知）、E07（重启旁路）、F30 ①（拔雷达）都没做（真机验证.md:129,161,171） |
| 乱序 / 时间戳 | 代码 + 单测 | 定位帧：时间戳往回超 1 s 按钟拨过处理，本机桥按序号丢乱序（问题关闭记录 Phase 2 第 5 条；bridge_localizer.py:163 `STAMP_STEP_S`）；障碍帧钟估计 `test_obstacle_clock.py`；遥控帧序号（teleop_frames.py:41-42）；许可序号 | 跨进程时间语义（雷达帧头钟）F26 没做（真机验证.md:167） |
| 网络切换 / 断网 | 代码 + 单测 + 真机（部分） | MQTT 重连先发 `Reconcile` 再补事件（runtime.py:3408-3420）；按任务策略 `continue_if_safe` / `stop_and_wait`（runtime.py:3985-4000）；引擎断连 5 s 暂停（engine/safety.py:45-46, 128-133）；遥控断网停（真机 C06 ✅，真机验证.md:71）；离线 21 s、重连 15 s（C10 半做） | **自动巡逻中断网会继续走完这一趟**（内部安全说明.md §二、§七，设计接受）；断网 + 控制权丢 H17、断网重启 H18、2 小时断网 H19 都没做 |
| 掉电 / 重启 | 代码 + 单测 | 代次原子写（commands.py:143-148）；事件簿 fsync（events.py:133）；原点 fsync（homes.py:5,67-71）；定位锚按 `boot_id` 绑定，重启后不认（bridge_localizer.py:1364-1442，「不 fsync：断电就是重开机」）；锁存按 boot_id；重启后新仲裁器无会话无许可（`test_I02_重启以后不认旧会话的许可`）；没电池保钟 → 等钟（nexwar_wait_clock） | 12-03 当天 Orin journal 整天缺失（POC 文档 §0.1），日志持久化 Phase 6 才批准准备；幂等记录不 fsync |
| 进程崩溃 | 代码 + 真机（部分） | 所有单元 `Restart=always`（agent 5 s、sidecar 2 s，`StartLimitIntervalSec=0`）（deploy/*.service）；Nav2 转接节点 respawn、退出码 75 整组重启（nexwar_nav2.launch.py:27-37, 72-81）；生命周期 bond 10 s；代理崩 → 旁路 ≤300 ms 自停（软件层）；代理断开旁路时**不作废目标**，靠 TTL（patrol_agent.cpp:991-995）；新版本起不来 boot-guard 回退（nexwar_agent.service ExecStartPre） | **没有任何 `WatchdogSec` / `sd_notify`**（全仓 grep 为 0）：代理事件循环卡死（进程不退）systemd 不会发现，旁路 TTL 兜住运动，但站点状态、叫停回执都停了；真机 F30 ④「杀代理」没做；旁路被杀无零速（§7 D1） |
| 资源压力 | 代码 + 真机（部分） | `resources.py` 只是任务资源账本，不是算力；上装主控板过热分级 → 返航（boardhealth.py；engine/safety.py:150-156）；发件箱满拒巡逻（runtime.py:876-879）；Nav2 bond 放宽到 10 s 因 Orin load 4.7（nexwar_nav2.launch.py:68-71）；真机 11-20「代理事件循环 10 s 没动」（nav2_nav.py:1165-1167 注释） | **没有事件循环滞后监测**：主循环按固定 `dt` 推进（main.py:507-520），实际一拍多久不量；Orin 磁盘 99%（Phase6 决定 P0）；E09 30 分钟满载没跑完（真机验证.md:131） |
| 任务 / 状态一致性 | 代码 + 单测 | 单队列单消费者引擎（machine.py:1-14）；状态快照 + state.json + 广播捆一起（machine.py:749）；站点以 `Reconcile` 为准；资源先停旧再给新（resources.py；commands.py） | 代理重启 = 任务丢失（不续），站点靠 Reconcile 对账；H13 / H18 真机没做 |
| 看门狗 | 代码（应用层） | 旁路 TTL（进程级）；许可 TTL 0.5 s（同进程）；撤销后停车确认 2 s 重发（runtime.py:1580-1596）；Nav2 20 s 无速度重发；监护心跳过期中止（runtime.py:3632-3647；test_supervision.py 18 条） | 无 systemd 看门狗；同进程看门狗随进程一起死（I01） |
| 持久化 | 代码 + 单测 | 幂等 `command_id → 回执`（idempotency.py，KEEP 5000）；发件箱确认即删（outbox.py）；锁存、锚、预算落盘（bridge_localizer.py:1364-1442, 1623-1640）；区域、路网每版本落盘（runtime.py:309-313） | 见上：代次、幂等、锚不 fsync；12-03 日志缺失说明运维层面的持久化没到位 |

---

## 3. 硬安全门清单

### G1 错误位姿被信任（并据此运动）

- **挡它的机制**：定位器本地 FATAL 隔离 + 代理 `BridgeLocalizer` 锁存（跳变、越界、发散；bridge_localizer.py:609-653, 1610-1621）；人给位置只当先验、要 `prior_verify` 独立点云核对（prior_verify.py；runtime.py:1544-1561）；绝对锚预算耗尽 → 停下核对（runtime.py:1506-1542）；许可要求定位可信 + 未锁存 + 已提交会话 + **calibrated 误差界**（motion_permit.py:397-439）；会话作废直达仲裁撤销。
- **证明它的测试**：`test_loc_fatal.py`（29 条，含 `test_T02_同一连接里瞬间跳了_锁存_之后连续小σ的帧也不解`、`test_越出地图范围_锁存_回到图里也不解`）；`test_motion_permit.py::test_T22_*`、`test_走着走着定位严重异常_撤销直达_马上叫停_*`；`test_prior_verify.py`、`test_relocalize.py`；localizer 包 `test_Phase3_*`（合成：12-03 真实帧）。
- **残余路径**：
  1. （已确认，设计内）生产误差界永不 calibrated → 本分支生产里错误位姿**驱动不了自主运动**；但现场 build 39 没有这层许可。
  2. （已确认）遥控不要定位许可，硬禁区守卫用位姿判（teleop.py 头注、`_zone_check`），位姿错 → 禁区判断错；守卫在「位置不可信」时全程限速，只能部分缓解。
  3. （疑似，设计弱点）导航命令的会话号在发出时补贴（hal_nav.py:478），仲裁的「命令会话 = 当前会话」对 `nav` 来源挡不住「旧会话算出的路径」；真正的保护是 `on_loc_session` 清缓存（nav2_nav.py:1048-1055，planned_nav.py:284-297）+ `loc_ack_why` 等新路线（nav2_nav.py:1057-1072）。Nav2 的 TF 不带会话号，代码注释自承「以切换以后的新路线作 TF 已用上新坐标的证据」。真 Nav2 上没集成验收（问题关闭记录 P3-I4「没做」）。
  4. FAR 无真值、无法统计（Phase6 决定 §2）——「错误位姿被信任」的概率现在没有数。

### G2 没有许可就运动

- **挡它的机制**：`hal.set_velocity` 在运行时构造时被替换成过闸版本，装在 HAL 实例上（runtime.py:292, 1376-1415）；所有代理内的运动出口（导航桥 hal_nav.py:476、跟人 follow.py:337、保持距离 standoff.py:223、遥控 teleop.py:293）都经它；遥控必须带当前遥控任务的租约（runtime.py:1422-1433）；旁路只收认证连接的 `vel` / `walk`（cmd_auth.hpp）。
- **测试**：`test_默认拒绝_没标来源的命令按导航算_不带会话不放`、`test_P3_I2_遥控冒充_没租约_租约不对_运行时没接_都拒`、`test_T22_端到端_生产误差界_定位可信也不起飞_狗不动`；C++ `test_cmd_auth`（未本次复跑）。
- **残余路径（都不经过仲裁器）**：
  1. （已确认，无法消除）**厂家 App / 手持遥控器**：抢占后我方不能抢回、不能叫它停（POC 文档 §0.5，15:13:40–15:16:15 共 74 条 `[robot_remote]` Move）。代理只识别、撤许可、中止任务。
  2. （已确认，设计外）**厂家回充 / 出桩**：`recharge_start` / `undock` 是厂家自主动作（tasks/dock.py:78, 187），只受控制权、监护、受力、位置可疑这些准入管（runtime.py:851-879；commands.py:629-636），**不受运动许可管**。生产里自主导航签不出许可，回充 / 出桩照样能让机器人动（出桩会后退）。
  3. （已确认，设计外）**姿态切换** stand / lie / crawl（runtime.py:1276-1294 → hal.py:290-303）不过仲裁；有急停检查（runtime.py:1283-1287），没有许可检查。
  4. （已确认，有意保留）**现场工具拿令牌直连旁路**：`tools/field-record/calibrate_drive.py:48-54`（用 `walk`）、`tools/w00d_motion_check.py:120`；同账号 `robot` 的任何进程都能读令牌（cmd_auth.hpp:16-19 自承）。
  5. （已确认，低）旁路的老 `walk` 命令绕过 vel_gate：只查控制权、范围、净空门（patrol_agent.cpp:604-615），**不查本地急停闩锁、姿态、档位**；靠厂家 SDK 自己的急停状态兜底。只有拿令牌的现场工具会发。
  6. （疑似，低）`clear`（净空许可）免令牌（cmd_auth.hpp:43-47）：本机任何进程能伪造许可，让第二层失效；但它自己不能让狗动。

### G3 执行过期 / 旧会话 / 旧代次命令

- **挡它的机制**：站点命令 `control_epoch` + `expires_at` + 幂等（commands.py:164-205）；halt 永不过期且重投只停车（runtime.py:3572-3601）；遥控帧代次 / 序号 / 在途上限（teleop_frames.py）；许可序号、在途截止、单调钟（motion_permit.py:197-215）；导航层旧速度过滤（nav2_nav.py:1209-1246，`CMD_FRESH_S`）；旁路目标代次，急停 / 叫停 / 丢控制权后旧目标永不复活（vel_gate.hpp:28-30, 302-305）。
- **测试**：`test_T17_旧会话的命令积压_新会话不执行`、`test_T17_I02_序号合法但在途延迟已过截止的许可_不收`、`test_T17_只用单调钟_墙上时间回拨不影响`、`test_I02_重启以后不认旧会话的许可`、`test_loc_session_nav.py` 4 条、`test_teleop_drops.py` 5 条、`test_idempotency.py` 4 条、C++ `test_vel_gate`（「状态变坏作废且不复活」）。
- **残余路径**：
  1. （疑似，低）代次文件 `write_text + os.replace` 不 fsync，读失败回 0（commands.py:137-148）：掉电后若文件变空，代次回到 0，旧代次命令重新被接受（代码注释本身就说「代次倒退，旧代次命令重新被接受」是要防的事）。有 `expires_at` 和幂等记录兜着，影响面小。
  2. （已确认，设计接受）`expires_at` 按狗的墙钟判；钟只保证过了 2026-01-01；站点派单时查钟差 `_check_skew`（dispatcher.py:577, 834）。内部安全说明 §六 认定「出错方向是停」——对**遥控续租**成立，对**任务命令**（钟慢 → 过期命令被当成没过期）不一定成立。
  3. （疑似）G1-3 的会话自贴标签问题。

### G4 严重故障后做危险的恢复动作

- **挡它的机制**：定位 FATAL → 撤销 → 叫停 → 确认停稳前不签新许可 → 新会话独立核对 → T_RESUME_HOLD 3 s（§1.2）；受力锁（翻倒 / 抱起 / 处置没做完）挡所有速度（runtime.py:1390-1398, 1605-1620）；遮挡挡运动；控制权丢 → 中止、不续；急停 → 中止运动任务、本地锁到站点按代次恢复（runtime.py:1300-1333）；脱困动作每拍过守卫 + 地图墙扫掠 + 后面看不见不退（nav2_nav.py:1609-1675；测试 `test_外审POC_C2_*`）；感知断 → `sensor_lost` 中止（planned_nav.py:1214-1221）。
- **测试**：`test_P3_I3_撤销后运控一直不回执停下_过时限再叫停_一直不签新许可`、`test_P5_I5_叫停还没下发时运控说停着_不算确认_下发后连续停够才算`、`test_force.py`（30 条）、`test_端到端_走着被拿走控制权_报事件_撤许可_狗停_这一趟中止_拿回来不自己接着走`。
- **残余路径**：
  1. （**已确认的代码缺口**，后果取决于厂家）**SDK 致命故障不进引擎**：见 §7 D2。电机过流之类的 fatal 故障出现时，导航、恢复链（退原路、K 字挪、Nav2 BackUp）照常执行。
  2. （已确认，设计接受）定位锁存后代理自动在最后可信位姿附近重定位，核过后自动续走，不要人确认（bridge_localizer.py:1162-1214；machine.py:1543-1550）。
  3. （已确认）Nav2 行为树里的 BackUp 不受代理恢复链的次数管，只受行为树 `number_of_retries=6`；每条 BackUp 速度照样过守卫和仲裁。

### G5 碰撞

- **挡它的机制**：代理守卫（实际指令扫过的机身轮廓、按实测速度算刹停，W11）；地图墙扫掠；禁行区 backstop + σ 加宽；看得清多远 / 遮挡限速；许可上限按前后空距和停车距离反解（safety_margin.py:166-177）；旁路第二层净空许可（可选、只管前进）；急停 / 叫停。
- **测试**：`test_obstacle_avoid.py`、`test_safety_margin_space.py`（10 条）、nav2_backend 守卫系列；W11 报告称有「第一层关掉第二层单独也停得住」仿真测试。
- **真机**：F22 用户挡路 4 次都停住绕开（旧版）；K02 0.31 m/s 叫停滑 0.06 m。
- **残余路径**：
  1. （**已确认，跟规范冲突**）现场缺省 `legacy` 盲带：两侧看不见当空、原地转和后退不拦（obstacles.py:59-64）。规范 §3 明写「盲区不假设安全，也不靠放宽安全限制提高成功率」。代码注释「这是安全上的取舍：盲带里真有人时转身可能扫到」。
  2. （已确认）遥控没有近场障碍守卫，只有硬禁区（tasks/teleop.py:18-21）和可选的第二层前进净空。
  3. （已确认）第二层默认关、只管前进；倒车、转向只靠同进程守卫。
  4. （已确认）刹车参数没标：守卫按 `decel 0.5`、`latency 0.2`（obstacles.py:516-517），真机只在 0.31 m/s 量过；巡逻上限已 1.0 m/s。
  5. （疑似，低）许可没有单独的横移上限（motion_permit.py:316-321 只限合速度）；目前导航不发 vy。

---

## 4. 故障注入能力

| 能注入的 | 工具 / 夹具 | 位置 |
|---|---|---|
| 控制权丢失、头尾变化、IMU 姿态（翻倒、抱起）、定位丢、电量、电池包、SDK 故障码（含 fatal）、瞬移 | 仿真 HAL | `packages/adapter-sim/src/nexwar_adapter_sim/robot.py:138-200`（`inject_control_lost`、`inject_imu`、`inject_loc_lost`、`inject_fault`、`teleport`） |
| 仿真定位器冻结、卡顿 | 仿真定位器 | `packages/adapter-sim/src/nexwar_adapter_sim/localizer.py:179-187` |
| 定位丢 / 恢复、算法故障码、导航失败、减速、完全不动、帧号归零、响应延迟乱序、断链、半开链路 | 仿真厂家导航 / 设备服务 `nexwar_sim` 的注入命令 | `src/nexwar_sim/inject.py:25-40`；`tests/scenarios/test_fault_scenarios.py`（13 条） |
| 仿真旁路：丢控制权、电量、vel 门行为 | `src/nexwar_sim/agent_server.py:738-770` | `tests/sim/test_agent_vel.py` |
| 运控不回执停下、在途命令时撤销 | 测试里替换 `hal.stopped` / 挂起 `set_velocity` | `test_motion_permit.py::test_P3_I3_*`、`test_P5_I5_*` |
| 定位跳变、越界、发散、来回跳（含 12-03 真实帧） | 回放 runner、localizer 测试 | `runs/loc-baseline/…`；`packages/localizer/tests/test_loc_core.py::test_Phase3_*`；`test_loc_fatal.py` |
| 动态行人、Nav2 卡住、窄道 | Nav2 仿真台 | `tools/nav_stability_bench/`、`tools/nav_stability_bench_dev/`（含 `agent_guard.py`、`goal_driver.py`） |
| C++ 门：halt 插进检查与登记之间、并发压测、状态变坏作废 | `after_check_hook_for_test`（vel_gate.hpp:297-299） | `motion/test_vel_gate.cpp` |

**注入不了 / 没有工具的**：

- 厂家 SDK 层：Move 停发后的实际行为、SDK fatal 故障分级、`OnControlLost` 漏发、厂家 App 抢占的真实时序——只能真机；
- **杀进程类**：没有现成的「杀旁路 / 杀代理 / 杀 Nav2 进程后量停车」脚本或测试（F30 ④ 没做；仿真里只验证了代理不发命令时仿真狗按 TTL 停）；
- 代理事件循环卡顿（CPU 饱和、GC、同步 IO）——没有注入点，也没有监测；
- 网络切换（Wi-Fi ↔ 4G、NAT 变化）、MQTT broker 失效的组合场景——只有 `disconnect` / `half_open` 这种单链路注入；
- 磁盘满 / 只读重挂：代码里有容错路径（events.py:105-114、idempotency.py 的 `persist_error`），没找到系统级注入；
- 时钟跳变：单元测试有（`test_T17_只用单调钟_墙上时间回拨不影响`），系统级（NTP 跳 56 年）没有自动化场景，只有真机经历；
- 传感器级：雷达掉帧、点云时间戳错位在感知回放里能做，对守卫的端到端注入（拔网线）没有。

---

## 5. 恢复策略的实现

**没有统一的行为树 / 恢复管理器。** 恢复散在四层，各自计数：

1. **Nav2 行为树**（deploy/nav2/navigate_to_pose_d1max.xml）：`RecoveryNode(6)` 包住「1 Hz 重规划 + MPPI→RPP 跟路」，失败时 RoundRobin「清代价地图 → 等 5 s → BackUp 0.30 m @0.15 m/s」，去掉 Spin（两侧盲区原地转会扫到看不见的东西）。
2. **代理 Nav2 桥的恢复链**（nav2_nav.py）——每个目标一套状态：
   - 卡住判定：20 s 没靠近也没挪窝，或 10 s 内转向来回换 4 次（`_recover_check`，1396-1436）；
   - 1 级 replan（取消重发）→ 2 级 retreat（沿记下的来路倒退 1.5 m，`_start_retreat` 1693-1716 / `_back_step` 1762-1788）→ 3 级 maneuver（K 字挪，≤24 步、≤60 s，`_start_maneuver` 1495-1506 / `_man_step` 1567-1608）→ give_up `controller_stalled`；
   - 规划不出且没挪窝：先 maneuver 再 retreat（2016-2031）；
   - 旁支：Nav2 20 s 不给速度重发 ≤2（1941-1955）；MPPI→RPP→重查路线 ≤2（1963-1974）；台阶脱困 ≤2（1303-1335）；走廊掉头 ≤2（1453-1494）；只差朝向时代理接管原地转，10 s 转不过去算到（184, 1185-1198）；被挡 30 s 无进展报 `nav_blocked`（178-180）；
   - 每级发 `recovery_step` 事件（1389-1395）。
3. **代理自规划桥**（planned_nav.py）：被挡 2 s 绕、5 s 重试、20 s 放弃（82-84）；挪着看两侧 ≤3 次（149）；重规划 ≤3（161）；起步卡墙 1 m 内挪出（147）。
4. **任务引擎**（engine/machine.py + engine/safety.py，有显式 FSM：`RunState` IDLE / PREFLIGHT / LOCALIZING / RUNNING / PAUSED / SUSPENDED / …，machine.py:106-）：
   - 定位丢：PAUSE + 重置，120 s 内 3 次 → ABORT（safety.py:36-39, 87-93；machine.py:1543-1550, 1587-1600）；等待上限：自动 30 s / 人给 600 s（hal_nav.py:49-53, 315-323）；
   - 被挡（厂家码 13330）等 20 s → 判点位失败（safety.py:43, 102-107）；
   - 点位失败：`retry_then_skip`，默认重试 1 次；后端标 `fail_final`（目标被占、恢复链试完）则不重试（machine.py:1282-1345, 1398）；
   - 控制权丢 → 中止；SDK fatal → ABORT（**规则在，但生产路径上永远收不到事件**，见 D2）；电量 → 返航 / 中止。

**尝试计数 / 预算**：全部是「每目标」或「每时间窗」，没有「每地点 × 每动作」的记忆，也没有「新的环境信息」判据（§2.1 第 6 行）。**人工升级**：`controller_stalled` / `robot_trapped` / `goal_occupied` 带「请遥控接管 / 挪开后再派」的人话原因；站点 `nav_blocked`（P2）、`run_abort`、`loc_lost_paused`（P1）。

---

## 6. 没验证的现场事实，以及文档里的测量计划

| 事实 | 现状 | 已有数据 | 计划在哪 |
|---|---|---|---|
| 厂家 SDK：Move 停发后机器人会不会自己停、多久停（I01 核心） | **未知** | 无 | V0.2 §1「要实测确认 SDK 有这项能力，没有就在桥里加看门狗」；V0.2.1 评审 I01；定位实施计划.md:101 L4「断网、杀代理、杀执行层、停车命令 / 滞留命令」；:126 状态表 NOT_RUN；规范 §12 合并门槛「最坏停车时延与距离真机实测……运控 SDK 指令超时停机已确认」未勾 |
| 撤销 → 停稳 时延和距离（四种故障） | 未测 | 仿真 0.3 s 内速度归零（问题关闭记录 Phase 3 对比表，仿真） | 同上；`STOP_CONFIRM_S` 2 s、`STOP_SETTLE_S` 0.2 s 都写着「暂定，I01 真机实测定」（motion_permit.py:49-53） |
| 叫停 → 停住 | 低速有 | 真机 K02：0.31 m/s 叫停 0.32 s、滑 0.06 m；软急停 0.55 s 站住（K01） | F24 0.3 / 0.6 / 1.0 m/s 头尾各量（真机验证.md:165）——标「不用做（V1）」 |
| 制动减速度 | 有粗测 | 11-04 量 1.2–2.5 m/s²，代码填 1.0（F21 原记录）；守卫类缺省 0.5（obstacles.py:517） | F24；安全余量 `brake_decel_mps2`、`stop_latency_s`、`yaw_decel_rps2` 待 Phase 6 标定（定位实施计划.md:82） |
| `stopped()` 的判停阈值 0.02 | 未测 | 「待测：四足站着不动时里程速度的噪声没量过」（hal.py:91-93） | W00d 探针 |
| 控制权丢失被识别的延迟 | 一次观察 | 12-03 15:05:09 App 接管约 2 s 后旁路报 `held=0`（control_watch.py:9-10） | 真机验证 A19 待测；`tools/field_control_watch.py` |
| SDK 故障等级哪些算致命 | 未知 | `level >= 2` 是假设（src/nexwar_patrol/backends/sidecar_device.py:420-422）；`FAULT_FRESH_S` 10 s「待真机」（hal.py:97-98） | POC 文档 §0.7 问厂家 |
| 杀代理 / 拔雷达 / CPU 满 / 定位给错 / 链路慢时多久停、报没报 | 未测 | — | F30（真机验证.md:171）——标「不用做（V1）」 |
| 旁路没了时按急停 | 11-20 失败（站点回 502），已修待复测 | K03 | 真机验证.md:255 |
| 指令 → 动作延迟、换向响应 | 半做 | F25 用户目测没冲过头，时延没量 | F25 |

观察：真机验证表里跟停车相关的 F21、F24、F25、F30、K03 在 11-24 被用户收窄为「V1 不用做」；而规范 §12 和 V0.2.1 I01 把其中的停车实测列为**禁止自主运行的前置条件**。两份文档的门槛口径不一致（V1 发版 vs nav-foundation 合并门槛），审计按后者算。

---

## 7. 主要风险与缺陷

### 已确认（代码事实）

**D1【醒目】旁路进程收到 SIGTERM / SIGINT 立即 `std::_Exit(0)`，退出前一条零速都不发。**
- 证据：`motion/patrol_agent.cpp:1112-1118`（`OnSig` 只打印后 `std::_Exit(0)`），`:1198-1199` 注册给 SIGINT、SIGTERM。旁路是 `Restart=always`（deploy/nexwar_sidecar.service），重启、升级、`systemctl stop/restart nexwar_sidecar`、OOM 都走这条路。
- 后果：如果当时在动，最后一条非零 `Move` 有没有被厂家运控保持，完全取决于**没量过**的 SDK 指令超时（I01）。V0.2.1 I01 写明「最后一条非零命令滞留」是必须实测的场景，「没有独立有效保护 → 禁止自主运行」。
- 缓解：代理侧改设置（`ops_settings`）要空闲才执行（ops.py:356-376），常规运维重启不会在任务中发生；K03 真机里「systemctl stop sidecar 后机器人原地站着」是**站着时**做的。
- 判断：代码事实已确认；是否构成真实危险**待 I01 实测**（疑似）。不释放控制权的设计是对的，但在 `_Exit` 前用已握的 SDK 锁补发几次 `Move(0,0,0)` 不影响控制权，缺这一步是可避免的缺口。

**D2【醒目】SDK 致命故障在代理生产路径上不会让任务中止。**
- 证据：引擎规则表 `FaultEvent(fatal) → ABORT`（engine/safety.py:112-116）；起飞前检查明说「FatalError 级故障不在这里轮询——故障是推上来的 `FaultEvent`，由安全规则表处置」（engine/preflight.py:86-91）。但代理的设备桥 `HalDeviceBackend.step` 只发 `ControlLostEvent`、`BatteryEvent`、`OverheatEvent`（bridges/hal_device.py:111-126），**全仓 agent 源码里没有任何地方产生 `FaultEvent`**（grep：只有 `src/nexwar_patrol/backends/sidecar_device.py:418`，那个后端在代理里被 `D1MaxHal` 包着，事件没人订阅）。代理对 HAL 故障只做 `robot_fault` 上报（runtime.py:3965-3983），站点只按文字认「跌倒」（site alert_sources.py:866-875）。D1MaxHal 和旁路门都不看故障。
- 后果：电机过流之类的 fatal 故障出现时，导航和脱困动作（退原路、K 字挪、BackUp）照常下发；断网时没有任何一方处置。测试只覆盖了「上报」（`test_runtime.py::test_HAL故障集合变了才发robot_fault_消了发空列表`），没有「中止」。
- 判断：**文档 / 代码不一致，已确认**；实际危险取决于厂家运控在 fatal 时会不会自己拒绝 Move（未知）。

**D3 现场缺省盲带策略违反规范 §3。** `FIELD_DEFAULT_BAND = "legacy"`（obstacles.py:59-64），12-03 现场 env 也显式写 `GUARD_BAND=legacy`。代码注释承认「盲带里真有人时转身可能扫到」。

**D4 没有进程级看门狗，也没有事件循环滞后监测。** 全仓没有 `WatchdogSec` / `sd_notify`；主循环按固定 `dt` 推进，不量实际间隔（main.py:507-520）。运动由旁路 TTL 兜住，但叫停回执、状态上报、许可撤销都跟着卡；真机已见过 10 s 卡顿（nav2_nav.py:1165-1167 注释）。

**D5 规范 §6 的「同一动作 3 次」只做到每目标一次。** 跨点位重试、跨圈没有记忆；`waypoint_retry` 没上限；恢复梯子不按原因选（§2.1）。

**D6 运动许可之外仍能动的路径**（G2 残余 1–5）：厂家 App（无法阻止）、厂家回充 / 出桩、姿态切换、拿令牌的现场工具、旁路 `walk` 不查本地急停闩锁。

**D7 新安全链零真机。** 现场是 build 39；本分支生产许可签不出；I01、F24、F30 都没做；规范 §12 的对应项都没勾。

**D8 控制权被厂家抢走，站点不告警**（只入库 `control_changed`），而 12-03 正是这种场景下站点没有任何提示（POC 文档 §0.5「对产品的含义」）。

### 疑似（要进一步核实）

- **S1** 导航命令会话号是发出时补的标签（hal_nav.py:478），仲裁的命令会话检查对 `nav` 来源近似同义反复；Nav2 的 TF 不带会话，靠「切换后的新路线」间接证明（nav2_nav.py:1057-1072）。真 Nav2 集成上没验证。
- **S2** 旁路在代理断开时不作废 vel 目标（patrol_agent.cpp:991-995），靠 TTL 到期；认证过的客户端可以把 TTL 给到 1000 ms（vel_gate.hpp:65, 81-82）。代理自己给 300 ms，问题只在其它拿令牌的客户端。
- **S3** 旁路 `walk` 命令只查控制权、范围、净空门（patrol_agent.cpp:604-615），不查本地急停闩锁、姿态、档位——只有现场工具（calibrate_drive.py）会用。
- **S4** 代次文件不 fsync、读坏回 0（commands.py:137-148）；幂等记录不 fsync。掉电后可能接受旧代次命令（有 `expires_at` 兜着）。
- **S5** 第二层净空许可 `clear` 免令牌（cmd_auth.hpp:43-47），本机进程可伪造，让第二层失效。
- **S6** 许可没有单独的横移上限（motion_permit.py:316-321）；导航现在不发 vy，跟人 / 保持距离也没看到 vy，暂无实际路径。
- **S7** `expires_at` 按狗墙钟判，钟慢时过期的任务命令会被当成没过期（commands.py:204）；内部安全说明 §六只论证了遥控方向「出错是停」。

### 文档 / 代码不一致汇总

| 文档说 | 代码实际 |
|---|---|
| preflight.py:86-91、safety.py:112-116：fatal 故障由推上来的 `FaultEvent` 处置 | 代理路径不产生 `FaultEvent`（D2） |
| 规范 §3「盲区不假设安全」 | 现场缺省 `legacy`（D3） |
| 规范 §3「安全检查独立于规划器运行」 | 对代理侧规划、脱困同进程（§1.3） |
| 规范 §6「同一动作失败 3 次……不试第 4 次」 | 每目标各一次、跨目标清零、无「新信息」判据（D5） |
| V0.2 §1：仲裁器崩溃 → SDK 指令超时停机（要实测） | 没测；旁路被杀时不发零速（D1） |
| V0.2 §6.3a：撤销后「确认已停（运控报速度为零）」 | 已实现，但判停阈值 0.02 是「待测」值（hal.py:91-93） |
| 真机验证.md 11-24：F24、F30 等「V1 不用做」 | 规范 §12 / I01：停车实测是禁止自主运行的前置条件 |
| 问题关闭记录 Phase 3 第 1 步「导航丢掉旧路径」 | 当时没实现，`c70dfda3` 补上（文档已自行更正），Nav2 侧仍无显式 ack |
