# 三维定位 P0 第 4 轮最终独立复测（2026-12-11）

判读规则见 `p3d-prereg.md` §7（`e2656769`，写在任何第 4 轮运行之前）。

## 0. 固定版本与边界

| 项 | 值 |
|---|---|
| 被测 DEV | `d3d-p0-r4-20261211@8a0d0610`（研究线只读分离工作树 `/media/liang/E/navbench-wt/p3d-dev4`，每次运行后 `git status --porcelain --ignored` = 0 行） |
| DEV 报告 | `2a9b6ca7` |
| 上轮 RES | `9513ffdd`；预注册 §6 `5e1fb368`、§7 `e2656769` |
| 原脚本 | `v2_retest_engine.py`（原样）、`v2_retest_agent.py`（原样跑一次，再由研究线自写适配 → `v4_retest_agent.py`） |
| 本轮核对脚本（`r4-check`） | `v4_checks_engine.py`、`v4_checks_runtime.py`、`v4_checks_agent.py` |
| `bbs_cli2` | 与第 3 轮相同（研究线自编，sha256 `c10d8628…`；DEV 本轮没改 `native/`） |
| 输出 | `runs/navigation-benchmark/p3d/v4/`（不进 git） |

**执行边界**：
- 每次运行都单独 `systemd-run --user --scope`，MemoryMax 3G、MemorySwapMax 0、`taskset 4-7`。开工时可用内存 22 GiB，PSI full 0。
- 没跑固定样本回归，没碰 Orin、机器人，没改 DEV，没合并，没部署。

**层级**：
- `engine`：真实 `U3Engine`，合成真值。
- `component`：真实类，桩提供者。
- `runtime-component`：真实 `AgentRuntime` + 真实 `BridgeLocalizer` + 仿真机器人和定位器，经本机桥。
  - 影子提供者是只记录的替身。
  - 测试替身沿用 DEV 测试 `conftest.py`，逐项记在输出里：核对一律通过、误差界和余量用测试值、`REQUIRE_SRC_PROOF = False`。
  - **不是生产链。**
- `function`：直接调函数。

## 1. 原脚本与 DEV 适配核对（任务 1）

**原脚本原样跑在 r4 上**：
- 引擎侧：29 条，判定与 DEV 证据 `res-v2-engine-on-r4.jsonl` **逐条一致**。
- 代理侧：在 `_renew` 处崩溃（`SimpleNamespace` 没有 `_sh_drop`）。
- 在这之前，`predict` 没收到必填的 `odom_health`，所有预测都被拒绝，原脚本自动判定出了一条假 CONFIRMED。

**研究线自写的适配**（`v4_retest_agent.py`），逐条对照 DEV 的 `res-script-adapter.diff`：

| 适配 | DEV | RES | 差异 |
|---|---|---|---|
| A1 桩缺方法回落到真实 `AgentRuntime` | 有 | 同。实际只回落了 `_sh_drop`，已记在输出里 | 无 |
| A2 `predict` 的 `odom_health` | 默认注入 `VALID` | 分三种模式：<br>• `inject`（同 DEV）；<br>• `sim_source`：真实 `BridgeLocalizer` 喂源端时间戳和 frame_id；<br>• `d1max_read`：真实 `BridgeLocalizer` 按 D1 Max 现状喂，只有读取时刻 | **DEV 的注入改变了原反例的前提**，见下表 |
| A3 失锁用例 `_anchor_now` 指向同一定位器 | 有 | 同。核对过源码：真实运行时 `_anchor_now()` 返回的就是 `parts.nav.anchor` | 无 |

**同一批原用例，三种里程模式的结果**：

| 原用例 | DEV（注入） | inject | sim_source | d1max_read |
|---|---|---|---|---|
| `loss_clears_trusted` | MEETS | MEETS | MEETS | 锚点**保留**，但 plan = global（里程连续性 UNKNOWN） |
| `prior_rejection:predict` | MEETS | MEETS | MEETS | 一律不预测（安全侧；原脚本自动判成 CONFIRMED，属于误判） |
| `prior_rejection:renew_rejected` | MEETS | MEETS | MEETS | MEETS |
| `frozen_odom_segment` | MEETS | MEETS | MEETS | MEETS |
| 其余 15 条 | 与 DEV 一致 | 一致 | 一致 | 一致 |

