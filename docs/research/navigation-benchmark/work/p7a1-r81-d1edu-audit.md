# P7A.1 R81：D1 EDU 现有 2D 雷达资产只读审计 —— REUSE / ADAPT / REPLACE / BLOCKED 矩阵

> **全文 PROVISIONAL（暂定）**。这是只读研究，不是选型，也不是放行决定。
> **D1 Max 现场雷达（"M10"？）的真机标定（CAL）和验收（ACC）一律 BLOCKED**：本文没有一条 M10 真机证据，N10P 的证据**不能**拿来当 M10 的证据。
> 本文**不推荐** AMCL 或 SLAM Toolbox；下面提到 slam_toolbox，只是因为现有资产依赖它。**3D 投影不算真 2D 雷达。**

- 日期：2026-12-07（RES，第 7A.1 阶段，R81）
- 写入范围：只新建本文件。没有提交，没有改其他文件。
- 研究工作树：`navigation_research`，分支 `research/navigation-benchmark`，HEAD `308c3b71`（预注册 §0）。

## 0. 来源、基线、证据等级、做过什么

### 0.1 来源（全部只读）

| 来源 | 版本 | 怎么读的 |
|---|---|---|
| 外部仓库 `nexwar-d1edu` | `main` = `origin/main` = `268159bb`（8 个提交，`e3a12f6` → `268159b`），工作区干净 | `cat`、`git log`、`git show` |
| 外部仓库 `vendor/`（厂家 SDK v0.2.7、URDF `edu_description`） | 同上，`e3a12f6` 引入 | 只看 LICENSE 和目录 |
| `/home/liang/Projects/D1_Max/d1edu-vendor` | 不是 git 仓库 | 只列目录：说明书 PDF（`D1 Edu产品说明书 _CN&EN_v2.0_20260204.pdf`）、SDK 开发指南 PDF、`sdk/agibot_D1_Edu_v0.2.7`、`urdf/edu_description`。**PDF 没有读** |
| `/media/liang/E/D1_Max/upper/D1EDU_N10P_MOUNT` | 不是 git 仓库 | **只列目录**（按指令）：`cad/`（含 `params_v2.py`、`heightmap*.py`、`build_v2.py` 等）、`docs/`、`oem/`、`out/`、`renders/`、`README.md`、`README_V2.md` 和多份 `.bak`。**没有读内容**，所以支架上的雷达离地高度、遮挡角在本文仍是 UNKNOWN |
| 主仓库分支 `feat/w80-d1edu-model` | `8d416731`（本地 ref，= `origin/feat/w80-d1edu-model` 的本地缓存） | `git show 8d416731:…`、`git log master..8d416731` |
| DEV 只读基线 | `dev-phase7a@cbe7aba5`，工作树 `/media/liang/E/navbench-wt/p7a1-dev`（干净） | `cat` |
| RES 旧审计 | `work/p7a-r79-audit.md` | `cat` |

**PR #398 的状态**：`ae6f799` 的提交说明写着“要主仓库 PR #398（--robot-model、--mapping-orchestrator）”；DEV D71 文档（`开发线第7A阶段-D71-…md` 第 17 行）把 PR #398 对应到分支 `feat/w80-d1edu-model`（`8d416731`）。本机断网，**GitHub 上 PR #398 是开着、已合并还是关了，最终 SHA 是多少：UNKNOWN**。（审计时有一条只读命令 `git ls-remote` 误触网络，结果没有采用，结论不受影响。）

本地 `master` 是 `bbb38f63`（2026-11-20），`master..8d416731` 共 123 个提交；W80 相关的只有 `faeb4079`、`5d089206`、`8d416731` 三个。

### 0.2 证据等级

| 标记 | 含义 |
|---|---|
| **SRC** | 读过代码（文件 + 提交 + 行号） |
| **TEST** | 仓库里有测试，并且本次跑过、通过（见 §5）。**输入都是合成数据或台式机抓包，不是机器人上的数据** |
| **LOG** | 仓库里有真实运行留下的文件。全部资产里只有一份：`tests/data/n10p_desk.bin`（7397 字节，sha256 `2a417bfa…466a`）。这是 11-25 在**台式机**上对着真雷达抓的 80 包，**没装在机器人上** |
| **CLAIM** | 只有提交说明或文档这么说，没有日志或文件能核对 |
| UNKNOWN | 没有任何证据 |

### 0.3 做过什么（全部非侵入）

- 只读：`cat`、`git show`、`git log`、`git ls-tree`、`ls`/`find`（目录列表）。
- 跑了外部仓库的单元测试（详情和偏离见 §5）：最后结果 **49 过、1 跳过**。
- 在 scratchpad 里离线解析 `n10p_desk.bin`，并在合成房间上给 `Map2D.track` 计时（§6.1、§6.2）。
- 没起 ROS 节点，没碰串口或硬件，没安装任何东西，也没写入任何仓库。跑测试前后 `git status --short --ignored` 一样（§5）。

---

## 1. 结论摘要（headline）

1. **对 R79 审计的更正**：R79（`p7a-r79-audit.md` §1.1）的结论是“基线里没有任何 2D 雷达驱动 / LaserScan 生产消费者”。**对主仓库来说这句话成立**，但它没看外部仓库。外部仓库 `nexwar-d1edu@268159b` **已经有一整套 N10P 2D 资产**：驱动、2D 定位跟踪、2D 感知、2D 建图编排、出图、Nav2 参数、装机脚本和现场卡，**全部是 D1 Edu 用的**。
2. **雷达型号**：外部仓库自己写的是 **Wheeltec N10P**（`docs/设计.md:3` 引用户原话；`README.md:9`；驱动 `n10p.py`）。DEV D71 文档第 14 行说“`n10p.py`（**就是 M10**，模块名历史遗留）”，**没有证据支持**，而且跟外部仓库自己的文档矛盾。D1 Max 现场用哪型 2D 雷达（M10 / M10P / N10 / N10P…）**仍然 UNKNOWN**。
3. **证据很薄**：除了台式机上那 80 包，所有“真雷达 / 真 ROS 跑通”都只是 **CLAIM**。主仓库 `docs/真机验证.md` Q 节 Q01–Q10（`8d416731`）**全部 ⬜ 没做**：机器人上的建图、定位、导航一次也没有记录。
4. **矩阵一句话**：

   | 对象 | 结论 |
   |---|---|
   | D1 Edu / N10P | **ADAPT 4 项**（驱动、时间/里程/IMU、故障检测与停止、地图身份）· **REPLACE 1 项**（地图版本里冒充 3D 的占位文件）· **NEED_MORE_EVIDENCE 8 项**（真建图、已知初值、连续定位、重定位、歧义、打包、许可证、算力）· **BLOCKED 2 项**（扫描平面覆盖、无人值守安全）。**没有一项可以原样 REUSE 到产品**；能原样复用的只有不依赖传感器的纯函数工具：`mapfiles` 的 PGM/PNG 写盘、`nav2params` 的替换校验 |
   | D1 Max / "M10" | **全部 BLOCKED**：没有设备、录包、铭牌和协议对照 |

