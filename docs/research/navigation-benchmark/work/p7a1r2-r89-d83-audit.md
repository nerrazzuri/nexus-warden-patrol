# R89 第 2 轮:D83「原生消费身份配对器」独立复核

> **RES 主线程按语（2026-12-09）**
> - 本文由研究线子 Agent 写成，主线程已复跑 25 条合成反例，结果一致：13 MEETS / 12 GAP。
> - 文中 scratchpad 路径已迁入仓库：
>   - 脚本在 `research/navbench/p7a1/r2/r89_aux/`；
>   - 结果在 `runs/navigation-benchmark/p7a1/r2/r89/`。
> - **过程事件**：子 Agent 第一次运行时用了 `python -I`，在 DEV 工作树里写进 7 个 `__pycache__` 文件。这些文件被 git 忽略，不是受控文件，已删除。主线程用 `git status --ignored` 复核，结果为空。


- 对象:DEV 工作树 `/media/liang/E/navbench-wt/p7a1r2-dev`(HEAD `3464abd5`,D83 = `f33319ea`),只读。
- 范围:`nexwar_contract/identbridge.py`、`nexwar_agent/native_ident.py`、`nexwar_contract/src_ident.py`(被 D83 复用的 `SrcIdentTracker`)、`tools/d83_ident_replay.py`,以及 `motion_permit.py` / `bridge_localizer.py` / `nexwar_localizer/core.py` 的接线情况。
- 不在范围:D84 全链回放(NOT_RUN,等 W1 窗口);机器人、ROS、引擎、Nav2 都没碰。
- 状态词:CONFIRMED / HYPOTHESIS / UNKNOWN / NOT_CHECKED / GAP / MEETS。证据级别:SRC(读代码)、SYN(合成反例)、LOG(录包回放)。

## 0. 结论摘要

1. D83 只做到**身份层的一部分**:用时戳完全相等配对,外加 epoch / out_seq / 冻结 / 时钟回拨 / 积压 / 会话检查。这些检查本身有效,合成反例里 13 条 MEETS。
2. **输入完整层没有判定**。跳号只计数,不拒、不降级。雷达在进引擎**之前**就丢的帧(DDS 丢帧),引擎侧序号照样连续,所以连计数都没有。真实数据里 D72 有 2 处、D73 第 2 次有 3 处 ≥ 2 s 的输入缺口,这些点全部判 `proven`,`tracker_gaps` 是 0。(LOG,CONFIRMED)
3. DEV 报的 `tracker_gaps = 6 / 10`(D73 第 2 / 1 次)**不是丢帧**。那是 −1 s 重复键被拒以后,这几帧没喂给 tracker,下一帧序号看起来跳了,属于统计副作用。按身份报文逐条重算,引擎侧序号跳号是 0。(LOG + SRC,CONFIRMED)
4. **位姿正确层完全不检查**。`IdentBinder.on_pose(stamp_ns)` 只收时间戳,根本看不到位姿值。真实数据里,D73 第 1 次(先验错,INVALID)有 246 条位姿能在参考里找到同一时戳,246 条都判 `proven`,而且全部偏差 > 0.5 m(244 条 > 2 m,中位 557 m)。D73 第 2 次(跑飞)163 条可比:161 条偏差 > 2 m,中位 43 m,也都判 `proven`。(LOG,CONFIRMED)
5. 负时戳只在报文入口 `parse_ident` 被拒(SYN C02 MEETS)。DEV 回放工具直接构造 `Ident`,绕过了这道检查。结果 −1 s、0 条 IMU 的第一条输出被判 `proven`,第 1、2 次各 1 条。(LOG,CONFIRMED)
6. REV-7A1-01 三级:(a) 错位姿能通过身份检查:**CONFIRMED**。(b) 从 D83 到 TRACKING / 可信状态:**没找到路径**。(c) 从 D83 到运动许可:**没找到路径**。D83 没被任何生产模块导入。生产许可用的是 D53 推导身份,它同样只证明身份,不证明位姿;这一点见 §4。

## 1. 四层逐层对照(SRC)

