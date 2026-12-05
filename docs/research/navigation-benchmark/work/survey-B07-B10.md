# 调研 B07–B10：自主恢复 / 运动安全 / 鲁棒性 / 可观测性与部署

- 核查日期：2026-12-05
- 目标平台：轮足四足（厂商底层控制器，经 SDK 访问）；自主栈运行在 NVIDIA Orin（ARM64），ROS 2 Humble，Python agent + C++ 节点；fleet "site" server；厂商 App 可抢占控制权。
- 范围：只讨论**机制**（恢复编排、安全过滤与仲裁、看门狗、故障检测、记录、部署），不做算法替换。
- 核实方法（本次实际执行的）：
  - Humble 可用性：读取 `ros/rosdistro` master 分支 `humble/distribution.yaml`（2026-12-05 拉取）。
  - ARM64：读取 `packages.ros.org/ros2/ubuntu/dists/jammy/main/binary-arm64/Packages.gz`（2026-12-05 拉取），逐包 grep 版本号。表中凡写"arm64 deb 已核实"的，都在这份索引里看到了对应版本。
  - 行为细节：直接读 GitHub 上 `humble` 分支的源码（Nav2 collision monitor / velocity smoother / lifecycle manager、rosbag2 recorder、launch），不凭文档记忆。
  - License / 活跃度：GitHub API（`license.spdx_id`、`pushed_at`、release tag）。
- 标注约定："未核实" = 本次没有找到一手来源，或只来自二手资料 / 记忆；"推断" = 由已核实事实推出的工程判断。
- 本文用"现有 permit / 仲裁 / 锁存链"统称项目里已有的自研运动授权机制（运动许可、多源仲裁、故障锁存、需人工复位等）。我不了解它的内部细节。下文所有"不应替代"的判断都基于一条通用原则：**新增组件只能收紧（降速、停止、拒绝），不能放行、绕过或解锁。**

---

## 0. 贯穿全文的架构不变式（推断，供后续评审对照）

1. **单一运动出口**：只有一个进程能向厂商 SDK 发送运动指令，顺序是：agent/Nav2 → 仲裁 → 安全过滤 → 指令看门狗 → SDK。任何开源组件（Nav2 behavior、AssistedTeleop、BT 节点）都不能另开一条到 SDK 的通路。
2. **过滤器单调性**：安全过滤器的输出必须满足 |u_out| ≤ |u_in|，且方向不变或为 0。只缩放、不转向。CBF-QP 这类可能"加侧向分量"的方法必须限制成纯缩放形式（见 B08）。
3. **沉默即停止**：任何一级收不到新鲜指令时，都必须在有界时间内归零。不能依赖上游"会发 0"。（Nav2 velocity smoother 和 collision monitor 停止后都会**停发**，见 B08。）
4. **锁存与复位分离**：故障停止后能否恢复运动，由 permit/锁存链决定。lifecycle 自动重启、BT 重试、进程 respawn 都**不构成**重新授权。
5. **控制权纪元（epoch）**：厂商 App 抢占、E-Stop、SDK 重连都会让 epoch +1，之前纪元的指令一律拒绝。这一点参照 Boston Dynamics Spot lease 的公开设计。

---

## B07 自主恢复（Autonomous Recovery）

### B07 候选总览

| 候选 | 版本（观察到的） | Humble | ARM64 deb | License | 定位 |
|---|---|---|---|---|---|
| BehaviorTree.CPP v3 | 3.8.7（Humble deb）；v3.8 分支 package.xml 已到 3.8.8，未发布到 Humble | 二进制 `behaviortree_cpp_v3` | 已核实 3.8.7-1jammy.20261106 | MIT | Nav2 Humble 的 BT 引擎 |
| BehaviorTree.CPP v4 | GitHub release 4.11.0（2026-11-08）；Humble deb 4.11.1 | 二进制 `behaviortree_cpp`（rosdistro 条目名 `behaviortree_cpp_v4`） | 已核实 4.11.1-1jammy.20261117 | MIT | 新一代 C++ BT（脚本化前后置条件、Observer） |
| BehaviorTree.ROS2 | humble 分支，最后推送 2025-11-25 | 只有源码（不在 rosdistro） | 需自行编译 | Apache-2.0 | BT.CPP v4 的 ROS 2 Action/Service 节点封装 |
| Nav2 BT Navigator + behaviors（Humble 1.1.20） | 1.1.20 | 二进制 | 已核实 | Apache-2.0 | 导航级恢复（Spin/BackUp/Wait/DriveOnHeading/AssistedTeleop） |
| py_trees / py_trees_ros | 2.6.0（GitHub release 2026-09-10；Humble deb 2.6.0） | 二进制 | 已核实 2.6.0 | BSD（package.xml 写的是 "BSD"） | Python BT，适合 Python agent |
| SMACH（ROS 2 移植） | 3.0.3 | 二进制 | 已核实 | BSD | Python HFSM，极简 |
| FlexBE | 2.3.5（humble 分支） | 引擎有二进制；`flexbe_app` 只有源码条目；新 `flexbe_webui` 没有 humble 分支（未核实是否可用） | flexbe-core 已核实 | BSD | HFSM + 操作员"自主等级"协作 |
| YASMIN | 6.1.4（2026-11-14） | 二进制 | 已核实 | Apache-2.0 | Python/C++ HFSM，带 viewer/editor |
| 商用：Spot Mission Service | Spot SDK（版本未逐页核实） | n/a | n/a | 专有 | BT + Prompt 人工升级 + Retry |

### B07.1 BehaviorTree.CPP（v3 / v4）

- **职责**：tick 驱动的反应式任务编排。Fallback/Sequence/Reactive 节点、黑板、子树、装饰器（Retry、Timeout、RateController 等）。v4 增加了脚本化前后置条件（`_skipIf`/`_successIf`/`_onFailure` 等）、TreeObserver（统计每个节点的成败次数），并改进了端口类型检查。
- **局限**：
  - BT 本身**没有"尝试记忆"**。装饰器计数只在节点 halt 或重入前有效，树重载或进程重启就丢了。跨 tick、跨任务、跨重启的重试预算必须放在外部（黑板 + 持久化存储）。
  - BT 是"每 tick 重新评估"的模型，表达"已经锁存的故障"不自然。锁存语义应该留在 permit 链里，BT 只读它。
  - **v3 和 v4 不能混在同一进程**（两者都用 `BT` 命名空间；同进程链接冲突是推断，未实测）。Nav2 Humble 固定用 v3，自研节点如果用 v4，必须放在独立进程。
  - Groot2 可视化是闭源 freemium（具体授权条款未核实）；Groot1（开源）只支持 v3。
- **URL**：https://github.com/BehaviorTree/BehaviorTree.CPP ；https://www.behaviortree.dev/ ；https://github.com/BehaviorTree/BehaviorTree.ROS2
- **集成成本**：C++ 节点侧低到中（插件化）；跟 Python agent 交互需要通过 Action/Service 或话题。
- **公平测试**：同一套故障注入剧本（见 B09 矩阵）下比较"自研恢复逻辑 vs BT 实现"的三项指标：(a) 从故障发生到进入正确恢复分支的延迟；(b) 重试次数是否严格守住预算；(c) 恢复期间有没有发出未经 permit 的运动。BT 节点可以脱离 ROS 做纯单元测试（mock 叶子节点返回值序列）。
- **何时不应替代自研**：如果现有恢复逻辑已经包含故障分类 + 持久化尝试计数 + 人工升级，不要为了"标准化"迁到 BT。BT 只适合作为它的**表达层**，计数和锁存仍留在自研存储里。
- **淘汰理由（对本项目）**：在 Python agent 里没有优势（应选 py_trees）；v4 与 Nav2 Humble 的 v3 割裂。

### B07.2 Nav2 BT Navigator 与恢复行为（Humble 1.1.20，已读源码）

- **默认恢复结构**（`navigate_to_pose_w_replanning_and_recovery.xml`，humble 分支）：外层 `RecoveryNode number_of_retries="6"`，内部 `RoundRobin` 轮换"清 costmap → Spin 1.57 → Wait 5s → BackUp 0.30 m @0.05 m/s"。规划和跟踪各自带 `RecoveryNode number_of_retries="1"`（清 costmap 后重试一次）。
- **Humble 可用插件**（已列目录）：
  - behaviors：`assisted_teleop / back_up / drive_on_heading / spin / wait`
  - control：`pipeline_sequence / recovery_node / round_robin_node`
  - condition：含 `is_stuck / is_battery_low / time_expired / is_path_valid / transform_available` 等