**结论**：
- 注入 VALID 后得到的「失锁后走 Local」，只在里程带源端时间时成立。按 D1 Max 现状，失锁后影子只能走全局。这与 DEV §5.1 的自报一致，记为 **MEETS_SIM_ONLY**。
- 原 `frozen_odom_segment` 在 DEV 适配下判 MEETS，靠的是「没有时间戳 → UNKNOWN」，**不是**冻结检测本身起了作用。冻结检测另外单独验证，见 §2 第 3 项。

## 2. 12 项确认缺陷逐项

| # | 缺陷 | 判定 | 证据 |
|---|---|---|---|
| 1 | 短暂失锁就清空锚点 | **CLOSED**（锚点保留）／Local 可达性 **MEETS_SIM_ONLY** | runtime-component，两种里程模式都测了：<br>• `lost` 后 `void_kind = lost`，锚点保留，`current = False`，`kept = True`；<br>• 运动许可为空，会话撤销，**许可没有因为保留锚点而延长**。<br>恢复阶段：<br>• sim_source：有 1 条 `commit_wait/local/recovery_local`，窗口来自锚点 + 里程，会话恢复；<br>• d1max_read：只有 `recovery_global`。<br>**另见新缺陷 N1**：worker 延迟到秒级时，恢复阶段这条 local 查询也会被丢掉 |
| 2 | 重新核对判错，锚点不清 | **CLOSED** | 三种模式下，`renew_rejected` 后锚点都作废。<br>小风险：核验失败且候选落在锚点窗口里时，「作废锚点」要求里程健康为 VALID；UNKNOWN 时锚点保留（`v4_checks_agent` 用例 e）。好在 UNKNOWN 时本来也不预测，现阶段没有后果 |
| 3 | 冻结里程照样预测 | **CLOSED**（时间戳冻结）＋**残余 RISK** | 真实 `BridgeLocalizer`：<br>• 源端时间戳停 2 s → INVALID，不预测；<br>• D1 Max 读取时刻 → UNKNOWN，不预测。<br>**残余**：时间戳在走、里程数值卡住、车实际走了 1.0 m → 判 VALID，预测偏 **1.0 m（约 3.3 σ）**。<br>另外，`frame_id` 在 D1 Max / 仿真适配器里是常量 `"odom"`，只能区分坐标系，区分不了「同一路里程实例」 |
| 4 | 核验阶段影子以候选自开窗口 | **CLOSED（运行时）** | runtime-component 跟踪：核验阶段只发 `global/disambiguation` 和 `consistency`，都没有窗口；恢复阶段的 local 查询都不在核验阶段。<br>引擎侧原用例 MEETS，但原因是 `capture_physical UNKNOWN` 挡掉了种子。补上原生采集身份后（`v4_checks_engine` e1），以错锚点 (132, 4) 为中心的局部窗口给出 **usable = True + 种子**，偏差 8.0 m，`uniqueness = window_only`。这是 DEV 自报的 B3 残余：锚点本身来自生产误接受时，局部恢复会再次「找到」同一个错位置。<br>**另见 N1**：核验阶段的消歧查询在常见时序下根本没被执行 |
| 5 | 排队时间不计入截止 | **MEETS** | `queue_time`：截止是 offer 后 1.95 s，不超过 2 s 预算 |
| 6 | 各阶段各自重建预算 | **MEETS** | component：同一尝试只有 1 个截止，第三阶段不再发出。<br>runtime-component：所有运行里，每个 `attempt_id` 都只有 1 个截止 |
| 7 | 探针间隔里的竞态 | **MEETS** | `probe_race`：收结果时同步核身份 → `identity_changed_at_accept`，代次 +1 |
| 8 | 代理清单缓存 | **MEETS** | 每次都重新读清单 |
| 9 | 快照损坏后照样复用 | **MEETS** | 完好的快照再加载 → `reused = True`。<br>stat 不变、内容被改 → `reused = False`，从源目录重建，摘要对得上，耗时 0.013 s |
| 10 | L 不可用时 S 顶上 | **MEETS** | 客户端 `no_result`、没有位姿；S 只进 `S_diagnostic` |
| 11 | 证据 UNKNOWN 仍接受 | **MEETS** | 引擎写出工程结论的卡点（blockers），客户端再逐项核一遍。<br>现场后果是**一条可用结论都没有**，DEV 已自报（原生采集身份缺失） |
| 12 | T5 窗口模式被计为搜完 | **MEETS** | 局部查询登记为 `search.config = local_eng/v2`，`applicable = [T3]`，T5 记 SKIPPED（`window_sufficiency_unproven`），`config_prev` 保留了旧配置的失败。<br>全局查询照旧是 T1 / T3 / T5。<br>T5 没有计入局部完整性分母 |

