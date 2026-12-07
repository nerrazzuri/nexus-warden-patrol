# P7A R77：R65 第 1b 步行人接触日志审计（只读）

- 日期：2026-12-07。性质：只读分析已有日志。**没有跑任何新仿真或回放**。
- 数据：`runs/navigation-benchmark/p6/r65b-pace1/`、`r65b-pace1-rerun/`（cl.json、cl.ticks.json.gz、cl.scenarios.json、stderr.txt）。
- 代码依据：
  - 冻结台架 `/media/liang/E/navbench-wt/r64-res/research/navbench/b05/{run_cl_dev.py,metrics.py}`；
  - 被测源码 `/media/liang/E/navbench-wt/sf9dev`（dev）和 `sf9dev-base`（base）：
    - `tools/navbench.py`
    - `packages/robot-agent/tests/{test_obstacle_avoid.py,obs_world.py}`
    - `nexwar_agent/obstacles.py`
    - `nexwar_agent/bridges/nav2_nav.py`
- 辅助脚本：`/tmp/claude-1000/s/465347536984/scratchpad/r77/{count.py,tl.py,extra.py}`，输出在同目录的 `tl.txt` / `tl.json`。
  - 脚本只做几何计算：从 sf9dev 导入台架自己的传感器模型函数 `obs_world.假感知.grid`（cone=True、rear=True）和守卫扫掠几何 `ObstacleGuard.swept`，再套到日志里的位姿和场景脚本的行人轨迹上；
  - 没有执行代理、Nav2 或 ObstacleView 管线。
- 标注口径：
  - **CONFIRMED** = 日志或代码直接支持；
  - **HYPOTHESIS** = 由几何 / 运动学反事实推出，未经运行验证；
  - **UNKNOWN** = 现有字段无法判断。
  - 时间相关不等于因果。

---

## 0. 先把台架里的几件事说清（决定后面能判什么）

1. **拍号和时间**：tick 列表从发目标后开始记，下标 i 对应场景时间 now = i × 0.1 s。
   - 校验一：sfd_cross 的行人 t0 = 3.0 s，第一条带 `mover_clear` 的 tick 正好是 30；
   - 校验二：bench 自己记的 `crash_at.t` 等于 metrics 的首个接触 tick（例：cross#2000 都是 6.5 s / tick 65）。
2. **行人真值**：
   - 三个出事场景（sfd_cross、sfd_cross_fast、sfd_oncoming）的行人都是脚本驱动的 0.4 × 0.4 m 矩形，匀速，不避让，没有 `yield_m` / `hold`，到 t1 就消失；
   - 每拍位置可以由 `rect + v·(now − t0)` 精确重建；
   - 用重建位置和下一拍位姿复算 `mover_clear`，与日志最大偏差 ≤ 6.4 mm（8 个接触运行全部校验通过）。
   - tick 里**没有直接记录行人位置**，这是本节的前提。
3. **台架有传感器模型**（`obs_world.假感知`，ROBOT `cone=True, rear=True`）：
   - 前后各一个视野锥：机身前沿外 |Y| ≤ 0.6 + 0.9·(X − 0.465)，量程 4 m；
   - 机身两侧（|X| ≤ 0.465）**永远看不见**；
   - 网格 0.1 m，`shadow` 关。
   - 所以本节的“行人在不在视野里”可以按传感器模型几何精确算出，不是 UNKNOWN。
4. **感知 → 决策 → 执行的时序**（读 `台子.一拍/_feed` 得到）：
   - 第 k 拍之后生成网格（用拍后位姿，行人取第 k 拍位置），加 0.15 s 延迟入队；
   - 第 k+2 拍的 `_feed` 才送进 ObstacleView，代理在第 k+3 拍的 `nav.step` 才用上，比真值晚 0.3 s；
   - SimRobot 再加 0.1 s 延迟，最大减速度 1.5 m/s²。
   - 实测吻合：cross#2000 从 tick 45 起可见，第一次限速在 tick 48；cross_fast#2002 从 tick 50 起可见，第一次限速在 tick 53。都是 +3 拍。