- **关键局限（已核实）**：Humble 的 `nav2_msgs/action/FollowPath` 结果里**没有 `error_code`**（result 只有 `std_msgs/Empty`）。Jazzy 起才有 `INVALID_PATH / PATIENCE_EXCEEDED / FAILED_TO_MAKE_PROGRESS / NO_VALID_CONTROL / TF_ERROR …` 和 `are_error_codes_present` 条件节点。所以 **Humble 的 Nav2 做不了按故障分类的恢复**，分类只能靠外部信号（诊断、TF 状态、定位置信度、厂商状态）自行判断。
- **对四足的不适配（推断）**：Spin / BackUp 默认假设"原地转、倒车"安全且廉价。轮足在台阶、坡面附近倒车有跌落风险，而 BackUp 在 Humble 只做基于 costmap 的简单碰撞检查。
- **AssistedTeleop（Humble）**：只缓存最后一条 teleop twist（`teleop_twist_ = *msg`），**没有 teleop 指令超时**。超时参数 `teleop_command_timeout`（默认 0.25 s，错误码 TELEOP_INPUT_TIMEOUT）是在 Lyrical→M-Turtle 迁移指南里才出现的。来源：https://docs.nav2.org/rolling/configuration_and_development/migration_guides/Lyrical/ ；Humble 源码 `nav2_behaviors/plugins/assisted_teleop.cpp`。→ **Humble 的 AssistedTeleop 不能作为远程人工接管通道**，否则网络中断时会持续执行最后一条指令（推断，未实测）。
- **URL**：https://github.com/ros-navigation/navigation2/tree/humble/nav2_bt_navigator ；https://github.com/ros-navigation/navigation2/tree/humble/nav2_behaviors
- **何时不应替代自研**：Nav2 恢复行为只应作为"导航层内部的局部脱困"，被自研上层恢复策略调用并受它约束，比如上层决定是否允许 BackUp。不能让 Nav2 外层 `RecoveryNode(6)` 自主决定 6 轮重试：它没有跨目标记忆，也不知道 permit 状态。建议把外层重试次数降到 0–1，由 agent 管预算。
- **公平测试**：在仿真里复现"卡住 / 路径被堵 / 定位跳变 / costmap 幽灵障碍"四类场景，对比默认 BT 和"agent 管预算 + 精简 BT"。指标：恢复成功率、平均恢复时长、无效动作次数（例如倒车进入危险区）。

### B07.3 py_trees / py_trees_ros（2.6.0）

- **职责**：Python BT，带黑板（2.x 有带权限的 Blackboard Client）、树快照 / 状态发布、行为树可视化（py_trees_ros_viewer、py_trees_js）。
- **局限**：单线程 tick，长阻塞操作必须异步化；跟 BT.CPP 一样没有持久化尝试记忆；性能足够做任务层编排，不适合高频控制。
- **URL**：https://github.com/splintered-reality/py_trees ；https://github.com/splintered-reality/py_trees_ros ；https://py-trees.readthedocs.io/
- **版本 / 日期**：py_trees GitHub release 2.6.0 = 2026-09-10；Humble deb 2.6.0（arm64 已核实）。注意 rosdistro 的 `source` 条目还指向 `release/2.2.x`，与 release 版本不一致，以 release 和 deb 为准。
- **集成成本**：低。对 Python agent 最自然。
- **何时不应替代自研**：如果 agent 已有清晰的 FSM / 恢复调度器且测试覆盖良好，迁到 py_trees 的收益主要是可视化和可组合性，不值得为此重写已验证的分支逻辑。可以先只把"恢复子流程"用 py_trees 表达，挂在现有调度器下面。
- **淘汰理由**：无硬伤；只看是否值得迁移。

### B07.4 HFSM：SMACH / FlexBE / YASMIN

| | SMACH 3.0.3 | FlexBE 2.3.5 | YASMIN 6.1.4 |
|---|---|---|---|
| 语言 | Python | Python（状态实现）+ UI | Python + C++ |
| 层次 / 并发 | 有（Concurrence） | 有 | 有 |
| 人在回路 | 无 | **有：自主等级（Off/Low/High/Full），低于转移所需等级时等操作员确认** | 无内建（有 viewer/editor） |
| 可视化 | smach_viewer（ROS 2 版状态未核实） | flexbe_app 只有源码条目；flexbe_webui 有 jazzy/ros2-devel 分支，Humble 未核实 | yasmin_viewer / yasmin_editor（随 deb 发布） |
| 活跃度 | maintained | developed（GitHub 最后推送 2026-05-20） | developed（2026-11-14 release） |
| URL | https://github.com/ros/executive_smach | https://github.com/flexbe/flexbe_behavior_engine | https://github.com/uleroboticsgroup/yasmin |

- **共同局限**：FSM 的状态爆炸；恢复分支多了以后可读性下降（BT 的动机正在于此）。三者都不提供持久化重试预算。
- **FlexBE 的可借鉴点**：它把"何时需要人工确认"建模成**转移属性**（required autonomy level），而不是散落在代码里的 if。这正是"人工升级模式"的一种干净抽象，可以只借概念，不引入框架。
- **淘汰理由**：
  - SMACH：功能最少、无 C++，对已有自研 FSM 没有增量。
  - FlexBE：引入成本高（需要 UI、onboard/offboard 分离），Humble UI 现状不清。
  - YASMIN：可作为"若要换 HFSM 框架"时的首选（Apache-2.0、Python/C++ 双栈、Humble arm64 deb 齐全），但前提是确实要换。
- **何时不应替代自研**：现有自研 FSM 如果已经承载 permit 状态或锁存逻辑，**绝不能**为换框架而把锁存迁进通用 FSM 库。锁存必须留在最小、可审查的安全链里。

### B07.5 故障分类恢复策略、重试预算与尝试记忆（模式，非软件包）

公开资料中可见的做法：
- **Spot Mission Service**（https://dev.bostondynamics.com/docs/concepts/autonomy/missions_service ）：任务就是行为树，有 Sequence/Selector/Retry/Repeat/ForDuration/SimpleParallel/Switch，加上 **Prompt 节点**（向"supervisor"提问，人或自动进程都可以通过 `AnswerQuestion` RPC 回答）。Release notes 提到失败行为之一是 "return to dock and try again later"，Prompt 严重级可以从黑板读取（`severity_in_blackboard`，4.1.1，二手转述，未逐字核实）。该页面**没有**给出 Retry 上限和 Prompt 超时，未核实。
- **Spot Fault Service**（https://dev.bostondynamics.com/docs/concepts/faults ）：故障分三类，System / Service / Behavior。Service Fault 支持**liveness 超时自动上报**；Behavior Fault 有 "clearable" 属性；规则是"谁上报谁清除，不要清除别人的故障"。这对"故障分类 + 清除权限"设计有直接参考价值。
- **Cobalt Robotics**（安防巡逻机器人，2017 年媒体报道，IEEE Spectrum / MIT Tech Review / OCBJ）：自主处理常规事件，遇到异常（陌生人、门窗异常）时**视频呼叫远程人工操作员**，由 24/7 指挥中心处理；如果有人破坏机器人，由操作员报警。现行策略未核实。

建议的机制（推断，用作自研规格）：
1. **故障分类表**（fault_class → 恢复策略 → 预算 → 升级目标）。至少区分：感知或数据陈旧、定位丢失或跳变、规划失败、跟踪失败或卡住、厂商底层故障、控制权丢失（App 抢占）、通信中断（fleet / 厂商链路）、资源耗尽（磁盘、CPU、温度）。
2. **尝试记忆的三级作用域**：同一目标内 / 同一位置（栅格或拓扑节点）跨任务 / 全天或全班次。最后一级要持久化到磁盘，重启后还在。
3. **预算耗尽的出口固定为**：安全停止 → 上报 site server（附带快照包 ID，见 B10）→ 等待人工。**禁止**预算耗尽后"降级继续尝试"。
4. **人工升级的"答复"只能是选项选择**（跳过检查点 / 返航 / 原地等待 / 人工遥控），任何选项都还要经过 permit 链。这与 Spot Prompt 的选项模型一致。

---

## B08 运动安全（Motion Safety）

### B08 候选总览

| 候选 | 版本 | Humble | ARM64 | License | 定位 |
|---|---|---|---|---|---|
| Nav2 collision_monitor（Humble） | 1.1.20 | 二进制 | 已核实 | Apache-2.0 | CPU 级 cmd_vel 区域过滤（stop/slowdown/approach） |
| Nav2 velocity_smoother（Humble） | 1.1.20 | 二进制 | 已核实 | Apache-2.0 | 速度 / 加速度 / 加加速度限幅，指令超时归零 |
| twist_mux | 4.3.0 | 二进制 | 已核实 | Apache-2.0 | 多源 cmd_vel 优先级仲裁 + 超时 + lock |
| ros2_controllers（diff_drive 等） | 2.54.1 | 二进制 | 未逐包核实 | Apache-2.0 | `cmd_vel_timeout` 参考实现（默认 0.5 s，已读 humble 参数文件） |
| CBF 工具：CBFkit | GitHub 最后推送 2026-10-15；release 只看到 v0.2.0（2024-04） | 非 ROS 包 | JAX on aarch64 GPU 未核实 | BSD-3-Clause | CBF 安全过滤研究工具箱（JAX） |
| HJ 可达性：hj_reachability | v0.7.0（2024-10-15），最后推送 2024-11 | 非 ROS 包 | 同上 | MIT | 离线值函数（JAX） |
| HJ 可达性：OptimizedDP | 最后推送 2026-11-16 | 非 ROS 包 | 未核实 | MIT | 离线 HJ 求解（Python / HeteroCL） |
| HJ：helperOC（MATLAB） | 最后推送 2023-06 | — | — | 无 LICENSE（GitHub 显示 null） | 经典 MATLAB 工具箱 |
| Spot Lease / E-Stop（概念参照） | 公开文档 | — | — | 专有 | 控制权纪元 + 心跳停机 |
| 标准 | ISO 13482:2014、ISO 3691-4:2023、ISO 13849-1:2023、IEC 61508、ISO/TS 15066:2016 / ISO 10218-2:2025、IEC 60204-1 | — | — | 付费标准 | 概念与术语 |

### B08.1 Nav2 collision_monitor（重点：Humble 与新版差异，已读源码）

