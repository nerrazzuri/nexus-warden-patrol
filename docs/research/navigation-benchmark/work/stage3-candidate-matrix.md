# 第 3 阶段第一轮：候选算法横向对照矩阵（2026-12-05，进行中）

> 依据：用户 12-05 第 3 阶段指令。全局规划第一轮冻结，Smac Lattice 为暂定基线，不做深度优化。十个能力先做广度对照：
> - 现有实现作基线；
> - 每个能力 2–3 个候选，**真跑原版实现**；
> - 简化实现一律标「代理」。
>
> **证据等级**
> - **实测**：真算法、真数据，有构造真值或独立参照；
> - **代理**：简化实现，或没有独立真值的一致性指标；
> - **推测**：理论或文献，没有跑。
>
> 回放 ≠ 闭环；仿真闭环 ≠ 真实制动。没有独立真值的地方，不报 FAR / FRR / P95。

## 1. 登记表

| 能力 | 候选 | 来源 / 版本 | 许可证 | Humble | ARM64（Orin） | 输入 | 资源（台式机实测） | 状态 | 基线 | 独立裁判 |
|---|---|---|---|---|---|---|---|---|---|---|
| B01 感知 | 生产 `fit_ground` + `classify_full` | 本仓库 `61adc848` | 自有 | 是 | 是（现网） | 前雷达点云 | 1.2 ms/帧 | 基线 | — | 构造真值（射线一致插入） |
| B01 | Patchwork++ | PyPI `pypatchworkpp` 1.4.1（url-kaist 官方） | BSD-2（以仓库为准） | 不依赖 ROS | 上游支持，未测 | 同上 | 24 ms/帧（单线程） | 第一轮完成：**暂缓**，不再深度调参（评审 12-05） | 生产 | 同上 |
| B01 | 局部最低点高程（**代理**，自写） | 本研究 | — | — | — | 同上 | 2.1 ms/帧 | 第一轮完成：方向**保留研究**，第二轮找原版实现 | 生产 | 同上 |
| B01 / B06 | elevation_mapping_cupy | GitHub leggedrobotics @ `20a8a26b`，上游核心 + 上游 `weights.dat` 可通行性网络 | MIT | 主线 ROS1；有 humble 分支（未用） | 需 CUDA，未测 | 点云 + 位姿（现场 LIO 实时位姿） | 7.1 ms/次更新（RTX 4060），显存 < 1 GB | E-B06-ELEV-01 完成；**进入第二轮候选（P1）**，第二轮对照 E01–E07 见 §4 | 生产逐帧 | 构造真值 |
| B01 | STVL（spatio_temporal_voxel_layer） | apt `ros-humble-spatio-temporal-voxel-layer` 2.3.4 + `ros-humble-openvdb-vendor` 2.3.4，**解包到外置盘叠加目录，不安装**（其余系统依赖本机已有） | LGPL-2.1（包内 package.xml）；openvdb MPL-2.0 | 是 | apt 有 arm64 包，未测 | 生产感知输出 `/nexwar/obs_occ` 标记、`/nexwar/obs_free` 视锥清除（**不是独立感知链**） | — | 冒烟 PASS（插件加载、激活，2 个场景 2/2，不算结果）；E-B01-STVL-01 待低负载跑 | 生产障碍层（E-B05-CTRL-01 prod） | navbench 闭环 |
| B01 | OctoMap | `liboctomap-dev` 1.9.7 已装；ROS 2 Nav2 层没有 Humble 现成包 | BSD | — | — | — | — | NOT_RUN：要找或写 Nav2 适配层，排在 STVL 之后（P1） | — | — |
| B02 定位 / 重定位 | R01 生产做法（**代理**：给定先验 + 局部 GICP；**不是**生产重定位器） | 本研究 | — | — | — | 扫描 + 地图 | — | E-B02-RELOC-01v2 完成 | — | 构造真值（虚拟扫描） |
| B02 | R02 全 360° BEV 相关、R03 粗到细 | 本研究（FFT） | — | — | — | 同上 | 3–7 s/次 | 同上 | R01 | 同上 |
| B02 | R04 Scan Context（基础版，**不是 SC++**；SC++ 另行登记，未测） | GitHub gisbi-kim/scancontext_tro @ `b463bb71`，python 原版 `ptcloud2sc` | **CC BY-NC-SA 4.0**：公司内部商业研发用途是否允许也要核实，不能理解为「不进产品就行」；要找许可证合适的实现 | — | — | 同上 | 0.03–1.9 s/次检索（未建索引） | v2 完成（v1 有泄漏，已作废） | R01 | 同上 |
| B02 | R05 KISS-Matcher | PyPI `kiss_matcher` 1.0.2（MIT-SPARK 官方） | MIT | 不依赖 ROS | 需核对 | 同上 | 0.5–2.2 s/次 | v2 完成：单帧对全图这种用法基本失败，**不淘汰**，第二轮改测扫描对关键帧 | R01 | 同上 |
| B02 | R06 多候选 + 统一 3D 校验 | 本研究 + small_gicp 1.0.1 | MIT | 是 | 是 | 同上 | 3.5–11 s/次 | v2 完成：5 张图最高 | R01 | 同上 |
| B02 | FAST-LIO2、Point-LIO、MOLA 3.6、NDT | — | — | — | — | — | — | NOT_RUN：要 colcon 编译；定位 Agent 正在重算地图、占 CPU；MOLA 3.2 apt 已装，可作为后续基线 | Super-LIO | 需真值轨迹 |
| B05 局部规划 | 生产（MPPI，失败后换 RPP） | 本仓库 `deploy/nav2/params.yaml` | Apache-2.0（Nav2） | 是 | 是 | Nav2 代价地图 | — | E-B05-CTRL-01 待跑（被外部高负载挡住）；要与 Nexus Warden 自研 `planned` 导航分开列 | — | navbench 闭环（构造世界） |
| B05 | 纯 MPPI、纯 RPP、DWB、RotationShim + RPP | Nav2 1.1.20（已装） | Apache-2.0 | 是 | 是 | 同上 | — | 同上 | 生产 | 同上 |
| B05 | Graceful 控制器 | apt 1.1.20 解包叠加，不安装 | Apache-2.0 | 是 | 是 | 同上 | — | 同上（冒烟通过） | 生产 | 同上 |
| B05 | TEB、NMPC | — | — | Humble 没有 apt 包 | — | — | — | NOT_RUN：要源码编译（TEB 依赖 g2o；NMPC 无现成 Nav2 插件） | — | — |
| B02 | SC++ | 待找许可证合适的实现 | 待核 | — | — | — | — | NOT_RUN | R01 | 同 R04 |
| B07 恢复 | 生产（代理的恢复链 + Nav2 行为树） | 本仓库 | 自有 | 是 | 是 | — | — | E-B07-REC-01 待跑 | — | navbench 闭环 |
| B07 | 恢复链消融：去掉恢复链 / 去掉掉头接管 / 去掉贴边脱困 / 提前到 10 s 开始恢复 | 内存里改模块常量（`run_cl.py --set`，写入结果） | — | — | — | — | — | 同上 | 生产 | 同上 |
| B08 运动安全 | 生产（代理 `ObstacleGuard` + 路线检查） | 本仓库 | 自有 | 是 | 是 | 感知输出 | — | 闭环基线（E-B05-CL-01） | — | navbench 闭环 |
| B08 | Nav2 Collision Monitor（前方 0.2 m 停车区 + 机身 1.2 s 接近预测） | Nav2 1.1.20 `nav2_collision_monitor`（已装） | Apache-2.0 | 是 | 是 | `/nexwar/obs_occ`（消费生产感知输出，**不是**独立感知链） | — | E-B08-CM-01：高负载期间跑了一部分，**PROVISIONAL**，12-05 13:56 停掉，等低负载重跑 | 生产 | 同上 |
| B08 | CBF 安全滤波 | — | — | — | — | — | — | NOT_RUN：Humble 没有现成实现；要自写，第一轮不做，以免拿代理冒充 | — | — |
| B09 鲁棒性 | 故障注入 F1–F15 | 本研究 | — | — | — | — | — | E-B09-FI-01 v1（`fi-matrix.md`） | — | 站点整链 |

