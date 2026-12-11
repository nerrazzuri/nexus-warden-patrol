# 三维定位 P0 工程版独立验证 V1（2026-12-11）

判读规则见 `p3d-prereg.md` §5（`af6e8cd9`，写在任何实验之前）。

## 0. 固定版本与执行边界

| 项 | 值 |
|---|---|
| 被测 DEV | `d3d-p0-20261211@45cddf47`（研究线只读分离工作树 `/media/liang/E/navbench-wt/p3d-dev`；每次运行后 `git status --porcelain --ignored` 均为空） |
| RES 基线 | `3abe2b10`（R05 v3b、U3 冻结基线、26 单元样本） |
| 预注册 | `af6e8cd9`（§5） |
| 依据 | `docs/三维定位P0-开发线-3D-D01至D06-20261211.md` |
| DEV 回归结果（只读） | `wt-3d/runs/loc3d-regress/rep1.jsonl` sha256 `1f4cbf66…`、`rep2.jsonl` `9c84d754…`，与报告一致 |
| 反例脚本 | `research/navbench/p3d/v1_counterexamples.py` |
| 输出 | `runs/navigation-benchmark/p3d/v1/`（不进 git） |

**运行方式**：全部是合成构造真值或组件级运行。每次 `systemd-run --user --scope`，MemoryMax=3G，MemorySwapMax=0，`taskset` 4 核，`PYTHONDONTWRITEBYTECODE=1`。开工时可用内存 23 GiB，PSI full 为 0。

**没有做的**：
- 没有全量回放；
- 没有连 Orin、没有操作机器人；
- 没有改 DEV 工作树、没有调阈值、没有合并、没有部署。

**顺带复核**（只是复核，不是新证据）：
- DEV 自带测试在研究线环境下全部通过：合同 / 进程 / 代理 82 条；引擎 7 条（带 `bbs_cli`，55 s）。

**层级标注**：
- `engine`：真实 `U3Engine`，合成地图；
- `component`：真实 `Shadow3D` 类，接口桩提供者；
- `function`：单个 DEV 函数。

以上**都不是生产链**。

## 1. 逐项结论

### (1) 协议、身份、会话代次、输入完整性、新鲜度、搜索充分性、四类证据、旧客户端

| 子项 | 结论 | 依据 |
|---|---|---|
| 旧客户端 / 坏行 | **MEETS** | `protocol_old_client`：旧 schema、无 schema、坏 JSON、无在线源这四种都回 void，进程继续。旧 schema 的回复被代理判 `unsupported_schema`，不当证据 |
| 回复绑定 | MEETS（有保留） | 代理按 `req_id`（`qid#n`）丢弃迟到回复。`check_reply` **不核**回复里的地图摘要和会话（RISK-低：靠 `req_id` 唯一性兜底，没有第二道核对） |
| 地图身份 | 见 (4)(5) | worker 只在请求**开头**核一次摘要 |
| 会话代次 | 见 (4) | 撤销只比 `(map_ref, loc_session)`，不比摘要 |
| 输入完整性 | **RISK（已复现，DEV 未声称覆盖）** | `stuck_driver_same_content`：同一帧点云配新时间戳重发 3 s，L 的完整性判 VALID。DEV 只核帧数、断档、跳号、负时间戳、等时间戳重发和乱序，**不核内容是否新鲜**。和 R83 C7、R89 C12 是同一类 |
| 新鲜度 | **RISK（已复现，DEV 声明为「只记录」）** | `live_lag_not_judged`：在线采集时刻比缓冲最新数据晚 4.9 s，freshness 仍是 VALID。`lag_at_capture_s` 只记录、不判 |
| 搜索充分性 | RISK | 局部级下 `search` 报的是各源**全图**搜完没有。长廊实例里 T1 保留 0/6、T5 保留 0/1，`search` 仍是 VALID。「搜完」不等于「局部范围被覆盖」 |
| 四类质量证据 | 与所有者决定一致 | `pose_correctness`、`candidate_recall` 恒为 UNKNOWN；`candidate_consistency` 标 `same_sensor:true`；`seed.authoritative=false` 并要求 Super-LIO 收敛、MapFit、生产核对 |

