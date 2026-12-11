# 三维定位 P0 第 3 轮工程整改独立复测 V2（2026-12-11）

判读规则见 `p3d-prereg.md` §6（`5e1fb368`，写在任何复测运行之前）。

## 0. 固定版本与执行边界

| 项 | 值 |
|---|---|
| 被测 DEV 代码 | `d3d-p0-20261211@51c45607`（研究线只读分离工作树 `/media/liang/E/navbench-wt/p3d-dev3`；每次运行后 `git status --porcelain --ignored` 均为 0 行） |
| DEV 报告 | `620112a9`（`docs/三维定位P0-开发线-第3轮正式整改-20261211.md`） |
| RES 前轮 | `e31a70d2`（冻结的 `v1_counterexamples.py`、R05 v3b） |
| 预注册 | `5e1fb368`（§6） |
| 复测脚本 | `research/navbench/p3d/v2_retest_engine.py`（引擎 / 函数侧，`venv-p0`）、`v2_retest_agent.py`（代理侧，`.venv-w74`） |
| `bbs_cli2` | 研究线按 DEV 固定源码（`bbs_cli2.cpp` sha256 `dbba5787…`）在 scratch 自编，库为 `3d_bbs@41529a3`；产物 sha256 `c10d8628…`。没用 DEV 编译产物 |
| 输出 | `runs/navigation-benchmark/p3d/v2/`（不进 git） |

**独立性**：
- `loc3d/3` 请求由研究线按 `protocol.py` 自己构造，D81 摘要用共享契约里的 `tree_sha256` 自己算。没有使用 DEV 的 `loc3dreq.py`，也没有拿 DEV 的移植测试充当验证。
- 代理侧直接驱动真实的 DEV 类和方法：`Shadow3D`、`Loc3DProvider.deadline_for`、`BridgeLocalizer`、`AgentRuntime._loc_revoke` / `_loc_commit` / `_renew` / `_sh_map_identity`（在最小桩 `self` 上做非绑定调用）、`predict`、`classify3`。worker 是桩，所以层级是**组件级，不是生产链**。

**层级标注**：
- `engine`：真实 `U3Engine` 工程模式，合成构造真值；
- `component`：真实类，桩提供者；
- `function`：单个 DEV 函数；
- `source`：源码。

**没有做的**：固定样本回归、Orin、机器人、改 DEV、调阈值、合并、部署、申请窗口，一项都没做。

**资源**：每次 `systemd-run --user --scope`，MemoryMax=3G，MemorySwapMax=0，`taskset 4-7`。开工时可用内存 22 GiB，PSI full 为 0。

**本轮内的判定勘误**（原输出全部保留）：

- 局部 Top-K 用例第一次跑的判定多加了一条「要有种子」，结果有 5 条误判为 STILL_OPEN。实际上这几条里窗内最优解就是真值，种子是因为窗内确实存在歧义才被扣下。已改回 v1 原失败条件（误差为空或大于 0.5 m）重跑（`v2_engine_topk_fix.jsonl`）。
- 「预热期间换图」第一次按脚本判成 CONFIRMED。复核后改判为 RISK，理由见 §4。

## 1. R-V2-01 原缺陷复测（输入、失败条件与 v1 相同，只换请求形状）

