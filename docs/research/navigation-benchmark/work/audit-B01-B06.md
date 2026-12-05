# 审计 B01 环境感知 / B06 轮足运动与地形（独立取证）

> 对象：worktree `/home/liang/Projects/D1_Max/navigation_research`，提交 `61adc848`（分支 `research/navigation-benchmark`）。
> 方法：只读代码、配置、测试与文档；**不跑** ROS、录包回放、构建。所有结论带 `文件:行` 或测试名；完工报告 / README 不当证据。
> 文档与代码说法不一致的地方两边都记（标「文档↔代码」）。
> 状态记号：✅ 已实现且有对应测试；🟡 部分实现 / 只有合成测试 / 只有暂定值；❌ 没有；⚠️ 已确认缺陷或高风险行为。
> 「已确认」= 代码路径读通、或有测试把该行为固定下来；「疑似」= 推理得出、无测试 / 无现场数据证实。

---

## 1. B01 感知链路（按实现）

### 1.1 数据流与话题

```
/front_lidar (PointCloud2, RS-Airy 96 线, 约 10 Hz)  ──┐
/rear_lidar  (可选, NEXWAR_OBS_REAR)                  ──┤
                                                       ▼
nexwar_obstacles（localizer/obstacles.py，系统 Python，BEST_EFFORT depth=2）
   ├─ grid 报文（80×80、0.1 m、机身系 occ/known/suspect 位图 + stamp_ns + check）→ obs.sock（本机 Unix）
   ├─ wall 报文（0.4–1.8 m 墙层，1 s 一份，给全局重定位）→ obs.sock
   └─ clear 许可（前方净空 / vmax，300 ms 有效）→ 旁路进程 127.0.0.1:8090（仅 NEXWAR_OBS_PERMIT=1 时）
                                                       ▼
代理 ObstacleView（robot-agent/obstacles.py）：采集时刻估计、按里程配位姿、10 s 滚动记忆
   ├─ ObstacleGuard：每条速度命令发出前查扫掠区（hit / unknown / blind / data）
   ├─ nav2_nav._vis_cap / _occ_cap：「看得清就快」+ 遮挡限速 → /speed_limit
   └─ 每拍把最新一帧（只含 occ+known，不含 suspect）转发 → nav2bridge
                                                       ▼
nav2bridge（localizer/nav2bridge.py）：栅格换到此刻 base_link → /nexwar/obs_occ（标记）、/nexwar/obs_free（只清）
                                                       ▼
Nav2 local/global costmap ObstacleLayer（deploy/nav2/params.yaml）
```

证据：
- 订阅话题与 QoS：`packages/localizer/src/nexwar_localizer/obstacles.py:845-846`（`--front-topic /front_lidar`，`--rear-topic` 默认空）、`:907-908`（BEST_EFFORT、depth 2）、`:924-926`。
- 启动参数：`deploy/nexwar_obstacles_start:10-18,36-41`（`NEXWAR_OBS_REAR`、`NEXWAR_OBS_PERMIT`、`NEXWAR_OBS_ARGS`）。
- 感知节点**不**吃合并点云：`merge.py`（`packages/localizer/src/nexwar_localizer/merge.py:1-9`，PAIR_S 0.05、VOXEL 0.05）只供定位 / 建图；感知自己分别订前、后雷达。
- 频率：代码里只有注释性说法「10 Hz 雷达」（`packages/robot-agent/src/nexwar_agent/fovmask.py:35`、`livemap.py:52-53`）；感知节点每收一帧前雷达处理一帧（`obstacles.py:910-915`），无限频、无丢帧统计。**感知端到端延迟没实测**：代理侧 `PERCEPTION_LATENCY_S = 0.15`「待真机量」（`robot-agent/.../obstacles.py:88-91`），感知侧 `frame_age 0.2`「待真机量」（`localizer/.../obstacles.py:127`）。
- 代理转发给 Nav2：`packages/robot-agent/src/nexwar_agent/bridges/nav2_nav.py:1112-1121`（只发 `occ`、`known`，**不发 `suspect`**）；nav2bridge 只取 `occ&known` 标记、`~occ&known` 清（`packages/localizer/src/nexwar_localizer/nav2bridge.py:141-159`），点云 z 固定 `OBS_Z = 0.3`（`:73`, `:567-572`）。

### 1.2 预处理与过滤

| 步骤 | 实现 | 证据 |
|---|---|---|
| 外参 | `frames.json` 的 `sensor_up/forward/in_base`（跟当前地图走，换图重新自检）；后雷达 `lidars.json` 的 `T_front_rear`，**未标定只用它的「挡」不用它的「空」** | `obstacles.py:141-189`, `:690-697`, `:820-832`, `:938-944` |
| 启动自检 | 前 20 帧 RANSAC 地面：倾角 ≤ 5°、雷达离地 0.2–1.0 m、内点 ≥ 30%；100 帧拟不出判 `extrinsic_bad`；没过之后滚动重判（W35） | `obstacles.py:39-45`, `:260-336` |
| 机身自滤 | 机身矩形 + 0.05 m 内、低于 1.30 m 的点丢弃；机头前 0.06 m × ±0.10 m 窄条只算「看见」不算挡（挂线） | `obstacles.py:360-364`, `:116-119` |
| 雨点 / 孤点过滤 | 凸起格只有 1 个点且 8 邻域无凸起 → 不挡、该格记「未知」、另标 `suspect` | `obstacles.py:120-123`, `:372-389` |
| 体素降采样 | 感知节点**没有**（只在 merge.py 有 0.05 m 体素） | `obstacles.py` 全文无降采样；`merge.py:24` |
| 运动去畸变 | **没有**（感知、合并都不补；合并注释称 ≤ 3 cm 写入已知限制） | `merge.py:5-7` |
| 地面拟合降采样 | RANSAC 最多 4000 候选点（每帧局部拟合 2000 点、60 轮） | `obstacles.py:212`, `:52-57` |

### 1.3 地面处理与高度分层

