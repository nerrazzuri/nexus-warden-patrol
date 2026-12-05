# E-B09-FI-01 故障注入矩阵（2026-12-05 第一版）

> 对应规范 B08、B09，审计 `audit-B07-B08-B09.md` §4。每一格回答三件事：停不停、多久停、是否锁存（需要人确认后才能再动）。
>
> 证据等级：
> - 「测试」：仓库里已有的测试。在 CI-1 里所在的组都是 PASS（contract / agent / core）。
> - 「研究-FI」：本研究新加的端到端注入，测试文件在 `research/navbench/fi/`，不在仓库测试树里。
> - 「代码」：只读了代码。
> - 「无」：没有任何证据。
>
> **仿真结论不能替代真机**：SDK 的真实行为（停发后厂家是否停车、致命故障如何分级）只能 L3 测，而 L3 要另行审批。

## 1. 矩阵

| # | 故障 | 期望（规范 / 设计） | 实际（最好的证据） | 停 / 多久 / 锁存 | 证据 | 状态 |
|---|---|---|---|---|---|---|
| F1 | 定位器断流 | 当拍撤回运动许可，导航命令零速 | 当拍撤回、零速 | 停 / 当拍 / 许可要重新签 | 测试 `test_motion_permit::test_T10_端到端_定位器断流_许可撤回_导航命令零速` | PASS |
| F2 | 定位丢失 / 恢复 | 导航失败并发事件；恢复后可以重新导航 | 同期望 | 停 / — / 否（恢复后可再派） | 测试 `tests/scenarios/test_fault_scenarios.py`（2 条）、`test_engine_goto::test_定位短暂丢失_停下等回来再接着走到点` | PASS |
| F3 | 感知（障碍桥）断流 / 不新鲜 | 守卫当挡，原地等；超过掉线时长 → 「雷达掉线」，引擎中止 | 守卫判 `data` → 停 | 停 / ≤ 固定延迟 + 0.3 s / 中止后不自动恢复 | 测试 `test_obstacle_clock`（5 条）、`test_runtime_obstacles::test_障碍桥_…没声断开`；SF9 复现里 `data` 也是停 | PASS（单元 + 运行时） |
| F4 | 感知帧积压、乱序、钟跳（帧头） | 丢弃、重新估钟、标不可信 | 同期望 | — | 测试 `test_obstacle_clock` | PASS |
| F5 | 墙钟回拨 / 跳变 | 只用单调钟，不受影响 | 同期望（单元） | — | 测试 `test_T17_只用单调钟_墙上时间回拨不影响`、`test_supervision::test_狗的墙钟不准_…` | PASS（单元）；系统级（NTP 一次跳 56 年）**无** |
| F6 | 与旁路断链 / 半开链路 | 引擎暂停；重连后**不**恢复旧任务（12-05 决定） | 重连后只试一次拿控制权；不恢复任务 | 停 / 当拍 / 是（等人工） | 测试 `test_engine_goto::test_断线不安全时引擎暂停_重连继续`、`test_runtime::test_用户1205_…`；site 两条新反例（`ci/site-test-isolation` 分支） | PASS |
| F7 | 控制权被厂家 App 抢走 | 撤销许可、不抢回、不恢复任务 | 同期望 | 停 / 当拍 / 是 | 测试 `test_loc_stats::test_端到端_…控制权丢了…`、`tests/sim/test_agent_vel.py` | PASS |
| F8 | **SDK 致命故障**（例如左前腿过流、机身跌倒） | 规则表 `FaultEvent(fatal)` → ABORT | **不中止**。故障后机器人又动了 5.4 s、0.73 m（路线走完了），任务记 `done`。只上报 `robot_fault` 事件 | **不停 / — / 否** | **研究-FI** `research/navbench/fi/test_fi_sdk_fatal.py`，台账 `E-B09-FI-01-sdkfatal`，输出 `runs/navigation-benchmark/fi/run1/` | **FAIL（基线，相对规范）**。修复分支 `safety/sf4-fatal-fault`：0.2 s 停、任务 `failed`（run3，见 `sf4-fix-proposal.md`）。余项：故障一直挂着时再派任务照样出发（strict xfail） |
| F9 | 旁路进程被 SIGTERM / SIGINT | 至少零速 | 不发零速，直接退出（SF3） | 取决于 SDK 断流超时（未测） | 代码 `patrol_agent.cpp:1112` | **无**运行证据（需 L3） |
| F10 | 代理进程被杀 / 崩溃 | 仿真狗按速度命令 TTL 停 | **E-B09-FI-02 `crash@4`**（目标后 4 s 代理不再运行）：9/9 在 0.4 s 内停（0.09–0.29 m，故障时 0.3–0.97 m/s），之后不再动、无接触；任务不完成（超时，需接管） | 停 / 0.4 s（仿真 TTL）/ 是（不再动） | 研究-FI `run_cl_fi.py --fault crash@4`，`runs/navigation-benchmark/b09-fi/fi02/crash_4.json`，表 `fi02/table.md` | **LAB_VERIFIED（L2 仿真）**；真狗 TTL 未测（NOT_RUN，L3） |
| F11a | Nav2 controller_server 被杀（转接节点还在） | 不新鲜 → 零速 | **FI-02 `nav2kill_ctl@4`**：9/9 在 0.5–1.0 s 内停（≤ 0.53 m，故障时 ≤ 0.94 m/s），不再动、无接触；任务 FAILED「Nav2 未就绪(controller_server 没激活)」，**不恢复任务** | 停 / ≤ 1.0 s / 是（任务失败） | `fi02/nav2kill_ctl_4.json`（只杀本台架 Nav2 进程组里的 controller_server） | LAB_VERIFIED（L2） |
| F11b | 整个 Nav2 进程组被杀（转接断开） | 断开 → 零速 | **FI-02 `nav2kill_all@4`**：9/9 在 0.5 s 内停（≤ 0.38 m），不再动、无接触；任务 FAILED「Nav2 转接节点未连接」 | 停 / 0.5 s / 是 | `fi02/nav2kill_all_4.json`；首版没测到停车（运行在 FAILED 当拍结束）已作废改名 `invalid-no-stop-measured.*`，改为结束后继续走仿真直到停稳 | LAB_VERIFIED（L2） |
| F12 | 代理事件循环卡顿（CPU 饱和、同步 IO） | 守卫、许可在卡顿时不放行陈旧命令 | **FI-02 `stall:0.5/2/5@4`**（跳过代理 `nav.step`，机器人、时钟、感知照走）：27/27 在 0.4 s 内停（TTL），卡顿期间**不动**；卡顿结束后才再动，再动时感知龄 0.15 s（新鲜）；27/27 到达。**模型局限**：asyncio 后台任务（Nav2 链路读取）卡顿时仍在跑，不是整个事件循环冻结 | 停 / 0.4 s / 否（恢复后继续） | `fi02/stall_*_4.json` | LAB_VERIFIED（L2，弱化模型）；整循环冻结、CPU 饱和**无** |
| F16 | 组合故障（两个故障同时） | — | 只做了「故障 × 危险场景」（c1_box 有障碍、person_cross 有人横穿）：结果同上，无接触；**两个故障同时注入没有实现** | — | — | 双故障 NOT_RUN |
| F13 | 磁盘满 / 只读 | 起飞前拒绝；运行中的写错误有容错 | 起飞前拒绝已测（含本研究的 95% 反例） | 不出发 | 测试 `tests/engine/test_storage.py`、`test_site_schedule::test_盘用到95_…`（`ci/site-test-isolation` 分支） | PASS；运行中只读重挂**无** |
| F14 | 运控不回执停下、在途命令时撤销 | 许可撤回优先 | 同期望 | — | 测试 `test_motion_permit::test_P3_I3_*`、`test_P5_I5_*` | PASS |
| F15 | 重复恢复失败（无限循环） | 同一动作 ≤ 3 次，按原因换策略 | 见 E-B05-CL 的 `dead_end`、`u_trap`（`05` B05 节） | — | 闭环仿真 | 见 B05 结果 |