| 层 | D83 实际检查了什么(file:line) | 判定 |
|---|---|---|
| **身份正确** | 位姿和身份按 `stamp_ns == pose_stamp_ns` 完全相等配对(`native_ident.py:83-136`);会话(`:117-122`,`:70-79`);重复 / 迟到(`:87-95`,`:123-129`);引擎换 epoch(`:109-116`;`src_ident.py:123-128`);out_seq 不前进(`src_ident.py:129-132`);输入冻结 / 时钟回拨(`src_ident.py:141-145`);报文入口要求时戳 ≥ 0(`identbridge.py:29-32,86`)。**没有检查**:位姿时戳是否落在所消费输入的时间范围内;位姿时戳是否单调;键是否在 `_done` 记忆(`native_ident.py:179`,4×256 键)以外重复。回放工具绕过 `parse_ident`(`tools/d83_ident_replay.py:28-29`)。 | **PARTIAL** |
| **输入完整** | 引擎侧雷达序号跳号只累加到 `gaps`,**不拒**(`src_ident.py:146-149`)。积压只在 `recv_ns` 非空时才检查(`src_ident.py:150-153`),而报文允许 `recv_ns=null`(`identbridge.py:83-87`)。`from_superlio` 读不到引擎自报的 `backlog` 和 `dropped_old`;`imu_n=0` 只是不加 IMU 输入,并不拒(`src_ident.py:79-84`)。上游(进引擎前)丢帧看不见。 | **NOT VERIFIED**(只有统计) |
| **输出新鲜** | 配对窗口 0.5 s,用代理自己的单调钟计(`native_ident.py:48,138-151`);所有输入都声明复用时,不刷新鲜度(`:164-168`);`freshness_why(now, fresh_s)`(`:193-198`)。鲜度锚在**代理收到**的时刻,没有拿引擎产出时刻(`proc_ns`)跟收到时刻比。整对输出一起晚到,照样算新鲜(SYN C18)。没接进许可(全仓 grep:`native_ident` 只被测试和工具导入)。 | **PARTIAL** |
| **位姿正确** | 不检查。`on_pose(stamp_ns: int)` 只收时间戳(`native_ident.py:83`);文档自己写了「原生身份不证明位姿正确」(`native_ident.py:21`,`identbridge.py:14`)。 | **NOT VERIFIED**(DEV 已声明) |

## 2. 合成反例(SYN)

脚本 `r89_d83_syn.py` 是自己写的,判据(oracle)按所有者的四层要求来定,没有用 DEV 测试的 helper。只导入 DEV 生产模块。结果在 `syn_results.jsonl`。**合计 25 条:MEETS 13,GAP 12。** GAP 里 C12、C24 两条是 DEV 已声明的限制。