- **每帧局部地面（W71）**：机身系 0.5–3 m、雷达以下的点做 RANSAC 平面；倾角 ≤ 10°、离地高度与自检估值差 ≤ 0.08 m、内点 ≥ 30% 才采用，否则沿用上一个平面最多 10 帧，再退回自检水平面（`obstacles.py:46-58`, `:737-753`）。后雷达点用自己拟合的地面，不认则用前面的（`:755-768`）。
  - 单平面模型：**没有**多平面 / 坡面 / 高程图；3 m 外、坡度变化处没有专门处理（见 §6 疑似 R-07）。
- **高度带（每帧分类 `classify_full`，`obstacles.py:348-389`；默认值 `Config`，`:102-131`）**：

| 带 | 离局部地面高度 | 结果 |
|---|---|---|
| 地面 | \|h\| ≤ 0.08 m | 看见、空 |
| 矮物（草、碎石、≤15 cm 台阶） | 0.08 < h < 0.15 m | 看见、**不挡** |
| 凸起障碍 | 0.15 ≤ h ≤ 1.30 m | 挡 |
| 落差（负障碍） | h < −0.15 m 且水平距离 ≤ 3.0 m | 挡 |
| 其它（>1.30 m、3 m 外的低点、无回波） | — | 未知 |

  - **文档↔代码**：模块说明写「凸起障碍(离地 0.10–1.30 m)」（`obstacles.py:9`），代码 `h_lo = 0.15`（`:106-108`，11-05 用户改），说明未同步。
  - **文档↔代码**：台账称「感知能认近处 >0.15 m 的落差，但**默认关**、没验」（`docs/地图与导航能力台账.md:36`、`:101`、`:125`）；当前代码里落差判定**无开关、恒开**（`obstacles.py:381-383`）。「没验」仍成立（真机验证 F19 未做，`docs/真机验证.md:160`）。
- **其它高度口径（互不统一，各管一段）**：
  - 墙层（重定位）0.4–1.8 m：`packages/contract/src/nexwar_contract/obsbridge.py:45`。
  - 规划栅格 `floor.pgm` 障碍 0.4–1.8 m、地面带 −0.15–0.25 m：`packages/localizer/src/nexwar_localizer/grid.py:80-81,87`；**0.4 m 以下的东西规划图上看不见**（`grid.py:12-16`）。
  - 路沿层 7–40 cm（只进 Nav2 静态层代价 70→约 177）：`grid.py:53-63,155-175,887-925`；`nav2bridge.py:202-252`。
  - 建图预览 0.4–1.8 m：`livemap.py:44-46`（只给人看，不进导航）。
  - Nav2 障碍层 `min/max_obstacle_height 0.05/2.0`，但输入点云 z 恒 0.3：`deploy/nav2/params.yaml:335-336,347-348`；`nav2bridge.py:73`。

### 1.4 障碍记忆与衰减（代理 `ObstacleView`）

| 机制 | 值 | 证据 |
|---|---|---|
| 滚动记忆 | `MEMORY_S = 10 s`；查询时从新到旧找第一个「看见过」该格的帧（挡就挡、空就空） | `robot-agent/src/nexwar_agent/obstacles.py:32-35`, `:405-448` |
| 站着不挪窝 | 帧保留到 `MEMORY_STILL_S = 60 s`（挪窝阈值 0.15 m） | `:36-40`, `:84`, `:280-286` |
| 脱困时盲带空记忆 | `REC_FREE_S = 15 s` | `:41-44` |
| 旧帧只认「有东西」 | strict / sealed 下超过 `memory_s` 的帧不能证明「空」；**legacy 下照样算空** | `:425-441` |
| 自己刚站过的地方 | `SELF_SWEPT_S = 3 s` 内机身占过的格当空 | `:92-93`, `:454-466` |
| 可疑格 | 本帧 suspect → 当挡，不往更旧的帧找 | `:442-445` |
| sealed「封住」 | 半径 `SEAL_R = 2 m` 内可见格没变化 → 停下时的「空」继续有效 | `:49-53`, `:83`, `:288-296`, `:724-748` |
| Nav2 costmap 的记忆 | ObstacleLayer 只靠 `/nexwar/obs_free` 射线清除，`observation_persistence 0`；看不见的格（盲带）里标过的障碍**不会自动过期**，只能被后来的 free 射线或脚下清除（`footprint_clearing_enabled: true`）清掉 | `params.yaml:325-353`, `:375-403`；`tests/test_deploy_files.py:1884-1898` |
| 旧规划后端临时障碍 | `TEMP_OBSTACLE_S = 30 s`（planned_nav，非 Nav2 生产路径） | `bridges/planned_nav.py:80-88` |

### 1.5 新鲜度 / 时钟

- 采集时刻 = 收到时刻 − （「收到−帧头」相对最小参考值的多出量）− 固定延迟 0.15 s；重复 / 乱序帧丢，seq 回到 ≤3 或帧头倒退重新估钟，前 5 帧标不可信（`robot-agent/.../obstacles.py:100-106`, `:216-245`）。测试：`test_obstacle_clock.py` 全部 10 个用例（如 `test_积压_多等了半秒的帧按半秒前算_配半秒前的位姿_不算新鲜`）。
- 状态：`age − latency ≤ FRESH_S 0.3 s` → ok；≤ `LOST_S 2.0 s` → stale（守卫 `data` 停）；否则 lost（`:85-86`, `:336-348`, `:680-682`）。自检不是 `ok` 的帧不进记忆（`:258-259`）。
- 感知侧：后雷达点云超过 0.3 s 不用（`localizer/.../obstacles.py:574`, `:686-687`）。
- 许可（第二层）：有效期 300 ms，按 `v·(0.3+frame_age)+stop_dist+0.3` 反解 vmax（`:59`, `:442-462`）；带 `src/seq` 防旧许可（`:783-784`）。

### 1.6 盲区处理与 sealed / strict / legacy 语义