5. **最大的几个具体缺口**（细节见 §4、§6）：
   - 时间戳用主机墙上时间，按批次给、不是按包给；`time_increment = 0`，没有运动畸变信息；
   - 里程没有按扫描时刻对齐；
   - 连续跟踪没有任何多解 / 歧义检查；
   - 质量门槛按假房间定，全局重定位门槛按 D1 Max 3D 数据定；
   - 地图版本里不记雷达型号、驱动、序列号，还用占位文件冒充 3D 先验；
   - 雷达离地高度和遮挡没量过；
   - 没有物理急停；
   - 量程 12 m 没核过：台式机抓包最远只有 2.8 m。

---

## 2. 主仓库 vs 外部仓库：分开说

| 问题 | 主仓库（`8d416731`、`cbe7aba5`、本线 HEAD） | 外部仓库 `nexwar-d1edu@268159b` |
|---|---|---|
| 有没有真 2D 单线雷达驱动 | **没有**。`git grep -iE "N10P\|\bM10\b\|LSM10"` 在 py/yaml/json/docs 里只命中测试突变编号（如 `docs/W00-完工报告.md:74` 的 “M10 派遣客户端不去重”），跟雷达无关（同 R79 §1.1） | **有**：`src/nexwar_d1edu/n10p.py`（`fed563a`，383 行） |
| 历史上的 “2D” | `pointcloud_to_laserscan` 把 3D 点云切一层再喂 slam_toolbox（`docs/R阶段-ROS2与建图手册.md:53,274`；`config/params/*.yaml` 里的 `slam_toolbox:` 段），W08/W09c1 已退役。**这是 3D 投影，不是真 2D** | 不适用 |
| LaserScan 的生产消费者 | `cbe7aba5` 有 `nexwar_agent/backend_select.py`（D71）和 `nav2d.py`（D79），都是**默认不接线的原型**、只用合成数据；其余只有 `tools/` 下的投影 / 基准工具 | `scan2d.py`、`loc2d.py`、`obs2d.py`、`mapview.py`（都订真 `/scan`） |
| 机型档案 | 只在 PR #398 分支（`8d416731` `nexwar_agent/robot_models.py`），`dev-phase7a` 主线没有；档案字段（第 50 行）**没有任何传感器信息** | `deploy/robot-models/d1edu.json`（`268159b`）：相机、灯、换算、建图编排、6 个服务，**也没有雷达型号** |
| 2D 定位共用的部分 | `nexwar_localizer.core.LocalizerCore`、`BridgeClient`、`nexwar_agent.globalloc`（W41）、`obsbridge` 合同 | 直接 import 主仓库这些模块（`loc2d.py:29-30`、`obs2d.py:23`、`match2d.py:68-79` 用 `nexwar_contract.planning.costmap`） |

**对账结论**：

- “主仓库没有 M10 / 2D”：**成立**。
- “外部仓库已有 N10P 资产”：**成立**。
- 两者合起来，**不等于**“已经有 M10 支持”。

---

## 3. 资产清单（外部仓库，按提交）

| 提交 | 内容 | 文件 |
|---|---|---|
| `e3a12f6` | 开仓：设计稿、厂家 SDK v0.2.7（含 aarch64 / x86_64 `.so` 和 cpython-310 绑定）、URDF | `docs/设计.md`、`vendor/agibot_D1_Edu_v0.2.7/`、`vendor/edu_description/` |
| `48fe553` / `1ba04dc` | 旁路（厂家 SDK → D1 Max 旁路协议）；物理急停**暂不做** | `robot.py`、`sidecar.py` |
| `460a2c8` | 2D 定位（跟踪 + 接 LocalizerCore）+ 2D 感知（grid/wall/hb） | `scan2d.py`、`match2d.py`、`loc2d.py`、`obs2d.py`、`ros_nodes.py`、`tests/fake2d.py` |
| `ae6f799` | 2D 建图编排（slam_toolbox online_async + mapview 补边）、出图、Nav2 参数、装机、现场卡 | `slam2d.py`、`mapview.py`、`mapfiles.py`、`nav2params.py`、`deploy/*`、`docs/现场卡-D1Edu.md` |
| `fed563a` | N10P 驱动（协议是逆向的，**没有厂家文档**） | `n10p.py`、`tests/data/n10p_desk.bin`、`tests/test_n10p.py` |
| `3422bf2` | 读不出的束改当“不知道” | `scan2d.py:73-75` |
| `268159b` | 机型档案 | `deploy/robot-models/d1edu.json`、`install-d1edu.sh` |

---

## 4. 逐项审计

每一项都写：现有什么 / 证据等级 / 结论 / 明确缺口。**下面的结论都只针对 D1 Edu + N10P；对 M10 一律 BLOCKED**（§4.15）。

### 4.1 雷达驱动

**现有**：`n10p.py@fed563a`。