| v1 用例 | 第 1 轮 | 本轮 | 观测 |
|---|---|---|---|
| `local_topk_truncation` | CONFIRMED | **CLOSED** | 误差 0.0 m。T1 已跳过；T3 窗内保留 12/12 或 7/7。<br>• 航向半宽 19°（生命周期默认）：找到并给种子；<br>• 航向半宽 180°（等同 v1）：长廊 180° 对称导致 `window_ambiguous` → 升级全局，不给种子 |
| `local_topk_hard` 偏 4.5 m | CONFIRMED | **CLOSED** | 误差 0.0 m。窗内含 124 m 和 132 m 两个同形柱位 → `window_ambiguous` → 升级全局，不给种子 |
| `local_topk_hard` 航向偏 40° | CONFIRMED | **CLOSED**（180°）／不可比（19°） | 航向半宽 19° 时真值航向在窗外，这是设计行为，记 `window_fit_low` 并升级 |
| `local_escape` ×2、`local_outside_radius` | CONFIRMED | **CLOSED** | 6 次运行里报告出的解都在半径内，或者没有报告解；出窗的都丢掉并计数（`window_check`） |
| `deadline_wallclock_forward` | CONFIRMED | **CLOSED** | 全进程墙钟 +300 s，结果 `done` |
| `deadline_wallclock_backward` | CONFIRMED | **CLOSED** | 0.2 s 内 `void timeout`，`forms` 为空，`partial_diag.not_evidence` |
| `t5_hang_overruns_deadline` | CONFIRMED（63 s） | **CLOSED** | 3.0 s 返回 void，子进程已杀，无位姿 |
| `digest_binding` | CONFIRMED | **CLOSED** | 改动 D63 清单外的文件后，D81 摘要变了，D63 没变；旧身份在冷启动 worker 上回 `map_mismatch` |
| `stuck_driver_same_content` | RISK_REPRODUCED | **CLOSED** | 完整性 INCOMPLETE（`content_repeats` 10），物理采集 UNKNOWN |
| `live_lag_not_judged` | RISK_REPRODUCED | **CLOSED** | 没有门槛时 UNKNOWN，门槛 1 s 时 STALE。**但 UNKNOWN 在客户端照样放行，见 §5** |
| `protocol_old_client` | MEETS | **CLOSED** | `u3-shadow/1`、`loc3d/2`、无 schema、坏行、无在线源，全部回 void，循环继续 |
| `shadow_change_without_offer`（v1 原输入：什么信号都没有） | CONFIRMED_COMPONENT | **组件级仍成立** | q1 照常进对照。没有任何信号时本来就不可能发现，闭环要靠运行时钩子 |
| 同上，加运行时钩子（`_switch_map` 的调用方式） | — | **CLOSED** | `revoked_gen` |
| `shadow_ABA_with_offers` | MEETS | **CLOSED** | `revoked_map` |
| `shadow_same_ref_new_digest` | CONFIRMED | **CLOSED** | `revoked_map` |

**DEV 移植测试的保真核对**（`test_loc3d_round3_cx.py`、`test_3dp0r3_cx.py`）：
- 世界、真值、先验、半径、时钟跳变、截止、替身和失败条件都保留了。
- 改动：
  - 局部用例的航向半宽由 DEV 自选（30° / 60°），既不是 v1 的无约束，也不是生命周期默认的 19°；
  - `change_without_offer` 的移植加了钩子调用，并另加一条「探针发现、不恢复」的变体，v1 原输入（无任何信号）没有原样移植；
  - DEV 的快照测试断言「stat 对上就复用」是正确行为。研究线认为这恰是缺陷，见 §4。
- 这些差异不影响上表的关闭结论，但在 DEV 报告里没有说明。

## 2. R-V2-02 定位生命周期