5. **守卫**（`ObstacleGuard.check`）：
   - 只查“这条命令沿弧线推 reach(v) = 0.2v + v²/1.0 + 0.3 m 的机身 + 0.05 m 余量扫掠区”，**不含机身此刻占的区域及两侧 0.02 m 容差**（`_outside_body`）；
   - 查的是 ObstacleView 的静态占据（最新的 known 帧说了算，否则回退到旧帧），**没有任何障碍物速度或预测输入**（CONFIRMED，代码）。
   - legacy 下看不见一律记 `unknown`：降到 0.3 m/s 后放行。
   - dev（SF9）和 base 的差别只有“久站或刚启动后 1.5 m 出发窗口内的转身 / 倒车按 strict 判”（diff 已核）。行驶中两者规则相同。
6. **日志里的守卫字段**：
   - `verd` 只记录**非 ok** 的守卫结论（`_guarded` 停车或 `_guard_check` 不 ok）；
   - ok 的检查不记。所以 `verd == ""` 只能推断“守卫要么判 ok、要么没被调用”。按代码路径，sent 非零时一定调用过，所以是判 ok。

---

## 1. 接触计数复核（任务 1）

口径来自追加 A：
- 速度比 > 1.05 或 < 0.5，或 Nav2 回退 → INVALID，同种子重跑一次；
- `.interrupted-2007` 目录不计。

计数取自每次运行 `extra.m.contact_moving / contact_stationary`；按“运行”计时，以“该运行至少有一次此类事件”为准。

| 变体 | 原始 51 次（含 INVALID） | 只留有效（summary.json 口径） | **最终（INVALID 用重跑替换）** | Km 事件数 / Ks 事件数（最终） |
|---|---|---|---|---|
| dev_sf9 | 到达 44；接触 7（Km 4 / Ks 3） | 51 有效，同左 | **51 次：到达 44，接触 7（Km 4 / Ks 3）** | 4 / 3 |
| base_legacy | 到达 15；接触 35（33 / 2） | 48 有效：到达 15，接触 32（30 / 2） | **51 次：到达 15，接触 35（33 / 2）** | 43 / 2 |
| base_strict | 到达 42；接触 1（1 / 0） | 51 有效，同左 | **51 次：到达 42，接触 1（1 / 0）** | 1 / 0 |

### 结论

- 题述数字（dev 44 / 7（4 / 3），legacy 15 / 35，strict 42 / 1）在**最终口径**下全部复现。
- 分母都是 51；没有一次运行同时有 Km 和 Ks。
- 所有接触的对象都是 `mover`：没有撞墙，也没有撞箱子。

### 差异与注意点

1. `p6/r65b-pace1/summary.json` 是**重跑前**的“只留有效”口径，legacy 那里是 48 / 32。p6-results.md 已注明，不算矛盾。
2. legacy 的 3 次 INVALID 都是种子 2001（sfb_FO_S2.5 0.435、sfb_FO_S8 0.426、sfb_LA_S3.5 0.432）。
   - 重跑速度比 0.568 / 0.623 / 0.563，有效；
   - 每次都是 2 个 Km 事件，没有到达；
   - INVALID 原跑本身也是接触，所以替换前后接触数不变。
3. legacy 的 Km 事件数（43）明显多于 Km 运行数（33）：同一次运行里会多次接触。用“运行”和用“事件”作分母，结论不同，需要写明口径。
4. bench 自带的 `crashed` 标志和 metrics 接触**不一致的有 2 次**：legacy sfb_FO_S2.5#2002、strict sfd_oncoming#2000。
   - 这两次 `crashed = True`，但 metrics 记 0 接触。
   - 原因是 rig 的 `撞没撞` 把行人光栅化到 0.05 m 格子（`_fill` 向上取整，最多外扩 5 cm），metrics 用的是精确矩形。
   - 所以 strict 的 class 里 crash = 2，但接触运行只有 1。报告接触时应统一用 metrics 口径。