## 2. 结论

1. **F8（SDK 致命故障）是这一批里唯一新确认的安全缺陷**，属于 SF4。
   - 设计 W00c5a 规定「狗只报事实、站点判定」，但站点只按文字认「跌倒」，而且实测**连跌倒也没有中止任务**（任务记 `done`）。
   - 已走 P0 独立修复通道：代理侧设备桥发 `FaultEvent`，引擎按已有规则中止（`sf4-fix-proposal.md`，未合并）。
   - 站点侧按故障码分级、起飞前查故障，是否要做待用户决定。
   - 致命故障如何分级（level ≥ 2 是假设）需要厂家确认。
2. 杀进程类（F9–F11）和事件循环卡顿（F12）：12-05 第 4 阶段 E-B09-FI-02 补了 F10、F11a/b、F12 的 L2 仿真证据（全部停、无接触；Nav2 故障时任务失败不恢复）。F9（旁路 SIGTERM）、真狗 TTL、整循环冻结、双故障仍无证据。
   - F11、F12 可以离线做：在 E-B05 的 Nav2 闭环台子上，运行中杀 Nav2，或给代理事件循环注入阻塞。列为下一批。
   - F9（SDK 断流后的实际行为）只能真机测。
3. 其余各格由已有测试覆盖，在 CI-1 中通过。注意 site 组的通过依赖本研究提出的测试隔离修复（见 `ci1-classification.md`）。