- **Humble 能力**：动作类型只有 `DO_NOTHING / STOP / SLOWDOWN / APPROACH`（`types.hpp` humble），**没有 `LIMIT`**（main 分支已有 `LIMIT = 4`）。区域可以是多边形、圆，或 footprint（仅 approach 用）。数据源支持 LaserScan / PointCloud2 / Range。多区域同时触发时取最激进的动作。README 给出的单帧处理时间：激光 360 点约 4.45–4.93 ms；点云 24K 点约 4–20.67 ms（approach + 多边形 footprint 最慢）。这个数字不是 Orin 上测的，需要实测。
- **关键安全语义（已核实，Humble 与 main 都是如此）**：
  1. **数据源陈旧时被"忽略"（fail-open）**：`Source::sourceValid()` 发现 `now - stamp > source_timeout`（默认 2.0 s）时只 WARN "Ignoring the source." 并返回 false，**不会触发停止**。main 分支 `source_timeout=0` 甚至可以关闭这项检查。→ 传感器挂掉时，collision monitor 会让指令原样通过。
  2. **由输入驱动**：只在收到 `cmd_vel_in` 时处理和发布。上游停发它就停发；进入 STOP 后会再发 `stop_pub_timeout`（默认 1.0 s）的零速，然后停发。→ 下游必须有自己的"沉默即停止"。
  3. **main 分支新增 `~/toggle` 服务和 `enabled` 参数**，可以在运行时关闭整个 collision monitor。升级到新版时这个服务必须从外部不可达（SROS2 权限或不暴露），否则就是一条绕过通道。
- **定位**：README 明确说明它"does not provide hard real-time safety certifications"。它是 CPU 级的附加防线，**不是安全功能（safety function）**。
- **URL**：https://github.com/ros-navigation/navigation2/tree/humble/nav2_collision_monitor ；配置文档在 docs.nav2.org，路径近期有调整，旧路径 `configuration/packages/configuring-collision-monitor.html` 返回 404，请到 docs.nav2.org 站内搜索 "Collision Monitor"。
- **集成成本**：低（参数化）；但必须在它外面包一层"数据源健康检查 → 不健康即 STOP"（推断）。
- **公平测试**：
  - 用 rosbag 回放 + 注入（ros2_fault_injection 的 scan drop / delay / sector dropout，或 topic_tools 节流）构造"障碍进入区域""传感器停发""时间戳回跳"三类用例。
  - 断言：区域内障碍 → 在 N ms 内输出 0；传感器停发 → **期望停止**（Humble 原生会失败，以此验证外层包装确实起作用）。
  - 在 Orin 上测单帧处理时间的 p99，对比 README 数字。
- **何时不应替代自研**：如果现有自研链已有基于传感器的减速 / 停止并且 fail-closed，collision monitor 只能作为**串联的额外一级**（放在仲裁之后、指令看门狗之前），不能替换它，也不能放在 permit 之前（否则它"放行"的指令会被误认为已过安全检查）。

### B08.2 Nav2 velocity_smoother（Humble）

- **行为（已读 humble 源码）**：定时器驱动。`velocity_timeout`（默认 1.0 s）内没有新指令时，把目标设为 0 并**按加速度限幅减速**；到 0 后 `stopped_=true` 并**停止发布**。它用的是 ROS 时间（`now()`），sim time 或时钟跳变会影响超时判断（推断）。
- **安全含义**：它产生的停止属于"受控减速停止"，对应 IEC 60204-1 的 Category 2 风格（推断类比）。如果把 collision monitor 放在 smoother **上游**，STOP 会被加速度限幅"软化"。所以 collision monitor 应该在 smoother **下游**（推断；Nav2 新版 bringup 的推荐顺序未逐版核实）。
- **何时不应替代自研**：厂商 SDK 自身通常也做限幅，叠加两级 smoother 会增加相位延迟。如果自研指令出口已经限幅，smoother 只在 Nav2 内部链使用。

### B08.3 指令仲裁与看门狗：twist_mux、ros2_control `cmd_vel_timeout`

- **twist_mux（4.3.0，Humble arm64 已核实）**：按优先级在多个 Twist 源中选择，每个源有 timeout，还有 "lock" 话题（高优先级 lock 可屏蔽低优先级）。局限：本身不做 epoch 或 lease 校验；lock 是布尔话题，语义比较弱。
- **ros2_controllers diff_drive_controller（Humble）**：参数 `cmd_vel_timeout` 默认 0.5 s，"A value of 0.0 disables the timeout"（已读 humble 参数 yaml）。这是一个**参考实现**：我们走厂商 SDK、不走 ros2_control 硬件接口，所以只借鉴语义。
- **何时不应替代自研**：twist_mux 不能替代现有 permit / 仲裁 / 锁存链。它没有锁存、没有授权、没有 epoch。最多用于"非安全的人工遥控源 vs 自主源"的便捷切换，并且必须放在 permit 链**上游**。

### B08.4 Lease / E-Stop / Epoch 模式（Boston Dynamics Spot 公开文档，作为设计参照）

- **Lease**（https://dev.bostondynamics.com/docs/concepts/lease_service ）：
  - 资源树（body 下有 arm、mobility 等）；同一时刻只有一个所有者。
  - lease 序列：root 编号 + 子 lease 追加编号，按字典序比较，较新者胜。**epoch 限定可比较范围**（"only leases with the same epoch can be compared"）。服务端拒绝旧 lease 或非所有者的指令，并返回 `LeaseUseResult`。
  - `RetainLease` 是心跳；停止心跳后 lease 变成 stale，其他客户端可以 Acquire。`TakeLease` 是强制夺取，文档说它"should only be used expressly by a human"。
- **E-Stop**（https://dev.bostondynamics.com/docs/concepts/estop_service ；proto：https://github.com/boston-dynamics/spot-sdk/blob/master/protos/bosdyn/api/estop.proto ）：
  - 多 endpoint 心跳，用 challenge/response（一补码）防止重放；所有 endpoint 都按时 check-in 才允许上电。
  - **proto 注释（已核实）**：`timeout` 超时的效果等同于 `ESTOP_LEVEL_SETTLE_THEN_CUT`，可能先坐下；`cut_power_timeout` 超时后"motor power will be disconnected immediately"，相当于 `ESTOP_LEVEL_CUT`；未设置时默认为 timeout 加上到达安全状态的名义时长，"typically 3-4 seconds"。
- **对本项目的映射（推断）**：
  - 厂商 App 抢占 ≈ `TakeLease`。自研侧必须**检测到控制权丢失**（通过 SDK 状态或厂商回调，取决于厂商 SDK 是否暴露这类信息，未核实），此后立即令 epoch +1，丢弃所有在途指令，并进入"需人工复位"锁存，**不能自动夺回**。
  - 自研 agent → 运动出口：每条指令携带 `(epoch, seq, stamp, ttl)`；出口拒绝 epoch 不符、seq 回退、`now - stamp > ttl` 的指令。这就是"陈旧指令拒绝"。
  - site server → 机器人：远程停止采用"两级超时"，即先软停（受控停止 / 趴下），再断动力（如果厂商支持）。直接借用 Spot E-Stop 的 timeout / cut_power_timeout 分级。
  - 补充（未核实，据 Spot SDK 记忆）：Spot 的速度类指令要求带 `end_time` 并且依赖时间同步（TimeSync），过期指令不执行。这是另一种在指令自身携带 TTL 的形式。

### B08.5 CBF 安全过滤（Control Barrier Functions）

- **实践现状**：
  - 本次没有找到成熟的、可以直接接入 `/cmd_vel` 的 ROS 2 Humble CBF 包。
  - 可用的是研究工具箱：CBFkit（https://github.com/bardhh/cbfkit ，BSD-3，基于 JAX，描述为 "CBF safety filters, MPPI planning, drop-in safe-RL layer"）。
  - 社区里有单人项目（例如 Discourse 帖子 "A small deterministic gate between the planner and the wheels"，Jazzy，Simplex 风格，**不是** CBF），成熟度未知。
  - NTNU ARL unified_autonomy_stack 的 CBF 面向四旋翼加速度设定点，不适用。
- **工程化建议（推断）**：如果做，就自研一个**最小 CBF 速度缩放器**。
  - 模型：单轮车或全向运动学 + 最近障碍距离 h(x) = d − d_safe（来自已验证的局部障碍表示）。
  - 约束：ḣ ≥ −α·h，求出最大允许速度。
  - 输出：**只做标量缩放** u_out = s·u_in，s ∈ [0,1]。这是解析解，不需要 QP 求解器，可以审查，也满足不变式 2。
  - 不采用一般 CBF-QP（min‖u−u_in‖ 会产生侧向或反向分量，等于"创造运动"）。
- **局限**：CBF 的保证依赖模型准确（轮足的滑移、步态相位）、状态估计、障碍感知完整。感知缺失时 CBF 同样 fail-open，与 collision monitor 是同一个问题。
- **何时不应替代自研**：CBF 永远是 permit 链之后的"收紧器"，不参与授权；不能用来"在安全时自动恢复运动"。
- **公平测试**：在仿真里用固定的障碍接近剧本（正面、侧面、动态行人），对比"现有限速 / 停止逻辑" vs "+CBF 缩放"的最小距离分布、急停次数、任务时间损失；然后在回放中注入感知丢帧，验证它与外层健康检查配合后是 fail-closed。
- **淘汰理由**：任何 JAX 工具箱都不应部署到机载（依赖重；aarch64 + CUDA 的 JAX 支持未核实）。它们只适合离线设计和验证参数。