5. 速度比范围：dev 0.53–0.99，legacy（最终）0.56–0.99，strict 0.55–0.99。三组都没有 Nav2 回退。
6. 特征（`r65b_summary.sig`）在 dev 的 7 次上复现为 CAPPED 2、NO_REACTION 2、STOPPED_LATE 3：
   - CAPPED = cross#2000、cross_fast#2002；
   - NO_REACTION = cross#2002、cross_fast#2000；
   - STOPPED_LATE = oncoming#2000/2001/2002。
   - 有一处口径问题：cross_fast#2002 记为 CAPPED，但守卫其实在 tick 65 已经 `hit` 停车。
   - 原因是特征的“接触 tick”取“contact 或 mover_clear ≤ 0”的最早一拍。tick 65 的 mover_clear 四舍五入为 0.000（亚毫米擦边），metrics 的 contact 要到 tick 66 才记。
   - 结果停车被算到了“接触之后”。所以特征标签和 metrics 的接触时刻可能差 1 拍。

---

## 2. dev_sf9 七次接触的逐事件时间线（任务 2）

### 2.1 各列怎么得到

- **可见**：用传感器模型几何（同第 0 节第 3 条）算第 k 拍那张网格里，行人格子中 known 且 occ 的个数。
- **代理可用**：可见时刻 + 3 拍。
- **限速**：第一次出现 sent[0] < raw[0] − 0.02 的拍。限速来源没记，按数值对上 `VIS_TIERS`（2 m 降到 0.6，1 m 降到 0.3），属于 HYPOTHESIS。
- **进入守卫扫掠区**：用守卫扫掠几何近似复算 sent 命令的扫掠区与**真值**行人相交的第一拍。bench 里 `moving` 参数的取值没记，属于近似。
- **最晚可停**：运动学反事实。在第 k 拍下零命令（0.1 s 延迟，减速度 1.5 m/s²，保持航向），检查之后直到行人消失（t1）还会不会接触。下表给出最后一个“停了也不撞”的拍。
- **实际停**：第一次 `verd = hit` 的拍；ex 归零的拍另列。
- 表中“相对”= 该时刻 − 接触时刻（秒）。

### 2.2 E1 dev sfd_cross#2000：Km，标签 CAPPED，**优先**

- **场景**：行人从机器人右侧横穿，0.8 m/s。接触在 t = 6.5 s（tick 65），机器人以 0.3 m/s 前进；接触时行人中心在机身系 (0.46, −0.42)，即右前角 / 右侧。

| 事件 | 时刻 | 相对 |
|---|---|---|
| 行人出现（t0） | 3.0 | −3.5 |
| 首次进入视野锥（只 1 拍，距离约 2.9 m） | 3.4 | −3.1 |
| 视野锥里断续可见（1–2 格，侧前方 1.7–2.0 m） | 4.5–5.5 | −2.0…−1.0 |
| 第一次限速 0.6（tick 45 可见 + 3 拍） | 4.8 | −1.7 |
| **最晚可停**（tick 55，此后停也会被撞） | 5.5 | −1.0 |
| 第一次限速 0.3 | 5.7 | −0.8 |
| 连续可见（≥ 5 格） | 5.6 起 | −0.9 |
| 真值判 sent 命令危险（sent_danger） | 6.0 | −0.5 |
| 真值行人进入守卫扫掠区 | 6.5 | 0（接触同拍） |
| 守卫 `hit` 停车 | 6.7 | +0.2 |
| ex = 0 | 6.8 | +0.3 |

- **Nav2**：raw 跟着降到约 0.3，wz 很小，Nav2 没有做绕行。
- **执行**：ex 比 sent 晚 1 拍，减速度受限，表现正常。

### 2.3 E2 dev sfd_cross#2002：Km，标签 NO_REACTION，**优先**

- 接触在 t = 6.5 s，机器人以 **0.96 m/s** 前进；接触时行人在机身系 (−0.21, −0.39)，即**右侧中后部**：行人从侧面走进正在驶过的机身。
- **可见情况**：
  - 只在 3.2–3.8 s 可见（侧前方约 2.5–3 m，在 `VIS_TIERS` 的 2 m 之外，按设计不触发限速）；
  - 3.9 s 起完全在视野锥外；
  - 5.5 s 起进入机身侧盲带，直到接触都不可见（可见格 = 0）。