**被核位姿与里程时刻（任务 5）**，两种情形分开报：
- **函数级直接构造错时锚点**（原用例 `trusted_time_mismatch`）：仍是 RISK，偏差 0.86 σ / 2.29 σ。这符合预期：输入本身就是错的。
- **运行时生成的锚点**（`v4_checks_runtime --move-during-verify 0.8`，sim_source，核对替身）：
  - 在运行时核对期间把车移动 0.8 m；
  - 锚点取的是被核那一帧的位姿 (0, 0) 和那一帧配上的里程 (0, 0)，不是核完时的里程 0.8；
  - 之后的预测是 0.8 m，与仿真真值一致，误差 0.0。
  - 结论：**CLOSED（运行时）**。

## 3. 新确认缺陷

**N1（CONFIRMED，runtime-component）：会话提交清空影子队列，核验阶段的查询被静默丢掉，不留任何记录**

- **机制**：
  - `_loc_commit` 首次提交时调用 `on_identity_change(..., kill=False)`。这一步只保住**正在算**的那一条，但仍会执行 `self._q.clear()`。
  - 被清掉的查询只让 `dropped_gen` 计数加一，**不写记录行**，也没有归入 `historical_diagnostic`。
  - 核验通过后，下一拍就提交，而核验阶段的查询这时一般还在队列里（采集要等 0.2 s，前面还有 `commit_wait` 查询）。
- **实测**（同一场景，只改替身提供者的延迟）：

| 提供者延迟 | 核验阶段查询：发出 / 写出记录 | `dropped_gen` | 恢复阶段 local 查询被执行 |
|---|---|---|---|
| 0 s（DEV 接线测试的记录者就是这样） | 2 / 4 行（消歧 + 一致性） | 0 | 是 |
| 0.02 s | 2 / **0** | 2 | 是 |
| 1.0 s | 2 / **0**（全程只写出 1 行） | 9 | **否** |

- **后果**：
  - 第 4 项的整改（核验阶段改走全局消歧 + 一致性检查）在实际延迟下**基本拿不到证据**；
  - 第 1 项的局部恢复在秒级 worker 下也可能被丢掉；
  - 所有者要求的「历史诊断独立存档」在这条路径上没有兑现。
- DEV 的接线测试之所以能通过，靠的是 0 延迟替身。
- **建议**（由 DEV 决定实现）：清队列时，被丢掉的条目逐条写一行 `historical_diagnostic`（discard = `dropped_gen`）。另外请评估：同一尝试的核验阶段查询，是否应该在首次提交后照样算完、归档成历史诊断。

**N2（CONFIRMED，导出接口，合成记录上测得）：导出工具把一致性检查和 no_result 都映射成 `reject`，历史行也没有隔离**

- 用 DEV 的 `tools/shadow3d_to_v3b.py` 导出本轮 runtime-component 的影子目录：
  - `consistency` 行（`op = check`，只有描述，没有结论）的 `outcome` 是 `reject`；
  - 所有 `no_result` 行同样是 `reject`。
- 冻结的 v3b 裁判（`shadow_judge.py`）把 `reject` 判为 `OK_REJECT`，等同于影子拒绝了。结果：
  - 一致性检查和全局消歧混在了一起（任务 8）；
  - 「证据不足」被记成了「影子拒绝」。现场受原生采集身份缺失影响，**每一行**都会是这种情况。
- `historical` / `void` 行也照样写进 v3b 的 `shadow.jsonl`。v3b 不读 `evidence_class`，只能把它们当 `OK_NO_RESULT` 计入（任务 6）。
- **建议**：
  - 导出时按 `purpose` 和 `evidence_class` 分文件，只把 `current_run` 的消歧 / 恢复行交给 v3b；
  - `no_result` 映射成「没有结果」，不要映射成 `reject`。
- RES 的 v3b 保持冻结，不改。

## 4. 其余任务

**任务 6：历史诊断隔离**
- 记录层：每行都带 `evidence_class`、`gen_at_done`、`session_at_done`。runtime-component 实测：提交前发出、算完时代次已变的行是 `historical_diagnostic / revoked_gen`。
- 判读层的隔离缺失，见 N2。
- 被丢掉的队列条目没有归档，见 N1。