| 子项 | 现状（行号） | 证据 |
|---|---|---|
| 型号 | “Wheeltec N10P”（`docs/设计.md:3`，用户原话）；驱动内**没有**型号、固件、序列号自报 | CLAIM（型号）；SRC（不自报） |
| 接口 | USB 串口，CH9102 `1a86:55d4`（`:49-50`）；按 sysfs 找口（`find_port` `:163-176`）；用 termios、不用 pyserial（`open_port` `:179-194`） | SRC |
| 波特率 | 460800 8N1（`:41`、`:183-186`） | SRC + LOG（抓包能按这个参数解开） |
| 包格式 | 92 字节：`A5 5A` + 起始角（0.01°）+ 一包微秒数 + 41 个距离（mm，大端）+ `FF FF` + `FA FB`（`:5-9`、`Parser` `:65-98`） | SRC + LOG + TEST |
| 帧率与分辨率 | 一圈 24 包 × 15°，984 束，约 10 Hz（`:9`、`BEAMS` `:47`）。离线解析抓包：一包 4144–4189 µs（均值 4167），整圈 `scan_time` = 0.100 s | LOG（台式机）；“`/scan` 9.97 Hz”是 CLAIM（`fed563a` 说明） |
| 角度方向与零位 | 默认顺时针（`:11-14`、`:311-312`），“11-25 真雷达核过”；**`--zero-deg` 没核**（`:13`、`:313`） | CLAIM（方向）、TEST（换算 `test_direction_clockwise_maps_to_ros_ccw`）；零位 UNKNOWN |
| 时间戳来源 | **主机**：`time.time()` 在 `os.read` 返回后取一次（`:236`），**同一次 read 里的所有包共用这个时刻**（`Parser.feed(data, now)` `:241`）；圈的 stamp = 第一包的 t − 该包微秒数（`:157`）。是墙上时间，不是单调时间（`:349-351` 注释：要跟代理按墙上时间发的 `/clock` 对齐）。**包里没有设备时间戳** | SRC |
| 每束时间 | `time_increment = 0.0`（`:356`）：下游没法去运动畸变 | SRC |
| 无效束 | 0、0xFFFF、< 0.05 m、> 12 m 一律发 **NaN**（`:48`、`:153-154`），不发 inf（`:16`）。下游 `scan2d.beams` 把 NaN 当“不知道”、整束丢掉（`:73-75`，`3422bf2`） | SRC + TEST（`test_invalid_and_out_of_range_are_nan`、`test_读不出的束不知道_不算空也不算挡`） |
| 量程 | `RANGE_MAX = 12.0`（`:52`）是写死的；**抓包里最远只有 2.798 m**，12 m 没核 | LOG（2.8 m 上限）；12 m 是 UNKNOWN |
| 半圈 | 少于 20 包（`MIN_PACKETS` `:54`）不发；**20–23 包的残圈照样发出去，没有标记**（`:136-138`） | SRC；LOG：抓包第一圈只有 22 包，缺的 82 束是 NaN，被发出去了 |
| 断线 | 1 s 没数据只打警告（`:226-228`）；读错 / 拔掉后 1 s 重开、不退出（`:245-247`） | SRC；没有测试覆盖 |
| ROS 发布 | `/scan`，RELIABLE、depth 5（`:339-340`）；frame 来自 `NEXWAR_D1EDU_LASER_FRAME`（缺省 `laser`） | SRC |

**结论（N10P）：ADAPT**。解包和拼圈可以留用（有 LOG + TEST）。

**缺口**：

1. 时间戳要改成按包取（或者至少按到达估计、减去 USB 缓冲延迟），换成单调时钟或核对过的时钟，并且实测延迟；
2. 残圈要带标记或者不发；
3. 驱动要自报身份：型号、固件、序列号，协议里有没有这些 UNKNOWN。`1a86:55d4` 是 CH9102 串口芯片的号，**不是雷达独有的**（DEV D71 文档第 15 行也这么说）；
4. 零位要上机核；
5. 量程 > 3 m、低反射、玻璃都要核；
6. 协议是逆向的，固件一变可能就失效；
7. 断流现在只打日志，没有发出健康信号（下游由 LocalizerCore 的 `NO_SCAN_S` 兜底，见 4.10）。

**结论（M10）：BLOCKED**。

- R79 §2.1 引的厂家资料说 M10 也是 460800 bps、10 Hz、0.36°（约 1000 束/圈），跟 N10P 实测的 460800 / 10 Hz / 984 束**数值上接近**，但**接近不等于同一协议**：M10 的包格式没对照过（R79 也没读 M10 手册原文）。
- N10 是 230400 bps，跟 N10P 也不一样，说明同一家的型号之间就不能互套。

### 4.2 真 2D 建图

**现有**：

- `slam2d.py@ae6f799`：`Slam2DOrchestrator`。`start_record` `:151-186` 起 `ros2 bag record`（`RECORD_TOPICS` `:35` = `/scan /odom /tf /tf_static`）+ slam_toolbox `async_slam_toolbox_node`（参数 `:42-72`：`use_sim_time: true`、分辨率 0.05、`max_laser_range: 12.0`、`do_loop_closing: true`）+ mapview。
- `mapview.py`：在 slam_toolbox 栅格四周补 1 m “不知道”，外圈被打到 ≥ 2 次的格补成“挡”（`PAD_M` `:35`、`EDGE_MIN_HITS` `:37`、`_padded` `:71-92`）。理由是 Karto 算图范围时最大边少一格（模块说明 `:9-14`）。
- `mapfiles.write_version` `:125-144`：出一整版图。
- `rebuild` `:222-223`：**从录包重建直接报“不支持”**。

**证据**：

| 内容 | 等级 |
|---|---|
| 编排顺序、打包、补边逻辑 | TEST（`test_slam2d.py` 9 条，用假进程） |
| “真雷达 → slam_toolbox 出图”（`fed563a`）；“台式机真 ROS 冒烟、站点判能用”（`ae6f799`） | CLAIM |
| “补边后套图 0.80–0.90、定位差 3.5–7 cm”（`docs/设计.md:75`） | CLAIM，而且是假房间 |
| 机器人上建过的图 | **没有**（Q06 ⬜） |

**结论：NEED_MORE_EVIDENCE**。编排、出图这一层算 ADAPT 候选；**建图引擎本身不在本文评价范围，也不推荐**。

**缺口**：

1. 机器人上一张图都没有；
2. 回环做没做、做了几次没有记录（`build.json` `loop_closure.ran: false`，`mapfiles.py:112`）。图漂没漂只看起点到终点的距离；
3. 补边是绕开上游 bug 的补丁：外圈“挡”只按命中次数判，玻璃反光、行人也可能被补成墙；
4. 不能从录包重建，图做坏了只能重走；
5. 腿式里程在建图时的漂移没量过（`docs/设计.md:133`）；
6. 原始录包留在机器人上，但地图版本里**没有引用它，也没有摘要**（见 4.7）。

### 4.3 已知初值定位（人给位置）

**现有**：

- `loc2d.EduLocBackend.relocalize` `:176-185` → `_apply` `:187-192` → `Tracker.set_pose` `:83-85`：**把人给的位姿直接设成跟踪位姿**；
- 地图还在加载时，先存着最多 60 s（`PENDING_MAX_S` `:47`，`check` `:203-211`）；
- “可不可信”交给主仓库 `LocalizerCore`（重定位确认、σ 往下降；`test_人给位置_偏一点_跟上并且可信` 要求 6 s 内 σ < 0.3、`icp_quality` > 0.7）。

**证据**：TEST（`test_loc2d.py` 8 条，假房间 `fake2d.room`、射线合成扫描）+ CLAIM（`460a2c8`：“台式机冒烟，偏 15 cm/3°，首帧套回”）。

**结论：NEED_MORE_EVIDENCE**（ADAPT 候选）。

**缺口**：

1. 人给的位置是直接采用、没有先核：跟 D79 `Offline2DBackend.seed` 的语义（“人工位姿**只当先验**，要重新核”，`nav2d.py` `seed`）不一样。两套语义要统一，等 D82；
2. 跟踪窗只有 ±0.25 m / ±8°（`match2d.py:20-21`）。人给的位置偏得比这多，就只能靠全局重定位；
3. 真机上的初值误差分布、多久收敛，都 UNKNOWN。

