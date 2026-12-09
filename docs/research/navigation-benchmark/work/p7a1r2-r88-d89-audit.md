# 第 7A.1 阶段第二轮 R88（+R87 复核）：D89「Nav2 实时性」新归因的独立复核 + 修正计时 / 消融计划

> **RES 主线程按语（2026-12-09）**
> - 本文由研究线子 Agent 写成。文中 scratchpad 路径已迁入仓库：
>   - 脚本在 `research/navbench/p7a1/r2/r88_aux/`；
>   - 结果在 `runs/navigation-benchmark/p7a1/r2/r88/`。
> - **两处更正**：
>   - §3 计划里的 `MemoryMax=4G` 违反指令 §2「研究 MemoryMax=3G / MemorySwapMax=0」，以 3G 为准。先做短冒烟实测峰值；超出 3G 就停下，另行申请，不自行放宽。
>   - 计划里的因子水平「W0 / W1」（台架等待策略）跟所有者的「W1 独占窗口」重名，下文分别称「等待策略 W0 / W1」和「W1 窗口」。
> - 计划**未运行**。不在 W1 窗口期间运行，要等所有者另批窗口。


- 日期：2026-12-09；审计人：研究线（独立）
- 被审：DEV `3464abd5`（只读分离工作树 `/media/liang/E/navbench-wt/p7a1r2-dev`），D89 = `25c4050b`（`git diff 25c4050b 3464abd5` 对 D89 文档和工具无改动）
- 数据：`/media/liang/E/navbench-wt/d78-runs`（只读），4 个跑次：g1-timers、g1-cprof（默认控制器 / 默认限速 1.0）、abl-fp-04（FollowPath，限速 0.4）、abl-ft-04（FollowTight，限速 0.4），**都只有 roadnet_L#2000 这 1 个场景、1 个种子**
- 被冻结的被测树：`/home/liang/Projects/D1_Max/wt-d62`（`cl.json.modules` 指向；当前 HEAD `6d639e6b`，`tools/navbench.py` 干净）
- 证据层级：LOG（已有日志）+ SRC（读代码）。**没有跑任何 Nav2 / 仿真 / 台架**
- 我的脚本（独立，不用 `d89_tick_audit.py` 当基准）：`/tmp/claude-1000/s/465347536984/scratchpad/r88/r88_tick_parse.py`（主解析器）+ `r88_fresh.py`、`r88_ctl_late.py`、`r88_segs.py`、`r88_wallshare.py`（同目录，辅助拆分）

---

## 1. 独立重算

### 1.1 方法（和 DEV 的差别）

| | DEV `d89_tick_audit.py` | 本审计 `r88_tick_parse.py` |
|---|---|---|
| 每拍来源 | `exec.jsonl` 的 `src`（被测代理自己记） | `cl.ticks.json.gz` 台架逐拍记录：`st`、`raw = [vx, wz, src]` 或 None、`raw_state`、`sent` |
| 和墙钟对齐 | 两份**按尾部等长**对齐，速度一致率 0.66–0.97 | `sent != None` 的拍按顺序对 `profile_raw.json` 的 `cmds`（`_send` 时的 `time.monotonic()`），**逐拍核对 vx、wz：370/370、370/370、459/459、490/490 = 100% 一致** |
| 间隔归属 | 区间 k→k+1 归 exec 第 k 行 | 区间 k→k+1 归第 k 拍（台架等待循环在第 k 拍的 `一拍()` 之后执行，`navbench.py` 第 209–216 行）；另按第 k+1 拍归属做敏感性，结果相同 |
| 交叉核对 | 无 | 和台架自己的 `extra.late_ticks`、`m.nav2_wait_wall_ms`、`m.raw_none_ticks` 对账 |

分母：4 个跑次；拍数（ticks / 有下发的拍 / 区间数）：g1-timers 373 / 370 / 369，g1-cprof 373 / 370 / 369，abl-fp-04 462 / 459 / 458，abl-ft-04 493 / 490 / 489。

### 1.2 304 ms 从哪来（CONFIRMED，LOG + SRC）