## 2. 结果

运行完成后逐项补充。原始结果在 `runs/navigation-benchmark/` 下：`b01-seg-v3/`、`b06-elev/`、`b02-reloc-v2/`、`b05/ctrl01/`、`b08-cm/`、`b07-rec/`。

## 3. 作废与更正记录

| 实验 | 问题 | 处理 |
|---|---|---|
| E-B01-SEG-01 v1 | 检出统计把插入前就已占用的格也算了进去 | INVALID → v2 |
| E-B01-SEG-01 v2 | 指标正确，但很多摆放位置事先已被真实物体占用，混淆了结果 | 保留作参考 → v3 增加「干净摆放」子集 |
| E-B02-RELOC-01 v1 | 查询点取自 Scan Context 库的同一个 2 m 网格，查询正好落在库的关键帧上，构成泄漏 | INVALID → v2：库改为 1 m 网格，查询改为连续随机位置 |
| E-B06-ELEV-01 冒烟 | LIO 里程计位姿不是雷达坐标轴；AVOIDP1 这段录包几乎没走动 | 用数据估出固定旋转（24 种轴向排列中最优，并做每包自检）；换用 PATROL3、ROUTE2 |
| 12-05 13:1x | 另一实例冒烟时与闭环矩阵共用同一个 `runs/navbench/nav2.log`，被截断 | 只影响日志，不影响结果文件；`run_cl.py` 已改为每次运行单独写日志 |
| 12-05 13:15 起 | X2_Movement 评估占满 CPU（负载约 120） | 用户 12-05 决定：高负载期间的实时闭环统一标 **PROVISIONAL**，不进正式排名；与此前结果一致也不能代替低负载复测。复测要核对控制周期、时钟、超时、输入帧完整性和日志。13:56 负载约 180，已停掉自己的矩阵（sf9fix 变体）和 CM 批次。负载记录在 `runs/navigation-benchmark/loadavg.log` |
| 12-05 约 14:22 | X2_Movement 起了新一批评估（十多个进程，每个 1.4–1.8 GB），系统内存严重不足，宿主停掉了本研究的全部后台任务：负载记录、SF4 全量回归、控制器通道（`prod` 跑到一半）、通道 B（CM-r2 `guard` 跑到一半）。研究代理随后自行暂停了外参扫描（12 / 43 组完成，`pitch1` 未完成） | 未完成的目录都加了 `INCOMPLETE.txt`；按宿主规定，**不自行重启**，等用户同意 |
| 12-05 14:36–14:43（控制器 `prod` 带守卫） | 运行开始时负载还在 35–90 | 用低负载（load≈4）复跑前 8 个场景（`prod-rerun-early`），24/24 结局一致，用时差 ≤ 2.5 s。**原结果保留**（`LOAD-CHECKED.txt`）。顺带发现：`late_ticks` 也会计入 Nav2 有意不发指令的拍（原地转向、规划失败时），在 load≈4 下 dead_end 351 对 352，**不能单独作为负载有效性判据** |
| 12-05 15:54–17:48 | **同一脚本、固定 ROS 域被两条车道同时执行**：<br>- `run_stvl.sh` 都用 90 号域；<br>- `run_rec.sh` 都用 89；<br>- `run_matrix_r2.sh` 都用 92。<br>「已完成 / 正在跑」检查只防重复跑同一组，没防同域并发，两套 Nav2 互相串扰（STVL 不带守卫的 controller_server 启动失败，Nav2 超时拍 97%） | 作废（目录加 `-INVALID-domain`，内有 `INVALID.txt`）：<br>- STVL 带守卫 / 不带守卫；<br>- 恢复消融 no_edge / fast10（no_uturn 最后 6 s 重叠，保守重跑）；<br>- 带宽矩阵 r2 strict / legacy / sealed。<br>CM r2、控制器对比（87/95/96 号域）、恢复消融 prod / noladder **不受影响**。<br>修复：`run_cl.py` 按域加排他锁（`/dev/shm/navbench-domain-<id>.lock`，同域第二个运行会等待），各脚本的域可以外部覆盖。17:48 起按不同域重跑 |
| 12-05 15:01–15:36（外参扫描） | 我的脚本 bug：`--perturb -0.25,…` 以负号开头被 argparse 当成选项，roll 负方向 4 组失败 | 改为 `--perturb=…`，失败目录改名 `-FAILED-argparse` 保留，4 组补跑完成 |
| 12-05（外参扫描口径） | 只要有扰动，`prod` 就要重新做 RANSAC 地面拟合，抽样随机性混进了「外参效应」 | 增加 5 组换种子的噪声底对照，只把超出噪声底的变化算作外参效应（`b01-ext-sweep.md`） |
| 12-05（E-B02-LIO-01） | FAST-LIO 冒烟：UDP 分片丢点云；残留进程在同一个域交错发布；**雷达→IMU 用了单位外参（错误）** | 都已修正，作废目录内有说明；改用生产外参（只读拷贝）后重跑（`b02-lio-results.md` §3） |
| 12-05 约 17:45（控制器 graceful 带守卫，95 号域） | controller_server 报 `std::bad_alloc` 崩溃，之后 Nav2 一直不可用；`run_cl.py` 改用回退路径跑完剩下的场景，**43/72 不是 Graceful 控制器的结果**，但汇总时会混进合计（显示 60/72）。不是域冲突（95 号域只有这条车道；X/Y 车道 17:48:50 才启动） | 目录改名 `graceful-INVALID-nav2crash`，保留崩溃日志作证据；`summarize_cl.py` 增加「回退运行数」行，>0 的列标为无效；扫描了全部有效结果，**其他变体回退数都是 0**；19:02 重跑，看崩溃能不能复现 |
| 12-05 第 4 阶段（planned 基线） | `run_cl.py` 的 planned 后端在导入时就绑定了原始 `run_planned`，**stand_s（sf9 场景起步前站立）和所有包装都被跳过** | 第 3 阶段 planned 基线中 sf9 场景的结果 INVALID；`metric01/guard/planned` 已用修复后的绑定重跑替代 |
| 12-05 第 4 阶段（R-SF-01 车道 A） | `run_sf.sh` 漏了 `--only`，strict 变体跑了全部 41 个场景（台账 config 写的「17 个 R-SF 场景」不对） | 结果不作废：分析时按 17 个 SF 场景过滤。其余变体改用 `run_sf2.sh`（带 `--only`），车道 A 的后续变体用 `RUNNING` 占位挡住 |
| 12-05 第 4 阶段（LIO-SAM） | 原生雷达坐标系下重力在 x 轴（俯仰 90°，LIO-SAM 欧拉角奇点），IMU 预积分在 x4 抛 `IndeterminantLinearSystemException` | 只影响冒烟；正式批次用 `--rot-z-deg 90` 预处理 + 相应外参（`liosam_airy96_rz90.yaml`） |
| 12-05 第 4 阶段（FI `nav2kill_all`） | 代理在断开当拍判 FAILED，运行循环随即结束，停车过程没测到（`t_stop` 空） | 改名 `invalid-no-stop-measured.*` 保留；`run_cl_fi.py` 改为结束后继续走仿真直到停稳（≤ 5 s）后重跑 |
| 12-05 第 4 阶段（高程第二轮冒烟） | 直接读上游 `elevation_map` 原始数组，与 `get_map_with_name_ref` 的输出差两次翻转，几何层与坐标错位 | 只影响冒烟；正式批次改用上游 getter |
| 12-05 第 4 阶段（R-RELOC 真实查询） | **用错地图**：11-05 的 route2、patrol1 是在商场采的（MALL3），研究却配到广场图 PLAZA2 v2；plaza-v4 确在广场。先前「生产 map 坐标系无法确定」的结论不成立 | E-B02-RELOC-02 整批 INVALID（目录 `-INVALID-wrongmap`）；B03 的 ROUTE2 场景标签由「广场」改为「商场」（PLAZAV4 仍为广场）；重定位研究转 P0 专项 E-P0-GLOC（对 MALL3 的窗口配准内点率 0.86–0.91） |
| 12-05 第 4 阶段（裁判口径） | 仿真的碰撞标志按 0.05 m 栅格判（`ceil`/`floor`），最多提前约 0.07 m；裁判按精确矩形判接触 | 不作废；汇总里单列「仿真判碰撞但几何未接触」（oncoming_person #2001，净距 0.056 m） |