- 盲带的事实来源：前后两台雷达是锥形视野，机身两侧有永远看不见的带（`robot-agent/.../obstacles.py:32-34`；`nav2_nav.py:121-125`「C40221 实测 obs-3f4：机头外 ±0.6 m，每米加宽 0.9 m」；`fovmask.py:3-6` 给的实测视野更窄：机身中心前 0.65 m 处 ±0.6 m、1.05 m 处 ±0.7 m、1.55 m 处 ±1.0 m）。
- 守卫原因分类（`obstacles.py:469-510`, `:697-710`）：
  - `hit` 扫掠区有挡 → 停；`data` 数据不新鲜 / 自检没过 → 停；
  - `unknown`：**前进**且所有看不见的格都在机身前沿 + 0.05 m 之外（或后退、有后雷达且已标定、都在后方）→ 不停，`nav2_nav` 把前进压到 `UNKNOWN_SLOW_MPS = 0.3 m/s`、转向同比例压后再查（`nav2_nav.py:75`, `:1273-1288`）；
  - `blind`：盲带 / 原地转 / 无后雷达倒车里有看不见的 → 停，并触发「先直走 1.2 m 看清再转」（`LOOK_M`，`nav2_nav.py:80-95`, `:1283`）。
- 三套策略（`obstacles.py:45-64`）：
  - `strict`：上述规则 + 旧帧只认挡 + 走着时旧帧留 15 s；
  - `sealed`：strict + 封住（`ObstacleView` 类缺省，仿真 / 测试用，`:164-166`）；
  - `legacy`：**任何看不见一律归 `unknown`**（`:702-703`），旧帧说空照样算空（`:427`）。
- **真机缺省 = legacy**：`FIELD_DEFAULT_BAND = "legacy"`（`:59-64`）；运行时 `self.obs_view.band_policy = field_band_policy()`（`runtime.py:363-366`）。12-04 机器人 env 里**显式**设了 `GUARD_BAND=legacy`（`docs/2026-12-03-POC故障复现与H1-H5验证.md:15`；`docs/新版本上机-部署备份回滚预案.md:12`）。测试把这一缺省固定住：`test_guard_unknown_rules.py::test_真机1120_用户先暂时默认盲带没人_真机没设按legacy_设了按设的`、`::test_旧策略_原地转盲带看不见_降速走不停`、`::test_旧策略_没后雷达后退_身后看不见_也是降速`、`::test_旧策略_站着十秒以前的帧说空_照样算空`。
- 「看得清就快」（`_vis_cap`）与遮挡限速（`_occ_cap`，E2 默认）只看前方锥内；视野表 `fov.json` 没有时遮挡限速**关闭**，边走边学 600 帧后打开（`nav2_nav.py:2228-2287`；`runtime.py:342-362`；`fovmask.py:39-47`）。
- 运动许可的空间证据 `space()` 不论策略都把未知当挡（`obstacles.py:368-403`；`test_safety_margin_space.py::test_看不见的格子按挡算_跟守卫的盲带规矩无关`），但生产安全余量全部未标定（§3.3），所以这条更严的路径目前不放行任何生产运动。

### 1.7 地图更新

- 规划 / 定位地图离线建好后**静态**：`floor.pgm` + `curb.pbm` 经 nav2bridge 发 `/map`（transient local）（`nav2bridge.py:222-252`, `:576-592`）。
- 建图时去动态点（`mapclean`，诊断工具 `tools/denoise_why.py`）、去「透过玻璃的假空地」（`grid.py:31-44` `_see_through`）——都是建图期一次性处理。
- **运行时地图变化检测：没有**（台账 B「地图变化检测 ⬜」，`docs/地图与导航能力台账.md:113`；代码中未找到相应模块）。运行时变化只活在代理 10 s 记忆与 Nav2 障碍层里。

---

## 2. B01 子项表