- 304 来自研究线自己的 R-METRIC 补丁：`research/navbench/b05/run_cl_dev.py` 第 158–161 行在台架等待循环外面套 `_w0 = time.monotonic()`，每个 ACTIVE 拍都记一条 `nav2_wait_ms`；`b05/metrics.py` 第 345–348 行把整串**不分来源**取 p50 / p95 / max，存为 `m.nav2_wait_wall_ms`，**原始逐拍序列被 pop 掉，没落盘**。
- 等待循环（`wt-d62/tools/navbench.py` 第 209–216 行）：ACTIVE 拍里等 `link.cmd` 的时戳 `c[1] >= want`（`want = t.nav._t_ms`），最多 `60 × sleep(0.005)`，实测等满约 304–305 ms。
- 台架记录：g1 两次 `late_ticks / active_ticks = 203 / 369 = 55%`，超过一半，所以中位数落在「等满」那一组里，p50 = 303.8 / 304.9 ms，这就是循环跑满的时间，不是 Nav2 响应时间。abl 两次 `178 / 458 = 39%`、`179 / 489 = 37%`，不到一半，p50 变成 36.4 / 36.1 ms，**p95 仍然是 307 / 308 ms**。所以「降到 36 ms」确实是摊薄出来的（DEV 说法成立）。

### 1.3 逐拍拆分（本审计数字）

拍分三类：
- **新鲜 ctl**：`raw` 来源 ctl、`raw_state == ""`、`sent == raw`；
- **接管 · 无 Nav2 速度**：`raw is None`；
- **接管 · ctl 已过期**：`raw` 标 ctl，但 `raw_state ∈ {stale, await_plan}` 或 `sent != raw`。

下表是每拍 `_send` 之间的墙钟间隔（ms）。

| 跑次 | 新鲜 ctl：n / P50 / P95 / max / ≥295 | 接管 · 无 Nav2：n / P50 / P95 / ≥295 | 接管 · ctl 过期：n / P50 / ≥295 | 合计 ≥295 | 台架 late_ticks |
|---|---|---|---|---|---|
| g1-timers | 149 / **50** / 64 / 78 / **0** | 177 / 322 / 344 / 176 | 43 / 315 / 28 | 204 | 203 |
| g1-cprof | 151 / **50** / 56 / 62 / **0** | 177 / 333 / 359 / 175 | 41 / 321 / 28 | 203 | 203 |
| abl-fp-04 | 258 / **50** / 55 / 63 / **0** | 150 / 321 / 324 / 149 | 50 / 317 / 29 | 178 | 178 |
| abl-ft-04 | 300 / **50** / 65 / 76 / **0** | 150 / 321 / 329 / 149 | 39 / 329 / 30 | 179 | 179 |

- 合计：新鲜 ctl 一共 **858 拍，等满 0 次**，P50 都是 50 ms，P95 55–65 ms，最大 78 ms。
- 等满的拍和台架的 `late_ticks` 对得上：3 次完全相等，g1-timers 差 1（区间阈值落在段边界）。
- 代理自己的计算墙钟（台架 `wall_ms`）P50 只有 14–27 ms，P95 ≤ 45 ms。接管拍的间隔约 320 ms ≈ 304 ms 的等待 + 约 17 ms 计算。

**墙钟去向**（`r88_wallshare.py`）：

| 跑次 | 新鲜 ctl | 接管（无 Nav2 + ctl 过期） | 合计 | 接管占比 |
|---|---|---|---|---|
| g1-timers | 7.4 s | 57.5 + 9.6 s | 74.5 s | 90% |
| g1-cprof | 7.5 s | 69.2 s | 76.7 s | 90% |
| abl-fp-04 | 12.9 s | 58.3 s | 71.2 s | 82% |
| abl-ft-04 | 15.0 s | 58.6 s | 73.6 s | 80% |

DEV 说「仿真 / 墙钟比 0.58 主要是空等造成的」：成立。新鲜 ctl 段里大约 0.1 s 仿真只用约 50 ms 墙钟，台架其实跑在约 2 倍实时。

**接管拍是什么**（`r88_segs.py`，SRC 对照 `nav2_nav.py` 的 `_look_go` 第 2741 行、`_prerot_step` / `_turn_step`）：

| 段 | 出现在 | 拍数 | 下发 | 对应代码 |
|---|---|---|---|---|
| A | 4 个跑次都有，拍 3–152 | 150 | +0.2 m/s ×64、−0.2 m/s ×61、原地转 wz 0.6→ 约 25 拍；`raw` 全是 None | `_look_go` 先挪看清 + 交路前原地转 |
| B | 只在 g1 两次，拍 263–289 | 27 | 全是原地转（wz 0.6→0.37）；`raw` 是 None | 途中重查 / 重新接入，具体分支 **UNKNOWN**，没记录 |
| C | 4 个跑次都有，收尾约 28–30 拍 | 约 28–30 | **不是零速**：原地转到终点朝向，wz 0.6 → 0.15；`raw` 停在 ctl 的 `[0, 0]`，`raw_state` 是 stale / await_plan | 终点 `_turn_step` |