### B08.6 Hamilton-Jacobi 可达性（实用工具）

- **hj_reachability**（https://github.com/StanfordASL/hj_reachability ，MIT，v0.7.0 / 2024-10-15，此后基本没有活动）；**OptimizedDP**（https://github.com/SFU-MARS/optimized_dp ，MIT，2026-11 仍活跃）；**helperOC**（MATLAB，GitHub 无 LICENSE）。
- **实用定位（推断）**：只做**离线**计算。对低维模型（相对位置 + 速度，3–4 维）算出"给定最大减速度与反应延迟下的不可避免碰撞集"，用来**校核**速度上限表、collision monitor 区域尺寸和 CBF 的 α 参数。不上车在线求解（arXiv 2611.04096 提出 GPU 在线求解器，属于研究，未评估）。
- **淘汰理由**：在线 HJ 对 Orin 和本项目的认证路径都没有收益；离线校核可以用更简单的制动距离公式替代，HJ 只在存在动态对手或坡面这类非对称动力学时才有增量。

### B08.7 安全标准概念（只取概念，不声称合规）

| 标准 | 已核实状态 | 对本项目的可用概念 |
|---|---|---|
| ISO 13482:2014（个人护理机器人，含 mobile servant robot） | 第 1 版，2020 年复审确认；ISO 目录标注 "to be revised"，修订进行中（BSI 项目页） | 风险评估框架；移动机器人与人接触的危险分类；稳定性 / 跌倒危险（对足式机器人有意义） |
| ISO 3691-4:2023（无人驾驶工业车辆） | 第 2 版，2023 年发布（二手来源写的是 6 月） | "人员检测"（4.8.2 节 Detection of persons in the path）；制动须能在人员检测范围内停下；速度与检测场联动（区域切换） |
| ISO 13849-1:2023 | 第 4 版，2023-04 | PL（性能等级）、类别（Category B/1/2/3/4）、诊断覆盖率；"安全相关控制部分"与普通控制分离 |
| IEC 61508（功能安全总则） | 版本细节未核实（通常引用 ed.2 2010） | SIL、独立安全通道、诊断与安全状态 |
| ISO/TS 15066:2016 → ISO 10218-2:2025 | ISO 10218-2:2025（第 2 版，2025-02）部分吸收了 TS 15066 的内容；TS 15066 是否撤销未核实 | 速度与分离监控（SSM）：保护性分离距离 = 人移动量 + 机器人反应期移动量 + 制动距离 + 测量不确定度 + 侵入距离（概念形式，具体公式需对照原文） |
| IEC 60204-1 停止类别 | 概念广为引用，本次未取原文 | Cat 0：立即断动力；Cat 1：受控停止后断动力；Cat 2：受控停止、保持动力 |

- **对轮足四足的推断**：
  - Cat 0（直接断动力）会让机身倒塌，本身就是危险，所以常规"安全停止"应该是厂商提供的 Cat 1 / Cat 2 等价物（停稳 / 趴下）。Spot 的 SETTLE_THEN_CUT → CUT 两级正是 Cat 1 的实现方式。
  - **独立安全通道**：真正的 PL / SIL 安全功能必须由厂商控制器或独立硬件（安全激光雷达 + 安全继电器 / PLC）承担。Orin 上的 ROS 节点（包括 collision monitor、CBF）都只是"非安全相关的风险降低措施"。文档和对外宣传里不得称其为安全功能。
  - 公开的工业 AMR 做法（OTTO、Clearpath 等）普遍是"安全激光雷达（如 SICK，Humble 有 `sick_safetyscanners2` 1.0.5 驱动）+ 安全控制器做区域切换"，导航软件只负责选择区域。本次**未取得 OTTO / Clearpath 公开安全说明原文**，未核实。

---

## B09 鲁棒性（Robustness）

### B09 候选总览

| 候选 | 版本 | Humble | ARM64 | License | 定位 |
|---|---|---|---|---|---|
| systemd WatchdogSec / sd_notify | 系统自带 | — | — | LGPL-2.1+（systemd） | 进程活性看门狗 + 重启 + 限流 |
| ROS 2 lifecycle + nav2_lifecycle_manager（bond） | 1.1.20 | 二进制 | 已核实 | Apache-2.0 | 托管节点心跳与整体复位 |
| launch `respawn` | launch 1.0.16 | 二进制 | 已核实 | Apache-2.0 | 进程崩溃后重启（Humble 无次数上限） |
| diagnostics（aggregator / updater） | 4.0.7 | 二进制 | 已核实 | BSD-3-Clause | 标准健康上报与聚合（STALE 语义） |
| greenwave_monitor（NVIDIA） | 1.0.0 | 二进制 | 已核实 | Apache-2.0 | 话题频率 / 延迟监控 → diagnostics |
| graph_monitor（rosgraph_monitor + rmw_stats_shim） | 0.2.3（Humble） | 二进制 | 已核实 | Apache-2.0 | 整图结构与话题统计健康 |
| ros2_medkit | 0.7.2 | 二进制 | gateway 已核实 | Apache-2.0 | 故障管理网关（REST，故障 → 快照 + bag） |
| system_modes（micro-ROS） | 0.9.0 | 二进制 | 已核实 | Apache-2.0 | 系统级模式 / 降级模式建模 |
| rmw_zenoh（Humble） | 0.1.11（deb）；humble 分支 package.xml 已到 0.1.12 | 二进制 | 已核实 | Apache-2.0 | 替代 DDS 的 RMW |
| Fast DDS 2.6.x / Cyclone DDS 0.10.5 | Humble 自带 | 二进制 | 是 | Apache-2.0 / EPL-2.0（Cyclone 未逐一核实） | 默认 RMW |
| ros2_fault_injection | 最后推送 2026-10-16，14 stars | **只有源码；CI 只跑 Jazzy** | 未核实 | MIT | 话题 / TF / 服务代理式故障注入 |
| tc/netem、stress-ng | 系统工具 | — | — | GPL-2.0 | 网络 / 资源压力 |

### B09.1 Watchdog 层次（谁监视谁）

1. **systemd**（https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html ；https://www.freedesktop.org/software/systemd/man/latest/sd_notify.html ）
   - **职责**：
     - `WatchdogSec=` + 进程周期发送 `sd_notify("WATCHDOG=1")`，超时就杀掉并按 `Restart=on-watchdog/on-failure` 重启。
     - `StartLimitBurst / StartLimitIntervalSec` 提供**重启预算**（launch 没有这个功能）。
     - `OnFailure=` 可以挂一个上报单元。
     - 系统级 `RuntimeWatchdogSec=`（system.conf）可以喂硬件看门狗；Orin 有 Tegra 硬件 WDT，具体可用性未核实。
   - **局限**：只看"进程有没有在喂狗"。喂狗点必须放在**真正的工作循环里**（例如指令出口的每个周期），否则线程卡死时仍然在喂狗。多线程 ROS executor 下，喂狗点选错就会假阳性。
   - **集成**：C++ 用 libsystemd 的 `sd_notify`；Python 可以直接往 `$NOTIFY_SOCKET` 写 datagram，无需额外依赖。launch 拉起的子进程要喂狗时需要 `NotifyAccess=all`。
2. **nav2_lifecycle_manager bond**（已读 humble 源码）
   - 参数：`bond_timeout` 默认 4.0 s；`attempt_respawn_reconnection` 默认 true；`bond_respawn_max_duration` 默认 10 s。
   - 行为：任何一个托管节点的 bond 断开，日志报 "CRITICAL FAILURE … Shutting down related nodes"，然后 `reset(true)` 把**所有**托管节点退回非激活状态。之后每 1 s 检查一次所有节点是否都恢复（可以 `get_state`）；全部恢复就**自动 `startup()` 重新激活**，超过 10 s 则放弃。
   - **风险（推断）**：自动重新激活意味着 Nav2 会在无人确认的情况下回到 active。它本身不会自发产生运动（没有 goal），但如果 agent 的恢复逻辑看到 "Nav2 active" 就重发目标，就会形成**无授权的自动恢复**。必须让 agent 把 "bond 断开" 当作锁存故障，等 permit 复位后才重新下发任务。
3. **launch respawn**（已读源码）：Humble 只有 `respawn` 和 `respawn_delay`，**没有 `respawn_max_retries`**（rolling 才有，默认 -1 即无限）。→ Humble 下用 launch respawn 等于"无限重启、无预算"。建议关键进程交给 systemd 管理（有 StartLimit），launch 只管非关键节点。
4. **SIGSTOP 类"活着但不动"**：respawn 只对进程退出生效，bond 和 systemd watchdog 才能发现挂起。这是测试矩阵里必须有的一项。

### B09.2 FDI（故障检测与隔离）

- **diagnostics 4.0.7**（https://github.com/ros/diagnostics/tree/ros2-humble ）：
  - `diagnostic_updater` 提供 `FrequencyStatus` 和 `TimeStampStatus`，覆盖频率与时间戳偏差。
  - `diagnostic_aggregator` 按 analyzer 分组，超过 timeout 未更新的项标为 STALE。
  - **局限**：只是"上报与汇总"，没有隔离或决策；STALE 的处理需要消费方自定义。
  - 这是 FDI 的**数据层标准**，建议所有自研节点统一上报到这里。