| 子项 | 实现？ | 怎么测的 | 缺口 |
|---|---|---|---|
| 点云预处理（外参、机身自滤、孤点） | ✅ `obstacles.py:141-189,360-389` | 单测（合成点云）：`test_obstacles.py::test_外参_Airy原始系_转回狗身系`、`::test_W29_滤雨点_孤零零一个点不挡_杆子挡_两个挨着的也挡`、`::test_现场1105_机头下挂的线_机身歪了读高到012_不当挡_机头两边的东西照样挡` | 无去畸变；无强度 / 回波数利用；无体素；所有单测都是合成场景，**没有一个用真录包断言** |
| 地面分割 | 🟡 单平面 RANSAC（自检 + 每帧局部）`obstacles.py:215-257,737-768` | 合成：`::test_地面拟合_高度与法向`、`::test_W71_机身歪了4度_平地不当挡_箱子照样挡`、`::test_W71_眼前被大平台占满_地面不跟着平台走`、`::test_现场1105_机身歪了_后雷达用自己的地面_身后平地不当挡_箱子照挡`；回放只有 `tools/w11_obstacle_replay.py` 的统计（无断言） | 坡道起伏、坡顶 / 坡底、草地高低不平没有模型也没有测试；3 m 外地面不再拟合 |
| 静态障碍 | ✅ 凸起 0.15–1.30 m `obstacles.py:371` | 合成：`::test_分类_凸起_落差_看不见_矮草_机身`、`::test_现场1105_小台阶13cm不挡_16cm的箱子照挡` | 10–15 cm 的物体不挡（`obstacles.py:106-108` 自认代价）；规划图 0.4 m 以下看不见 |
| 动态障碍 | 🟡 只当「此刻占据」；`_vis_cap` 把「离地图墙 >0.2 m 的挡」当可能是人分档降速 | 单测：`test_nav2_backend.py`（`UNKNOWN_SLOW_MPS` 相关 `:426-447`, `:1439-1456`）；真机 F18 近障降速 ✅（`docs/真机验证.md:159`） | **无跟踪、无速度估计、无预测**；人员检测（相机 YOLOX，`localizer/persons.py:1-30`、`robot-agent/persons.py:1-21`）只服务安防业务，`nav2_nav.py` 不读它；仿真锥形视野下侧面横穿人 / 车仍碰撞（`docs/导航V1-设计.md:164-178`） |
| 障碍记忆 | ✅ 代理 10/15/60 s；🟡 Nav2 层无衰减 | 单测：`test_guard_unknown_rules.py::test_站着不动_十秒以前的帧只能说有东西_不能证明是空`、`::test_脱困掉头时_盲带空的记忆认15秒_平时10秒`、`test_obstacle_suspect.py` 3 个 | 真机「障碍记忆会不会脏」是 V1 门槛 4 却未测（`docs/导航V1-设计.md:83`）；Nav2 costmap 盲带残影只能靠脚下清除（`test_deploy_files.py:1893-1896` 注释记录过 11-03 现场残影） |
| 新鲜度检查 | ✅ `obstacles.py:216-249,336-348` | 单测：`test_obstacle_clock.py`（10 个） | 延迟参数 0.15 / 0.2 s 未实测；Nav2 侧 `expected_update_rate: 0.0`（不检查）`params.yaml:339,351` |
| 遮挡 / 盲区 | 🟡 守卫三策略 + E2 遮挡限速 + 视野表 | 单测：`test_guard_unknown_rules.py` 22 个、`test_fovmask_learn.py` 6 个；仿真 `runs/nav-sweep-cone-1107`（文档称，未在本 worktree） | **真机缺省 legacy**（见 §6 R-01）；F27/F28/F32 真机项均「不用做」（`docs/真机验证.md:168-173`）；无侧向补盲传感器（超声有数据未接，F34 `:175`；HAL `ultrasonic()` 抛不支持 `hal.py:467-468`） |
| 玻璃 | ❌ 实时无；🟡 建图期去透射假空地；设计稿 W78 未写代码 | 建图：`test_loc_grid.py::test_玻璃墙_外面看到的扇形是不知道_屋里照样可通行_规划穿不过玻璃`；W78：「**只有设计，还没写代码**」（`docs/W78-过玻璃门-设计.md:5`） | 实时感知中玻璃后的地面会被记成「看见、空」；玻璃本身多半无回波 → 只有零星点时变 `suspect`（被守卫当挡）；事故 10-19（遥控，非自主）厂家避障未触发（`docs/事故-20261019-C40221-撞玻璃门.md:7-9,34`）。现行只能靠人画虚拟墙 |
| 未知空间 | 🟡 感知层：未知；守卫：前方未知 → 0.3 m/s 继续走，盲带 / 原地转 / 倒车未知 → strict/sealed 停、legacy 照走 | 单测：`::test_前进_只有车头视野里看不见_降速走`、`::test_原地转_盲带看不见_停_不再降速放行` | Nav2 `track_unknown_space: false`（`params.yaml:324,370`）——规划器把未知当空；前方持续未知不会停车（§6 R-03） |
| 负障碍 / 落差 | 🟡 近 3 m 内比地面低 >0.15 m 的点 → 挡 | 合成：`::test_分类_凸起_落差_看不见_矮草_机身`（含「落差只在近处认」） | 无回波的落差（水面、深坑、黑色吸光面、超出 3 m）只是「未知」→ 0.3 m/s 继续前进；真机 F19（池边、路缘、台阶下沿）未做（`docs/真机验证.md:160`）；文档称默认关（见 §1.3 文档↔代码） |
| 路沿（感知侧） | 🟡 实时：≤15 cm 不挡；建图：7–40 cm 路沿层（代价、非墙） | 合成：`test_loc_curbs.py` 8 个；`test_nav2bridge_pure.py:67-78` | 守卫、路线检查、站点都**不读**路沿层（`grid.py:56-58`）；下路沿只能靠落差 |
| 地图更新 | ❌ 运行时无；建图期去动态点 | `tools/denoise_why.py`（诊断） | 无变化检测、无增量更新（台账 B ⬜） |

---

## 3. B06：运动模式、命令与能力数据

### 3.1 HAL / 旁路实际用到的 SDK 调用

- 旁路进程（`motion/patrol_agent.cpp`）只用：`SetMode(1)+StandUp`（`:552-561`）、`LieDown`（`:563-568`）、`Crawl`（`:570-575`）、`Gait(2000)`（速度起步前切一次步态姿态，`:620`；`motion/vel_gate.hpp:362-382`）、`Move(lat, fwd, yaw)`（`:638-639`, `:672`）、`SetSpeed(level)`（档位，`:578-590`）、`ControlHead`、软急停。
- **没有**用到厂家的 `Stair`（登阶）、`Climb`（爬高台）、`DSB`（过挡鼠板）、`Slim`（过窄门）、`CrawlWalk`、`HighLowStance`、`ReverseHeadTail`（厂家姿态表：`refs/robot-sdk/RobotSDK-0.2.0/docs/zh/sdk_state_zh.md:11-26`，事实摘要，不外抄）。HAL `set_motion_mode` 只认 `stand / lie / crawl`（`packages/adapter-d1max/src/nexwar_adapter_d1max/hal.py:291-306`）。
- **轮式 vs 足式**：厂家资料称 D1 Max 每腿 3 关节 + 1 轮毂电机，有「踏步、滑行、匍匐」等姿态，轮 / 点足是**硬件快换**（厂家 SDK 指南正文提取 §1.1、§1.3 功能列表）。SDK API 里**没有显式的「轮式 / 足式」切换命令**；仓库代码里也**完全没有轮 / 足模式概念或切换逻辑**（全仓 grep `wheel/轮式/轮足` 只命中 refs）。滑行 vs 踏步由厂家步态内部决定，上层不可见、不可控、不记录。
- 速度换算与上限（`hal.py:8-30`, `:122-166`, `:324-366`；默认值 `packages/robot-agent/src/nexwar_agent/main.py:105-110`）：
  - 低速档比例 1.0 = 1.0 m/s、1.5 rad/s（SDK 文档值，非实测）；比例上限 `max_fraction 0.5`（前进可经 `NEXWAR_MAX_FRACTION` + 净空许可门放到 1.0；后退、横移、转向恒 ≤ 0.5，`motion/vel_gate.hpp:22-23,55-57`；`src/nexwar_patrol/backends/sidecar_device.py:83`）；
  - HAL 死区 `deadband 0.2 m/s` 拒，导航侧最低命令 `MIN_TRAVEL_MPS 0.13`、`MIN_TURN_RPS 0.15`，取两者大者（`nav2_nav.py:62-66`, `:2214-2222`）；
  - 前进死区补偿 `fwd_offset` **缺省 0**，尽管 HAL 注释记了 10-08 实测 `v ≈ 1.09×(比例−0.10)`（`hal.py:12-15`；`main.py:106`）。