### 1.4 和 DEV 工具对比（DEV 工具原样只读跑过，输出在 `dev_tool_out/d89_out.jsonl`）

DEV 工具复现了 D89 表格里的全部数字（例如 g1-timers 对齐 0.67；ctl 158 / 51 / 78 ms / 等满 7；agent 202 / 321 / 343 ms / 等满 188）。

| 项目 | DEV | 本审计 | 判定 |
|---|---|---|---|
| Nav2 真在出速度的拍，间隔 P50 | 50–51 ms | 50 ms（858 拍） | **一致** |
| ctl 拍 P95 | 55–78 ms | 55–65 ms；最大 78 只在 g1-timers 出现 | 基本一致 |
| ctl 拍等满次数 | g1 7 / 7，abl 0 / 0 | **新鲜 ctl 4 次都是 0** | **不一致**。g1 那 7 次是 DEV 尾部对齐错位（对齐率 0.67）造成的。DEV 自己列的「对齐错位」假设方向对，现在可以落实：精确对齐后没有 ctl 拍等满 |
| 代理拍等满 | 188 / 187 / 176 / 177 | 无 Nav2 + ctl 过期 = 204 / 203 / 178 / 179，和台架 late_ticks 对上 | 数量级一致，DEV 的分组漏了一部分 |
| 「停车阶段（零速，各约 27 拍）也一样」 | 文档这么写 | DEV 工具自己的输出里**没有 zero 分组**（exec 里 0 条零速）；这 27–30 拍是**终点原地转向**（wz 0.6 / 0.15），不是零速。g1 另有一段途中原地转 27 拍 | **DEV 表述错误**（不影响主结论） |
| g1-timers 内存 PSI avg10 最高约 46%，g1-cprof 没有 | 文档这么写 | g1-timers 最高 45.98；g1-cprof 最高 0.30；两次 late 都是 203 | **一致**：内存压力不是原因 |
| Nav2 日志里「missed its desired rate」 | 0 条 | 4 个日志都是 0 条 | 一致，但这是**弱证据**（见 §2.2） |

---

## 2. 判定

### 2.1 结论

**主归因（304 ms 是测试台在代理接管拍里空等，不是 Nav2 延迟）：CONFIRMED（LOG + SRC，限 roadnet_L#2000 × 4 个跑次）。**

依据：
1. 等满的拍里，代理接管拍占 **100%**：精确逐拍对齐后，新鲜 ctl 858 拍里等满 0 次。
2. 接管拍里 `raw is None`（没有 Nav2 速度），或者 ctl 速度已经过期（stale / await_plan）。等待条件 `c[1] >= want` 在没有新 Nav2 速度时必然跑满 60 次。
3. p50 = 304 只是因为等满的拍占了 55%（203 / 369）。

需要 DEV 改的表述（不影响主结论）：
- (a) g1 里「ctl 拍等满 7 次」是对齐伪影，实际是 0；
- (b) 「停车零速 27 拍」应改成「终点原地转向约 28–30 拍（代理发 wz，Nav2 速度已过期）」；g1 另有途中原地转 27 拍；
- (c) DEV 工具用尾部对齐，建议改用 `cl.ticks` 和 `cmds` 按顺序逐拍精确对齐（本审计已验证 100% 一致）。

**「Nav2 本身不慢」：HYPOTHESIS，不是 CONFIRMED。** 现有证据只能说明：在**锁步台架**里，每 0.1 s 仿真拍，新的 ctl 速度都在 ≤ 78 ms 墙钟内到达（858 拍里 0 次等满）。下面几点证明不了：
- Nav2 控制器**单次计算耗时**：没有记录，UNKNOWN；
- 1 倍实时下能不能跟上：现有跑次都没开 `--pace`，研究字段 `pace` = 0.0，新鲜 ctl 段约 2 倍实时；
- 50 ms 等于 `controller_frequency: 20.0` 的周期，说明等待被控制器节拍量化了。但控制循环按墙钟还是仿真钟节拍（`use_sim_time: true`），要看 Nav2 版本的实现，**NOT_CHECKED**。

### 2.2 还剩的替代解释