| ID | 层 | 情况 | 期望 | 实际 | 判定 |
|---|---|---|---|---|---|
| C01 | 身份 | 正常一对一(对照) | proven | proven | MEETS |
| C02 | 身份 | 只有位姿时戳 = −1 s,走 `parse_ident` | 拒 | ContractError | MEETS |
| C03 | 身份 | −1 s 时戳、3 条不同输出共用一个键,走回放工具同款路径(直接构造 Ident) | 一条都不该 proven | 第 1 条 proven,其余 dup | **GAP** |
| C04 | 身份 | 位姿时戳比所消费雷达帧末尾晚 10 s | 拒 | proven | **GAP** |
| C05 | 身份 | out_seq、输入都前进,位姿时戳却倒退 | 拒 / 标记 | proven, proven | **GAP** |
| C06 | 身份 | 同一身份原样重发 | dup_ident | dup_ident | MEETS |
| C07 | 新鲜 | `_done` 淘汰后,旧的整对重发 | 拒 | out_seq 拒 | MEETS |
| C08 | 身份 | `_done` 淘汰后,同一时戳键被新输出复用 | 识别键重复 | proven | **GAP** |
| C09 | 身份 | out_seq 2 比 1 先到 | 拒 1 | out_seq 拒 | MEETS |
| C10 | 身份 | 旧身份(雷达序号相同、没声明复用)挂到新位姿键上 | frozen | frozen | MEETS |
| C11 | 身份 | 序号前进、输入时间还是旧的 | clock_back | clock_back | MEETS |
| C12 | 身份 | 旧内容换新时间戳(序号、时间都前进) | 无法识别 | proven | GAP(DEV 已声明) |
| C13 | 输入 | 雷达引擎侧跳号 1,2,6 | 拒 / 降级 | proven,gaps=3,fresh=True | **GAP** |
| C14 | 输入 | 进引擎前丢帧:序号连续,时间跳 2.6 s | 判缺口 | proven,gaps=0 | **GAP** |
| C15 | 输入 | native 身份没有 IMU 输入 | 判不完整 | proven | **GAP** |
| C16 | 输入 | `recv_ns=null`,积压检查被跳过 | 仍能判积压 | proven | **GAP** |
| C17 | 输入 | proc − recv = 400 ms | backlog | backlog | MEETS |
| C18 | 新鲜 | 整对输出在引擎产出约 0.1 s 后、代理侧却 5 s 后才到 | 不算新鲜 | proven,fresh=True,freshness_why='' | **GAP** |
| C19 | 新鲜 | 同一帧全部声明复用,连续出 11 条 | 不刷新鲜度 | proven=11,fresh=False,2 s 后报不新鲜 | MEETS |
| C20 | 新鲜 | 身份晚 0.6 s 才到 | missing → late | missing_ident, late_ident | MEETS |
| C21 | 新鲜 | 帧头钟比代理墙钟差 230 天 | 身份不受影响,鲜度不拿帧头比墙钟 | proven,鲜度正常 | MEETS |
| C22 | 身份 | 引擎重启后,旧 epoch 迟到 | epoch_mid | epoch_mid | MEETS |
| C23 | 身份 | 旧会话的身份 | old_session | old_session | MEETS |
| C24 | 位姿 | 身份全对,位姿值错(on_pose 只收 stamp) | 不得当位姿正确 | proven | GAP(DEV 已声明) |
| C25 | 身份 | 交叉:身份写的是上一帧输入,键却是下一条位姿 | 拒 | proven | **GAP** |

按层合计:身份 14 条(MEETS 8,GAP 6);输入 5 条(MEETS 1,GAP 4);新鲜 5 条(MEETS 4,GAP 1);位姿 1 条(GAP 1)。

## 3. 录包回放(LOG)

### 3.1 复现 DEV 的数字(`tools/d83_ident_replay.py`,只读,输出在 `replay_dev_tool.jsonl`)

| 录包 | 位姿 / 身份(分母) | proven | 拒绝码 | 覆盖 | 配对 P50/P95/max ms | 最长新鲜断档 s | tracker_gaps |
|---|---|---|---|---|---|---|---|
| D72 smoke-map | 351 / 351 | 351 | — | 1.0 | 0.066 / 0.098 / 0.152 | 3.994 | 0 |
| D73 第 3 次(0.5x) | 318 / 318 | 318 | — | 1.0 | 0.063 / 0.228 / 0.345 | 2.654 | 0 |
| D73 第 2 次(1x,FAIL) | 255 / 255 | 249 | dup_pose 6,dup_ident 6 | 0.9765 | 0.078 / 0.105 / 0.215 | 2.375 | 6 |
| D73 第 1 次(INVALID) | 387 / 387 | 377 | dup_pose 10,dup_ident 10 | 0.9742 | 0.22 / 0.306 / 0.628 | 1.732 | 10 |

跟 D83 文档 §2 的表**完全一致**(CONFIRMED)。DEV 测试 17 条也全过(`pytest_d83.txt`)。

### 3.2 独立逐层核算(`r89_d83_replay_audit.py`,结果在 `replay_audit.jsonl`)

参考值取 D73 第 3 次(0.5x,DEV 判 PASS)**同一帧头时戳**的输出,只比平面 xy。注意:参考本身不是真值,第 3 次前约 9 s 自身误差 0.2–1.15 m(见第 1 轮)。D72 是建图模式,坐标系不同,所以**不可比**(算出来 18 m 是坐标系差,不当证据)。