### 4.4 连续定位

**现有**：

- `Tracker.on_scan` `loc2d.py:101-114`：先用里程从上一帧推到现在（`predict` `:90-99`，里程跳 > 1 m 或 > 1 rad 就不信 `:42-43`），再 `Map2D.track` `match2d.py:110-130` 做两级相关性匹配：粗 ±0.25 m / 1° 步，细 ±res / 0.25° 步；
- 分数是贴近度 `exp(−(d/σ)²)` 的平均，σ = 0.10（`:19`），跟代理 `globalloc` 用同一把尺；
- 命中点 < 30 个时报 0 分（`MIN_HITS` `loc2d.py:45`）；
- 质量线 `EDU_QUALITY`（`:39-40`：good 0.6、bad 0.35…）注明“**按假房间定的初值，待真机标**”（`:17`、`:37-38`）。

**证据**：TEST（`test_套图_偏开二十公分五度_套回来`、`test_里程漂了_套图拉回来`，都是合成扫描、静态房间）；CLAIM（冒烟“跟到最后差 < 1 cm”）。

**结论：NEED_MORE_EVIDENCE**（ADAPT 候选）。

**缺口**：

1. 机器人上的连续轨迹精度没有任何记录（Q07 ⬜）；
2. 没有动态物体、人群、四足俯仰的测试；
3. 没有运动畸变补偿（4.1 的 `time_increment = 0`）；
4. 里程没按扫描时刻对齐（4.9）；
5. 输出 σ 由核心按分数换算，不是由匹配曲面算出来的；
6. 算力：`docs` 和代码注释说“RK3588 上几毫秒”（`match2d.py:8`），实测 x86 单线程每帧约 19 ms（§6.2），RK3588 UNKNOWN。

### 4.5 局部 / 全局重定位

**现有**：

- **局部**：只有跟踪窗内的匹配（4.4）。`LocalizerCore` 判卡住时，`EduLocBackend.check` `:196-200` 按最后的位姿重跟。
- **全局**：主仓库 `nexwar_agent/globalloc.py@8d416731`（W41）。吃 `obs2d` 每秒发一条的 `wall`（`obs2d._feed_wall` `:73-92`：1 s 里各帧命中格的**并集**，机身系）；粗找用 FFT、按 3° 一档扫朝向，取前 6 名细调；判决 `decide` `:233-245`（`MIN_FIT 0.5` `:41`、`MIN_GAP 0.1` `:42`）。代理只在**机器人静止**时取 wall（`globalloc.py` `scan()` / `still_valid()`，约 `:330-360`）。

**证据**：

| 内容 | 等级 |
|---|---|
| globalloc 读代码 | SRC |
| globalloc 在主仓库有自己的测试 | 没在本次跑 |
| 用 N10P 实际跑全局重定位 | **没有**（Q08 ⬜） |
| globalloc 的门槛 | 按 **D1 Max 3D 雷达**那一次现场的数据定的（`:16-17`：“0.72 对 0.44，待真机标”）。2D 单平面的分数分布可能完全不同 |

**结论：NEED_MORE_EVIDENCE**（globalloc 接口 ADAPT 候选）。

**缺口**：

1. 2D 下的门槛要重标；
2. `wall` 只在静止时才可信，这是代理端保证的，obs2d 自己不判；
3. obs2d 的 `wall` 网格是 0.1 m × 200 格（20 m 见方，`:31-32`），超出的点直接丢；
4. 结果要绑定到某张地图上：globalloc 有 `map_key`，但地图身份本身有缺口（4.7）。

### 4.6 多候选歧义

**现有**：

- **连续跟踪：没有**。`Map2D.track` 只取 argmax（`match2d.py:125-130`），不看第二名，长走廊、对称房间会**静默锁错**。`LocalizerCore` 的跳变检测（`core.py@8d416731` `JUMP_MARGIN_*` `:73-74`、`JUMP_WINDOW_S 5`、`JUMP_LOST_N 3` `:75-77`）只能抓到“跳”，抓不到“稳稳地锁在错的地方”。
- **全局重定位**：`globalloc.decide` 有第二名检查：第二名离第一名 ≥ 1 m 或朝向差 ≥ 25°、分差 < 0.1 就拒（`:14-16`、`:242-245`）。
- **DEV D79**：`KnownPoseCheck2D.check`（`nav2d.py`，`ambig_gap 0.03`、`distinct_xy 0.3 m`）有先验附近的歧义拒绝，`test_长走廊_沿走廊方向歧义_拒` 用的是合成数据。

**证据**：SRC；TEST 只有合成数据。

**结论：NEED_MORE_EVIDENCE**。分开看：跟踪层的歧义检查**要新加**（现有资产没有可复用的部分）；globalloc 判决 ADAPT。

**缺口**：

1. 连续跟踪没有歧义信号输出；
2. 2D 单平面下，歧义门槛（MIN_GAP 0.1 / D79 0.03）没有真数据支撑；
3. R79-1 的 PROXY 扫描可观测性研究里，全局歧义是 NOT_RUN。

### 4.7 地图身份 / 来源身份 / 防误用

**现有**：

- 地图引用是 `map_ref = (名字, 版本)`。同一张图不重载（`loc2d.py:151-152`），换图时作废旧位姿和挂起的重定位（`:153-158`）。`load_prior` 只检查 `floor.pgm` / `floor.yaml` 存不存在（`:149-150`），**不校验摘要**。站点那边的 sha256 校验是 `mapfiles.py:10-11` 注释里说的，在主仓库，本次没核。
- 地图版本里有什么（`mapfiles.write_version` `:125-144`）：
  - `floor.pgm/yaml`；
  - `coverage.json`；
  - `build.json`（`builder: slam_toolbox`、`source: slam_toolbox:live`、`grid.rays: 2d_scan`，`:103-116`）；
  - `frames.json`（单位阵 + 雷达偏移）；
  - **占位**的 `prior.mm` 和 0 点 `superlio_map.pcd`（`:142-143`），目的是满足合同要求的 7 个文件，D1 Max 误加载时“明确失败”。
- **不记**：雷达型号、驱动版本、固件、序列号、安装位姿的标定 ID、原始录包摘要、时钟来源。
- 机型档案 `d1edu.json` 和主仓库 `RobotModel`（`robot_models.py@8d416731:50`）都**没有传感器字段**。

**证据**：SRC + TEST（`test_辅助节点_预览_收尾存盘_打包出整版`）。“D1 Max 误加载会明确失败”是 CLAIM（注释，没有测试）。

**结论：ADAPT**（map_ref、换图作废逻辑）+ **REPLACE**（占位文件这种做法）。