| 子项 | 结论 | 观测 |
|---|---|---|
| 02-1 可信 → 短暂失锁 → Local？ | **CONFIRMED** | 真实链路：`BridgeLocalizer.on_state("lost")` → `_void` → `on_void` → `AgentRuntime._loc_revoke` → `_sh_trusted = None`（无条件清空）→ `predict` 回「没有核过的可信位姿」→ `classify3` 判 **global**。失锁前同样输入能预测出 local。定位器报 lost、initializing、断开、重设位置都会走这条路。**短暂失锁后不会进入 Local** |
| 02-2 拒绝历史先验 | 换图、断段、超龄、超距、无里程：**MEETS**<br>原位姿错：**CONFIRMED** | `predict` 对前 5 种都不给预测。<br>但「停下重新核对」（`_renew`）判定当前位姿错误之后，`_sh_trusted` **不清空**，仍能预测出 local 窗口。只有 `_loc_revoke` 和 `_switch_map` 会清空；后续候选核对失败也不清空 |
| 02-3 被核位姿与里程时刻 | **RISK**（DEV 自报 8.5） | 被核的是候选帧那一刻的位姿，里程却取核对**结束**那一刻。核对期间若走了 0.3 m 或 0.8 m，误差就是 0.3 m 或 0.8 m，分别是 σ 的 0.86 倍和 2.29 倍。核对期间车会不会动，本轮没有确认 |
| 02-4 同一段号能否证明里程有效且新鲜 | **CONFIRMED（函数级）** | 真实 `BridgeLocalizer.update` 连续 200 次喂同一个有效里程（模拟冻结），段号和累计里程都不变，20 s 后 `predict` 仍给预测（moved 0，σ 0.3 m）。`hal_nav` 只看 `loc_quality > 0 and odom.valid`，没有时间戳年龄或重复检查。HAL 实际会不会给冻结里程，属于生产链影响，记 RISK |
| 02-5 Known / Tracking | **FUNCTION_ONLY** | runtime 里唯一的 `classify3(...)` 调用固定传 `committed=False, tracking=False`；runtime 从不设 `check_pose_deg`。`op = check` 只有协议、worker 和测试 |
| 02-6 局部失败升级全局 | **WIRED**（`Shadow3D` 层） | 桩回 `escalate: global` → 同一截止内补一次全局查询（截止相同）。**可达性**见下一行 |
| 新：最终核对的「自窗口」 | **CONFIRMED** | `_verify` 中 `_sh_trust(a, pose, "verify")` 在 `_shadow_offer(...)` **之前**执行。所以最终核对这一步的影子查询拿到的是以「生产刚核过的位姿」为中心的新鲜预测，窗口半径 3.9 m、航向半宽 19°。<br>引擎实测：长廊中生产把位姿错核到 8 m 外的同形柱位 (132, 4)，影子局部窗口在 132 m 处**接受并给出种子**（与真值差 8.0 m，`found_in_window`）。同一输入的全局查询则报 `ambiguous`。<br>后果：影子在最有价值的场景（生产错接受）里跟着生产错，对照记成 `both_accept`。<br>结合 02-1：失锁后只走全局；运行时里实际出现的 local 查询**基本只剩这种自窗口** |

## 3. R-V2-03 截止与身份

| 子项 | 结论 | 观测 |
|---|---|---|
| 03-1 排队时间计入截止？ | **CONFIRMED** | 真实 `Shadow3D` + 真实 `Loc3DProvider.deadline_for`，预算 2 s：q2 排队 1.45 s 后，截止是 offer 后 **3.45 s**。截止在**出队**时才定（`_one` → `deadline_for` = 现在 + 预算） |
| 03-2 同一尝试各阶段共享总截止？ | **CONFIRMED** | 同一个 `attempt_id` 的 find、reloc、verify 三个阶段，截止分别是首次 offer 后 2.0 / 3.1 / 4.2 s，各自重新计时。runtime 源码里**没有任何地方设置 `attempt_deadline_ns`**；只有「局部 → 全局升级」共享截止 |
| 03-3 / 03-4 提交前后归属 | 首次提交：**RISK**<br>换会话：**MEETS** | 首次提交（无 → 7）：DEV 的设计是代次不加 1，所以提交前发出的 q1（会话为空）在提交后返回，照常进对照（`agree = shadow_only_accept`），记录里**没有**「返回时会话已变」的标记。按快照会话归属（为空），没有被记成新会话的证据，所以不判 CONFIRMED。但下游没有生产记录时无法区分 → RISK。<br>从已提交会话 3 换到 7：`revoked_gen`，符合要求 |
| 03-5 竞态 | **CONFIRMED（组件级）** | 探针每 0.2 s 查一次；完成时只核代次、撤销和最后一次 offer，不再查探针。后端代次在结果返回前 50 ms 变化，结果照常进对照，代次仍是 0。钩子覆盖的变化（换图、会话作废或换会话）在同一事件循环里同步处理，不受影响 |

**对 DEV 设计决定「提交本次尝试的会话不让代次加 1」的复核意见**：可以接受，但前提是记录里要能看出查询期间会话变过。例如：
- 记 `session_at_done`，或写出身份事件流；
- v3b 用生产记录做区间核对（目前生产记录缺失，BLOCKED）。

否则提交前的结果和提交后的有效证据分不开。

## 4. R-V2-04 地图身份