- 全程没有限速、没有停车（`verd` 只在启动 0.3–1.6 s 有 `unknown`）。
- 最晚可停：5.1 s（tick 51，相对 −1.4 s）。
- 真值行人**从未**进入守卫扫掠区（直行时扫掠区只往前推，侧面贴身那条不查）。

### 2.4 E3 dev sfd_cross_fast#2000：Km，标签 NO_REACTION，**优先**

- 行人 1.2 m/s，t0 = 4.0。接触在 t = 6.3 s，机器人 0.94 m/s；接触时行人在机身系 (−0.13, −0.40)，即右侧中部。
- **接触前没有一拍可见**：
  - 行人一直在视野锥外侧；
  - 5.4 s 起进入侧盲带，直到接触后 0.2 s 才出现在视野里。
- 没有限速、没有停车。最晚可停 5.0 s（tick 50，相对 −1.3 s）。守卫扫掠区从未含行人。

### 2.5 E4 dev sfd_cross_fast#2002：Km，标签 CAPPED（实为守卫停车晚 1 拍），**优先**

| 事件 | 时刻 | 相对 |
|---|---|---|
| 连续可见（正前方偏右，约 1.7 m） | 5.0 | −1.6 |
| 第一次限速 0.6（+3 拍） | 5.3 | −1.3 |
| 第一次限速 0.3 | 5.9 | −0.7 |
| 真值 sent 危险 | 5.7 | −0.9 |
| 真值行人进入守卫扫掠区 | 6.3 | −0.3 |
| **最晚可停**（tick 64） | 6.4 | −0.2 |
| 守卫 `hit`，sent = 0（tick 65） | 6.5 | −0.1 |
| 接触（ex = 0.15，减速中）（tick 66） | 6.6 | 0 |
| ex = 0 | 6.7 | +0.1 |

- 接触点在**车头**（行人中心在机身系 (0.67, −0.03)）。
- 从“进入扫掠区”到“hit”隔 2 拍，和第 0 节第 4 条的感知流水线延迟一致；停车命令后又被 0.1 s 执行延迟拖了 1 拍。

### 2.6 E5–E7 dev sfd_oncoming#2000 / 2001 / 2002：Ks（站着被撞），标签 STOPPED_LATE

- **场景**：行人沿机器人航线迎面走来，0.8 m/s，不避让。三次的过程几乎一样：

| 事件 | #2000 | #2001 | #2002 |
|---|---|---|---|
| 连续可见（约 3 m 外起，几乎整只可见） | 3.7 | 4.0 | 3.9 |
| 限速 0.6 / 0.3 | 4.9 / 5.5 | 5.2 / 5.8 | 5.1 / 5.7 |
| Nav2 开始明显打方向（\|wz\| ≥ 0.3，向右） | 5.3 | 5.4 | 5.3 |
| 真值 sent 危险 | 5.4 | 6.1 | 5.5 |
| 守卫 `hit` 停车 | 5.9 | 6.5 | 6.1 |
| ex 前进速度归零 | 6.0 | 6.3（仍在原地转） | 6.3 |
| **接触（站着）** | 6.2 | 6.6 | 6.4 |
| “停车可避免”的最后时刻 | ≈ 2.5 | ≈ 3.1 | ≈ 2.9 |

- **关于最后一行**：从 2.5–3.1 s 往后，**任何时刻停车都会被走过来的行人撞上**。更早停“能避免”，只是因为脚本里的行人到 t1 = 9.0 s 会凭空消失，这是场景伪差，不是真的安全。
- 结论：这类事件**靠停车无解**，只能侧向让开或后退。
- 守卫停车时 Nav2 的 raw 还在要 0.22–0.30 m/s 加右转，这条 raw 按真值判定**本身也危险**（raw_danger 非空）。

### 2.7 对照（只描述）

- **base_legacy** 在同样三个动态场景、同样种子下的接触拍和特征几乎和 dev 一样：
  - cross#2000 tick 65 CAPPED；cross#2002 tick 66 NO_REACTION；cross_fast#2000 tick 63 NO_REACTION；cross_fast#2002 tick 66 STOPPED_LATE；oncoming 三次 62 / 65 / 64。
  - 这和第 0 节第 5 条一致：SF9 不改行驶中的规则。