**缺口**：

1. 地图版本要显式记录“建图传感器种类 / 型号 / 驱动 / 安装标定”（D71 文档 §5 第 2 条也提了，没接线）；
2. 现在没有任何东西能防止 “N10P 建的图被 M10 机器人加载”，也防不了 “2D 图被 3D 定位器加载”。后者只靠 0 点 pcd 加载失败这个副作用；
3. 定位器加载时不核对摘要；
4. 原始录包不在地图版本里，以后没法从 bag 重现这张图。

### 4.8 扫描平面覆盖（安装高度、遮挡）

**现有**：

- `Mount` 默认离地 0.45 m（`scan2d.py:36-43`；`slam2d.mount_from_env` `:240`；`d1edu.env.example` `NEXWAR_D1EDU_MOUNT=0.0,0.0,0,0.45`），注释写“**支架装好后量了再改**”；
- 遮挡角屏蔽 `NEXWAR_D1EDU_MASK` 默认空；
- 机身自滤用的是 0.635 × 0.36 m 外框 + 5 cm 余量（`scan2d.py:80-82`）；
- 设计稿说“装在最高点，360° 不被头和机身挡”“大约 0.45–0.5 m”（`docs/设计.md:43`）；
- 比雷达平面低的东西看不见，靠深度相机（型号未定）+ 禁行区（`scan2d.py:15`；`docs/设计.md:134`）。

**证据**：SRC；高度和遮挡都是 CLAIM 或者没量。支架资料在 `D1EDU_N10P_MOUNT/`，按指令只列了目录、没读。

**结论：BLOCKED**（没量的东西不能评价）。

**缺口**：

1. 实际离地高度、俯仰、相对 `base_link` 的外参；
2. 头和支架挡住的扇区；
3. 四足步态下扫描平面的俯仰摆动幅度，会不会扫到地面；
4. 低于平面的障碍、落差、坡道。2D 永远看不到这些，要写进能力声明。D79 的 `CAPS_2D.blind` 已经列了，但外部仓库没有对应的声明。

### 4.9 时间 / 里程 / IMU

**现有**：

- **时间**：所有节点 `use_sim_time`，`/clock` 由代理按墙上时间发（`n10p.py:349`；`slam2d.py:44`；`nexwar_d1edu_tf_start` 也 `use_sim_time:=true`）。雷达 stamp 用主机墙上时间（4.1）。
- **里程**：
  - 旁路 20 Hz 轮询厂家 SDK `getPosition` / `rpy` / `body_velocity`（`sidecar.py:165-207`），SDK 不给时间戳；
  - `/odom` 由主仓库转接节点按代理每拍转出来（`ros_nodes.py:3-5`）；
  - 定位节点的 `on_odom` 只记**最新**一帧（`ros_nodes.py:128-131` → `Tracker.on_odom` `loc2d.py:87-88`），`predict` 用“最新里程”而不是“扫描时刻的里程”。
- **IMU**：旁路把 roll / pitch / 冲击发给代理（`sidecar.py:199-206`）；**2D 定位、感知、建图都不用 IMU**，也不按俯仰把扫描门控掉。

**证据**：SRC。没有任何时延或漂移的实测（`docs/设计.md:133`：“腿式里程漂移多大不知道”）。

**结论：ADAPT**（要改）+ NEED_MORE_EVIDENCE（要量）。

**缺口**：

1. 雷达、里程、`/clock` 三条时间线的偏差和抖动；
2. 里程要按扫描时刻插值；
3. 腿式里程漂移率；
4. 用俯仰做扫描有效性门控；
5. 时钟来源（NTP / chrony 状态）要进采集卡。

### 4.10 故障检测与停止机制

**现有**：

| 层 | 机制 | 位置 | 证据 |
|---|---|---|---|
| 驱动 | 1 s 无数据打警告；断线 1 s 重开；systemd `Restart=always` | `n10p.py:226-247`；`nexwar_d1edu_lidar.service` | SRC |
| 感知 | 一帧命中 < 20 → `check: initializing`，栅格全“不知道”，代理不宣告能自主走 | `obs2d.py:36`、`:57-63` | SRC + TEST（`test_雷达被挡_报初始化_全未知`） |
| 定位 | 命中 < 30 → 0 分；核心管跳变 / lost / σ / 无扫描（`NO_SCAN_S 1.0`、`STALL_S 1.0`，`core.py@8d416731:95-96`） | `loc2d.py:45`、`:108-109` | SRC + TEST（部分） |
| 定位 | **`core.on_scan(None)` 关掉了核心的“雷达被挡”判定**（核心按 ≥ 5000 有效点判，`core.py:101`），2D 只靠命中数和分数 | `loc2d.py:220` | SRC |
| 运动 | 软急停 / 停车立刻落 0、锁住；速度有效期过了归 0；SDK 掉了报 `control_lost`；厂家 3 s 收不到就自己趴下 | `sidecar.py:9-17`、`:230-244` | SRC + TEST（`test_sidecar.py` 11 条，假机身） |
| 运动 | 物理急停：**暂不做**（`1ba04dc`）；`--estop-gpio` 可选但默认关 | `sidecar.py:335-342`、`:384` | SRC；CLAIM（用户决定） |
| 运动 | 手持遥控器在 SDK 控制时抢不回来（`docs/设计.md` §5） | — | CLAIM（厂家 FAQ） |

**结论：ADAPT**。

**缺口**：

1. 驱动断流没有显式健康信号；
2. 残圈、低有效率的帧没有降级标记；
3. 定位层没有“锁错但分数高”的检测（4.6）；
4. 以上没有一条在机器人上演练过（Q03 ⬜）；
5. 停车距离、停车时延没量过。

### 4.11 ROS 2 Humble / aarch64 打包

**现有**：

- `deploy/install-d1edu.sh`：apt 装 `ros-humble-slam-toolbox`、`navigation2`、MPPI、RPP、Smac、`tf2-ros`、`python3-numpy`（`:47-51`）；
- 只拷本机架构的厂家 SDK（`:55-64`，`.so` 只有 cpython-310 aarch64 / x86_64）；
- 5 个 systemd 单元，ROS 域 61，`rmw_fastrtps_cpp`（`nexwar_d1edu_ros_start`）；
- 纯 Python + numpy，不用 colcon；
- 依赖主仓库某一版的 `/opt/nexwar/current`（`PYTHONPATH` 里拼了 localizer / contract / src）；
- 装机脚本会 **disable D1 Max 的 `nexwar_sidecar` / `nexwar_localizer` / `nexwar_obstacles`**（`:161-165`）。

**证据**：SRC。RK3588 上装过没有：CLAIM（板子 11-23 刷了 Ubuntu 22.04 + Humble），Q01 ⬜。Humble arm64 上能不能 apt 到这些包：本次断网，UNKNOWN。