- **greenwave_monitor 1.0.0**（https://github.com/NVIDIA-ISAAC-ROS/greenwave_monitor ）：C++ 话题频率 / 延迟监控，结果发到 diagnostics；也提供 header-only 库，节点内直接计算，开销更低。README 写着在 Humble 上测试过，不依赖 Isaac ROS。**适合当作"传感器话题陈旧"检测器，替代手写的 hz 检查。**
- **graph_monitor 0.2.3**（https://github.com/ros-tooling/graph-monitor ）：监视整个 ROS 图（节点 / 话题是否在、发布订阅匹配），结果发到 diagnostics；`rmw_stats_shim` 是 RMW 包装层，用于收集全局话题统计。局限：项目年轻（41 stars）；shim 需要替换或包装 RMW 层，对生产风险需要评估。
- **ros2_medkit 0.7.2**（https://github.com/selfpatch/ros2_medkit ）：自动发现节点 / 话题 / 服务，把错误日志、失败 action、`/diagnostics` 转成"故障"（带严重级），并且附带**故障时刻的快照和 rosbag**；对外是 REST API（SOVD 风格），还声称支持 OTA 等。局限：年轻、功能面宽，有商业平台（selfpatch）背景。**定位与自研 site server 故障上报重叠**，只适合借鉴数据模型，或者先在旁路评估。
- **system_modes 0.9.0**：用 lifecycle 扩展出"模式"（如 NORMAL / DEGRADED），配有 mode inference。它可以作为降级模式的建模参考，但引入它会与 agent 自身的模式管理重叠。
- **何时不应替代自研**：任何监控工具的结论（"话题陈旧""节点缺失"）只能作为 permit 链的**输入**。不能由监控工具直接调用 lifecycle 或重启服务去"自愈"。自愈动作要么在 B07 预算内，要么上报人工。

### B09.3 失效安全降级模式（模式）

- 降级阶梯（推断）：正常 → 限速（某传感器降级）→ 只允许停车点内低速移动 → 原地受控停止（Cat 2 等价）→ 趴下或断动力（Cat 1 等价，厂商决定）。
- 每一级必须**同时**有进入条件和"只能经人工或明确条件才能回升"的规则，避免抖动（加滞回 + 最短驻留时间）。
- 降级决策放在 permit 链；监控只提供证据。

### B09.4 DDS / 网络鲁棒性

- **Fast DDS 2.6.x（Humble 默认 RMW，`rmw_fastrtps` 6.2.11）**：同机默认走共享内存传输（SHM）。真正的零拷贝（data-sharing）需要 loaned message 和定长类型。已知运维点：进程崩溃可能在 `/dev/shm` 留下段文件，可以用 `fastdds shm clean` 清理（工具名据记忆，未核实）。文档：https://fast-dds.docs.eprosima.com/ （2.6.x SHM 页面路径未核实）。
- **Cyclone DDS 0.10.5（`rmw_cyclonedds` 1.3.6）**：配置简单，跨机发现稳定性口碑较好（社区经验，未核实）；iceoryx SHM 需要额外配置 RouDi。
- **rmw_zenoh（Humble 0.1.11 deb，arm64 已核实；humble 分支 2026-11-25 仍有提交）**：
  - 需要 router（`rmw_zenohd`）做发现，不依赖组播，对 Wi-Fi / 跨网段友好。
  - 局限：Humble 非默认 RMW；router 本身成了新的单点（需要 systemd 守护）；与 Fast DDS 节点**不能互通**，全系统要一起切换。
  - Humble 上的成熟度、SHM 支持细节未核实。
- **建议（推断）**：
  - 机内保持 Fast DDS 或 Cyclone，不切换。
  - **机器人 ↔ site server 不走 DDS**，走显式应用层协议（带心跳、序号和 epoch）。这样可以避免 DDS 发现风暴和组播问题，也和"沉默即停止"语义一致。
  - 如果一定要用 ROS 跨机，再评估 rmw_zenoh 或 zenoh_bridge_dds（Humble 0.5.0）。
- **公平测试注意**：tc/netem 只作用于网络接口，**同机 SHM 通信不受影响**。要测 DDS 丢包，必须让被测流量真正经过网卡（跨机，或在 network namespace 中禁用 SHM）。对厂商 SDK 链路和 fleet 链路，可以直接在对应网卡上加 netem。

### B09.5 故障注入与长时浸泡

- **ros2_fault_injection**（https://github.com/reeceholland/ros2_fault_injection ，MIT，docs：https://ros2-fault-injection.readthedocs.io/ ）：
  - 代理式注入：producer → `/x_raw` → injector → `/x`。支持 odom / scan / joint_state / imu / tf / twist / point_cloud / trigger_service。
  - 故障类型包括 drop_probability、delay_ms、bias、噪声、scan 扇区丢失，以及 **twist 的 `stale_replay_enabled`（重放旧指令）**；带场景断言。
  - 局限：2026-09 才发布，CI 只跑 Jazzy，**Humble 兼容性未核实**。
  - 定位：值得在 Humble 源码编译试用。若不可用，可以照它的"代理 remap"思路自写 5–6 个注入器，成本不高。
- **topic_tools 1.1.2**（Humble arm64 已核实）：relay / throttle / drop / mux，可以做粗粒度的丢帧和节流注入。
- **进程级**：`kill -9`（崩溃）、`kill -STOP / -CONT`（挂起）、`systemctl stop`、cgroup CPU 配额（`systemd-run -p CPUQuota=`）。
- **资源级**：stress-ng（CPU / 内存 / IO）；`fallocate` 填满磁盘；Orin 温度和降频用 `tegrastats` 观察。GPU 压力需要自写 CUDA 负载（现成工具未核实）。
- **网络级**：tc/netem（loss / delay / reorder / duplicate）、`ip link set down`、iptables DROP，分别作用于 fleet 链路和厂商 SDK 链路。
- **时间级**：系统时钟跳变（`date -s`，chrony step）对基于 `now()` 的超时逻辑影响很大，必测。
- **浸泡测试实践（推断，业界通用做法）**：
  - 72 h 以上连续运行（真实或仿真），周期性注入轻量故障。
  - 曲线监控：RSS、fd 数、线程数、`/dev/shm` 占用、bag 目录占用、CPU 温度和频率、DDS 参与者数、话题频率漂移。
  - 判据：资源单调增长为零，恢复后指标回到基线，计划外 respawn 为零。

---

## B10 可观测性与部署（Observability & Deployment）

### B10 候选总览

| 候选 | 版本 | Humble | ARM64 | License | 定位 |
|---|---|---|---|---|---|
| ros2_tracing / LTTng | 4.1.2（Humble） | 二进制，但 **Humble 二进制未启用 tracepoints**，需在 overlay 里编译 `tracetools` | tracetools deb 已核实 | Apache-2.0 | 低开销内核 / 用户态追踪 |
| tracetools_analysis | 3.0.0 | 二进制 | 未逐包核实 | Apache-2.0 | 追踪数据分析 |
| rosbag2 snapshot 模式 | 0.15.17（Humble） | **有 `--snapshot-mode`** | 已核实 | Apache-2.0 | 内存环形缓冲 + 服务触发落盘 |
| rosbag2_storage_mcap | 0.15.17 | 二进制 | 已核实 | Apache-2.0 | MCAP 存储插件 |
| foxglove_bridge（来自 foxglove-sdk） | Humble deb 3.6.3；GitHub 最新 ros-v3.7.0（2026-12-01） | 二进制 | 已核实 3.6.3 | MIT（bridge / SDK）；Foxglove 桌面或云端应用为商业 | 远程可视化 |
| MCAP 库 | python mcap v1.7.0（2026-12-02） | — | — | MIT | 容器格式与工具 |
| launch_testing / ros_testing | 1.0.16 / 0.4.0 | 二进制 | 已核实 | Apache-2.0 | 集成测试 |
| replay_testing（Polymath） | 0.0.4 | 二进制 | 已核实 | Apache-2.0 | MCAP 回放回归测试框架 |
| Jetson image-based OTA + rootfs A/B | Jetson Linux r36.x | — | Orin 全系 | NVIDIA 许可 | BSP / OS 层更新 |
| RAUC | v1.15.2（2026-03-27） | — | 是 | LGPL-2.1 | A/B 镜像更新 |
| SWUpdate | 2026.12（2026-12-02） | — | 是 | GPL-2.0 | A/B 或单分区更新 |
| OSTree | v2026.7（2026-11-13） | — | 是 | LGPL-2.0（"Library GPL v2"） | 原子化文件系统树 |
| Mender（client） | 5.2.0（2026-10-23） | — | 是 | Apache-2.0（client）；服务端有商业版 | 托管 OTA + A/B + update modules |
| syft / CycloneDX | syft v1.57.2；cyclonedx-python v9.0.2 | — | 是 | Apache-2.0 | SBOM 生成 |

### B10.1 ros2_tracing / LTTng（开销数据）