| # | 替代解释 | 现有证据 | 要什么才能分开 |
|---|---|---|---|
| 1 | 接管段里 Nav2 其实有活动目标，但 BT 在等规划（`await_plan`）或控制器没起来，所以没出速度。这是「Nav2 没出速度」，不是「不需要 Nav2」 | 段 C 有 2–3 拍 `await_plan`；段 A 有没有 Nav2 目标**没记录** | 每拍记 Nav2 目标状态（goal_id、goal_state、BT 状态） |
| 2 | 转接节点 / 套接字丢消息、积压（`navbridge.py` 的 `cmd` 处理），导致 `link.cmd` 过期 | 新鲜段 0 次等满，不支持；接管段没法排除 | 转接节点收发时戳（`c[0]`）、`c[-1]` 收包序号逐拍落盘 |
| 3 | 仿真钟和 Nav2 时戳错位（`want` 比 Nav2 的 `t_ms` 跑得快），导致 `c[1] < want` | 新鲜段每拍都能满足，不支持系统性错位；接管刚结束的第 1 拍没法核 | 逐拍记 `want`、`c[1]`、`c[1] − want` |
| 4 | 控制器偶发慢（MPPI 计算）被锁步台架掩盖 | 「missed rate」= 0 条，但这条警告只在控制器执行目标时才打；日志级别、警告节流都 NOT_CHECKED | `controller_server` 计算耗时，或 `/cmd_vel_nav` 头时戳对照转接节点收到的墙钟；1 倍实时（pace）对照 |
| 5 | g1 的段 B（途中原地转 27 拍）是 1.0 m/s 才有的行为，会混进速度消融 | 只在 g1 出现，abl（0.4）没有 | 每拍记代理分支（look / prerot / turn_only / rejoin / recheck） |

### 2.3 缺的追踪字段（和 DEV §2 对照，补齐）

DEV §2 列了四项（want / 等到的时戳 / 次数 / 是否等满；同一拍号的来源；代理状态；控制器耗时）。我同意，另补：
- **逐拍 `nav2_wait_ms` 原始序列**：现在被 `b05/metrics.py` 第 345 行 pop 掉，只剩分位数。这是**研究线自己的缺陷**，修正版必须保留；
- Nav2 目标状态（goal_id、goal_state、是否在等规划）；
- `link.cmd` 的完整元组：`c[0]` 收到时刻、`c[1]` 时戳、`c[-1]` 收包序号、goal_id、src；
- `raw_state` 的取值说明。现在 `cl.ticks` 有这个字段，但含义没文档化，`raw_ignored_ticks` 26–29 和段 C 大致对得上，没逐项核；
- 同一个单调钟（`time.monotonic_ns`）下的拍开始、`_send`、等待开始、等待结束；
- 是否开了 pace，以及 pace 的补睡时长。

### 2.4 R87 复核（R77 的 NO_REACTION / CAPPED / 误拒）

- `d78-runs` **只有 roadnet_L#2000**（4 个跑次都是），没有 sfd_* 行人场景，也没有 long_route_90s / road_closure_alt。所以 DEV 说「现有日志缺关键记录、路径几何 UNKNOWN」，在这份数据上**成立**。
- `d78-runs` 以外的 R77 原始记录，本轮 **NOT_CHECKED**（轻量范围）。R87 维持 BLOCKED，等 §3 的新字段。

---

## 3. 修正计时方法 + 消融计划 —— **准备，未运行（NOT_RUN）**

> 本节只是计划。要负责人批准一个单独窗口；**不得在 W1 独占窗口期间运行**（W1 申请要求窗口内台式机不跑其他重负载，而且 pace = 1.0 这一组本身对负载敏感）。不改产品代码，不改冻结的 D62，只改台架 / 研究侧外壳（R78 §2：研究侧内存消融要单独标「研究消融」，并由所有者先确认）。

### 3.1 修正计时方法（台架侧研究补丁）

1. **统一时钟**：所有墙钟都用 `time.monotonic_ns()`，不用 `time.time()`，不四舍五入到 ms。仿真钟单独记 `t_ms`。
2. **每拍一条记录**，用同一个拍号 `k`，**不做尾部对齐**。字段：
   - `k`、`t_ms(want)`；
   - `mono_tick_start`、`mono_send`、`mono_step_end`、`mono_wait_start`、`mono_wait_end`；
   - `wait_polls`、`wait_capped`、`wait_skipped_reason`；
   - `cmd = {stamp c[1], rx_mono c[0], rx_seq, goal_id, src}`、`cmd_age_ms = mono_wait_end − rx_mono`；
   - `src_sent ∈ {ctl, beh, agent, zero}`；
   - `agent_branch ∈ {look_go, prerot, turn_only, edge, retreat, recheck, rejoin, follow}`；
   - `nav2_goal = {id, state, await_plan}`；
   - `pace_sleep_ms`；
   - `step_cpu_ms`（`thread_time`）。