**结论：NEED_MORE_EVIDENCE**（ADAPT 候选）。

**缺口**：

1. 没有在目标板上的安装记录；
2. 跟主仓库版本强耦合，要求主仓库带 `robot_models` 的那一版，也就是 PR #398，状态 UNKNOWN；
3. 离线安装（`NEXWAR_SKIP_APT=1`）怎么补包没写清楚；
4. 驱动版本没有自己的版本号，只有仓库 SHA；
5. 不适用于 D1 Max：装机脚本会关掉 D1 Max 的服务。

### 4.12 依赖与许可证

| 依赖 | 许可证 | 用法 | 证据 / 状态 |
|---|---|---|---|
| slam_toolbox（Humble apt） | LGPL-2.1（R79 §2.3） | `ros2 run` 起成独立进程，不链接 | SRC（用法）；**法务结论 UNKNOWN** |
| Nav2 各包 | 多为 Apache-2.0 / BSD（以各包 package.xml 为准） | 主仓库 nexwar_nav2 | 本次没逐包核 |
| 厂家 SDK `agibot_D1_Edu_v0.2.7` | BSD 3-Clause（Copyright 2025 ZsiBot，`vendor/.../LICENSE`） | 二进制 `.so` | SRC |
| URDF `edu_description` | `package.xml:8` 写的是 **`TODO: License declaration`** | 只拷进仓库，运行时不用 | SRC：**许可证不明** |
| `nexwar-d1edu` 本身 | 仓库里**没有 LICENSE 文件**（`git ls-tree HEAD`） | — | 私有仓库；对外分发的条款 UNKNOWN |
| N10P 协议 | 没有厂家文档，靠抓包逆向（`n10p.py:3`） | — | 法律和保修风险 UNKNOWN；固件变了可能失效 |
| numpy、rclpy、tf2_ros | BSD / Apache | — | 常规 |

**结论：NEED_MORE_EVIDENCE**（法务）。

### 4.13 计算

**现有**：

- 设计稿估 RK3588 满载 10–15 W，整机背负 ≤ 36 W（`docs/设计.md` §1、§2）；
- `match2d.py:8` 说“RK3588 上几毫秒”；
- slam_toolbox 的 CPU 和内存没有记录；
- `nexwar_d1edu_ros_start` 把 BLAS 设成单线程。

**证据**：

- CLAIM；
- 本次 x86 实测（PROXY，§6.2）：i7-14700、单线程 BLAS、合成房间 984 束（清理后 703 点），`Map2D.track` 每帧约 **19 ms**。RK3588（A76 / A55）上预计会更慢，具体 UNKNOWN。10 Hz 下预算是 100 ms/帧，跟踪加感知加 slam_toolbox 能不能同时跑完，UNKNOWN。

**结论：NEED_MORE_EVIDENCE**。

**缺口**：

1. 目标板上各节点的 CPU、内存、延迟，并发建图时的峰值；
2. 掉帧率；
3. 热和功耗。

### 4.14 安全

**现有**：

- 软停 / 急停、看门狗、厂家 3 s 趴下（4.10）；
- “不知道”当挡（`3422bf2`，用户 11-25 决定，在代理那头，本次没核代码）；
- 低于平面的东西靠深度相机（型号未定）+ 禁行区；
- **没有物理急停**，手持遥控器抢不回来；
- 现场卡要求第一次走时旁边一定有人（`docs/现场卡-D1Edu.md:5`）。

**证据**：SRC（旁路），其余是 CLAIM。

**结论：BLOCKED**（无人值守 / 自主运动）。有人跟随的低速试验算 NEED_MORE_EVIDENCE。

**缺口**：

1. 物理急停；
2. 遥控接管路径；
3. 低矮、悬空、落差、玻璃这些盲区的处置，以及能力声明；
4. 停车距离实测；
5. 人群场景。

### 4.15 M10（D1 Max 现场）

| 项 | 状态 |
|---|---|
| 设备身份（型号、铭牌、固件、接口、USB 号 / IP） | UNKNOWN |
| 协议 / 驱动 | 没有；N10P 驱动**不能**假定兼容 |
| 安装位姿、遮挡、时间戳语义、量程 | UNKNOWN |
| 真机录包、地图、定位 | 没有 |
| **结论** | **BLOCKED**（CAL / ACC 全部 BLOCKED，等 §7 采集卡的数据） |

---

## 4'. 汇总矩阵

| # | 项 | 外部仓库现有（提交） | 证据 | N10P / D1 Edu 结论 | M10 / D1 Max |
|---|---|---|---|---|---|
| 1 | 雷达驱动 | `n10p.py` `Parser` / `Assembler` / `revolutions`（`fed563a`） | SRC + TEST + LOG（台式机 80 包） | **ADAPT** | BLOCKED |
| 2 | 真 2D 建图 | `slam2d.Slam2DOrchestrator`、`mapview`、`mapfiles`（`ae6f799`） | SRC + TEST（假进程）+ CLAIM | **NEED_MORE_EVIDENCE** | BLOCKED |
| 3 | 已知初值定位 | `EduLocBackend.relocalize` → `Tracker.set_pose`（`460a2c8`） | SRC + TEST（合成） | **NEED_MORE_EVIDENCE** | BLOCKED |
| 4 | 连续定位 | `Tracker.on_scan` + `Map2D.track`（`460a2c8`） | SRC + TEST（合成） | **NEED_MORE_EVIDENCE** | BLOCKED |
| 5 | 局部 / 全局重定位 | 跟踪窗；主仓库 `globalloc`（W41）吃 `obs2d` wall | SRC（+ 主仓库测试，本次没跑） | **NEED_MORE_EVIDENCE** | BLOCKED |
| 6 | 多候选歧义 | 跟踪层**没有**；`globalloc.decide` 有；D79 有（合成） | SRC | **NEED_MORE_EVIDENCE**（跟踪层要新加） | BLOCKED |
| 7 | 地图 / 来源身份 / 防误用 | `map_ref`、`mapfiles.write_version`（占位 3D 文件） | SRC + TEST | **ADAPT** + 占位做法 **REPLACE** | BLOCKED |
| 8 | 扫描平面覆盖 | `Mount` 默认 0.45 m、`MASK` 空、机身自滤 | SRC，没测量 | **BLOCKED** | BLOCKED |
| 9 | 时间 / 里程 / IMU | 主机墙上时间、`use_sim_time`、最新里程、IMU 不用 | SRC | **ADAPT** | BLOCKED |
| 10 | 故障检测与停止 | 驱动重连、obs `initializing`、核心跳变 / 无扫描、旁路落 0 | SRC + TEST（部分） | **ADAPT** | BLOCKED |
| 11 | Humble / aarch64 打包 | `install-d1edu.sh`、systemd、apt | SRC | **NEED_MORE_EVIDENCE** | BLOCKED（脚本会关掉 D1 Max 服务，不适用） |
| 12 | 依赖与许可证 | slam_toolbox LGPL、SDK BSD-3、URDF TODO、仓库无 LICENSE | SRC | **NEED_MORE_EVIDENCE**（法务） | BLOCKED |
| 13 | 计算 | 声称“几毫秒”；x86 实测约 19 ms/帧（PROXY） | CLAIM + PROXY | **NEED_MORE_EVIDENCE** | BLOCKED |
| 14 | 安全 | 软停 / 看门狗，无物理急停 | SRC + CLAIM | **BLOCKED**（无人值守） | BLOCKED |
| — | 纯工具（不碰传感器） | `mapfiles.png` / `write_floor` / `grid_image`、`nav2params.make`（替换次数不对就报错） | SRC + TEST | **REUSE**（只限工具层面） | 不相关 |