- **论文**：Bédard, Lütkebohle, Dagenais, "ros2_tracing: Multipurpose Low-Overhead Framework for Real-Time Tracing of ROS 2", IEEE RA-L 7(3):6511–6518, 2022（arXiv:2201.00393）。摘要给出：启用全部 ROS 2 instrumentation 时，端到端消息延迟平均增加 **0.0033 ms（约 3.3 µs）**。
- **LTTng-UST 单 tracepoint 开销**：ros2_tracing README 引用 Gebai & Dagenais（ACM CSUR）的表 6，平均 **158 ns / tracepoint**。这个数字来自 x86 实验平台，ARM64 / Orin 上的数值未核实，需要实测。
- **Humble 注意（已核实，humble README）**：如果使用 ROS 2 二进制包，需要把 ros2_tracing 克隆到工作空间并编译 `tracetools` 才能启用 tracepoints；用 `ros2 run tracetools status` 检查。内核追踪要装 `lttng-modules-dkms`。在 Jetson L4T 内核上能否编译 lttng-modules 未核实，建议只用用户态追踪。
- **用途**：离线测量回调、执行器、端到端延迟（指令出口周期抖动、感知 → 指令链路延迟）；不适合常开做线上监控（推断）。CARET（tier4，`caret_trace` 0.5.0 在 Humble rosdistro 中，但 arm64 deb 列表里没看到）是基于 tracing 的端到端延迟分析框架，可以作为分析层备选。
- **何时不应替代自研**：自研的结构化事件日志（业务语义：任务、恢复、permit 变化）不能由 tracing 替代。tracing 只回答"慢在哪"，回答不了"为什么停"。

### B10.2 rosbag2 快照 / 滚动录制（Humble 现状，已读源码）

- **`ros2 bag record --snapshot-mode` 在 Humble 中存在**（humble 分支 `ros2bag/verb/record.py`）："Messages will not be written to the bagfile until the "/rosbag2_recorder/snapshot" service is called."
  - 实现（`sequential_writer.cpp` humble）：snapshot 模式要求 `--max-cache-size > 0`，否则抛异常。它使用 `CircularMessageCache(max_cache_size)`，**按字节**限定环形缓冲。`take_snapshot()` 会把缓冲落盘，然后 `split_bagfile()`。服务名是 `~/snapshot`（`rosbag2_interfaces/srv/Snapshot`）。
  - 缓冲是双缓冲（producer / consumer 各一个 `max_cache_size`），**内存峰值约为 2× 设定值**。README 原话："in pessimistic case up to twice the parameter value of memory is needed"。
  - **Humble 缺失（与 rolling 对比，已核实）**：没有 `--max-cache-duration`（按时长限定快照窗口），没有 `--max-bag-files`（按文件数滚动删除）。→ 在 Humble 上，"保留最近 N 分钟"只能换算成字节近似；"连续分段录制 + 自动删除最旧文件"需要外部清理脚本（推断）。
  - MCAP 存储插件 `rosbag2_storage_mcap` 0.15.17 在 Humble 有 arm64 deb。
- **两种黑匣子架构（推断）**：
  - A. **内存快照**：`--snapshot-mode` 加事件触发（故障锁存、恢复预算耗尽、人工标记时由 agent 调用服务）。优点是不磨损闪存，缺点是断电丢失。
  - B. **磁盘滚动**：连续分段录制（`--max-bag-duration`，例如 60 s）+ 外部守护按配额删除最旧分段，事件发生时把对应分段"钉住"并上传。优点是断电后仍有数据，缺点是持续 IO 和闪存磨损。
  - 建议两者结合：高频大数据（点云、图像）用 A；低频关键数据（指令、permit、状态、诊断、定位）用 B，常开。
- **备选**：
  - ros2_medkit：故障触发快照 + bag，评估中。
  - Foxglove：MCAP 生态加远程查看。foxglove_bridge 开源，桌面和云端应用是商业产品，在数据合规上需要评估。
- **开销实验**：见推荐部分 B10-E1。

### B10.3 结构化事件日志与版本指纹

- **结构化事件日志（推断，自研为主）**：
  - 每个事件是一行 JSON，包含 `ts_mono / ts_wall / boot_id / epoch / fault_class / state_from→to / action / budget_left / bag_snapshot_id / version_fingerprint`。
  - 写入 journald（systemd 结构化字段）或本地滚动文件，再异步上报 site server。
  - ROS 的 rcl_logging（spdlog）只适合人读的调试日志。`rcl_logging_syslog` 在 Humble rosdistro 中只有源码条目，没有 release。
- **版本指纹**：
  - 构建时嵌入 git SHA 和 dirty 标记（每个仓库）、`dpkg -l` 中 ros-humble-* 的清单哈希、参数文件 / BT XML / 地图 / 模型文件哈希、厂商 SDK 与固件版本、L4T 版本（`/etc/nv_tegra_release`）。
  - 启动时以 transient_local 话题发布，同时写入每个 bag 的元数据或首条消息，并上报 site server。
- **SBOM**：
  - 对 rootfs 或容器镜像用 syft（https://github.com/anchore/syft ，Apache-2.0，v1.57.2）生成 SPDX / CycloneDX。
  - Python 依赖用 cyclonedx-python（v9.0.2）。
  - colcon 工作空间本身没有 SBOM 生成器（未发现），需要用 `package.xml` 加 git 信息自行拼装。

### B10.4 A/B（双槽）部署与回滚

- **Jetson 原生（OS / BSP 层）**：
  - **Image-based OTA**（Jetson Linux r36.x 文档 https://docs.nvidia.com/jetson/archives/r36.4/DeveloperGuide/SD/SoftwarePackagesAndTheUpdateMechanism.html ）：按分区写入预生成镜像；支持跨分区布局变化（文档列出 35.5.0 → 36.4.0）；在主机生成 `ota_payload_package.tar.gz`，在设备上执行 `nv_ota_start.sh`。断电后进入 recovery kernel 继续更新；`OTA_MAX_RETRY_COUNT` 默认 0；失败日志在 `/ota_logs/`。**该页面没有描述"回滚到旧镜像"**。支持 AGX Orin、Orin NX、Orin Nano。
  - **Rootfs A/B**（r36.x RootFileSystem 文档，例如 https://docs.nvidia.com/jetson/archives/r36.4/DeveloperGuide/SD/RootFileSystem.html ）：刷机时设置 `ROOTFS_AB=1`、`ROOTFS_RETRY_COUNT_MAX`（0–3）；连续启动失败达到次数后切换到另一槽；用 `nvbootctrl -t rootfs dump-slots-info / set-active-boot-slot` 查看和切换。
  - **社区报告（非官方，未核实）**：r36.5.0 / JetPack 6.2.2 上出现过断电后意外切槽；也有人反映"只有 APP 分区损坏到无法挂载时才会切换"。这说明**rootfs A/B 只保证"能启动"，不保证"应用健康"**。
  - Bootloader A/B 和 capsule 更新的细节本次未取得原文，未核实。
- **通用 A/B 框架**：
  - RAUC（https://rauc.io ，LGPL-2.1）、SWUpdate（https://sbabic.github.io/swupdate/ ，GPL-2.0）、OSTree（https://ostreedev.github.io/ostree/ ，LGPL-2.0）、Mender（https://docs.mender.io ，client Apache-2.0）。
  - Tegra 支持主要通过 Yocto 层：OE4T/meta-tegra（MIT，有 `master-l4t-r38.x` 等分支）、meta-mender-community 中的 `meta-mender-tegra`。**在 Ubuntu / JetPack 镜像上直接套用的可行性未核实**；mender-convert 对 Jetson 的支持未核实。
  - 局限：都需要定制分区布局与引导集成。和 NVIDIA 自己的 OTA / A/B 机制并存时容易冲突。
- **建议分层（推断）**：
  - **OS / BSP 层**：沿用 NVIDIA image-based OTA + rootfs A/B，低频更新。
  - **应用层（ROS 工作空间、agent、参数、BT、地图、模型）**：自研"版本目录 + 原子符号链接切换"，或容器镜像标签切换。新版本启动后经过**部署自检**（见下）和观察窗口才"提交"（commit），失败或超时就自动回滚到上一个已提交版本。这一层更新频繁，必须快速可回滚，不需要整盘 A/B。
  - Mender 的 update module（应用级）或 OSTree 可以作为应用层的产品化替代，在 fleet 规模扩大后评估。
- **何时不应替代自研**：如果现有部署脚本已经实现"版本目录 + 自检 + 回滚"，没有必要引入 RAUC / Mender 做整盘 A/B 来替代。整盘方案的价值在 OS / BSP 层。

### B10.5 机器人 CI 与真实 bag 回归

- **launch_testing（1.0.16）/ ros_testing（0.4.0）**：启动被测节点组，在 active test 中断言话题输出，在 post-shutdown test 中断言退出码。Humble 二进制已核实。
- **replay_testing（Polymath Robotics，0.0.4，Humble arm64 deb 已核实，https://github.com/polymathrobotics/replay_testing ）**：用 MCAP 回放驱动被测节点，自动录制输出；三阶段装饰器（fixtures → run → analyze），支持参数扫描、CMake `add_replay_test()` 接入 `colcon test`，输出 xunit。项目早期（0.0.x，30 stars）。
- **CI 编排**：ros-tooling/action-ros-ci（0.4.8，2026-05-15）、ros-industrial/industrial_ci。
- **回放回归的公平性要点（推断）**：
  - 用 `--clock` 加 `use_sim_time`。
  - 被测节点的输入必须**只**来自 bag，从 bag 中剔除被测节点的原输出话题。
  - 断言用容差或统计量（例如 p95 横向误差、指令出口的零速覆盖率），不做逐条精确比较。
  - 回放倍速 ≤1，避免掩盖时序问题。
  - 在 ARM64 runner（或 Orin 实机夜间作业）上至少跑一次，因为 x86 与 ARM 的浮点和时序差异会导致回归结果不同。
  - 安全链的回归用例要包含"注入故障后的 bag"（用 B09 的注入器生成），而不只用正常巡逻 bag。