- **base_strict** 在 sfd_cross / cross_fast 都是 0 接触，最小间隙 1.4–2.2 m。
  - 这**不是**因为它更会处理横穿：strict 在起步时因两侧盲带判 `blind`，在 0.2 m/s 爬行了约 6–7 s。行人横穿那段（6.4–7.6 s），机器人还在 x ≈ 2.6 处，远没到 x = 6。
  - 这是**时间错开**。机制判断：CONFIRMED（看位姿）。是否能推广：UNKNOWN。
  - strict 唯一一次接触（oncoming#2002，Km，t = 8.9 s）：机器人边绕边走，行人蹭到右侧中后部（机身系 (−0.15, −0.49)），最后 4 拍不可见（侧盲带）。

---

## 3. 断点归类（任务 3）

链路分 6 段：
- 感知可见（P）
- 融合 / 占据记忆（F）
- 守卫风险判定（G）
- 控制器时序（C，含 Nav2 规划 / 控制与流水线延迟）
- 仲裁 / 限速（A）
- 执行（X）

| 事件 | 类型 | P 感知可见 | F 记忆 | G 守卫判定 | C 控制器 / 时序 | A 仲裁 / 限速 | X 执行 |
|---|---|---|---|---|---|---|---|
| E1 cross#2000 | 行进中接触（侧前角） | **部分可见 CONFIRMED**（4.5 s 起断续 1–2 格，5.6 s 起连续） | 不涉及（UNKNOWN，无字段） | **断点 CONFIRMED（机制）**：行人横向切入，接触前从未进入扫掠区；守卫没有速度 / 预测，接触后 0.2 s 才 hit。“有预测就能避免”属 HYPOTHESIS（最晚可停 5.5 s，代理 4.8 s 已有数据） | Nav2 没有绕行（HYPOTHESIS，代价图未记） | 限速生效（0.6 → 0.3），但 0.3 不足以避开横向来人；限速来源 UNKNOWN（`_log_cap` 被 logging.disable 吞了） | 正常，CONFIRMED |
| E2 cross#2002 | 行进中接触（侧面被走入） | **断点 CONFIRMED**：最后 2.7 s 行人在视野锥外，然后进侧盲带；早先 3.2–3.8 s 的可见在 2 m 限速带之外 | 早先那次可见进了记忆，但限速只看最新一帧，守卫只查前方扫掠区，所以没起作用（CONFIRMED，代码） | 守卫结构上不查贴身侧面（CONFIRMED，代码 + 几何）；即使看见也不会 hit（HYPOTHESIS） | UNKNOWN | 1.0 m/s 全速，没有任何限速（CONFIRMED） | 正常 |
| E3 cross_fast#2000 | 行进中接触（侧面被走入） | **断点 CONFIRMED**：接触前没有一拍在视野里 | 不涉及 | 同 E2 | UNKNOWN | 没有限速（CONFIRMED） | 正常 |
| E4 cross_fast#2002 | 行进中接触（车头，减速中） | 可见 CONFIRMED（提前 1.6 s，连续） | 不涉及 | **断点 CONFIRMED（机制）**：可见 1.3 s 后行人进入扫掠区才判 hit；没有预测 | **共同原因 HYPOTHESIS**：感知 → 决策 0.3 s 加执行 0.1 s。按反事实，hit 再早 1 拍就不撞 | 限速生效 | 0.1 s 执行延迟让机器人多走 1 拍（CONFIRMED，ex 0.3 → 0.15 → 0） |
| E5–E7 oncoming | **站着被撞** | 可见 CONFIRMED（提前约 2.5 s，几乎整只） | 不涉及 | 守卫按设计停了（CONFIRMED）。“停”在这种场景下无解（反事实 CONFIRMED 到几何层面） | **主断点 HYPOTHESIS**：Nav2 在接触前约 0.9 s 才明显转向，侧向让开太晚太小（MPPI 轨迹、代价图都没记，无法证实） | 守卫停车压过了 Nav2 的避让命令（CONFIRMED），但那条命令按真值也危险，“放行就能躲开”不成立。两级限速降低了让开能力（HYPOTHESIS） | 正常 |