| 层 | 指标 | D72 | D73-3 | D73-2 | D73-1 |
|---|---|---|---|---|---|
| 身份 | 负时戳(−1 s)仍判 proven | 0 | 0 | **1** | **1** |
| 身份 | proven 但位姿时戳不在输入时间范围内 | 0 | 0 | 1(就是 −1 s 那条) | 1(同上) |
| 身份 | proven 且 imu_n = 0 | 0 | 0 | 1 | 1 |
| 身份 | 位姿时戳不递增的步数 | 0 | 0 | 6 | 10 |
| 输入 | 第一条输出用的 in_seq(之前 n−1 帧没出输出) | 7 | 12 | 12 | 12 |
| 输入 | 引擎侧序号跳号(逐条重算) | 0 | 0 | **0** | **0** |
| 输入 | DEV tracker_gaps | 0 | 0 | 6 | 10 |
| 输入 | 传感器时间缺口 > 1 s / > 2 s | 4 / **2** | 3 / 0 | 6 / **3** | 3 / 0 |
| 输入 | 最大缺口 s | 3.9 | 1.2 | 3.7 | 1.9 |
| 输入 | 引擎自报 backlog 最大值(D83 不读) | 0 | 6 | 5 | 7 |
| 新鲜 | 引擎 recv→pub ms P50/P95/max | 1.7/7.7/23.7 | 2.1/12.8/35.1 | 1.7/8.0/19.1 | 3.4/6.1/18.2 |
| 位姿 | 有参考的 proven 条数 | 不可比 | 318(自比,0 m) | 163 | 246 |
| 位姿 | proven 且偏差 > 0.5 m / > 2 m | — | 0 / 0 | **162 / 161** | **246 / 244** |
| 位姿 | 偏差 P50 / P95 / max m | — | — | 43.2 / 68.7 / 73.9 | 557 / 1643 / 1766 |

解读:

- DEV 的 `tracker_gaps` 6 / 10 跟 −1 s 重复键的条数**完全一样**。被判 `dup` 的身份没进 tracker,下一条有效身份的序号因此看起来跳了。真实的引擎侧跳号是 0。**这个统计不能当丢帧率用。**(CONFIRMED,LOG+SRC:`native_ident.py:123-129` 在 `_pair`/`tracker.feed` 之前就 return 了。)
- 真正的输入缺口在传感器时间上(D72 2 次、D73-2 3 次 ≥ 2 s),D83 对它们**没有任何判定**。这跟第 1 轮「1 倍速跑飞的起点 = 约 2.6 s 雷达缺口」(HYPOTHESIS,强)是同一类缺口:跑飞前后的输出全部判 `proven`、`fresh=True`。
- D72 补丁在报文里给了引擎侧的 `backlog`(排队帧数)和 `dropped_old`,`from_superlio` 都没读。这两个字段的确切语义没核对补丁源码:**UNKNOWN**。

### 3.3 关于时钟偏差(230 天)

D83 的鲜度只用代理自己的单调钟,不拿帧头跟墙钟比。所以 230 天偏差**不影响** D83(SYN C21 MEETS)。反过来,D83 也**发现不了**这个偏差。数据里的帧头时戳约等于 2026-04-17,跟第 1 轮的发现一致。

## 4. REV-7A1-01 三级

| 级 | 问题 | 结论 | 证据 |
|---|---|---|---|
| (a) | 错位姿能不能通过 D83 身份检查 | **CONFIRMED:能** | SYN C24、C25;LOG:D73-1 有 246/246、D73-2 有 161/163 条 > 2 m 的错位姿判 `proven`。`on_pose` 只收 stamp(`native_ident.py:83`) |
| (b) | D83 的 proven 能不能让定位变成 TRACKING / 可信 | **没找到路径**(SRC,只到 grep 和读代码这一级) | `native_ident`、`IdentBinder`、`identbridge` 只被 `tests/test_d83_native_ident.py` 和 `tools/d83_ident_replay.py` 导入。`tracking` 由定位器 `nexwar_localizer/core.py:562-592` 的 `_judge` 决定,依据是有没有先验、在不在载图、雷达有没有数据、匹配跳不跳,**不看**身份。生产定位桥仍是协议 2(`locbridge.PROTO`)。另外(不属于 D83):`_judge` 本身也没有位姿正确性判据,只有 `_jump_lost`;D73-1 这类错收敛能不能拿到 tracking,这里没做实验 → **HYPOTHESIS**(按代码看很可能能) |
| (c) | D83 的 proven 能不能让运动许可放行 | **没找到路径**(SRC) | 许可的源端证明看的是 `motion_permit.py:436-440`(`REQUIRE_SRC_PROOF = True`,`:109`),调的是 `BridgeLocalizer.freshness_why`(`bridge_localizer.py:627-660`,**D53 推导身份**),不是 D83 的 `IdentBinder.freshness_why`。D53 那条同样只证明「对上了更新的雷达帧」,文档自认识别不了旧内容换新戳(`bridge_localizer.py:640-641`)。所以在生产许可链上,错位姿在 D53 这一关**一样会过**。后面的 bounds / caps / 降级窄道各关能不能挡住错位姿,本轮 **NOT_CHECKED** |