---

## 5. 测试运行记录

| 次 | 命令要点 | 结果 | 说明 |
|---|---|---|---|
| 1 | 指令给的命令：系统 `python3`（3.10.12），系统 pytest，在 scratchpad 里 | **7 个模块收集失败** | `No module named 'nexwar_d1edu'`。系统 pytest 太旧，不认 `pyproject` 的 `pythonpath`、`asyncio_mode` |
| 2 | 加 `PYTHONPATH=<repo>/src:<repo>/tests` | `test_n10p`、`test_scan_match`、`test_robot_model` 能收集；`test_loc2d`、`test_obs2d`、`test_slam2d`、`test_sidecar` 收集失败 | 缺 `nexwar_contract`、`nexwar_localizer`、`nexwar_adapter_d1max`（主仓库包）；`test_nav2params` 2 条失败（同样缺 `nexwar_localizer`）；系统 python 没有 pytest-asyncio |
| 3 | **偏离说明**：改用外部仓库**已经装好的** `.venv/bin/python`（pytest 9.2.0 + pytest-asyncio 1.5.0；editable 指向 `/home/liang/Projects/D1_Max/wt-edudep`，它就在 `8d416731`），`env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONDONTWRITEBYTECODE=1 timeout 120 nice -n 15 … -p no:cacheprovider -p asyncio -o pythonpath=<repo>/tests`，工作目录是 scratchpad | **49 passed, 1 skipped，5.86 s** | 跳过的 1 条是 `test_robot_model.py:37`：`No module named 'nexwar_agent'`（主仓库代理包没装进这个 venv），所以“主仓库解析器认 d1edu.json”**没有验证**。没有安装任何东西，没有起 ROS。前后 `git status --short --ignored` 一样（`.venv/`、`__pycache__/` 本来就有） |

**测试覆盖了什么**：

- 解包、拼圈、方向换算、无效值（其中 1 条用真抓包）；
- 合成房间上的套图和跟踪；
- 栅格规则；
- 假进程编排；
- 假机身旁路；
- Nav2 参数替换。

**测试没覆盖什么**：机器人、真实 ROS 时间同步、动态场景、真实里程、M10。

---

## 6. 本次额外发现

### 6.1 离线解析 `n10p_desk.bin`（LOG，台式机）

- 7397 字节解出 80 包，跳过 29 字节（首尾半包）；一包 4144–4189 µs。
- 3 圈：第 1 圈 **22 包**（`MIN_PACKETS = 20`，所以会被发出去），982 束里 NaN 137；第 2、3 圈各 24 包，NaN 57 / 56（约 5.7%）。
- **`3422bf2` 说明里的“真雷达那一圈：读不出 137/984 束”，正好是那个 22 包的残圈**：其中 82 束是缺包造成的，不是“读不出”。按整圈算，读不出约 56–57 / 984。这说明“读不出比例”的统计口径混了缺包，会把雷达本身的表现说差。
- 原始距离里 0 值 188 个、0xFFFF 2 个（共 3280 个）；最远 2.798 m，最近 0.098 m。

### 6.2 跟踪计算量（PROXY，x86）

用合成房间 `fake2d.room()`、984 束扫描（清理后 703 点），`Map2D.track` 连跑 10 次取平均：**约 19 ms/帧**（i7-14700，`OPENBLAS_NUM_THREADS=1`）。这只是 x86 上的 PROXY，不代表 RK3588。

### 6.3 文档与代码不一致（外部仓库内部）

| 文档说 | 代码实际 |
|---|---|
| `docs/设计.md:54`：“AMCL 定位后端（§3.3）” | §3.3（`:80`）已改成“不用 AMCL”；`:133`、`:135` 也还写着 AMCL |
| `docs/设计.md:43`：雷达驱动用“Wheeltec / 镭神给的 ROS 2 驱动（源码编）” | 用的是自己逆向写的 `n10p.py` |
| `docs/设计.md` §3.4：“没回波的那一束当一直空到栅格边”、“Nav2 障碍层吃 `/scan`” | NaN 已改成“不知道”（`3422bf2`）；`nav2params.py` 说明里写“障碍层吃转接节点的点云，跟 D1 Max 一模一样” |
| `match2d.py:8`：“RK3588 上几毫秒” | 没有实测；x86 约 19 ms（6.2） |

### 6.4 DEV D71 文档里有一条没证据的说法

`开发线第7A阶段-D71-…md:14`：“`n10p.py`（就是 M10，模块名历史遗留）”。外部仓库全部文档都说 N10P，用户原话也是“Wheeltec N10P”。这条应当在 D82 里更正，或者给出证据（铭牌照片、协议对照）。

---

## 7. 真机数据采集卡（DNB）补充：真 2D 雷达评估

**目的**：给 2D 后端（不论最后接哪种算法）提供第一份真数据，同时供 D1 Edu / N10P 和 D1 Max / M10 用。**每台雷达单独一张卡，N10P 的卡不能代替 M10 的卡**。只采集，不改产品。人遥控或手推，不跑自主导航。现场照旧：先问用户，旁边有人，手上有能停的手段。

### 7.1 设备身份（每次开采前）

- [ ] 雷达铭牌照片（正面、背面、标签），手写型号 / 序列号 / 生产日期；
- [ ] 接口：USB 还是以太网；`lsusb -v` 里该设备那一段（VID / PID / iSerial），或者 IP / MAC；`/dev/serial/by-path/` 物理口位置；
- [ ] 固件版本（驱动能读就读，读不到注明“读不到”）；
- [ ] 驱动：仓库 + SHA（N10P：`nexwar-d1edu@<sha>` 的 `n10p.py`；M10：来源、版本、许可证）、启动命令行、完整启动日志；
- [ ] 波特率、包头 / 包长（前 1 KB 原始串口字节另存 `.bin`，**跟 `/scan` 同时录**）；
- [ ] 主机：板子型号（RK3588 / Orin）、OS、内核、ROS 发行版、`RMW_IMPLEMENTATION`、`ROS_DOMAIN_ID`。