**任务 7：全链接口**

| 接口 | 结论 |
|---|---|
| prod / base | 有接口（`prod_log`，默认关）。**真实数据 BLOCKED** |
| 身份事件流 | 落盘到 `events/identity_events.*.jsonl`，runtime-component 实测有 `session_commit` / `session_revoked`，带 inflight 和 queued 计数；导出工具也会一并导出。<br>但被清掉的队列条目只有计数，没有逐条记录（N1） |
| 写回监控 | 机制是包住**固定列表**里的入口方法，再看调用栈判断是不是影子发起的。<br>覆盖面是列表决定的，不能证明「其他路径没有写」→ 完整性 **UNKNOWN**。没开监控时导出 `writes = null`，这一点正确 |
| 定位后端周期 | `loc_backend` 按后端报文头时间（秒）记；只对通过去重的帧计数。真实数据 **BLOCKED** |
| 执行端周期 | `exec` 只有接口，**BLOCKED** |
| 代理循环 | 改名为 `agent_loc` / `agent_ctl`，导出时不映射成 v3b 的 `loc` / `ctl`，符合要求 |
| 资源干扰 | **UNKNOWN**（没有真实的影子开 / 关对照） |

**任务 8：Known / Tracking 与全局消歧**
- 运行时用三种 `purpose` 分开：`tracking_check`、`consistency`（`op = check`）、`disambiguation`（全局查询）。
- 引擎实测：以错位置为中心做 `consistency` 检查，只回 `light_check` 描述，没有种子，没有研究门结论，没有工程结论。
- Known / Tracking 由 `NEXWAR_SHADOW3D_TRACK_S` 控制，默认 0 → **WIRED_DEFAULT_OFF**。
- 混同只发生在导出层（N2）。

**仍为 BLOCKED / NOT_RUN 的**：
- 真实全链 Shadow、prod / base 真实记录、执行端周期：BLOCKED；
- Orin：NOT_RUN；
- CAL 标定（`ENG_PARAMS` 等都标着 `calibrated: False`）：NOT_RUN；
- D1 Max 里程源端时间、原生采集身份：BLOCKED（需要硬件 / 旁路负责人）；
- D1 Ultra：UNKNOWN。

## 5. 收口判定（按 §7）

- 原 12 项：
  - 1 项 CLOSED（锚点保留）＋ Local 可达性 MEETS_SIM_ONLY；
  - 第 2、9 项 CLOSED / MEETS；
  - 第 3 项 CLOSED ＋ 残余 RISK；
  - 第 4 项 CLOSED（运行时）；
  - 其余 MEETS。
- **原缺陷没有 STILL_OPEN。**
- 但本轮另外确认了 **N1**（r4 的提交推进代次引入）和 **N2**（导出语义）。
  - N1 直接削弱第 1、4 项的整改在实际时序下的效果，也让「历史诊断独立存档」落空；
  - N2 影响将来的真实全链判读。
  - 两者都是小范围代码改动，不涉及算法。
- **RES 建议**：
  - 原 12 项代码缺陷视为收口；
  - N1、N2 由 DEV 做一次小修，RES 只用本轮的 `v4_checks_runtime.py`（三档延迟）和导出核对复测；
  - 之后结束代码收口，等真实数据源和全链验证。是否这样安排，由所有者决定。

**残余风险（不阻断收口，登记）**：
- B3：锚点来自生产误接受时，局部窗口会再次给出可用的错误种子（DEV 已自报）；
- 里程数值卡住但时间戳在走，判 VALID，预测偏 1.0 m；`frame_id` 是常量，不是里程实例身份；
- 污染锚点要作废时依赖里程健康为 VALID；
- 写回监控的完整性 UNKNOWN。

**本轮内的勘误**：
- 原代理脚本在 r4 上自动判出的 `prior_rejection:predict` CONFIRMED（`d1max_read` 模式及原样运行）是假判定：缺了 `odom_health`，导致包括正常情况在内的所有预测都被拒绝。按安全侧不预测处理。
- `v4_checks_runtime` 第一次 `--move-during-verify` 运行时，移动发生在启动期的核对里，生成锚点的是另一次核对，结论不成立，所以把移动改到 r1 之后再触发，重跑一次。原输出已覆盖，记录在此。