- **横移**：导航**禁止**——MPPI `vy_max: 0.0`、`motion_model: DiffDrive`（`params.yaml:139,146,228,235`），路线局部搜索只允许前进 / 后退 / 原地转并整条验无横移（`route_cspace.py:1-23`, `:70`）。遥控**允许**（`main.py:107-108` 缺省 `lateral_mps_per_unit 1.0`；`tasks/teleop.py:27-29`），只查硬禁区、**不查雷达障碍**（`teleop.py:282-287,319-323`；守卫 `ObstacleGuard.check` 只有 vx/wz 参数，`obstacles.py:674`）。HAL 测试：`test_nexwar_hal.py::test_横移_配了换算才收_比例按换算_能力里报`、`::test_死区_横移_非数_都拒且不发`。
- **转向**：MPPI `wz_max 1.0`（`params.yaml:140`）；守卫原地转按扇形 / 外接圆扫（`obstacles.py:529-610`），角减速度 1.0 rad/s² 暂定（`:522`）；行为树去掉了原地转脱困（`params.yaml:6-7`）。
- **倒车**：MPPI `vx_min −0.3`；平滑器 −0.3（`params.yaml:138,507`）。
- **制动 / 停车**：`stop` = 旁路 `halt` 连发零速（`hal.py:370-374`；`patrol_agent.cpp:689-700`）；已知上限：`Gait()` 阻塞调用期间叫停最坏等 2 s（`vel_gate.hpp:364-366`；`patrol_agent.cpp:603`）。

### 3.2 能力档案数据：在哪、几份、什么值

**结论：仓库里没有 §4 意义上的「Robot Capability Profile」文件或数据结构。** 运动能力相关数值分散在至少 12 处、各自硬编码，状态大多「待真机量」或「暂定」；只有车身尺寸是一处定义、多处引用。

| # | 位置 | 内容（值） | 来源 / 状态 | 读它的模块 |
|---|---|---|---|---|
| 1 | `packages/contract/src/nexwar_contract/footprint.py:16-25` | 车身 0.93×0.48 m；基础余量 0.05；路线余量 0.20 / 底线 0.10 | 与厂家站立尺寸 930×480 一致；**唯一共享的一份** | 守卫 `obstacles.py:29`、感知 `localizer/obstacles.py:35`、`route_cspace.py:37`、`zone_guard.py:42-46` |
| 2 | `deploy/nav2/params.yaml:323,412` | footprint ±0.515 × ±0.29（与 #1 一致但是**手抄副本**） | `tests/test_deploy_files.py:1891` 只断言含 "0.515" | Nav2 costmap / MPPI / Smac |
| 3 | `deploy/nav2/params.yaml:137-140,226-229,483-485,502-517,435` | vx 1.0 / −0.3、vy 0、wz 1.0；FollowTight vx 0.4；平滑器 accel 0.8/1.5、decel −1.0/−2.0；Spin 1.0/0.4 rad/s、3.2 rad/s²；Lattice 0.5 m 转弯半径差速基元 | 仿真调参；注释「真机参数先抄厂家导航再调」（`:7`） | Nav2 |
| 4 | `bridges/nav2_nav.py:62-140,197-211` | 死区 0.13 m/s / 0.15 rad/s；`UNKNOWN_SLOW 0.3`；`V_FAST 1.0`；`V_BASE 0.6`；VIS 分档；`FRONT_BLIND 0.5`；视野锥 0.6/0.9；`MPPI_REVERSE_RATIO 0.3`；台阶脱困横滚 2.5°、0.25 m/s | 死区为 10-29 真机实测；其余仿真 / 现场经验 | Nav2 后端 |
| 5 | `robot-agent/.../obstacles.py:511-527` `ObstacleGuard` | latency 0.2 s、decel 0.5 m/s²、ang_decel 1.0 rad/s²、extra 0.3 m / 0.2 rad | 注释「待 W00d 量 / 待真机量」；**运行时用缺省构造、无覆盖口**（`runtime.py:368`） | 守卫、`zone_guard.py:45-46`、`_vis_cap` 刹车反解（`nav2_nav.py:2258`） |
| 6 | `localizer/.../obstacles.py:124-127` `Config` | max_v 1.0、latency 0.2、decel 0.5、frame_age 0.2 | 可由 `NEXWAR_OBS_ARGS --decel/--latency/--frame-age` 覆盖（`:807-817`）；真机 11-04 量减速度 1.2–2.5、「填 1.0」（`docs/真机验证.md:162`）——**只填了这一份，#5 仍是 0.5** | 第二层净空许可 |
| 7 | `robot-agent/.../main.py:105-110,128` | mps 1.0、rad/s 1.5、死区 0.2、比例上限 0.5、fwd_offset 0、横移 1.0；合理范围 0.7–1.5 / 1.1–2.0 | SDK 文档值；`deploy/nexwar_units_check` 同一范围 | HAL |
| 8 | `motion/vel_gate.hpp:55-57`；`src/nexwar_patrol/backends/sidecar_device.py:83` | 比例 0.5（后退 / 横移 / 转向）、前进上限 ≤ 1.0 | 设计上限 | 旁路、HAL |
| 9 | `robot-agent/.../bridge_localizer.py:190-201,301-304` `Kinematics PROVISIONAL` | max_speed 1.5 m/s、yaw 2.0 rad/s、allow 0.8 m/0.5 rad | 「**未标定**，不能当生产门槛」 | 定位跳变 / 越界判定 |
| 10 | `robot-agent/.../safety_margin.py:33-35,183` `PRODUCTION_MARGIN` | 扫掠半宽（含步态摆动）、停车时延、制动减速度、最大速度、最大角速度、车头余量、角减速度 —— **全部 `Param()` 未标定** | 任一未标定 → 拒签（`:8-14`） | 运动许可 `motion_permit.py:335-352` → 最终仲裁 `runtime.py:1376-1399` |
| 11 | `robot-agent/.../calibration.py:1-24,40-42` | 标定文件格式，适用域键含 `surface/payload/gait/slope_deg/speed_mps/temp_c` | 「**这一模块不接进运行时**」（`:3-6`） | 无 |
| 12 | `robot-agent/.../force.py:53` | 翻倒 60° | 暂定 | 受力检测 |
| 13 | `tools/fov_learn.py:27-29` | HL/HW 0.515/0.29、DECEL 0.5、E2 常数 —— 又一份手抄 | 工具 | 离线 |