3. **逐拍原始序列落盘**（jsonl.gz）。汇总脚本只读原始序列，不再在 metrics 里 pop。
4. **把指标拆开报**，不再报一个混合的「Nav2 等待」：
   - `nav2_resp_ms`：只算「代理在等 Nav2」的拍，也就是 `agent_branch = follow`、Nav2 目标 ACTIVE、不在等规划。报从上一拍 `_send` 到新 ctl 到达的时间；
   - `takeover_ticks`、`takeover_wall_s`；
   - `stale_cmd_ticks`；
   - `sim_per_wall`：分全程 / 跟车段两个口径。
5. **Nav2 侧（可选，台架参数，不改产品）**：转接节点给每条 cmd 记 ROS 头时戳和发布时墙钟；`controller_server` 的计算耗时如果能用日志级别或 tracing 拿到就记，拿不到写 UNKNOWN。
6. **自检**（跑消融之前，用 1 次冒烟）：
   - 新字段要能复现本审计的数字：接管拍 ≈ 304 ms，新鲜 ctl P50 ≈ 50 ms；
   - `late_ticks` 和 `wait_capped` 的计数相等；
   - 逐拍 `sent` 和 `cmds` 100% 一致。
   - 不满足就停，修台架，不进消融。

### 3.2 消融因子与组

| 因子 | 水平 | 说明 |
|---|---|---|
| W 台架等待策略 | W0 原样（每个 ACTIVE 拍都等） / W1 只在 `agent_branch = follow` 且 Nav2 目标 ACTIVE 时等 | 只改台架，直接检验 D89 的归因 |
| P 节拍 | lockstep（pace = 0，原样） / rt1（`--pace 1.0`） | rt1 才回答「1 倍实时下 Nav2 跟不跟得上」 |
| M1 速度 | 0.4 / 1.0 | 同一控制器、同一参数 |
| M2 控制器 | FollowPath / FollowTight | 多参数混杂，只报「控制器整体差异」（R78 §1） |
| M3 换路 | 固定路径 / 动态换路 | 控制器、速度、安全层固定 |

**分阶段**：每阶段先跑 1 个种子冒烟；遇到停止条件就不扩大。

| 阶段 | 内容 | 组 × 场景 × 种子 | 次数 |
|---|---|---|---|
| S0 | 仪表自检：W0 + lockstep，roadnet_L#2000 | 1 × 1 × 1 | 1 |
| S1 | 计时归因：W × P = 4 组；FollowPath、1.0；roadnet_L | 4 × 1 × 5（种子 2000–2004） | 20 |
| S2 | M1 × M2 = 4 组；W1 + rt1；roadnet_L、long_route_90s | 4 × 2 × 5 | 40 |
| S3 | M3 两组；W1 + rt1；默认控制器 / 速度；road_closure_alt、d61_roadnet_bypass | 2 × 2 × 5 | 20 |

合计 **81 次**，每组 n = 5，满足 DEV 说的 n ≥ 5。种子固定 2000–2004，场景定义固定到冻结 SHA。

### 3.3 判读规则（跑之前定）

- **分母**：每组报跑次数、总拍数、`follow` 拍数、接管拍数、等满拍数；失败和无效的跑次都留着。
- **H-bench（D89 归因）** 判 CONFIRMED 要同时满足三条：
  1. S1 的 W0 组里，≥ 95% 的等满拍 `agent_branch ≠ follow` 或 Nav2 目标不 ACTIVE；
  2. W1 组的 `nav2_resp_ms` 每个跑次 P95 ≤ 100 ms（两个控制器周期），等满拍 ≤ 1%；
  3. W1 相对 W0 全程 `sim_per_wall` 上升。
- **有效性前提**：lockstep 下同一种子，W0 和 W1 的逐拍 `sent` 序列必须完全一致（g1-timers 和 g1-cprof 已经显示台架是确定性的）。不一致就说明等待策略改了行为，S1 只报计时、不比较结果，标 INVALID-for-outcome。
- **H-nav2-slow** 判 SUPPORTED，满足任一条即可：
  1. rt1 下 `follow` 拍的 `cmd_age_ms` P95 > 100 ms；
  2. `nav2_resp_ms` 的等满拍 > 1%；
  3. Nav2 日志「missed its desired rate」> 0。
  - 都不满足 → 「1 倍实时、本台式机、本场景下没有观察到 Nav2 跟不上」。这**不外推到 Orin / 真机**。