### (2) 局部重定位

**结构**：已确认是「全图搜索 → 按先验半径过滤候选 → 加先验本身作种子」，不是局部搜索。
- 源码依据：`engine._localize`，注释写明「只筛候选,不扩大搜索」。
- DEV 报告对此有说明。

**Top-K 截断**：在源级别**已复现**。
- 构造：240 m 长廊，每 8 m 一对相同柱子，共 29 个同形位置。真值在先验半径内。
- 结果：T1 全图前 6 个候选、T5 唯一解都不在局部范围内（kept T1 0/6、T5 0/1、T3 2/12）。
- 端到端仍找回真值（误差 0.0 m），三个实例都是：先验偏 2.5 m、偏 4.5 m（半径 5 m）、航向偏 40°。**找回靠的是「先验种子」的精配**，不是全图候选。
- 在这些实例上，端到端判 **MEETS**。
- 留下一个 RISK：先验种子在 runtime 里来自**生产自己的候选位姿**（见 (3)）。局部级的三维结果经常就是「对生产候选再精配一次」，对生产而言**不是独立证据**。拿它做 Shadow 一致率会虚高。

**精配越出局部半径：CONFIRMED。**
- 实例 `local_escape:room_prior_2.5m_north_r2`：先验 (12.0, 11.5)，半径 2 m。最终位姿离先验 **2.5 m**，超出半径。
- 研究门 `accept`，`seed` 照常给出，`search.local` 和其他分项都**没有**越界标记。
- 本例越界后落到真值上，无害；缺陷在于「局部级」的声明在输出里没有被核对。
- 另一例（偏东 2.5 m）没有越界（1.34 m），但离真值 3.84 m，研究门 reject。这符合 DEV 声明的「先验错了只在附近给解」。
- 勘误（本轮内）：该项第一次运行用「字段里出现 radius 字样」当作越界标记，结果是假 MEETS——匹配到的是请求回显和覆盖半径的配置字段。已改为排除这些配置字段后重跑，判 CONFIRMED。两次输出都保留（`v1_cx_local2.jsonl` 和 `v1_cx_escape.jsonl`）。
- 本次重跑没给 `bbs_cli`，T5 NOT_RUN，所以 `search` 是 INCOMPLETE。这不影响越界判读。

### (3) 四级生命周期：函数实现 vs 运行闭环

| 能力 | 函数里有 | runtime 实际调用 |
|---|---|---|
| known / tracking 不问三维 | 有 | **没有**。钩子只在定位尝试里触发（find / reloc / commit_wait / verify），`classify` 固定传 `committed=False, tracking=False` |
| 用候选位姿走 local | 有 | 有。候选 = 生产这一步的位姿 |
| 最近可信位姿（`last_trusted`） | 有（30 s / 5 m） | **没有**。全仓库唯一的调用点不传这个参数 |
| 里程预测 | **没有** | 没有 |
| 局部失败 → 升级全局 | **没有** | 没有。只有「local 但没有先验」时降成 global |

**结论**：只是函数实现。当前接入运行路径的只有「有候选 → 局部；否则 → 全局」。这与 DEV 自报的 G5 一致，不是隐瞒的缺陷；但所有者要求的闭环**未完成**。

### (4) 截止时间、时钟、T5 等待、取消、迟到作废、换后恢复

**墙钟截止：CONFIRMED。** 引擎用 `time.time()` 算截止。
- 墙钟前跳 300 s：120 s 截止的请求 0.02 s 内就被判 `timeout` 作废（`deadline_wallclock_forward`）。
- 墙钟回拨 3600 s：0.1 s 截止的请求跑满 5.87 s，状态仍为 `done`（`deadline_wallclock_backward`）。
- 部分缓解：新鲜度改用单调钟，标了 STALE。
- 机上若没有可靠 RTC，上电后 NTP 校时会产生跳变，本项就有现实触发条件（Orin 的时钟行为未在本轮核实）。