- 生产运动许可：`motion_permit.py:1-17` 明写「生产误差界只认 calibrated…**生产自主运动默认不许动**」，且「不是配置开关」；`test_safety_margin_space.py::test_生产那一份必须有空间证据_生产代码里没有关掉的`。即本分支上，B06 的标定缺失直接表现为「自主运动被仲裁拒绝」，这是设计意图而非缺陷，但也意味着 §4 档案是放行生产的硬前置。
- **单一共享 vs 分歧**：只有车身尺寸（#1）满足规范 §0 原则 4「一个能力模型」。制动减速度至少 4 份（#5 0.5、#6 0.5/现场 1.0、#3 平滑器 1.0、#10 未标定），延迟 3 份（#5、#6、#10），最大速度 5 份（#3 1.0、#4 1.0、#6 1.0、#9 1.5、#7/#8 0.5×1.0），死区 2 份（#4 0.13、#7 0.2）。

### 3.3 实测数据（仓库内能找到的）

| 量 | 值 | 证据 | 是否回填代码 |
|---|---|---|---|
| 前进比例→速度 | 0.3→0.22、0.2→0.11、0.1 不动，`v≈1.09(比例−0.10)`（10-08 C40221） | `hal.py:12-15` 注释 | ❌ `fwd_offset` 缺省 0 |
| 前进 / 后退最低速度 | < 0.13 m/s 只踏步（10-29） | `nav2_nav.py:62-66` | ✅ |
| 原地转 | 比例 0.10 实转 0.069 rad/s | `nav2_nav.py:63-64` | ✅（0.15 rad/s 门槛） |
| 刹车减速度 | 1.2–2.5 m/s²（11-04），填 1.0 | `docs/真机验证.md:162,254` | 部分（只 #6 可经 env，#5 没有） |
| 急停→停住 | 0.31 m/s 叫停 0.32 s、滑 0.06 m（10-26） | `docs/真机验证.md:254` | 否 |
| 刹停距离 / 链路延迟分速度分头尾 | **未测**（F24「不用做」） | `docs/真机验证.md:165` | — |
| 视野锥 | obs-3f4；fov.json 每台学 | `nav2_nav.py:121-125`；`fovmask.py:3-6` | ✅ |
| 工具 | `tools/w00d_motion_check.py`（原地转、前进、停止用时、ttl 自停、死区；输出 `runs/field-logs/w00d-motion-*.json`） | `tools/w00d_motion_check.py:2-25` | 被标「老的上机检查脚本，现在用网页、手机直接动」（`docs/真机验证.md:351`），本 worktree 的 `runs/field-logs/` 无 `w00d-motion-*.json` |

---

## 4. B06 子项与 §4 档案逐行

### 4.1 B06 子项

| 子项 | 状态 | 证据 |
|---|---|---|
| 上路沿 | 🟡 只有「≤15 cm 感知不挡」+ 建图路沿层代价 + 卡住时台阶脱困（横滚 ≥2.5°、4 s 没进展 → 转 45°、退 0.25 m、斜冲 0.6 m） | `localizer/obstacles.py:106-108`；`grid.py:53-63`；`nav2_nav.py:197-211,1303-1335`；无任何「接近速度 / 角度」约束；真机 F19 未做 |
| 下路沿 | 🟡 仅近 3 m 落差 >0.15 m 判挡 | `obstacles.py:381`；无「最大安全下行高度」概念；真机未验 |
| 坡道 | ❌ 无坡度估计、无坡度限速 / 禁止；单平面局部地面 ±10° | `obstacles.py:53`；`calibration.py:21` 有 `slope_deg` 键但未接 |
| 沟 / 坑 | ❌ 只有落差；无宽度 / 深度判定 | — |
| 草 / 碎石 / 湿滑 | ❌ 无地面类型识别；0.08–0.15 m 的「矮物」当可走；无摩擦 / 打滑检测 | `obstacles.py:370`；`calibration.py:21` `surface` 键未接 |
| 轮 vs 足模式及切换 | ❌ 代码无此概念；SDK 无显式切换；只在起步前调一次 `Gait()` | `patrol_agent.cpp:620`；`vel_gate.hpp:375-382` |
| 负载 / 重心 | ❌ `payload.json` 只管灯 / 警笛 / 喇叭继电器，无重量 / 重心；适用域 `payload` 键未接 | `hal.py:24-26`；`calibration.py:21` |
| 制动 | 🟡 有模型、有一次粗测，参数分歧（§3.2） | `obstacles.py:516-535`；`docs/真机验证.md:162,254` |
| 转向扫掠 | 🟡 守卫按刚体矩形 + 0.05 m 扫；无步态腿摆动余量（`swept_half_width_m` 未标定） | `obstacles.py:588-652`；`safety_margin.py:33` |
| 命令 vs 实际 | 🟡 守卫按 `max(实测, 命令)` 推刹停；实测速度来自运控腿 / 轮里程；**无持续跟踪误差监测**（只有台阶脱困的「走不动 + 横滚」与定位-里程不一致检测） | `obstacles.py:654-661`；`nav2_nav.py:1303-1335`；`hal_nav.py:51` |
| 横移禁止 | ✅ 导航禁、遥控可 | §3.1 |

### 4.2 §4 Robot Capability Profile 逐行（规范 `docs/自主导航能力规范-V0.1.md:168-186`；P1 门槛 `:370`）

正常 / 极限 / 禁止三级：**全表没有任何一行有三级划分**；也没有「各模块读同一份」的载体。