| 子项 | 结论 | 观测 |
|---|---|---|
| 同名清单变化（代理侧缓存） | **CONFIRMED** | 真实 `_sh_map_identity`：清单摘要从 `aaaa…` 改成 `bbbb…`，缓存仍返回 `aaaa…`（不走缓存的读取是 `bbbb…`）。`_sh_ident` 只在 `_switch_map` 里清空；`_sh_probe` 读的是同一份缓存，所以**探针也看不见** |
| 同名目录原地改内容（worker 侧） | **MEETS** | 冷启动 worker 拿旧身份去预热改过的目录 → `map_mismatch` |
| 快照损坏 | **CONFIRMED** | 快照内某文件被改了内容，大小、inode、mtime 都不变（位翻转或恢复了 mtime 的改写）。再次 `snapshot()` 时照样复用（`verified_full = False`），而快照的 D81 摘要已经**对不上身份**。复用只看 (inode, size, mtime_ns) |
| 预热期间换图 | **RISK**（先判 CONFIRMED，后改判） | 预热 A 时换成 B，B 能就绪。但之后一条旧身份 A 的请求就让 worker 丢掉 B、改去预热 A，紧接着 B 的请求回 `map_not_ready`。worker 只有一个地图槽，任何请求都会挤掉当前图。代理在身份变化时会杀 worker，所以正常路径下旧请求不应再到达 worker → RISK |
| 统一摘要规范 | **缺口** | 地图摘要规范（`tree_sha256`，跳过 `map_manifest.json`，排除快照标记文件）只写在 `nexwar_loc3d.mapident` 里。共享契约 `nexwar_contract` 和站点 / D81 侧都没有地图清单的生成或校验实现；代理只读清单、不核摘要；影子记录里仍并存 D63 摘要和逐文件清单。所有者批准的原则是「所有模块共享统一摘要规范」，目前**没有落到共享契约** |

## 5. R-V2-05 结果语义

| 子项 | 结论 | 观测 |
|---|---|---|
| L 不可用 → S 成为主要接受结论 | **CONFIRMED** | 移动中的输入：L 完整性 INVALID，研究门为空。S 研究门 accept 并带种子 → 客户端 `parse` 改用 S 作主结论 → `decision = accept`，位姿 (12.0, 9.0, 35°)，`withheld` 为空。这违反所有者决定「L 主、S 只作候选 / 诊断」 |
| freshness UNKNOWN、capture_physical UNKNOWN | **CONFIRMED** | 在线 `RingSource`，没有滞后门槛（UNKNOWN），没有原生身份（UNKNOWN）→ 客户端照样 accept 并给位姿。客户端只拦 freshness 为 STALE；`capture_physical` 根本不看 |
| 身份证据不完整（缺会话或后端代次） | **CONFIRMED** | worker 记 `identity: INCOMPLETE`，客户端照样 accept 并给位姿 |
| 搜索不完整 | **MEETS** | 客户端回 `no_result`，没有位姿；worker 不给种子。注意 worker 原始输出里研究门仍写 `accept`，绕过客户端直接读 worker 输出会误用（低风险） |
| 补充：全局歧义也给种子 | 记录 | 全局模式下 `gate = ambiguous`，种子照样给出（离真值 72 m）。客户端结论是 ambiguous，不是 accept；种子是 `authoritative: False` |
| T5 窗口模式 EMPTY | **MEETS（语义）** | 上游 3D-BBS：只有没超时、且没有达到分数比例的叶子才记 EMPTY（有超时就记 TIMEOUT）。合成例里没有出现把截断记成 EMPTY 的情况 |
| 新：T5 窗口模式并不只搜窗口 | **CONFIRMED** | `bbs_cli2` 把窗口外接框交给 BBS，BBS 按顶层分辨率（1 m × 2^层数，数十米）取整生成初始平移集，实际搜的是**超集**，而且只回一个全局最优。<br>长廊三次运行，T5 返回的唯一解离窗心 42.5 m、19.5 m，窗外，被 `window_check` 丢掉。房间错窗口一次同样如此。本轮 21 次局部运行（含重跑）里，T5 有 **19 次**是「1 个精配、1 个出窗、保留 0」，其余 2 次是 EMPTY（真值航向在窗外的设计情形），**一次也没有在窗内留下候选**，同时 T5 记 `complete` 且计入搜索分母，`search = VALID`。所以 T5 在局部级实际没有提供候选，局部搜索完整性的分母里却算它搜完了。DEV 的 B5 声明「T5 真正限制候选生成」不成立 |