## 4. 评审决定（12-05 第 3 阶段 B01 评审）

| 方向 | 决定 | 优先级 |
|---|---|---|
| 生产地面分割 | 保留 | 初筛完成 |
| Patchwork++ | 不再深度调参 | 暂缓 |
| Elevation Mapping | 进入第二轮候选，**现在不深做** | P1 |
| STVL | 继续原版测试 | P0 |
| OctoMap | 继续 | P1 |
| MPPI、RPP、DWB、Graceful | 完成闭环对照；与自研 `planned` 分开列 | P0 |
| Scan Context、KISS-Matcher、GICP | 完成重定位对照（v2 已完成） | P0 |
| FAST-LIO2、Point-LIO、Faster-LIO | 初筛 | P1 |
| TEB、NMPC | 视第一轮控制器结果 | P1 |
| ART Planner | 保留研究 | P1 |
| Collision Monitor | 完成闭环对照（低负载重跑） | P0 |
| 自主恢复 | 消融 + 策略对照 | P0 |

**第二轮感知对照（计划，未跑）**

| 编号 | 方案 | 目的 |
|---|---|---|
| E01 | 生产逐帧分类 | 原始基线 |
| E02 | 生产完整时序（含 `ObstacleView` 记忆） | 公平比较现有系统 |
| E03 | 局部地面模型（原版实现） | 坡道 |
| E04 | Elevation Mapping | 累积式地形 |
| E05 | 生产 + Elevation Mapping | 互补收益 |
| E06 | 生产 + STVL | 时序占据 |
| E07 | 生产 + 高程图 + STVL | 完整三维表达 |