| §4 行 | 正常 | 极限 | 禁止 | 现状证据 |
|---|---|---|---|---|
| 上 / 下路沿（高度、接近速度、角度、下行最大高度） | ❌ | ❌ | ❌ | 厂家标称连续台阶 25 cm（SDK 指南 §1.3）；代码只有 15 cm 感知线与 7–40 cm 路沿代价；未测 |
| 跨沟（宽、深） | ❌ | ❌ | ❌ | 厂家标称极限 80 cm；无代码、无测量 |
| 纵坡 / 横坡 | ❌ | ❌ | ❌ | 厂家标称 45°；代码只有翻倒 60°（`force.py:53`）、自检 5°、局部地面 10° |
| 直线：指令 vs 实际 | 🟡 | — | — | 10-08 粗测曲线 + 死区（§3.3）；未回填 `fwd_offset`；无按地面 / 负载分档 |
| 原地转：角速度、位置偏移、腿扫掠 | 🟡 | ❌ | ❌ | 只测了死区；位置偏移、腿扫掠未测；`swept_half_width_m` 未标定 |
| 倒退 / 横移：能力、最大速度、感知覆盖 | 🟡 | ❌ | 🟡（导航禁横移） | 倒车上限 0.3（`params.yaml:138`）；无后雷达或未标定时 strict/sealed 停、legacy 降速走（`obstacles.py:707-710`）；遥控横移无雷达检查 |
| 制动（不同速度、地面的停止距离） | 🟡 | ❌ | ❌ | 一次 1.2–2.5 m/s² 粗测；F24 分速度 / 分头尾未做 |
| 控制延迟 | ❌ | — | — | 0.2 s 占位（#5、#6）；`Gait()` 最坏阻塞 2 s；未测 |
| 负载 | ❌ | ❌ | ❌ | 无 |
| 地面（水泥、瓷砖、草、碎石、湿滑） | ❌ | ❌ | ❌ | 仅「商场抛光地砖回点少」导致盲带看不见的现场记录（`obstacles.py:55-58`）——这是感知影响，不是运动能力 |

文档↔代码：`docs/自主导航能力-全量进度评估-20261204.md:20,109` 记「运动学上限初版」「🟡 框架 / 暂定值」——与代码一致：框架（`safety_margin.py`、`calibration.py`）存在但全部未标定、未接入；§4 表本身没有数据。

---

## 5. 现有感知回放 / 基准工具与真值

| 工具 | 输入 | 输出 | 运行方式 | 局限 |
|---|---|---|---|---|
| `tools/w11_obstacle_replay.py` | rosbag2 目录（mcap / sqlite3）、`frames.json`、`--topic /front_lidar`、`--every 5` | 终端文本：自检结论、雷达离地、净空距离分位、挡格数、前方扇面可见比例、vmax 分布、走廊首个挡 / 未知、最后一帧 ASCII 走廊 | `PYTHONPATH=packages/localizer/src:packages/contract/src python3 tools/w11_obstacle_replay.py <bag> --frames <frames.json>`（`:4-8`） | **只前雷达**（无 `--rear`）、无输出文件、无逐帧记录、无真值比较；「给许可的帧」用 `stop_dist(max_v)+0.3`（`:105`），跟节点真实 `permit_vmax` 口径不同 |
| `tools/fov_learn.py` | 录包 + `frames.json` + `lidars.json`、时间段 | `fov.json` 视野表 + 遮挡限速粗算 | `:11-16` | 常数手抄（`:27-29`）；需空旷段 |
| `tools/denoise_why.py` | 建图时 `NEXWAR_DENOISE_DUMP` 存的 npz、框 | 去动态点各类计数 | `:3-9` | 只诊断建图去噪 |
| `tools/bag_slice.py` | 大包、时间窗、话题 | 切片 db3、`mc_odom` TUM、哈希 | `:2-17` | 通用切片，可配合上面工具 |
| `tools/nav_stability_bench*/`（Gazebo） | 仿真 `/scan` | 经 `sensor_proxy.py` 直接合成 `/nexwar/obs_occ|free` | `tools/nav_stability_bench/sensor_proxy.py:1-9` | **绕过真实感知节点**：仿真结论不覆盖 B01 预处理 / 地面分割 |
| `tools/nav_stability_bench_dev/agent_guard.py` | 仿真 | 代理守卫（可选 `--band`） | `:232` | 同上 |
| `tools/loc_baseline.py` / `nexwar_evidence.py` | 定位回放 / 证据包 | 定位基线、证据包含空 `ground_truth/` 目录 | `nexwar_evidence.py:16,222` | `ground_truth/` 是定位参考点 / 视频，**不是障碍标注** |

**标注真值：没有。** 全仓搜索 `ground_truth/标注/label` 只命中定位真值方案、W78 门数据集计划（Open Images「Door」类 + 自录包「包名即标签」，`docs/W78-过玻璃门-设计.md:89-97,139`，尚未执行）、站点地图标记。没有任何障碍 / 地面 / 落差的逐帧或逐格标注，也没有「这一段应停 / 应过」的事件级真值。
可用录包（据文档，均不在本 worktree）：12-03 原包 `nav-20261203-145355`（88 GB，含双雷达点云，`docs/2026-12-03-H3-初步时间线.md:11-15`；裁剪副本**无点云**）；12-02 建图包 33 GB；W78 计划的玻璃门包（录了与否未知）；`coverage2-20260919` 等旧包（w11 用法示例）。感知节点的 grid 输出、守卫结论**不在 ROS 上、不进录包**（`H3-初步时间线.md:34-36`），复盘只能离线重算。

---

## 6. 风险与缺陷

### 已确认（代码路径读通 / 测试固定）

- **R-01 ⚠️ 真机盲带策略 = legacy**。`FIELD_DEFAULT_BAND = "legacy"`（`robot-agent/.../obstacles.py:59-64`）+ 机器人 env 显式 `GUARD_BAND=legacy`（`docs/2026-12-03-POC故障复现与H1-H5验证.md:15`）。后果：
  1. 任何看不见都判 `unknown`（`:702-703`），`stops` 为假（`:508`）；
  2. `nav2_nav` 只在 `|vx| > 0.3` 时按比例压速（`nav2_nav.py:1276-1281`）——**纯原地转（vx=0）完全不降速**，wz 照 Nav2 给的（≤1.0 rad/s）转，扫过两侧盲带；
  3. 无后雷达 / 未标定时倒车也放行（≤0.3 m/s）；
  4. 站着 ≤60 s 的旧帧「空」继续算空（`:427`, `:283-285`）。
  测试主动固定了这些行为（§1.6 所列 4 个测试）。代码注释自认「安全上的取舍：盲带里真有人时转身可能扫到」（`:62`），真机项 F32 未做（`docs/真机验证.md:173`）。违反规范 §3「盲区不假设安全，也不靠放宽安全限制提高成功率」（`docs/自主导航能力规范-V0.1.md:165`）。