**T5 等待超过整体截止：CONFIRMED。**
- 用「挂住的 `bbs_cli` 替身」测试，整体截止 3 s，实际 **63 s** 才回 void（`t5_hang_overruns_deadline`）。
- 原因：`_readline_timeout` 等 T5 回复的上限是 `tmo + 60 s`。
- 回 void 后子进程已被杀，资源有释放。
- 生产链上，代理端的硬超时（默认 60 s，杀进程组）会先封顶，所以实际上限是硬超时，**不是请求自己的截止**。

**取消与迟到回复**：MEETS（源码 + DEV 测试复核）。
- 硬超时会杀进程组；
- 迟到回复按 `req_id` 丢弃（`stale_reply`）；
- 撤销后的结果不进对照。

**换后恢复 A→B→A：分三种情况。**

| 情况 | 结论 | 说明 |
|---|---|---|
| 换图和恢复都经 `offer()` 报给影子 | **MEETS** | `shadow_ABA_with_offers`：B 的 offer 当场撤销 q1，并杀进程 |
| 计算中换了又恢复，但没有新 offer | 组件级已复现；生产链 **RISK** | `shadow_change_without_offer`：q1 照常写入对照（`agree=shadow_only_accept`）。`Shadow3D` 只能从 `offer()` 得知变化，完成时只和「最近一次 offer」比，恢复后正好相等。runtime 在换图、换会话时没有专门钩子，只能靠定位尝试的钩子碰巧在 B 期间触发。`_shadow_wait_tick` 在 `a.session` 不为空时直接返回。是否漏判要看真实日志 → BLOCKED |
| 同一 `map_ref` 换了地图内容 | **CONFIRMED（组件级）** | `shadow_same_ref_new_digest`：撤销和过期判定都只比 `(map_ref, loc_session)`，不比摘要。q1 照常进对照。worker 也只在开头核一次摘要。是否会在生产出现，取决于发布流程是否允许同名同版本换内容 → RISK |

### (5) D63 与 D81 地图摘要绑定：CONFIRMED

`digest_binding`：
- D63 / loc3d 摘要只覆盖 5 个文件：`superlio_map.pcd`、`floor.pgm`、`floor.yaml`、`frames.json`、`build.json`。
- D81 的 `tree_sha256/v1` 覆盖整个地图目录。
- 在地图目录里改或增加 5 个文件之外的文件（实例：`prior.mm`、`coverage.json`），D81 摘要变了，D63 摘要不变。
- 没有任何字段把两者绑定：Shadow 记录里只有 D63 摘要和 `map_ref`。
- 所以「D81 认为是另一张图」时，三维影子可能仍当同一张图。
- 另：代理端摘要按（大小、mtime）缓存。同大小改内容并回写 mtime 的实例里，两边摘要都变了（缓存键含 `mtime_ns`，本例未打穿），不构成缺陷。

### (6) R05 v3b 检查真实工程日志：BLOCKED

- 当前不存在任何实际全链 Shadow 日志（`shadow3d.*.jsonl`）。DEV 自报 G7「全链回放 BLOCKED」，在线 ROS NOT_RUN。
- DEV 的 `d63_real_cases.py` 用的是 `U3Provider` 研究结果桩，是测试替身，**不作为生产链日志**送裁判。
- DEV 回归结果 `rep{1,2}.jsonl` 不是 Shadow 日志：没有生产判定、身份区间和周期耗时，v3b 不适用。
- 所以 R05 v3b 本轮没有可送的真实输入。

### (7) 固定样本比较与分母

| 口径 | DEV rep1 | DEV rep2 | RES R01 rep1 / rep2（参照） |
|---|---|---|---|
| 输出 MATCH | 26/26 | 26/26 | 26/26 / 26/26 |
| T5 搜完（status OK） | **18/26** | **20/26** | 20/26 / 20/26 |
| T5 超时 | 8 | 6 | 6 / 6 |
| 其中历史上搜完、本次超时 | 2（ROUTE2 S/L，均 20.0 s 超时） | 0 | 0 / 0 |
| 主判（双方都没超时）MATCH | 18/18 | 20/20 | — |
| 三源全 OK | 14/26 | 16/26 | — |
| T1 ERROR | 4（都是 SD1203-POC-amb，历史上也是 0 候选） | 4 | — |