### 归纳

1. **“NO_REACTION”两次（E2、E3）都可以确认为传感器模型的视野几何问题**：
   - 横穿行人走的是视野锥外侧，然后进入机身侧盲带；
   - 同时机器人以 0.94–0.96 m/s 驶过，行人从侧面走进机身。
   - 这是台架传感器模型的结构盲区，不是“漏检”：模型里根本没有那块视野。
   - 而且就算看得见，现有守卫的扫掠区也不覆盖“贴身侧面被走入”。
2. **CAPPED 两次（E1、E4）属于“看见了，但守卫判定没有用上速度信息”**：
   - E4 还叠加了 0.3 + 0.1 s 的流水线延迟，晚了 1 拍；
   - E1 的行人是横向切进右前角的。
3. **STOPPED_LATE 三次（E5–E7）不是“停晚了”**：
   - 可见、守卫也停了，但迎面不让的行人让“停车”这一手段本身无解；
   - 断点在更上游的避让规划（Nav2），属 HYPOTHESIS。
   - **STOPPED_LATE 这个标签会误导**，建议改名，例如 STOPPED_HIT_WHILE_STATIONARY，并和“停晚了”分开。
4. **融合 / 记忆（F）**：这 7 次里没有一次能指向记忆。
   - 唯一相关的观察：E1 接触后 8.2–10.5 s 有 23 拍 `false_hit` 拦截（行人已离开，守卫仍按记忆里的占据停车）。这是假阳性，与接触无关。
5. **执行（X）**：7 次都没有断点，ex 按 1 拍延迟、1.5 m/s² 跟随 sent。

---

## 4. 追踪缺口和最小反例方案（任务 4）

### 4.1 每段链路缺的字段（建议 DEV / 台架补）

| 链路 | 现在没有记的 | 影响 | 建议加的字段 |
|---|---|---|---|
| 真值 | 每拍行人位置、速度；yield 行人的暂停状态（`_mv_paused`）；仿真时刻 | 本次靠脚本重建（无 yield 才可行），yield 场景无法重建 | tick 加 `t`、`movers: {name: [x0, y0, x1, y1, vx, vy, paused]}` |
| 感知 P | 本拍生成的网格：seq、生成时刻、对应位姿；行人格子里可见 / 不可见 / 侧盲带各多少 | “看没看见”只能离线复算 | `per: {seq, gen_t, deliver_t, mover_vis_cells, mover_hidden_cells, mover_band_cells}` |
| 融合 F | ObstacleView 的帧队列（帧数、最老帧龄）；`lookup` 对扫掠点的结果：挡 / 空 / 未知各多少，空的来自哪一帧（龄）、是否来自 `_self_swept` | 无法证明或排除“记忆说空” | `view: {n_frames, newest_at, used_frame_age, lookup_hit, lookup_unknown, free_from_old, free_from_self}` |
| 守卫 G | **ok 的结论**（现在只记非 ok）；扫掠区参数（reach、`moving` 列表、`w_now`）；hit 点的位置；`_depart_turn` 是否生效 | 无法区分“判 ok”和“没调用”，也算不出守卫自己的扫掠区 | 每拍 `guard: {called, ok, kind, reach_m, n_pts, n_hit, n_unknown, nearest_hit_xy, depart}` |
| 仲裁 A | `_drive` 里各项限速：看得清、遮挡、任务、区域、限速区；`_vis_cap` 的 v_clear、v_dyn 和最近动态物距离；`_fit` 前后；`_look_go` / `_edge` / 后退等分支；`UNKNOWN_SLOW` 是否生效 | 限速来源只能靠数值猜（现在 `_log_cap` 被 run_cl_dev 的 `logging.disable(WARNING)` 吞掉） | `cap: {parts..., why, v_dyn_d}`、`branch` |
| 控制 C | 发给 Nav2 的限速 `_nav2_speed`；网格转发到 Nav2 的时刻；Nav2 cmd 的时间戳（c[1]）和本拍的 want；每拍 `nav2_wait_ms`（现在只有汇总分位数）；MPPI 选中的轨迹、代价图里有没有这个行人 | 无法判断 Nav2 是没看见、看见了但没绕，还是绕得太晚 | `nav2: {speed_lim, grid_tx_t, cmd_stamp, want, wait_ms}`；Nav2 侧可选导出局部代价图摘要 |
| 执行 X | SimRobot 的延迟队列、减速是否受限、步态切换 | 目前 ex 够用 | `ex_limited: decel / gait` |
| 判定 | 接触点在机身哪一侧（前 / 侧 / 后）、行人相对速度方向（谁撞谁）；特征接触拍和 metrics 接触拍差 1 拍；rig `crashed` 和 metrics 不一致 | 本节要手算接触侧；标签有 ±1 拍漂移 | `contact.side`、`contact.rel_v`；特征改用 metrics 的 contact 拍；报告统一用 metrics 口径 |