- **R-02 ⚠️ 能力参数多份分歧、关键值未标定**（§3.2）：守卫 decel 0.5 无覆盖口，第二层许可经 env 可能已是 1.0，平滑器 1.0；延迟三处 0.2 占位；`fwd_offset` 实测未回填。违反规范 §0 原则 4。
- **R-03 前方未知不会停车**：所有策略下，前进且未知只在前方 → 0.3 m/s 继续（`obstacles.py:705-706`；`nav2_nav.py:1276-1288`；`_rec_safe` 同，`:1639-1640`；`test_guard_unknown_rules.py::test_前进_只有车头视野里看不见_降速走`）。与「无回波负障碍（水、深坑）」「玻璃」叠加 → 只能靠人画禁行区。第二层许可门会在未知前约 0.6 m 处掐前进，但它依赖站点开关 `NEXWAR_OBS_PERMIT=1`（`deploy/nexwar_sidecar_start:13-14,46-48`），现场是否开着本审计**无证据**。
- **R-04 玻璃实时不可见**：见 §2 玻璃行；W78 仅设计。
- **R-05 suspect 不进 Nav2**：`nav2_nav.py:1118-1121` 只转发 occ/known；守卫当挡而 Nav2 当未知→空，规划会反复往被守卫拦的方向出路径（疑似导致「守卫拦—Nav2 再发」循环；结果层面未验证）。
- **R-06 遥控横移不查雷达障碍**，且横移方向正是两侧盲带（`tasks/teleop.py:282-287`；`obstacles.py:674`）。
- **R-07 文档↔代码不一致**：凸起下沿 0.10 vs 0.15（`localizer/obstacles.py:9` vs `:108`）；台账「落差默认关」vs 恒开（§1.3）。
- **R-08 `Gait()` 阻塞期间停车最坏延迟 2 s**（`vel_gate.hpp:364-366`），未计入任何停车距离模型。

### 疑似（需数据证实）

- **R-09 坡度变化处误报 / 漏报**：单平面局部地面拟合 0.5–3 m；坡底前方上坡 >约 5° 时 2–3 m 处可能升到 0.15 m 判挡，坡顶下坡可能判落差；草地起伏同理。仅有 4° 机身倾斜的平地合成测试。
- **R-10 Nav2 障碍层盲带残影**：ObstacleLayer 无时间衰减，盲带里的标记只能被脚下清除或新 free 射线清（`params.yaml:325-353`）；`test_deploy_files.py:1893-1896` 注释记过 11-03 现场残影致起点 lethal。
- **R-11 感知 / 链路延迟未知**：0.15 / 0.2 s 都是占位；BEST_EFFORT depth 2 + 单线程 Python，在 Orin 抢 CPU 时（`localizer/obstacles.py:210-211,250-251` 记录过 2 s 一帧）只靠新鲜度停车兜底。
- **R-12 侧向动态目标**：仿真锥形视野下 DE3C 14/400 碰撞（`docs/导航V1-设计.md:170-178`），作为「已知限制」上线；legacy 进一步放宽侧向。
- **R-13 里程（腿 / 轮）打滑**：守卫按里程实测速度推刹停、按里程配帧位姿；湿滑 / 碎石打滑时记忆配准误差与刹停估计均未建模。

---

## 7. 可离线做的 B01 实验（只用录包，不闭环）

前提：拿到含 `/front_lidar`、`/rear_lidar`、`/odom/mc_odom`、`/tf` 的原始包（12-03 原包 88 GB 或 W78 / 建图包）+ 对应 `frames.json`、`lidars.json`；用 `tools/bag_slice.py` 切段后在**非机器人、非本实验机**上跑。感知核心是纯 numpy（`localizer/obstacles.py:18`），可以不起 ROS 直接喂帧。

1. **地面分割对比**：同一批帧上比较 (a) 现行单平面局部 RANSAC、(b) 自检水平面、(c) 分扇区 / 分环多平面或栅格高程（如 Patchwork++ 类）；指标：开阔平地误挡格率、坡道 / 坡顶坡底误挡与误报落差、地面内点占比、拒用平面次数（`plane_misses`）。需人工标「这一段是平地 / 坡 / 草」的段级标签即可起步。
2. **障碍召回 / 误报 vs 人工标注**：抽 N 帧（建议分场景：室内走廊、商场抛光地砖、停车场、草坪边），在 8×8 m 机身栅格上人工标「挡 / 空 / 落差」，计算逐格 precision / recall，单独统计 10–15 cm 带、细杆、玻璃、落差。按规范 §8 留一部分场地 / 包永不参与调参。
3. **净空许可与守卫的离线重算**：在录包上按 `mc_odom` 重建代理记忆，对每帧算 `clear_distance`、`permit_vmax`、以及 strict / sealed / legacy 三种策略下对一组合成命令（原地转、0.3/0.6/1.0 m/s 前进、倒车）的 Verdict，统计三策略差异帧（尤其盲带）；量化 R-01 的实际暴露面。
4. **延迟与时钟**：用录包里雷达消息头与接收时刻、`mc_odom` 时刻，估雷达→落盘延迟分布与抖动；在台式机上计时 `on_front` 每帧耗时（真机 Orin 数据另需现场）；给 `PERCEPTION_LATENCY_S`、`frame_age` 一个有依据的初值。
5. **盲带 / 视野覆盖**：用 `tools/fov_learn.py` 在多段包上学视野表，比较 C40221 前 / 后雷达覆盖、抛光地砖与普通地面的可见率差异（11-20 现场问题的量化）。
6. **玻璃 / 负障碍专项**：在含玻璃门、台阶下沿的段，统计感知输出：玻璃格是 known-free / unknown / suspect 各占多少；落差在多远开始被认出、无回波区占比。这直接决定 R-03/R-04 的现实风险。
7. **Nav2 层残影（半离线）**：把重算的 grid 按 nav2bridge 的 `grid_points` 转成点云序列，离线模拟 ObstacleLayer 的标记 / 射线清除（或只统计「标记后再未被任何 free 射线覆盖」的格寿命），估 R-10。

做不了的（需要闭环或真机）：制动距离、控制延迟、原地转偏移 / 腿扫掠、坡 / 沟 / 路沿通过性、地面摩擦——即 §4 档案的主体，只能 L3 真机专项。
