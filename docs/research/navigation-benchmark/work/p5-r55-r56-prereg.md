# R55 / R56 预注册（第 5 阶段，2026-12-06，跑批前写定）

只在研究台架（`tools/navbench.py` 运动学仿真 + 真 Nav2，生产 Nav2 参数）里跑，L2。不改开发分支、不合并、不上机。

## R55：SF10 方案 1 原型真 Nav2 闭环

- **配对**：
  - A = `4fc3371e`（`nav-localization-impl`，原型的父提交），工作树 `/media/liang/E/navbench-wt/sf10a`；
  - B = `b161ced4`（`sf10-followpath-proto`，代码 `6c05a74b`），工作树 `/media/liang/E/navbench-wt/sf10b`；
  - B-FP = B，只把 `nav2_nav.PATH_CONTROLLER` 在内存里从 `FollowTight`（MPPI，`vx_max` 0.4）换成 `FollowPath`（MPPI，`vx_max` 1.0）。
    - 用于把「0.4 m/s 限速」和「照路走、不经行为树恢复」两种影响分开。
    - 只限研究，`--set` 记录在输出里。
- **场景**：台架 24 个基础场景（`tools/navbench_scenarios.json` 15 个 + `b05/scenarios_extra.json` 9 个），种子 2000–2002，n=3，每个变体 72 次。
- **盲带策略**：legacy（现场默认）。三个变体相同。
- **记录**：
  - `cl.json`：结果、失败原因、`extra.route_events`（只 B / B-FP 有）、`extra.m`（逐拍指标：raw / sent / 执行速度、几何裁判接触、拦截分级）；
  - `cl.ticks.json.gz`；
  - `cl.goals.jsonl`：`r55_run.py` 只读挂钩记录的每个 goal / cancel，含 path、via、controller、goal_id；
  - `nav2-logs`。
- **硬判据（先看，不达标就不比通行）**：
  1. B / B-FP 的 `route_events.unauthorized` 合计 = 0；
  2. B / B-FP 发出的 goal 全部 `has_path` 且 `via = false`；
  3. 三个变体里，过期 / 别的目标号的原始速度被执行的拍数 = 0。判法：`raw_state ∈ {stale, other_goal}`，且 sent 与 raw 相同、非零。
- **通行指标（次要）**：
  - 到达率；
  - 失败原因分布；
  - 成功用时中位；
  - `route_events.blocked`；
  - 重发 / 重查次数（从 goals 日志数）；
  - 几何接触；
  - 晚拍比例（有效性）。
- **判读规则（写定）**：
  - B 相对 A 的到达率差 ≥ 3 次（72 次中）才称「变差 / 变好」，否则「无可辨差异」；
  - B-FP 相对 B 的差异归因于限速，B 相对 A 剩余的差异归因于照路走与恢复语义；
  - n=3 不做显著性声明；
  - 运行有效性：
    - 晚拍（`late_ticks / active_ticks`）> 5% 的运行标 PROVISIONAL；
    - Nav2 崩溃或回退的运行标 INVALID，不入排名；
    - X2 训练在跑或 1 分钟负载 ≥ 12 时不开跑。
- 不宣布 SF10 关闭。

## R56：SF9 开发最新补丁回归

- **配对**：
  - base = `6b27f93d`（`dc003d23` 的父提交）；
  - dev = `9deef3d9`（= `dc003d23` + `9deef3d9`）；
  - 两者之间只改了 `obstacles.py` 和 3 个测试文件（`git diff --stat` 已核）。
  - 工作树：`/media/liang/E/navbench-wt/sf9dev-base`、`/media/liang/E/navbench-wt/sf9dev`。
- **变体**：
  - base_legacy；
  - dev_sf9（legacy）；
  - base_strict。
- **场景**：
  - 第 4 阶段的 17 个 R-SF 场景（`b08/scenarios_sf.json`，`--movers2`），种子 2000–2002，共 51 次；
  - 追加 4 个残留反例场景，种子 2003–2005，共 12 次：`sfb_LA_S1.5`、`sfd_oncoming`、`sfd_cross`、`sfd_cross_fast`。
- **分类**：
  - Km：行进中几何接触；
  - Ks：停着被撞；
  - Q：栅格判碰撞、几何未接触；
  - 错误放弃、超时；
  - 成功用时中位。
- **不调**：watch / TTC 参数，出发窗口常数（`DEPART_STILL_S` 3 s、`DEPART_CLEAR_M` 1.5 m）。
- **已知局限（先写明）**：
  - 台架每次运行都是代理刚起来，所以出发窗口总是由「刚起来」这一支打开；
  - 「久站 3 s」和「离开 1.5 m」两个边界在闭环里测不到；
  - 改在隔离工作树里跑开发自带的边界单测（`test_sf9_stage4.py`、`test_sf9_departure_turn.py`）核对。
- **判读**：
  - dev_sf9 相对 base_legacy 的几何接触（Km+Ks）和成功率；
  - 与 base_strict 比代价（用时）；
  - 与第 4 阶段 sf9fix（`e8e5f260`，40/51）做历史对照，不混合排名。