- **M1 / M2 / M3**：结果指标（到达、接触、停车、用时）按 R78 判读。计时指标只用 W1 口径；W0 的 nav2 等待分位数**不得**再当作 Nav2 延迟引用。
- **停止条件**（R78 §3 + W1 申请里的资源门）：
  - 出现漏拦、安全硬门失败，或接管 / 等满出现新的、未解释的模式；
  - 可用内存 < 4 GiB，或 PSI full avg10 > 40% 连续两次；
  - 外部负载 > 8（rt1 组对负载敏感，出现就作废重跑该次）。

### 3.4 资源估计（基于 D78 已有跑次的实测，**cgroup 是否覆盖 Nav2 子进程 UNKNOWN**，所以给上界）

- **单次墙钟**：
  - D78 lockstep 实测 76–82 s / 次（roadnet_L）；
  - W1 + lockstep 预计 ≤ 30 s（接管拍约 320 ms 降到约 20 ms）；
  - rt1 ≈ 仿真时长 + 启动，roadnet_L 约 50–60 s，long_route_90s 约 100–120 s。
  - 上界按 ≤ 120 s / 次算：81 次 ≤ **2.7 h 串行**，**加余量申请 3.5 h 窗口**。**不并行**：rt1 组对负载敏感。
- **CPU**：
  - D78 cgroup 实测 0.22–0.31 核（14.5–21.9 CPU·s / 次），这是下界；
  - 按 Nav2 + MPPI + 代理 ≤ 1.5 核的上界：81 × 120 s × 1.5 / 60 ≈ **243 CPU·min（上界）**；下界约 81 × 80 s × 0.3 / 60 ≈ 32 CPU·min。
- **内存**：D78 cgroup 峰值 195–233 MB，覆盖范围 UNKNOWN。按每次 ≤ 2 GiB 估，用 `systemd-run --user --scope -p MemoryMax=4G` 包住。
- **磁盘**：逐拍 jsonl.gz + Nav2 日志，每次 < 5 MB，合计 < 0.5 GB。
- **时段**：W1 独占窗口之外，机器空闲时段；运行前写启动核对（负载、PSI、swap）。

---

## 4. 本审计自己的资源占用

- 所有脚本都是只读的小 Python 解析：单条命令墙钟 ≤ 0.15 s，峰值 RSS 约 14 MB（`/usr/bin/time` 实测）。DEV 工具：0.02 s，13 MB。
- 加上读文档 / 代码，总用时约 15 min 人机交互；没有任何重负载。
- DEV 工作树写入检查：`git status --short` 为空，0 个文件；全程用 `PYTHONDONTWRITEBYTECODE=1` 和 `python3 -I`。

## 5. 没做 / 做不了

- 「Nav2 控制器单次计算耗时」和「1 倍实时能否跟上」：现有日志没有，UNKNOWN，要按 §3 新跑。
- Nav2 版本里控制循环的计时钟（墙钟还是仿真钟）：NOT_CHECKED。
- `raw_state`、`raw_ignored_ticks` 的精确语义：没逐项核，只做了数量对照。
- 段 B（g1 途中原地转）具体走的哪个分支：UNKNOWN。
- d78-runs 以外的 R77 原始记录：NOT_CHECKED。
- 消融：NOT_RUN（按指令）。

## 6. 产出文件

- `/tmp/claude-1000/s/465347536984/scratchpad/r88/p7a1r2-r88-d89-audit.md`（本报告）
- `/tmp/claude-1000/s/465347536984/scratchpad/r88/r88_tick_parse.py` → `r88_out.jsonl`
- `/tmp/claude-1000/s/465347536984/scratchpad/r88/r88_fresh.py` → `fresh_out.txt`
- `/tmp/claude-1000/s/465347536984/scratchpad/r88/r88_ctl_late.py` → `ctl_late_out.txt`
- `/tmp/claude-1000/s/465347536984/scratchpad/r88/r88_segs.py` → `segs_out.txt`
- `/tmp/claude-1000/s/465347536984/scratchpad/r88/r88_wallshare.py` → `wallshare_out.txt`
- `/tmp/claude-1000/s/465347536984/scratchpad/r88/dev_tool_out/d89_out.jsonl`（DEV 工具只读运行输出）
- `/tmp/claude-1000/s/465347536984/scratchpad/r88/r88_time.txt`（主解析器的 time -v）