- **部署自检（deployment self-check，推断）**：开机或部署后、permit 允许运动之前跑一组只读检查：
  - 版本指纹一致（与 site server 下发清单比对）。
  - 关键节点都处于 active，且 diagnostics 无 ERROR / STALE。
  - 传感器话题频率在阈值内（可以用 greenwave_monitor）。
  - TF 树完整。
  - 磁盘余量和 `/dev/shm` 余量。
  - 时钟同步（chrony offset）。
  - 厂商 SDK 连接正常，控制权归属正确，epoch 已初始化。
  - 指令看门狗自测：发送一条带过期 stamp 的指令，确认被拒绝。
  - 任一项失败都保持不可运动，并上报。

---

## 推荐（按 B07–B10）

优先级：**P0** = 安全或数据缺口，应尽快做；**P1** = 显著提升可靠性；**P2** = 有余力再做。

### B07 自主恢复

| 类别 | 内容 | 优先级 |
|---|---|---|
| 保留自研 | 恢复调度器、故障分类表、**持久化尝试记忆与预算**、人工升级流程（这些开源框架都不提供） | — |
| 保留自研 | 恢复动作的授权仍走 permit 链；BT 或 FSM 只读 permit 状态 | — |
| 调整 Nav2 | Nav2 Humble 外层 `RecoveryNode(6)` 降到 0–1；禁用或限制 BackUp / Spin（要按地形判断）；**不用 Humble AssistedTeleop 做远程接管**（没有输入超时） | P0 |
| 新增 | 因为 Humble Nav2 没有 error_code，在 agent 里建"故障分类器"，输入来自 diagnostics、TF、定位置信度和厂商状态 | P1 |
| 可选采用 | 如需表达层：Python agent 用 py_trees（2.6.0）表达恢复子流程，挂在现有调度器下；不引入 BT.CPP v4 到 Nav2 同进程 | P2 |
| 借鉴 | FlexBE 的"转移需要的自主等级"和 Spot Prompt 的"选项式答复"，作为人工升级接口的规格 | P1 |

**最小验证实验**：
- **B07-E1 预算守恒**：仿真中构造 4 类卡困场景，各 20 次。断言：每个目标、每个位置、每个班次的尝试次数从不超过预算；预算耗尽 100% 进入"停止 + 上报 + 等人工"；重启 agent 后计数不清零。
- **B07-E2 分类正确率**：同一场景用 B09 注入器制造 8 类故障，统计分类器的混淆矩阵和进入正确恢复分支的时延。
- **B07-E3 Nav2 默认 vs 精简 BT**：在四足仿真模型上比较恢复成功率、无效或危险动作次数（坡面附近倒车）。

### B08 运动安全

| 类别 | 内容 | 优先级 |
|---|---|---|
| 保留自研（不可替代） | permit / 仲裁 / 锁存链；单一运动出口；人工复位语义 | — |
| 新增 | **指令信封** `(epoch, seq, stamp, ttl)` 与出口的陈旧拒绝；厂商 App 抢占、SDK 重连、E-Stop 时令 epoch+1 并锁存（参照 Spot lease / epoch） | P0 |
| 新增 | 出口级**指令看门狗**（沉默超过 T 就进入受控停止），独立于上游任何组件；与 systemd watchdog 绑定（出口进程卡死就重启，并保持停止） | P0 |
| 新增 | site server 远程停止的**两级超时**（软停 → 断动力，若厂商支持），参照 Spot E-Stop 的 timeout / cut_power_timeout | P1 |
| 采用（有条件） | Nav2 collision_monitor（Humble）作为串联的额外一级，放在 smoother **下游**、看门狗上游；**必须外包"数据源陈旧即 STOP"**（原生是 fail-open）；升级到新版时屏蔽 `~/toggle` | P1 |
| 采用 | velocity_smoother 只在 Nav2 内部链使用；停止语义不依赖它（它停止后停发） | P2 |
| 新增（可选） | 解析式 CBF **纯缩放**限速器（s∈[0,1]），用离线 HJ 或制动距离校核参数 | P2 |
| 文档 | 明确声明 Orin 上所有软件防线都不是"安全功能"；真正的安全停止依赖厂商控制器或独立硬件；用 ISO 13482 / 3691-4 / 13849-1 的术语建立风险评估表 | P1 |

**最小验证实验**：
- **B08-E1 陈旧指令拒绝**：用 ros2_fault_injection 的 twist `stale_replay_enabled` 和 delay_ms，或自写注入器，注入延迟 / 重放 / 乱序 / 旧 epoch 指令。断言出口 100% 拒绝，厂商侧实测速度在 ttl 加控制周期内归零。
- **B08-E2 控制权抢占**：实机（低速、空旷）上用厂商 App 抢占，再交还控制权。断言 epoch 递增、自研侧没有自动夺回、交还后保持不可运动直到人工复位。
- **B08-E3 collision monitor fail-open 验证**：回放中让 scan 停发。原生 Humble CM 预期放行（作为"红灯基线"），加外层健康包装后预期 STOP；同时在 Orin 上测 CM 单帧 p99。
- **B08-E4 停止距离表**：在不同速度、地面和坡度下测量从 STOP 发出到静止的距离和时间，作为区域尺寸和 CBF 参数的唯一依据；HJ 或解析模型只做交叉校核。

### B09 鲁棒性

| 类别 | 内容 | 优先级 |
|---|---|---|
| 保留自研 | 降级阶梯与回升规则（在 permit 链里） | — |
| 采用 | systemd 托管关键进程：`WatchdogSec` 加上在**工作循环内**喂狗、`Restart=on-failure`、`StartLimitBurst`（重启预算）、`OnFailure=` 上报；launch respawn 只用于非关键节点（Humble 无次数上限） | P0 |
| 调整 | nav2_lifecycle_manager 的 bond 断开要视为锁存故障；agent 不因 Nav2 "自动 startup 回到 active" 就恢复任务（可以评估 `attempt_respawn_reconnection=false`） | P0 |
| 采用 | diagnostics（updater + aggregator）作为统一健康数据层；greenwave_monitor 做传感器话题频率 / 延迟检测 | P1 |
| 评估 | graph_monitor（整图健康）、ros2_medkit（故障模型 + 快照），先旁路运行，不接入决策 | P2 |
| 保持 | 机内 RMW 不切换（Fast DDS 或 Cyclone）；robot↔site 用应用层协议（心跳 / 序号 / epoch），不跨机走 DDS；rmw_zenoh 只在确需跨机 ROS 时评估 | P1 |
| 新增 | 故障注入工具链（进程 / 网络 / 资源 / 时间 / 话题五类），在 CI 夜间作业和实机周测中运行 | P0 |

**最小验证实验**：
- **B09-E1 故障注入矩阵**（核心）。行是故障，列是期望行为：

| 故障 | 注入方式 | 期望检测者 | 检测时限 | 期望状态 | 恢复 / 升级 |
|---|---|---|---|---|---|
| 传感器停发 | injector drop=1.0 / 停驱动 | greenwave / 自研健康检查 | ≤ 2× 周期 + 余量 | 限速或停止 | 恢复后需条件回升 |
| 传感器延迟 | delay_ms | TimeStampStatus | 同上 | 同上 | 同上 |
| 定位跳变 | odom / TF bias 阶跃 | 自研一致性检查 | ≤ 1 s | 停止 | 预算内重定位 → 超预算上报 |
| 指令重放 / 陈旧 | twist stale_replay / delay | 运动出口 | ≤ ttl | 拒绝 + 停止 | 无需人工（若上游恢复且 epoch 未变） |
| 关键进程崩溃 | kill -9 | systemd / bond | ≤ WatchdogSec / bond_timeout | 停止 + 锁存 | 重启后需复位 |
| 关键进程挂起 | kill -STOP | systemd watchdog / bond | 同上 | 同上 | 同上（**respawn 检测不到，必须用这一项验证**） |
| fleet 链路断开 | netem loss 100% / link down | 心跳 | ≤ 心跳超时 | 按策略继续巡逻或就地停 | 上报队列在恢复后补发 |
| 厂商链路断开 | 厂商网卡 netem | 运动出口 / 厂商侧 | 厂商定义 | 厂商侧停止 | 需复位 |
| App 抢占 | 厂商 App | epoch 机制 | 即时 | 让出 + 锁存 | 人工复位 |
| 时钟跳变 | `date -s` ±10 s | 各超时逻辑 | — | 不得误放行或误停滞 | — |
| 磁盘满 | fallocate | 自检 / diagnostics | ≤ 1 min | 停止录制但不影响运动安全 | 上报 |
| CPU 饥饿 | stress-ng / CPUQuota | 出口周期抖动监测 | — | 出口周期 p99 达标，或进入停止 | — |

  通过判据：故障后超过 X ms 无运动；无自动恢复绕过 permit；每次都有事件日志和快照 ID。
- **B09-E2 浸泡**：72 h 仿真 + 8 h 实机，每 30 min 随机注入一项轻量故障。监控 RSS / fd / 线程 / `/dev/shm` / 磁盘 / 温度 / 频率漂移，判据为零单调增长、零计划外重启。
- **B09-E3 ros2_fault_injection Humble 可用性**：只在工作空间源码编译，验证 8 种 injector 在 Humble 能否编译运行；不可用就按其代理思路自写。

### B10 可观测性与部署