**第二轮要求**
- 物体固定在世界坐标里（消除随机身转向的涂抹）；
- 地图状态区分四类：已确认可通行、已确认负障碍、高度不确定、未观测。未观测**不当成安全**。
- **更正：** 多帧累积不一定能发现远处的坑。所有视角都看不到坑底或坑壁时，累积再多帧也没有地形信息。第一轮的构造坑是理想坑：落进坑口的地面点沿射线被推到坑底或**远侧竖直坑壁**（`seg_bench.insert`）。远处的检出主要来自远侧坑壁的回波；真实的坑如果坑壁是斜坡、或者被草和积水遮住，可能根本没有这类回波。第二轮要检查坑的检出来自真实先前观测，而不是可通行性网络的推断。
- 5° 坡、0.10 m 台阶能否安全通行仍是假设，要 D1 Max 能力档案验证。

**外参敏感性实验（新增，计划）**
- Roll / Pitch / Yaw 各 ±0.25°、0.5°、1°、2°；雷达高度 ±1、2、5 cm；水平位置 ±1、2、5 cm。
- 同一物体、同一位置、同一帧做配对比较。这是测试范围，不是标定验收标准。
- 并入 B09 / B10：外参按机器人 ID 管理（雷达、IMU、前后雷达之间），带版本和哈希，地图引用标定版本。