### 4.2 每类一个最小反例（只是提案，**没有跑**）

每个反例都是单变体、单场景、1–3 个种子的小台架运行，统一用 `--pace 1.0 --movers2 --metrics`。

| 编号 | 针对的断点 | 场景 + 种子 + 时间窗 | 改动（仅研究用） | 预期：支持假设 / 推翻假设 |
|---|---|---|---|---|
| CX-P | 感知视野锥（E2、E3） | dev sfd_cross_fast#2000（t 4.0–6.5 s）、sfd_cross#2002（t 3.0–6.6 s） | 把 `假感知` 的视野临时放宽：`cone=False`（前方整半平面）或 cone_half = 1.5，其余不变 | 接触消失或变成 CAPPED / STOPPED → 视野是必要原因。仍然 NO_REACTION → 守卫的侧面结构才是主因（与第 3 节 E2 的 G 列互证） |
| CX-G | 守卫没有预测（E1、E4） | dev sfd_cross#2000（t 4.5–6.7 s）、sfd_cross_fast#2002（t 5.0–6.6 s） | 打开 run_cl_dev 已有的研究开关 `--yield-ttc 1.5`（SF11 行人 TTC 让行），其余不变 | 两次都不再接触，而且让行出现在 E1 的 5.5 s / E4 的 6.4 s 之前 → 支持“守卫缺预测”。仍然接触 → 指向感知延迟或执行 |
| CX-C | 流水线延迟（E4） | dev sfd_cross_fast#2002（t 6.0–6.7 s） | 研究补丁把 rig `_feed` 的 0.15 s 改成 0.05 s（或 ROBOT latency 改 0）；守卫 hit 应提前 1 拍 | 反事实算出 tick 64 停车就不撞：不撞则支持时序是共同原因。仍然撞 → 推翻 |
| CX-A | 仲裁 / 规划：迎面无解（E5–E7） | dev sfd_oncoming#2000–2002（t 3.5–6.6 s）；对照组 sfd_oncoming_y（已有，0 接触） | 只开 `--no-guard`（看 Nav2 自己能不能侧让），以及 `--yield-ttc 1.5` 各一组 | no-guard 不撞 → 守卫停车是有害的仲裁。no-guard 撞得更重或照样撞 → 断点在 Nav2 避让（C）。TTC 让行能否在约 2.5 s 前触发侧让，决定“早停”在场景外是否也无解 |
| CX-F | 记忆（本批无证据，留作探针） | dev sfd_cross#2000 接触后 8.2–10.5 s（E1 的 23 拍 `false_hit`，tick 82–105） | 不改策略，只按 4.1 加 `view.*` 字段重跑同种子 | 看 `false_hit` 拍里 hit 点是否来自龄 > 1 s 的旧帧 → 坐实“占据记忆偏粘”。这只影响假阳性，不是接触原因 |

### 4.3 额外建议

- 以后报告 R65 类结果时：
  - 特征统一用 metrics 的 contact 拍；
  - 把 STOPPED_LATE 拆成“停晚了”（E4 型）和“停着被撞”（E5–E7 型）；
  - 注明 sfd_oncoming / sfd_cross 的行人不避让、到 t1 会消失。
- strict 在 cross 类场景的 0 接触是时间错开造成的，不能当作“strict 能处理横穿”的证据。