| 类别 | 内容 | 优先级 |
|---|---|---|
| 保留自研 | 结构化事件日志（业务语义）、site server 上报协议、应用层版本目录与回滚 | — |
| 采用 | rosbag2 Humble `--snapshot-mode`（按字节的环形缓冲，服务触发）+ MCAP 存储，作为高频数据黑匣子；低频关键话题用分段连续录制，配合外部配额清理（Humble 没有 `--max-bag-files`） | P0 |
| 新增 | 版本指纹（git SHA / 包清单 / 参数 / BT / 地图 / 模型哈希 / 厂商固件 / L4T），启动时发布、写入 bag 和上报；SBOM 用 syft 生成 | P1 |
| 新增 | 部署自检清单（见 B10.5），作为 permit 链"允许运动"的前置条件 | P0 |
| 采用 | OS 层沿用 Jetson image-based OTA + `ROOTFS_AB=1`；应用层"自检通过才提交，否则自动回滚" | P1 |
| 采用 | launch_testing + replay_testing（或自写同类框架）做真实 bag 回归，包含故障注入 bag；至少有一个 ARM64 执行环境 | P1 |
| 按需 | ros2_tracing：在 overlay 中编译 tracetools，仅用于专项延迟分析，不常开 | P2 |
| 评估 | RAUC / Mender / OSTree 只在需要统一 OS+应用产品化 OTA 时评估；Foxglove 远程查看要先评估数据合规 | P2 |

**最小验证实验**：
- **B10-E1 Orin 上的滚动录制开销**（核心）：
  - 配置矩阵：{仅低频关键话题, +相机压缩图, +点云} × {snapshot 缓冲 256 MB / 1 GB} × {sqlite3 / MCAP} × {无压缩 / zstd}。
  - 指标：recorder 进程 CPU%（pidstat）、RSS（预期约 2× 缓冲）、系统级 CPU 和温度（tegrastats）、**运动出口周期 p50 / p99 抖动**和感知 → 指令端到端延迟（有录制 vs 无录制），录制丢消息数（对比发布计数）、快照触发到文件关闭的耗时和期间的 IO 峰值（iostat），闪存写入量 / 天。
  - 判据：出口周期 p99 增量 < 预设阈值（例如 1 ms，待定）；没有安全相关话题丢失。
- **B10-E2 tracing 开销复现**：在 Orin 上用 ros2_tracing 用户态 tracepoints 测"追踪开 / 关"时的出口周期与端到端延迟，与论文的 3.3 µs / 消息、158 ns / tracepoint 对比（预期 ARM 数值不同，以实测为准）。
- **B10-E3 回滚演练**：
  - 应用层：故意部署一个自检失败的版本，断言自动回滚到上一个已提交版本，并且整个过程 permit 不允许运动。
  - OS 层：在 `ROOTFS_AB=1` 开发板上模拟启动失败（损坏 APP 槽，或让 init 失败），验证切槽行为与 `ROOTFS_RETRY_COUNT_MAX`；同时做 10 次随机断电，统计意外切槽（对照社区报告）。
- **B10-E4 回放回归公平性**：同一 bag 在 x86 CI 与 Orin 上各跑 10 次，测量指标方差，以此确定断言容差。

---

## 未核实清单（汇总）

- BT.CPP v3 / v4 同进程冲突（推断，未实测）；Groot2 授权条款。
- FlexBE UI（flexbe_app / flexbe_webui）在 Humble 上的可用性；smach_viewer 的 ROS 2 状态。
- Spot Mission Service 中 Retry 上限与 Prompt 超时；`severity_in_blackboard` 与 "return to dock and try again later" 只来自二手搜索摘要；Spot 速度指令 `end_time` 机制（凭记忆）。
- Cobalt Robotics 当前的升级流程（只有 2017 年报道）；OTTO / Clearpath 公开安全说明原文（本次未取得）。
- IEC 61508 版本细节；ISO/TS 15066 是否已撤销；ISO 13482 修订版的发布时间；SSM 公式的具体形式。
- Nav2 新版 bringup 中 collision monitor 与 smoother 的推荐顺序。
- Fast DDS `/dev/shm` 残留的清理命令和文档路径；Cyclone 许可证（EPL-2.0 / EDL-1.0，凭记忆）；rmw_zenoh 在 Humble 上的 SHM 支持与成熟度。
- ros2_fault_injection 在 Humble 上的兼容性；JAX 在 Orin（aarch64 + CUDA）上的支持。
- Orin 硬件看门狗与 systemd `RuntimeWatchdogSec` 的配合；L4T 内核能否编译 lttng-modules。
- Jetson bootloader A/B 与 capsule 更新细节；mender-convert 或 meta-mender-tegra 对 JetPack 6 / Ubuntu 镜像的适用性；社区报告的意外切槽问题。
- caret_trace 的 Humble arm64 deb（rosdistro 里有，arm64 索引里没看到）。

## 主要来源

- rosdistro Humble：https://github.com/ros/rosdistro/blob/master/humble/distribution.yaml
- ROS arm64 包索引：http://packages.ros.org/ros2/ubuntu/dists/jammy/main/binary-arm64/
- Nav2（humble 分支源码）：https://github.com/ros-navigation/navigation2/tree/humble （nav2_collision_monitor、nav2_velocity_smoother、nav2_lifecycle_manager、nav2_bt_navigator、nav2_behaviors、nav2_msgs）
- Nav2 迁移指南（AssistedTeleop 超时）：https://docs.nav2.org/rolling/configuration_and_development/migration_guides/Lyrical/
- rosbag2（humble 分支）：https://github.com/ros2/rosbag2/tree/humble
- launch（respawn）：https://github.com/ros2/launch
- BehaviorTree.CPP：https://github.com/BehaviorTree/BehaviorTree.CPP ；BehaviorTree.ROS2：https://github.com/BehaviorTree/BehaviorTree.ROS2
- py_trees：https://github.com/splintered-reality/py_trees ；py_trees_ros：https://github.com/splintered-reality/py_trees_ros
- SMACH：https://github.com/ros/executive_smach ；FlexBE：https://github.com/flexbe/flexbe_behavior_engine ；YASMIN：https://github.com/uleroboticsgroup/yasmin
- Spot SDK 文档：https://dev.bostondynamics.com/docs/concepts/lease_service ；https://dev.bostondynamics.com/docs/concepts/estop_service ；https://dev.bostondynamics.com/docs/concepts/autonomy/missions_service ；https://dev.bostondynamics.com/docs/concepts/faults ；estop.proto：https://github.com/boston-dynamics/spot-sdk/blob/master/protos/bosdyn/api/estop.proto
- Cobalt：https://spectrum.ieee.org/cobalt-robotics-introduces-mobile-security-robot ；https://www.technologyreview.com/2017/03/01/5375/security-robots-get-a-designer-makeover/
- CBFkit：https://github.com/bardhh/cbfkit ；hj_reachability：https://github.com/StanfordASL/hj_reachability ；OptimizedDP：https://github.com/SFU-MARS/optimized_dp ；helperOC：https://github.com/HJReachability/helperOC
- 标准页：ISO 13482 https://www.iso.org/standard/53820.html ；ISO 3691-4:2023 https://www.iso.org/standard/83545.html ；ISO 13849-1:2023 https://www.iso.org/standard/73481.html ；ISO 10218-2:2025 https://www.iso.org/standard/73934.html ；TS 15066 与 10218-2:2025 关系的综述：https://www.arxiv.org/pdf/2602.17822
- ros2_tracing：https://github.com/ros2/ros2_tracing ；论文：https://arxiv.org/abs/2201.00393
- diagnostics：https://github.com/ros/diagnostics ；greenwave_monitor：https://github.com/NVIDIA-ISAAC-ROS/greenwave_monitor ；graph_monitor：https://github.com/ros-tooling/graph-monitor ；ros2_medkit：https://github.com/selfpatch/ros2_medkit ；system_modes：https://github.com/micro-ROS/system_modes
- rmw_zenoh：https://github.com/ros2/rmw_zenoh/tree/humble
- ros2_fault_injection：https://github.com/reeceholland/ros2_fault_injection ；topic_tools：https://github.com/ros-tooling/topic_tools
- systemd：https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html ；https://www.freedesktop.org/software/systemd/man/latest/sd_notify.html
- Jetson OTA：https://docs.nvidia.com/jetson/archives/r36.4/DeveloperGuide/SD/SoftwarePackagesAndTheUpdateMechanism.html ；Rootfs：https://docs.nvidia.com/jetson/archives/r36.4/DeveloperGuide/SD/RootFileSystem.html ；社区帖：https://forums.developer.nvidia.com/t/orin-rootfs-a-b-issue-caused-by-unexpected-power-loss/382841
- RAUC：https://github.com/rauc/rauc ；SWUpdate：https://github.com/sbabic/swupdate ；OSTree：https://github.com/ostreedev/ostree ；Mender：https://github.com/mendersoftware/mender ；meta-tegra：https://github.com/OE4T/meta-tegra ；meta-mender-community：https://github.com/mendersoftware/meta-mender-community
- syft：https://github.com/anchore/syft ；cyclonedx-python：https://github.com/CycloneDX/cyclonedx-python
- foxglove-sdk（含 foxglove_bridge）：https://github.com/foxglove/foxglove-sdk ；MCAP：https://github.com/foxglove/mcap
- replay_testing：https://github.com/polymathrobotics/replay_testing ；action-ros-ci：https://github.com/ros-tooling/action-ros-ci ；industrial_ci：https://github.com/ros-industrial/industrial_ci