## 6. R-V2-06 全链证据准备

| 项 | 结论 |
|---|---|
| 真实全链 Shadow 日志 | **BLOCKED**（没有） |
| 资源干扰 | **UNKNOWN**（没有真实影子开 / 关对照） |
| 生产 / 基线记录（v3b 的 `prod` / `base`） | **缺**（DEV 自报）。v3b 的地图、会话区间核对依赖它 |
| 身份变化事件流 | **缺**。`Shadow3D.identity_log` 是内存里 50 条的环形队列，不落盘，也不导出 |
| 导出工具 `shadow3d_to_v3b.py` | 风险：<br>• `writes` 写死为 `[]`，是导出时**断言**的「没有回写」，不是测得的；<br>• 作废、撤销统一映射成 `error`；<br>• 没有 `session_at_done` |
| 周期日志接口 | 风险：钩子挂在**代理**的 `BridgeLocalizer.update`（`loc`）和 `AgentRuntime.step`（`ctl`）上，量的是代理自己的循环，**不是** Super-LIO 定位后端或机载控制器的周期。资源干扰门需要的「定位 / 控制周期」要在后端和控制侧另外采 |
| 进程树资源 | 接口在（`tree_cpu_s`、`tree_rss_mb`）；没有真实数据 |

## 7. 汇总

**原缺陷关闭情况**：
- 第 1 轮 5 条 CONFIRMED：**全部 CLOSED**。墙钟截止、T5 超时等待、局部越界（另有 Top-K 截断）、同名换内容撤销、D63 / D81 绑定。
- 风险复现 2 条（同内容重发、在线滞后）：CLOSED。
- 组件反例：加上钩子后 CLOSED；原输入（无任何信号）本质上不可发现。

**新确认缺陷**（DEV 固定代码上可复现）：

1. 短暂失锁就清空可信位姿，失锁后不会进入 Local（02-1）。
2. 停下重新核对判定位姿错误后，历史可信先验不清空（02-2）。
3. 冻结里程（段号不变）照样给出预测（02-4，函数级）。
4. 最终核对的影子窗口以生产刚核过的位姿为中心，生产错接受时影子跟着接受（自窗口）。
5. 排队时间不计入截止（03-1）。
6. 同一尝试的各阶段各自重建预算，runtime 没设 `attempt_deadline_ns`（03-2）。
7. 探针间隔内的非钩子身份变化会漏判（03-5，组件级）。
8. 代理清单缓存不失效，探针也看不见（04）。
9. 快照内容损坏、stat 不变时照样复用（04）。
10. L 不可用时 S 成为主要接受结论（05-1）。
11. freshness / capture_physical 为 UNKNOWN、身份证据不完整时仍接受并给位姿（05-2）。
12. T5 窗口模式实际搜超集、只回一个解，并且每次都在窗外被丢，却仍计为搜完（05）。

**未证实风险**：
- 核对期间车动带来的时刻偏差（02-3）；
- 首次提交前的结果没有「返回时会话已变」的标记（03-3 / 4）；
- worker 单地图槽被旧请求挤掉（04）；
- 摘要规范没有进共享契约（04）；
- worker 原始输出的研究门在搜索不完整时仍写 accept；
- 导出工具的 `writes` 写死、周期钩子量错循环（06）。

**仅函数实现**：Known / Tracking（`op = check`）。

**实际运行证据**（全部是合成或组件级）：
- 引擎侧：26 + 6 + 3 条记录；
- 代理侧：19 条记录；
- DEV 工作树每次运行后都是干净的。

**仍需等待**：
- 真实全链 Shadow 日志；
- 生产 / 基线记录导出；
- 身份事件流；
- 定位后端和控制器的周期日志（影子开 / 关）；
- Orin 时钟；
- 固定样本工程模式回归（需所有者批准窗口，本轮不申请）。