判读：
- 「26 个输出 MATCH」**不等于**「26 个单元搜索完整」。T5 搜完只有 18/26 和 20/26。
- DEV rep1 有 2 个历史上搜完的单元（ROUTE2）这次 T5 超时。它们的输出仍是 MATCH，因为 pool 由 T1/T3 给出最佳解。
- DEV 主判的口径是「任一方超时就移出主判」。这样新增的超时会**缩小分母**，而不是记为失败。按 §5 (7)，这 2 个单元记为「T5 未搜完」，不算成功搜索。
- DEV 报告的说法是「刚加载就超时」，与上表 rep1 一致。这说明 T5 完整性随负载和冷启动变化，复现性比 RES R01 差（RES 两次都是固定的 6 个）。

### (8) Shadow 不干扰生产：UNKNOWN

没有定位周期或控制周期日志，资源干扰门槛**不关闭**。源码可见的隔离：
- worker 有 `nice 10`、`RLIMIT_AS 4 GiB`、BLAS / OMP 线程数上限、新进程组；
- 没有 cgroup 或 CPU 配额，也没有绑核；
- 忙闲探针只在**出队时**查一次（任务、换图、切版本）。正在算的查询不会因为任务开始而取消；
- Shadow 记录里的 `cost.cpu_s` 是 `time.process_time()`，量的是**代理进程自己**，不含 worker 子进程。现有记录无法证明 worker 的资源占用。

## 2. 汇总

**已确认缺陷（CONFIRMED，DEV 固定代码上可复现）**

1. 截止时间用墙钟：前跳会误作废，回拨会让截止失效（4）。
2. T5 等待可以超过整体截止约 60 s。生产链由代理硬超时封顶（4）。
3. 局部级的精配结果越出局部半径，没有任何标记，照常 accept 并给出种子（2）。
4. 同一 `map_ref` 下地图内容变了，正在算的查询不撤销、不判过期。组件级复现（4）。
5. D63（5 文件清单）和 D81（整目录 tree）两个地图摘要没有绑定。改清单外的文件时，D81 变而 D63 不变（5）。

**未证实风险（RISK）**

- A→B→A 在没有新 offer 时会漏判。组件级已复现，生产链要看真实日志。
- 局部级靠「生产候选作种子」，导致与生产的一致率虚高，不是独立证据。
- 搜索充分性在局部级不反映局部覆盖。
- 同内容重发判 VALID；在线滞后只记不判。
- `check_reply` 不核回复里的身份。
- 忙闲只在出队时查；`cpu_s` 不含 worker。
- T5 完整性随冷启动和负载变化（rep1 多 2 个超时）。

**仅函数实现**（与 DEV 自报 G5 一致）：
- known / tracking 级、最近可信位姿、里程预测、局部失败升级全局，都没有接入运行路径。

**MEETS**：
- 旧客户端兼容；
- `req_id` 绑定与迟到回复丢弃；
- 经 offer 报告的 A→B→A；
- 四类证据口径与所有者决定一致；
- 取消后子进程释放。

**后续必须等待的证据**（等到之前保持 BLOCKED / UNKNOWN）：

1. 实际全链 Shadow 日志（代理 + 定位器 + worker），包含身份区间（地图摘要、会话、代次）和换图 / 换会话事件。送 R05 v3b。
2. 同期的定位周期日志和控制周期日志（有 Shadow 和无 Shadow 两组），用于资源干扰门。
3. worker 子进程本身的 CPU、内存、时延记录。
4. Orin 上的时钟行为（NTP 跳变）和 T5 冷启动耗时。
5. DEV 对 D63 / D81 摘要绑定方案的说明，以及发布流程是否允许同一 `map_ref` 换内容。
6. 局部级运行闭环（最近可信位姿、里程预测、失败升级）的实现和运行证据。