### 7.2 原始数据（录包）

- [ ] `/scan`（原始驱动输出，**不要经过任何投影或滤波**），frame_id 照实；
- [ ] `/odom`、`/tf`、`/tf_static`、`/clock`（有的话）；
- [ ] IMU 或姿态（旁路的 roll / pitch / 冲击，或 SDK 的原始 IMU），带时间戳；
- [ ] 每个录包的 `ros2 bag info` 输出和 sha256；
- [ ] `ros2 topic hz /scan` 和 `ros2 topic delay`（如果能做）各录 60 s。

### 7.3 时间与时钟

- [ ] 时钟来源：`timedatectl`、`chronyc tracking` / `sources`（或 NTP 状态），`use_sim_time` 怎么配、`/clock` 由谁发；
- [ ] 雷达 stamp 语义：主机接收时刻还是设备时刻，按包还是按圈；
- [ ] 延迟实测：在雷达前快速挥板，同时用一个已知时刻的事件（例如相机拍到 LED 亮），算 stamp 和真实时刻之差；
- [ ] 里程和雷达的时间偏差：原地快速转 90°，比较两边的转角曲线。

### 7.4 安装位姿与覆盖

- [ ] 雷达中心相对 `base_link` 的 x / y / z / roll / pitch / yaw，用尺量并拍照。站立和趴下各量一次离地高度；
- [ ] 零位方向：机器人正前方 1 m 放箱子，记下 `/scan` 里的角度（N10P 可以用 `--where`）；
- [ ] 遮挡扇区：静止 10 s，统计每束距离一直 < 0.5 m 的角度段（头、支架、线缆）；
- [ ] 步态下扫描平面的摆动：原地踏步、前进 0.3 / 0.5 m/s 各 30 s，记录 IMU 俯仰幅度；扫描里出现地面点的比例。

### 7.5 地图与地面真值

- [ ] 建好的地图文件全套（`floor.pgm/yaml`、`build.json`、`coverage.json`、`frames.json` 等）和每个文件的 sha256，以及建图用的录包的 sha256；
- [ ] 建图时的路线草图、起点终点、是否闭环；
- [ ] **独立地面真值标记**：至少 6 个地面贴标（AprilTag 或十字），用卷尺或全站仪量出在地图系里的坐标。机器人每次停在标上拍照，记下当时的定位输出。**不能用同一台雷达的匹配结果当真值**；
- [ ] 每次停在标上至少静止 5 s，记“定位输出 vs 标记坐标”。

### 7.6 场景与风险（每段录包都标注）

| 风险 | 要录什么 |
|---|---|
| 玻璃 / 镜面 | 正对、斜 30° / 60°；有读数的比例、假点位置；地图上是“空”还是“墙” |
| 黑色低反射面 | 黑布 / 黑漆面在 1、3、5、8 m 处的有效率 |
| 人群 / 动态物体 | 1–5 人走过、围住机器人；定位分数和是否跳变 |
| 长走廊 / 对称房间 | 沿走廊匀速走；全局重定位候选第一名和第二名的分差 |
| 开阔空间 | 超过量程的方向占多少；NaN 和 inf 的比例 |
| 坡道 / 台阶 / 平面以下的落差 | 平面之下的东西看不看得到（预期看不到）；上坡时平面扫到地面 |
| 悬空障碍（桌面、横杆） | 高于雷达平面的东西看不看得到 |
| 阳光直射 / 强光 | 有效率、假点 |

### 7.7 每段录包的元数据（一行一段）

日期时间、场地、雷达卡编号、驱动 SHA、录包文件名 + sha256、场景标签（7.6）、操作员、机器人速度档、是否站立、备注（异常、停机、人员干预）。

---

## 8. 与 D82 对照：待 D82 交付

D82（DEV 自己的审计）还没交付。交付后按下面逐条对照，**不一致的地方两边都要给证据**：

1. 雷达型号：D82 是否仍然认为 `n10p.py` “就是 M10”（D71 文档第 14 行），证据是什么；本文认为 N10P ≠ M10，M10 UNKNOWN；
2. 驱动时间戳：D82 对“主机墙上时间、按 read 批次、`time_increment = 0`”的判断，以及打算怎么改；
3. 残圈（20–23 包）照发、没有标记：D82 是否发现，怎么处理；
4. 设备身份：CH9102 `1a86:55d4` 不唯一；D82 的 `SensorProfile.device` 打算登记什么（序列号、物理口位置）；
5. 人给位置的语义：`loc2d` 直接设位姿 vs D79 “只当先验、要重新核”，D82 选哪个；
6. 连续跟踪缺少歧义检查：D82 打算在哪一层补（跟踪器、核心还是 D71 证据）；
7. 质量门槛：`EDU_QUALITY`（假房间）和 `globalloc` `MIN_FIT` / `MIN_GAP`（D1 Max 3D）在 2D 下怎么重标；
8. 地图身份：占位 `prior.mm` / 0 点 pcd 的去留；地图版本里加“建图传感器种类 / 型号 / 驱动 / 标定 ID / 原始录包摘要”的方案（D71 §5 第 2 条）；
9. 里程和扫描的时间对齐、IMU 俯仰门控；
10. 机型档案（PR #398）状态，以及传感器档案放在哪；
11. 许可证：slam_toolbox LGPL 的使用方式、URDF 许可证 TODO、`nexwar-d1edu` 无 LICENSE；
12. 计算：目标板上的实测；
13. 安全：物理急停、遥控接管、2D 盲区能力声明（D79 `CAPS_2D` 和外部仓库要对齐）；
14. 测试：D82 是否在 `wt-edudep@8d416731` 环境下跑过外部仓库测试，`test_robot_model.py:37` 那条跳过的有没有补；
15. 文档不一致（§6.3）由谁修。

---

## 9. 声明

- 全文 PROVISIONAL。本文的 ADAPT / NEED_MORE_EVIDENCE 都只是“值得在真数据上评估”，**不是推荐**。
- 本文不推荐 AMCL、SLAM Toolbox 或任何具体算法。
- 3D 投影、合成扫描、x86 计时都只是 PROXY；台式机上的 N10P 抓包是 N10P 的 LOG，**对 M10 不成立**。
- M10 真机 CAL / ACC：**BLOCKED**，等 §7 的采集卡数据。
- GitHub PR #398 的实际状态：UNKNOWN（断网）。