## 5. 建议(给开发线,不改代码)

1. 输入层要有判定,不能只计数:传感器时间缺口(相邻 `start_ns − 上一帧 end_ns`)超过门限,就判「输入不完整」,并且不刷新鲜度。引擎自报的 `backlog` / `dropped_old` 读进来,先只做诊断也行。
2. 身份层补三条:位姿时戳 ∈ [输入起, 输入止 + ε];同一 epoch 内位姿时戳严格递增;负时戳、0 IMU 在 tracker 这一层就拒(别只靠 `parse_ident`,回放工具绕开了它)。
3. `tracker_gaps` 改为对**所有**收到的身份计数(包括被 dup 拒的),或者改个名字,免得被当成丢帧率。
4. 鲜度:按 epoch 估一个「引擎钟 → 代理钟」的偏移,用它判输出年龄(C18)。
5. 位姿正确性必须另外给证据(3D 打分 / 独立参考)。D83 的 `proven` 在任何报告里都只能写成「身份对上」。

## 6. 没做 / 限制

- D84 全链回放:**NOT_RUN**(要 W1 窗口)。
- 参考位姿是 D73-3 自己的输出,不是真值;D72 坐标系不同,不可比;航向没比(记录里没有朝向)。
- D72 补丁源码(`backlog` / `dropped_old` / −1 s 的来源)没读:**UNKNOWN**。
- 运动许可在 D53 之后各关对错位姿的拦截效果:**NOT_CHECKED**。
- **操作事故(已自行恢复)**:第一次跑合成脚本时用了 `python -I`。`-I` 会忽略 `PYTHONDONTWRITEBYTECODE` / `PYTHONPYCACHEPREFIX`,结果在 DEV 工作树里生成了两个 `__pycache__` 目录(`packages/contract/src/nexwar_contract/__pycache__`、`packages/robot-agent/src/nexwar_agent/__pycache__`,共 7 个 .pyc)。这两个目录都是 git 忽略的,不涉及受控文件。工作树 checkout 时间是 19:26:52,这两个目录创建于 19:32:06,确认是本次产生的,已删除。之后 `git status --porcelain --ignored`(排除 .venv)为空。

## 7. 资源

| 运行 | 墙钟 | 峰值 RSS |
|---|---|---|
| DEV 回放工具(4 个录包) | 0.12 s | 17.7 MB |
| 合成反例(25 条) | 0.10 s | 18.4 MB |
| 独立回放核算 | 0.10 s | 17.6 MB |
| DEV pytest test_d83(17 条) | 约 0.6 s | 约 40 MB |

## 8. 文件

- `/tmp/claude-1000/s/465347536984/scratchpad/r89/p7a1r2-r89-d83-audit.md`(本报告)
- `/tmp/claude-1000/s/465347536984/scratchpad/r89/r89_d83_syn.py`、`syn_results.jsonl`、`syn.err`
- `/tmp/claude-1000/s/465347536984/scratchpad/r89/r89_d83_replay_audit.py`、`replay_audit.jsonl`、`replay_audit.time`
- `/tmp/claude-1000/s/465347536984/scratchpad/r89/replay_dev_tool.jsonl`、`replay_dev_tool.time`、`pytest_d83.txt`
