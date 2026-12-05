# B02 定位与建图 / B03 环境适应：技术调研（候选筛选 + 公平测试方案）

- 核查日期：2026-12-05（所有 commit / tag / release 都是这一天通过 GitHub API 与 ROS 官方仓库索引读到的）
- 平台约束：ARM64（NVIDIA Orin）、ROS 2 Humble（JetPack 6.x 对应 Ubuntu 22.04，此对应关系本次未重新核实）、前后两台 3D LiDAR（各带内置 IMU）、厂商腿/轮里程计、可选 RTK
- 现状基线：Super-LIO（GPL-3.0）以重定位模式跑在预建地图上，配合自研 3D map-fit 打分和 2D FFT 全局搜索；离线用 MOLA 3.2（ros-humble-mola）做对比
- 已观察到的失败模式：
  - F1：重定位重启后，初值差时立即发散
  - F2：重定位 ICP 接受阈值过松，错误匹配也被接受
  - F3：走廊类区域出现两个相距约 6 m、都很稳定的歧义候选
  - F4：对初始 z/roll/pitch 敏感

## 证据标记约定

| 标记 | 含义 |
|---|---|
| 〔源码〕 | 本次直接读了仓库源码或配置（给出 commit/tag） |
| 〔README〕 | 来自官方仓库 README 或官方文档的作者声明，**未经独立复现** |
| 〔论文〕 | 来自论文摘要或正文 |
| 〔索引〕 | 来自 rosdistro `distribution.yaml`、packages.ros.org 的 `binary-arm64/Packages` 索引，或 GitHub API 元数据 |
| **未核实** | 本次没能从一手来源确认 |

所有算力和内存数字都只照搬来源的说法，**均未在 Orin 上复现**。

---

## 0. 结论摘要

1. **F2 有源码级的直接解释。** Super-LIO 上游重定位（`ros2` 分支 commit `c13c5de`，2026-12-02）的流程是：
   - 以配置文件里的 `lio.relocation.init_pose` 为初值，先做一次 PCL NDT（resolution 1.0），再做一次 PCL ICP（`setMaxCorrespondenceDistance(4.0)`）。
   - 接受条件只有一条：`icp.hasConverged() && getFitnessScore() <= 1.5`〔源码 `src/super_lio/src/lio/super_lio_reloc.cpp`〕。
   - PCL 的 fitness score 是对应点平方距离的均值，在 4 m 对应距离下取 1.5 m² 作门限，判别力很弱。
   - 上游既没有多假设、也没有歧义检测和退化检测。这和 F1/F2/F4 一致。
2. **MOLA 在 3.2 之后补上了正好对应 F2/F3 的能力。**
   - `mola_relocalization` 从 3.4.0（2026-11-01）起提供：带质量的候选列表、"mode" 聚类、最优与次优的质量差门限 `min_quality_margin`、`unambiguous` 标志，以及"用更严格的 ICP 逐 mode 精化"〔源码 `relocalization.h` @3.7.0 / CHANGELOG〕。
   - MOLA-LO 从 3.4.0 起提供：基于运动先验的 Mahalanobis 门限 `max_registration_mahalanobis`，以及 `global_search`（带 `min_quality_margin`）〔源码 `pipelines/blocks/*.yaml` @3.4.0/3.6.0/3.7.0；3.2.0 没有这两项〕。
   - 本机安装的 3.2.0 两者都没有。Humble arm64 官方二进制目前是 3.6.0〔索引〕。
3. **许可证是商用分发的硬约束。**
   - GPL：Super-LIO（GPL-3.0）、FAST-LIO 家族（GPL-2.0）、MOLA-LO 与 mola_relocalization（GPL-3.0，作者声明可另购商业许可〔README〕）。随机器向客户分发二进制时，会触发 GPL 的源码提供与传染义务（需法务确认）。
   - 明确非商用：Scan Context（CC BY-NC-SA 4.0）、FAST-LIO-Localization-QN / SC-QN（CC BY-NC-SA 4.0）、STD（GPL-2.0，并另行声明"仅限个人与学术使用"）。
   - 无许可证文件：DCReg、glim_ext 仓库根目录。
   - 闭源付费：GLIL（GLIM 作者的先验地图定位包）。
   - 宽松许可、可商用的骨干：Autoware `autoware_ndt_scan_matcher`（Apache-2.0）、lidar_localization_ros2（BSD-2）、small_gicp / KISS-ICP / KISS-Matcher / TEASER++ / 3D-BBS / SOLiD / RKO-LIO / drpm（MIT 或 BSD）、mp2p_icp（BSD-3，注意它不同于 MOLA-LO 本体）、robot_localization / GTSAM（BSD）。
4. **建议进入 benchmark 的短名单**（详见第 6 节）：
   - 跟踪后端：MOLA-LO 定位模式、lidar_localization_ros2（+RKO-LIO）、Autoware ndt_scan_matcher，以 Super-LIO 作基线。
   - 初值验证：Autoware `ndt_align`（TPE 蒙特卡洛）+ NVTL + MULTI_NDT 协方差；MOLA `RelocalizationICP_SE2` + `select_relocalization_candidate`；以及基于 small_gicp 的自研多指标验证器。
   - 全局候选与歧义：3D-BBS、lidar_localization_ros2 的 BBS_2D + NMS + 双次一致、SOLiD，以现有 FFT 作基线。
   - 退化检测：特征值/条件数基线、drpm、X-ICP 风格的 localizability（参考 perfectlyconstrained 实现）。

---

## 1. 失败模式与所需能力

| 失败模式 | 需要的能力 | 对应类别 |
|---|---|---|
| F1 重启后发散 | 初值不确定时先做多假设或局部网格搜索，不直接进滤波；接受前做多帧验证；接受后有恢复窗口 | (b)(d) |
| F2 接受阈值过松 | 多指标接受：inlier 比例（多个距离阈值）、重叠率、与运动先验的一致性（Mahalanobis）、Hessian 条件数、多起点收敛一致性；阈值用 ROC 标定，而不是凭经验 | (b)(e)(f) |
| F3 两个相距 6 m 的稳定歧义候选 | 候选按 mode 聚类，用最优/次优的质量差和"唯一性"判定；歧义时拒绝接受，等待运动积累或请求人工/RTK；离线做地图自相似度分析 | (c)(d)(h) |
| F4 初始 z/roll/pitch 敏感 | 用 IMU 重力对齐得到 roll/pitch；z 取自地图地面（MOLA `z_from_map_radius`）；全局搜索只在 4-DoF（x, y, yaw + 地面 z）上做 | (b)(g) |

---

## 2. 候选逐项记录（按主类别，互不重叠）

类别说明：

- (a) LIO/LO 里程计
- (b) 完整的先验地图定位系统
- (c) 地点识别 / 全局描述子
- (d) 全局配准（不依赖对应 / 鲁棒）
- (e) 局部配准库
- (f) 退化 / 可观测性检测
- (g) 多传感器融合与状态估计（含 RTK）
- (h) 地图可区分性 / 歧义分析

某个包也能承担其他角色时，在"备注"里交叉引用，但只归入一个主类别。

"工作流"一栏：

- **[验证]**：适合"已知初值 + 验证"
- **[全局]**：适合全局重定位兜底
- **[跟踪]**：只做连续跟踪

### (a) LIO / LO 里程计

#### a1. Super-LIO（现有基线）

- **职责**：基于 ESKF 的紧耦合 LIO，用 OctVoxMap 紧凑地图结构。附带一个重定位模式（`SuperLIOReLoc` 继承 `SuperLIO`）。
- **适用限制**：
  - 重定位只支持"固定初值 → NDT → ICP → fitness ≤ 1.5"一条路径，没有全局搜索和歧义处理〔源码〕。
  - 话题配置只有单一 `lio.ros.lidar_topic`，原生**不支持多 LiDAR**，需要上游先合并点云〔源码 `config/relocation.yaml`〕。
- **链接**：
  - 仓库 https://github.com/Liansheng-Wang/Super-LIO
  - 论文 arXiv https://arxiv.org/abs/2509.05723 ；RA-L 2026，DOI 10.1109/LRA.2026.3653372
- **版本**：无 release、无 tag。`ros2` 分支 `c13c5de2b7`（2026-12-02）；`ros1` 分支 `60b57aaac8`（2026-06-12）〔索引〕。
- **维护**：近 90 天 3 个 commit，GitHub 记录 1 位贡献者，open issue 0。最近 commit 是 "fix(lio): improve scan processing, map saving, and relocalization"（2026-12-01）。
- **ROS 2 Humble**：原生（README 写 Humble/Iron/Jazzy/Lyrical）。构建依赖 `livox_ros_driver2` 消息〔README〕。
- **ARM64**：README 徽章声称支持 "X86 + ARM64"。没找到 CI 证据，**未核实**。
- **输入**：
  - `lidar_type`：1 mid360、2 hesai16、3 velo16、4 velo32、5 nclt、6 ls16〔源码 `params.h`〕
  - 去畸变需要逐点时间（2026-06-07 有 "Corrected interpolation errors for distortion correction" 的提交）
  - IMU 频率要求未声明
- **依赖**：C++20、Eigen、PCL、glog、gflags、TBB。
- **算力**：README 声称"处理速度比同类快约 1.2–4 倍、资源占用更低"。**未核实**，也没有 Orin 数据。
- **许可证**：GPL-3.0。我们自研的打分与 FFT 模块如果和它链接进同一进程，就构成衍生作品，分发时须以 GPL-3.0 提供源码。
- **公平测试**：作为所有 (b) 候选的基线，输入用同一张地图（PCD）和同一合并点云。
- **结论**：保留为基线。重定位逻辑建议用第 6 节的验证器替换或包裹，不再依赖上游的 1.5 门限。

#### a2. FAST-LIO2

- **职责**：iEKF 紧耦合 LIO，ikd-Tree 地图。
- **限制**：纯里程计，不带先验地图定位。
- **链接**：
  - 仓库 https://github.com/hku-mars/FAST_LIO
  - 论文 arXiv https://arxiv.org/abs/2107.06829（FAST-LIO2，T-RO 2022；arXiv 号凭文献常识给出，本次未打开核实）、https://arxiv.org/abs/2010.08196（FAST-LIO，README 有链接）
- **版本**：无 release。`main` 为 `7cc4175de6`（2024-07-23）；`ROS2` 分支为 `cc3c9e8b14`（2026-10-25）〔索引〕。
- **Humble**：有官方 `ROS2` 分支（README 推荐 Humble）。
- **ARM**：README 声称支持 Khadas VIM3、TX2、RPi4，Orin **未核实**。
- **输入**：
  - 必须有逐点时间（缺 `time` 字段会报警告）〔README〕
  - Livox 需要 CustomMsg
  - 不支持多 LiDAR
- **许可证**：GPL-2.0。是否为 "or later" **未核实**（LICENSE 是标准 GPLv2 文本，源文件头没有逐一检查）。注意 GPL-2.0-only 与 GPL-3.0 代码不兼容。
- **结论**：与 Super-LIO 同属一类，许可证也同样受限，不建议再引入一个 GPL 后端。可作为额外的里程计对照（可选）。

#### a3. Faster-LIO

- **链接**：仓库 https://github.com/gaoxiang12/faster-lio ；论文 RA-L 2022（README 附 PDF）
- **版本**：`main` `8038fbac95`（2026-09-04），无 release。open issue 54。
- **Humble**：只有 ROS1（main）。社区 ROS2 移植**未核实**。
- **算力**：README 声称在桌面 CPU 上固态雷达 1k–2k Hz、32 线机械雷达 >100 Hz。
- **许可证**：GPL-2.0。
- **淘汰理由**：没有官方 ROS2；GPL；能力与 Super-LIO 重叠。

#### a4. Point-LIO

- **链接**：仓库 https://github.com/hku-mars/Point-LIO ；论文 Advanced Intelligent Systems 2023，DOI 10.1002/aisy.202200459
- **版本**：默认分支 `point-lio-with-grid-map` 为 `4b86a469eb`（2026-06-13）；`master` 为 `1510c3bbf1`（2024-05-20）。open issue 68。
- **Humble**：没有官方 ROS2。
- **输入**：逐点处理，强依赖逐点时间〔README〕。
- **许可证**：仓库 LICENSE 是 LOAM（CMU/SwRI）的 BSD-3 文本，但代码脉络源自 FAST-LIO（GPL-2.0），**许可证归属不清**，需法务确认。
- **淘汰理由**：没有 ROS2，许可证不清。它的优势（高频输出、抗剧烈运动）对巡逻机器人不是关键。

#### a5. iG-LIO

- **链接**：仓库 https://github.com/zijiechenrobotics/ig_lio ；论文 RA-L 2024，DOI 10.1109/LRA.2024.3349915
- **版本**：`main` `2d79259e3a`（2025-10-14），open issue 26。
- **Humble**：只有 ROS1。
- **输入**：只支持 Velodyne / Ouster / Livox。
- **许可证**：GPL-2.0。
- **淘汰理由**：同 a3。

#### a6. LIO-SAM

- **链接**：仓库 https://github.com/TixiaoShan/LIO-SAM ；论文 IROS 2020，arXiv https://arxiv.org/abs/2007.00258
- **版本**：`master` `0be1fbe627`（2023-04-17）；`ros2` 分支 `237878d58d`（2026-11-27）。open issue 187。
- **Humble**：`ros2` 分支在 Humble 上测试过〔README〕。
- **输入（硬性）**：
  - 必须是 **9 轴 IMU**（README 明确说 Ouster 内置 6 轴 IMU 不可用），建议 ≥200 Hz
  - 必须有逐点 `time` 和 `ring` 字段，只支持机械式雷达
- **RTK**：自带 GPS 因子（GTSAM）。
- **许可证**：BSD-3。
- **淘汰或保留理由**：LiDAR 内置 IMU 多为 6 轴（我方雷达的 IMU 规格需核对，**未核实**），这一条大概率成为阻断项。也没有先验地图定位模式。

#### a7. KISS-ICP

- **职责**：只用 LiDAR 的里程计（点到点 ICP + 自适应阈值），几乎不需要调参。
- **链接**：
  - 仓库 https://github.com/PRBonn/kiss-icp
  - 论文 RA-L 2023，https://www.ipb.uni-bonn.de/wp-content/papercite-data/pdf/vizzo2023ral.pdf
- **版本**：release `v1.3.0`（2026-04-26），`main` `1ffa7d7512`（2026-05-04）。
- **Humble**：ROS 2 包需从源码构建，Humble rosdistro 里**没有**这个包〔索引〕。
- **ARM**：CI 包含 `ubuntu-22.04-arm` 和 `ubuntu-24.04-arm`〔源码 workflow〕。
- **输入**：逐点时间可选，识别 `t`、`timestamp`、`time`、`time_stamp` 字段，缺失时只给警告〔源码 `ros/src/Utils.hpp`〕。
- **许可证**：MIT。
- **用途**：只用 LiDAR，可作"与 IMU 无关"的交叉检验通道（见第 5 节前后雷达一致性测试）。没有先验地图定位。

#### a8. GLIM（koide3）

- **职责**：GPU 加速的 range-inertial 建图，用 VGICP 因子做全局一致优化。
- **链接**：
  - 仓库 https://github.com/koide3/glim
  - 论文 RAS 2024，DOI 10.1016/j.robot.2024.104750，arXiv https://arxiv.org/abs/2407.10344
- **版本**：tag `v1.2.2`（无 GitHub release），`master` `1a197c999e`（2026-10-08）。open issue 121。本机已装 `ros-humble-glim-cuda12.6 1.2.2`。
- **Humble**：原生。README 写在 Ubuntu 22.04/24.04、CUDA 12.2/12.6/13.1 和 **Jetson Orin（JetPack 6.1）**上测试过〔README〕。
- **重定位 / 先验地图定位**：**开源版不支持**。作者在 issue #53、#84 中明确说先验地图定位在另一个闭源包 GLIL（https://koide3.github.io/glil_pubdoc/）里，需付费许可。
- **glim_ext**（https://github.com/koide3/glim_ext，tag `v1.0.0`，`master` `2dd2193a45`，2026-08-31）：
  - 包含 GNSS 约束模块（`libgnss_global.so`，只限 ROS2）
  - 包含 ScanContext 回环模块（依赖 CC BY-NC-SA 4.0 的 ScanContext）
  - 仓库根目录没有 LICENSE 文件，README 提示各模块许可证各异
- **许可证**：GLIM 本体 MIT。
- **用途**：离线建图或地图质量参照（建图属 B02 范畴）。**不作为在线定位候选。**

#### a9. DLIO / DLO（含 nano_gicp）

- **链接**：
  - 仓库 https://github.com/vectr-ucla/direct_lidar_inertial_odometry
  - 论文 ICRA 2023，arXiv https://arxiv.org/abs/2203.03749
  - DLO：https://github.com/vectr-ucla/direct_lidar_odometry
- **版本**：DLIO release `v1.1.1`（2023-06-27），`master` `fc8d183f18`（2024-11-08）。
- **Humble**：只有 `feature/ros2` 分支（社区贡献）。
- **输入**：PointCloud2 + 6 轴 IMU。
- **许可证**：MIT。
- **结论**：维护放缓，只作备选。

#### a10. RKO-LIO（2025–2026 新）

- **链接**：
  - 仓库 https://github.com/PRBonn/rko_lio
  - 论文 RA-L 2026，DOI 10.1109/LRA.2026.3685966，arXiv https://arxiv.org/abs/2509.06593
- **版本**：release `v0.4.3`（2026-11-21）。Humble 官方二进制 0.4.2，**arm64 有包**〔索引〕。
- **ARM**：CI 包含 `ubuntu-24.04-arm`。
- **许可证**：MIT。
- **用途**：lidar_localization_ros2 推荐的外部里程计；可作宽松许可的 LIO 前端。多 LiDAR 支持**未核实**。

#### a11. Kinematic-ICP

- **链接**：仓库 https://github.com/PRBonn/kinematic-icp ；论文 ICRA 2025
- **版本**：`v0.1.1`（2025-01-09），`main` `d5b513e7a4`（2025-07-31）。
- **Humble**：README 写支持 Humble/Iron/Jazzy，但没有进 rosdistro。
- **输入**：必须有轮式里程计 TF。
- **许可证**：MIT。
- **限制**：假设平面运动学模型。轮腿机器人在腿式步态时不满足这一假设，**适用性存疑**，只在轮式模式下可以考虑。

#### a12. GenZ-ICP

- **链接**：仓库 https://github.com/cocel-postech/genz-icp ；论文 RA-L 2024，arXiv https://arxiv.org/abs/2411.06766
- **版本**：`v0.3.2`（2026-05-05），`master` `d7eb808e15`（2026-11-30）。有 ROS2 包。
- **许可证**：MIT（README 徽章和 LICENSE 文本都是 MIT）。
- **用途**：用自适应加权提升退化场景（走廊）下的鲁棒性，可作 (f) 的对照里程计。

### (b) 完整先验地图定位系统

#### b1. MOLA-LO 定位模式 + mola_relocalization + mola_state_estimation

- **职责**：
  - `mola_lidar_odometry` 在 `start_mapping_enabled:=False` 下用预建 `.mm` 地图做纯定位〔文档 `docs/source/localization.rst`〕。
  - 初始化方式：`InitLocalization::FixedPose`、`FromStateEstimator`（结合 smoother 和 GNSS）、`PitchAndRollFromIMU`。
  - 服务：`/relocalize_near_pose`（`mola_msgs/srv/RelocalizeNearPose`）、`/relocalize_from_state_estimator`。
  - 输出话题：`lidar_odometry/pose_quality`（取值 [0,1]）和 REP-107 诊断〔`ros2api.rst`〕。
- **≥3.4.0 新增、与我们直接相关的参数**〔源码 `pipelines/blocks/acceptance.yaml`、`initial-localization.yaml` @3.7.0；3.2.0 没有〕：
  - `max_registration_mahalanobis`：配准结果相对运动预测的 σ 距离门限。注释明确写道 "ICP quality … a registration that settles on a plausible but wrong surface reports a perfect score"，这正是 F2。
  - `icp_prior_weight`
  - `gyro_rotation_prior`
  - `prior_cov_from_innovation`
  - `global_search`：`min_quality`、`min_quality_margin`（默认 0.1）、`z_from_map_radius`（从地图地面取 z，对应 F4）、`max_initial_guesses`
  - `additional_map_freeze_after_reloc_how_many_timesteps`
  - 自适应阈值的 `recover_on_sustained_failure`。注释记录了"恢复太慢会锁定到 30–40° 的错误 yaw"的实测现象。
- **mola_relocalization**〔源码 `relocalization.h` @develop / 3.7.0〕：
  - `RelocalizationLikelihood_SE2`：在 SE(2) 网格上评估观测似然。
  - `RelocalizationICP_SE2`：在 SE(2) 网格的每个初值上跑一次 ICP，`icp_minimum_quality` 默认 0.5，非网格自由度 z/pitch/roll 固定。
  - `select_relocalization_candidate`：按 `same_mode_max_distance` 1.0 m 和 `same_mode_max_yaw` 15° 聚 mode，要求最优 mode 比次优至少高 `min_quality_margin` 0.05，否则 `unambiguous=false`。
  - `refine_relocalization_candidates`：每个 mode 用更严格的 ICP 重新跑一遍。头文件注释写明："search ICP must converge from far, so its quality may not tell apart nearby poses: use … a stricter one"。
  - 这部分功能在 3.4.0（2026-11-01）加入〔CHANGELOG〕。
- **多 LiDAR**：`multiple_lidars.lidar_count` 和 `max_time_offset`（3.2.0 已有）〔源码〕。
- **逐点时间**：使用 `t` 字段，有逐点时间离群值剔除。
- **可用腿/轮里程计去畸变**：`deskew_odometry_sensor_label`（@3.7.0）。
- **链接**：
  - 仓库 https://github.com/MOLAorg/mola 、https://github.com/MOLAorg/mola_lidar_odometry 、https://github.com/MOLAorg/mola_state_estimation 、https://github.com/MOLAorg/mp2p_icp
  - 文档 https://docs.mola-slam.org/latest/
  - 论文 IJRR 2025，DOI 10.1177/02783649251316881，arXiv https://arxiv.org/abs/2407.20465
- **版本**：
  - GitHub release：mola `3.7.0`（2026-12-01）；mola_lidar_odometry `3.7.0`（2026-12-01）；mola_state_estimation `3.5.0`；mp2p_icp `3.3.0`。
  - develop 分支：mola_lidar_odometry `29836aa37d`（2026-12-05），mola `00a8256bf5`（2026-12-04）。
  - Humble：rosdistro 为 3.7.0-1；packages.ros.org 的 jammy **arm64** 官方二进制为 `mola-lidar-odometry 3.6.0`、`mola-relocalization 3.6.0`、`mola-state-estimation-smoother 3.4.0`、`mp2p-icp 3.2.1`〔索引〕。
  - 本机为 3.2.0。注意 3.3.0 起已移植到 **MRPT 3.x**（大版本变化，升级前需整体重编依赖链）。
- **维护**：非常活跃。mola_lidar_odometry 近 90 天 457 个 commit（6 位贡献者），mola 近 90 天 367 个。变动频繁，**benchmark 必须固定版本**。
- **ARM**：官方 buildfarm 有 `ubuntu_jammy_arm64` 二进制作业〔README 徽章 + 索引〕。Orin 实测数据**未核实**。
- **算力**：本次没有从来源取得 Orin 或 ARM 数字，**未核实**。
- **许可证**：
  - mola_lidar_odometry、mola_relocalization、mola_state_estimation 均为 GPL-3.0。README 写 "Commercial licenses available upon request"。
  - mp2p_icp 为 **BSD-3**。
  - mola 仓库按子包混合 GPL-3.0 与 BSD-3（以各 `package.xml` 为准）。
- **工作流**：[验证] + [全局]（只在局部区域内搜索）+ [跟踪]。
- **公平测试**：见第 5、6 节。**必须**分别跑 3.2.0（现状）和 3.6.0/3.7.0，否则会低估 MOLA。
- **结论**：进入短名单。商用前要么采购商业许可，要么只借鉴思路，用 BSD 的 mp2p_icp 或 small_gicp 自研。

#### b2. lidar_localization_ros2（rsasaki0109）

- **职责**：用 NDT（默认）或 GICP 做 scan-to-map 定位。
  - 外部里程计（RKO-LIO、轮/腿里程计）或 IMU 提供预测，配准失败时由里程计桥接。
  - 输出 `/alignment_status` 和 `/reinitialization_requested`。
  - 有自动全局初始化：BBS_2D 分支定界生成候选，NDT 打分，**两次查询在里程计运动后一致才接受**，歧义时请求人工给 2D 位姿；还有 `ambiguous_registration_retry`〔README、`docs/global_localization.md`〕。
- **链接**：
  - 仓库 https://github.com/rsasaki0109/lidar_localization_ros2
  - 文档在仓库 `docs/`（`global_localization.md`、`mid360_legged_jetson.md`、`benchmark.md`）
  - 没有专门的论文
- **版本**：release `v1.14.0`（2026-12-01），`main` `5373ff8233`（2026-12-01）。近 90 天 379 个 commit（4 位贡献者），变动极快。
- **Humble**：README 写 "Jazzy is the main target; Humble is supported"，从 `main` 源码构建。
- **ARM**：
  - 有 Jetson + MID-360 腿式机器人启动文档和低资源 preset，但文档自己说明 "**Jetson + MID-360 hardware validation has not been run**"。
  - 作者实测数据来自 x86（Xeon 2.3 GHz，绑 2 核）：
    - 小地图：CPU 0.145–0.21 核，单帧 14.5–21 ms，常驻内存约 100 MB
    - 200 万点地图：常驻内存约 275 MB，CPU 0.40–0.59 核
    - 全局查询：32 个候选 2.6 s
- **输入**：PointCloud2 + 可选 IMU/odom。单点云话题，**多 LiDAR 需上游合并**。
- **依赖**：ndt_omp_ros2（BSD-2）、可选 small_gicp（MIT）。
- **作者 benchmark**〔README，未复现〕：
  - Koide 户外数据 12/12 次正确起步；JEPLO（Unitree Go2）12/12 和 18/18 次。
  - 作者同时说明：大地图上可能停在歧义状态并请求人工位姿；没有做多小时长时运行和实机验证。
- **许可证**：BSD-2（README 引用的 JEPLO 数据集是 GPL-3.0，与代码无关）。
- **工作流**：[验证] + [全局] + [跟踪]。
- **结论**：进入短名单。设计目标与我们的问题高度一致（歧义时请求人工、双次一致），但单一作者、变动极快，要注意成熟度。

#### b3. Autoware `autoware_ndt_scan_matcher`（+ `autoware_pose_initializer`、`autoware_ekf_localizer`）

- **职责**：
  - 车用级 NDT 定位，提供 transform probability（TP）和 NVTL 两种得分，以及基于"去地面点"的得分。
  - 用 ROS 服务 `ndt_align_srv` 做**蒙特卡洛初始位姿估计**，采样器是 TPE（Tree-Structured Parzen Estimator），参数 `particles_num` 默认 200、`n_startup_trials` 默认 100〔源码 `schema/sub/initial_pose_estimation.json`〕。
  - **2D 实时协方差估计**，四种模式：`FIXED_VALUE`、`LAPLACE_APPROXIMATION`（Hessian XY 块求逆）、`MULTI_NDT`、`MULTI_NDT_SCORE`（从沿 Hessian 主方向排布的多个初值做 NDT，得到收敛分布）。
  - GNSS 正则项（默认关闭）、动态分块地图加载、诊断项 `skipping_publish_num` 等〔README〕。
- **适用限制**：
  - 依赖 Autoware 接口：需要 `ekf_pose_with_covariance` 作为初值，以及多个 `autoware_*` 消息和工具包。
  - 单独使用要自己接线，工作量**未核实**。
  - 协方差估计只做 2D（xx/xy/yy）。
- **链接**：
  - 仓库 https://github.com/autowarefoundation/autoware_core/tree/main/localization/autoware_ndt_scan_matcher
  - 文档 https://autowarefoundation.github.io/autoware_core/（具体页面路径**未核实**）
  - 算法来源为 Magnusson 的 NDT 博士论文（2009）及 Autoware 文档
- **版本**：autoware_core release `1.10.1`（2026-11-19），`main` `13a97084b9`（2026-12-03）。Humble rosdistro 为 `1.9.0-1`，**jammy arm64 二进制 `ros-humble-autoware-ndt-scan-matcher 1.9.0` 存在**〔索引〕。
- **维护**：autoware_core 近 90 天 105 个 commit，91 位贡献者，open issue 46。社区治理，成熟度最高。
- **许可证**：Apache-2.0（`package.xml` 同时列 Apache-2.0 和 BSD；NDT 实现源自 PCL/ndt_omp 的 BSD）。
- **输入**：PointCloud2（已转到 base_link）。不需要逐点时间，去畸变由 Autoware 的上游节点负责。
- **工作流**：[验证]（NVTL/TP 门限 + 协方差）+ [全局]（只在初值附近，TPE 采样范围取决于初值协方差）+ [跟踪]。
- **结论**：进入短名单。它是唯一同时满足宽松许可、Humble arm64 官方二进制、有协方差与验证机制的完整定位器。

#### b4. hdl_localization（+ hdl_global_localization）

- **职责**：UKF（IMU 预测）+ NDT_OMP 扫描匹配。`/relocalize` 服务调用 hdl_global_localization（BBS、FPFH+RANSAC、FPFH+TEASER）。
- **链接**：https://github.com/koide3/hdl_localization 、https://github.com/koide3/hdl_global_localization
- **版本**：hdl_localization `master` `de2dc7769a`（2024-07-26），open issue 68；hdl_global_localization `master` `a6a6b69929`（2024-09-06）。
- **Humble**：官方只有 ROS1，社区 ROS2 移植**未核实**。
- **许可证**：BSD-2。
- **淘汰理由**：没有 ROS2，维护停滞。可借鉴的思路已被 b2、b3、d4 覆盖。

#### b5. FAST_LIO_LOCALIZATION（HViktorTsoi）

- **职责**：FAST-LIO 做里程计，Open3D ICP 以 0.2–0.5 Hz 做全局对齐，初值靠人工或外部给出。
- **链接**：https://github.com/HViktorTsoi/FAST_LIO_LOCALIZATION
- **版本**：`main` `2bc274ed0b`（**2021-08-13**）。
- **Humble**：只有 ROS1。
- **许可证**：GPL-2.0。
- **淘汰理由**：多年未维护，ROS1，GPL，也没有验证机制。

#### b6. FAST-LIO-Localization-QN / -SC-QN（engcang）

- **职责**：FAST-LIO2 + Quatro + nano_gicp 做地图匹配（SC 版本再加 Scan Context）。
- **链接**：https://github.com/engcang/FAST-LIO-Localization-QN 、https://github.com/engcang/FAST-LIO-Localization-SC-QN
- **版本**：分别为 `123473d59b` 和 `fb6d1cc309`，均在 2024-10 末。
- **Humble**：只有 ROS1。
- **许可证**：**CC BY-NC-SA 4.0（禁止商用）**。
- **淘汰理由**：许可证禁止商用。

#### b7. GLIL（GLIM 作者的定位包）

- 闭源、付费许可，信息页 https://koide3.github.io/glil_pubdoc/（版本、价格、ARM 支持均**未核实**）。
- 如有预算可询价，**不纳入开源 benchmark**。

### (c) 地点识别 / 全局描述子

#### c1. Scan Context / Scan Context++

- **链接**：
  - 原仓库 https://github.com/irapkaist/scancontext 在 2026-12-05 访问返回 **HTTP 404**
  - 作者镜像 https://github.com/gisbi-kim/scancontext（`93672835bb`，2021-09-24）
  - SC++ 仓库 https://github.com/gisbi-kim/scancontext_tro（`b463bb7159`，2023-12-04）
  - 论文：IROS 2018；SC++ 发表于 T-RO 2021（DOI 未核实）
- **Humble**：没有官方包。
- **许可证**：**CC BY-NC-SA 4.0**，README 原文写 "You may not use the work for commercial purposes"。SC++ 仓库的许可证**未核实**，推定相同。
- **淘汰理由**：许可证禁止商用。如需这类思路，应"净室"重写，算法专利状态**未核实**。

#### c2. SOLiD

- **职责**：面向 FOV 受限 LiDAR 的轻量全局描述子，无需训练。适合前/后单雷达，或用合并点云生成描述子。
- **链接**：
  - 仓库 https://github.com/sparolab/SOLiD
  - 论文 RA-L 2024，arXiv https://arxiv.org/abs/2408.07330
- **版本**：release `v2.1.0`（2026-11-10），`main` `2a35e6edee`（2026-11-29）。近 90 天 48 个 commit。
- **Humble**：有 `slam/common/ros2`，并提供 Humble Docker 镜像〔README〕。
- **ARM**：CI 包含 `ubuntu-24.04-arm` / aarch64〔源码 workflow〕。
- **算力**：README 声称 CPU 上每关键帧约 1.5 ms，无需 GPU。
- **许可证**：BSD-3。
- **工作流**：[全局]，负责候选生成。地图端需要预先存储带位姿的关键帧描述子。
- **结论**：进入短名单 (3)。

#### c3. BEVPlace++

- **职责**：BEV 图像 + 旋转等变模块 + NetVLAD，先做地点识别再估计位姿。
- **链接**：
  - 仓库 https://github.com/zjuluolun/BEVPlace2
  - 论文 T-RO 2025，arXiv https://arxiv.org/abs/2408.01841
- **版本**：`main` `2d0636d59f`（2025-07-24）。
- **Humble**：没有 ROS 包。
- **依赖**：PyTorch / CUDA，需要训练或用预训练权重。
- **ARM**：Orin 上 PyTorch/TensorRT 部署**未核实**。
- **许可证**：MIT。
- **结论**：作为学习类对照的可选项。工程化成本高（训练数据、域迁移），**不进第一批**。

#### c4. STD（Stable Triangle Descriptor）

- **链接**：
  - 仓库 https://github.com/hku-mars/STD
  - 论文 ICRA 2023，arXiv https://arxiv.org/abs/2209.12435
- **版本**：`master` `6e5903cfa2`（2023-04-20）。
- **Humble**：ROS1。
- **许可证**：GPL-2.0，并另行声明 "only allow it free for personal and academic usage. For commercial use, please contact us"。
- **淘汰理由**：许可证。

#### c5. MapClosures（PRBonn）

- **职责**：用 BEV 密度图 + ORB 特征 + HBST 检索做地图级回环，支持**跨会话**（查询会话对参考地图）。
- **链接**：
  - 仓库 https://github.com/PRBonn/MapClosures
  - 论文 ICRA 2024，https://www.ipb.uni-bonn.de/pdfs/gupta2024icra.pdf
- **版本**：release `v2.2.0`（2026-10-07），`main` `52736fa1d3`（2026-12-02）。
- **Humble**：以 Python/C++ 离线管线为主，ROS 节点**未核实**。
- **许可证**：MIT。KISS-SLAM（https://github.com/PRBonn/kiss-slam ，`v0.0.2`，MIT）内部使用了它。
- **结论**：短名单 (3) 的备选，用作 BEV 类全局候选。

### (d) 全局配准（不依赖对应 / 鲁棒）

#### d1. 3D-BBS

- **职责**：3D 分支定界全局定位，重力对齐后做 4-DoF 搜索，有 GPU 版和 CPU 版。
- **链接**：
  - 仓库 https://github.com/KOKIAOKI/3d_bbs
  - 论文 ICRA 2024，arXiv https://arxiv.org/abs/2310.10023
- **版本**：release `v1.3.7`（2025-09-27），`main` `41529a34a2`（2025-10-30）。近 90 天 0 个 commit，进入稳定期。
- **Humble**：有 `ros2_test` 示例（Humble）。
- **ARM**：GPU 版需要 CUDA ≥12.0（JetPack 6 的 CUDA 版本需核对，**未核实**）；CPU 版可以 `-DBUILD_CUDA=OFF` 构建〔README〕。
- **算力**：README 给的数字是论文版平均 9,272 ms、最新版 3,494 ms、"直接加载已保存 voxelmap" 130 ms，另有"约 20 ms~"的说法，统计口径不同。**均未核实**。
- **许可证**：MIT。
- **工作流**：[全局]，结果天然是最优解。可以改成输出 top-K 并比较得分差，用于歧义判断（需要改源码，**未核实**是否已有 top-K 接口）。
- **结论**：进入短名单 (3)。

#### d2. KISS-Matcher

- **职责**：可扩展的全局配准，Faster-PFH 特征 + k-core 剪枝 + GNC 求解。
- **链接**：
  - 仓库 https://github.com/MIT-SPARK/KISS-Matcher
  - 论文 ICRA 2025，arXiv https://arxiv.org/abs/2409.15615
- **版本**：release `v1.0.2`（2026-05-10），`main` `8b58b118e0`（2026-08-13）。
- **Humble**：仓库有 `ros/` 包，README 徽章写 Humble。
- **ARM**：PyPI 只有 x86_64 与 macOS arm64 的 wheel，Linux aarch64 要从 sdist 构建，**未核实**。
- **依赖**：ROBIN（https://github.com/MIT-SPARK/ROBIN ，GitHub 识别为 NOASSERTION，**许可证需核实**）、TBB。
- **许可证**：MIT。
- **用途**：局部子图对全局子图的全局配准，作为 FFT 和 BBS 之外的第三种候选源，也可用于验证。
- **结论**：(3) 的备选。

#### d3. Quatro / Quatro++

- **职责**：利用地面先验的 4-DoF 鲁棒全局配准，Quatro++ 加入了地面分割。
- **链接**：
  - 仓库 https://github.com/url-kaist/Quatro（`2277be38f2`，2026-05-10）
  - 论文：Quatro 为 ICRA 2022，arXiv https://arxiv.org/abs/2203.06612；Quatro++ 为 IJRR 2024，43(5):685–715
- **许可证**：GPL-3.0。但 README 写 "Quatro is now fully supported by the TEASER++ library"，可经 MIT 许可的 TEASER++ 使用。
- **结论**：通过 TEASER++ 使用，不直接依赖 GPL 仓库。

#### d4. TEASER++

- **职责**：可认证的鲁棒配准，前提是外部提供对应关系（如 FPFH）。
- **链接**：
  - 仓库 https://github.com/MIT-SPARK/TEASER-plusplus
  - 论文 T-RO 2021，arXiv https://arxiv.org/abs/2001.07715
- **版本**：最新 release 是 `v2.0`（**2020-08-12**），`master` `52a9c52ee7`（2025-12-09）。open issue 43。
- **Humble / ARM**：没有 ROS 包，ARM **未核实**。
- **许可证**：MIT。
- **限制**：效果取决于对应关系前端；走廊这种重复结构中 FPFH 对应质量差。
- **结论**：作为 d2 的底层组件，不单独评测。

#### d5. hdl_global_localization

- 见 b4。BBS（2D）、FPFH_RANSAC、FPFH_TEASER 三种引擎，ROS1，BSD-2。
- 思路已被 b2 的 BBS_2D 和 d1 覆盖。**淘汰**。

#### d6. MOLA `RelocalizationICP_SE2`（基于网格多初值 ICP 的全局搜索）

- 见 b1。可以看作"用多起点局部配准实现的全局搜索"。
- 输出全部候选及质量，支持 mode 聚类和 margin 判定，正好对应 F3。
- GPL-3.0。算法本身简单，可用 BSD 的 mp2p_icp 或 small_gicp 等价重写。

### (e) 局部配准库

#### e1. small_gicp

- **链接**：
  - 仓库 https://github.com/koide3/small_gicp
  - 论文 JOSS，DOI 10.21105/joss.06948
- **版本**：release `v1.0.0`（2024-08-09），最新 tag `v1.0.1`，`master` `fa0cfc9834`（2026-09-29）。open issue 25。
- **功能**：header-only，支持 ICP / Point-to-Plane / GICP / VGICP，用 OpenMP 或 TBB 并行，**不含 GPU**。
- **ARM**：CI 用 QEMU 跑 aarch64，并有 macOS arm64〔源码 workflow〕。
- **Humble**：rosdistro 里没有，需源码构建。
- **许可证**：MIT。
- **用途**：**自研验证器和打分的首选底座**（宽松许可，可以只拿 Hessian 和残差）。

#### e2. fast_gicp

- **链接**：https://github.com/SMRT-AIST/fast_gicp ；VGICP 论文 ICRA 2021
- **版本**：`master` `0e7ec1441c`（2025-04-24），open issue 76。
- **Humble**：有官方二进制 `ros-humble-fast-gicp 0.0.0`，**arm64 有包**〔索引〕。CUDA 版本可选。
- **许可证**：BSD-3。
- **结论**：small_gicp 是它的继任者，新开发用 e1。

#### e3. nano_gicp

- **链接**：DLO 内部组件（MIT）；独立仓库 https://github.com/engcang/nano_gicp（MIT，最后推送 2024-01-13）
- **内容**：fast_gicp + nanoflann。
- **结论**：已被 e1 覆盖，不单独评测。

#### e4. mp2p_icp（MOLA 的配准层）

- **链接**：https://github.com/MOLAorg/mp2p_icp
- **版本**：release `3.3.0`；Humble arm64 二进制 `3.2.1`〔索引〕。
- **许可证**：**BSD-3**（与 MOLA-LO 的 GPL 不同）。
- **功能**：提供 ICP 管线、质量评估器和地图过滤工具。
- **用途**：可作为与 MOLA 同源、但许可宽松的验证底座，具体模块的许可以各 `package.xml` 为准。

#### e5. ndt_omp

- **链接**：https://github.com/koide3/ndt_omp（BSD-2，最后推送 2024-08-31）
- **Humble**：有官方二进制 `ros-humble-ndt-omp`，**arm64 有包**〔索引〕。
- **用途**：b2、b4 的底层。

### (f) 退化 / 可观测性检测

#### f1. 特征值 / 条件数基线（Zhang & Singh, ICRA 2016, "On degeneracy of optimization-based state estimation problems"）

- 对 ICP 或 NDT 的 Hessian（6×6，或平移、旋转分块）做特征分解。最小特征值或条件数低于门限时，判定对应方向退化。
- 没有官方仓库，属于经典方法（论文细节凭文献常识引用，本次未打开核实）。
- 注意 f6 指出：逐轴标签依赖坐标系选择。
- **用途**：作为 (f) 的必备基线。

#### f2. X-ICP 与 "Informed, Constrained, Aligned" 实地对比（perfectlyconstrained）

- **职责**：
  - X-ICP（T-RO 2024，vol.40 pp.452–471，arXiv https://arxiv.org/abs/2211.16335）：localizability 感知的配准，在点到面贡献层面检测退化方向，并约束优化。
  - Tuna 等人的实地对比论文（**IEEE Transactions on Field Robotics** 已接收，arXiv https://arxiv.org/abs/2408.11809，v3 为 2025-07-14）：比较 TSVD、不等式约束、Tikhonov 等主动/被动退化缓解方法。结论是"在优化之前或期间引入退化感知硬约束，优于事后处理"〔论文摘要〕。
- **代码**：https://github.com/leggedrobotics/perfectlyconstrained（"包含 X-ICP 的退化检测方法"，`0fbe4175ea`，2025-05-14）。
  - 依赖 **ROS Noetic**、libpointmatcher（ANYbotics 版）、Ceres 2.1、qpmad 和 open3d_slam。
- **许可证**：MIT（依赖各自有许可证）。
- **Humble**：无。
- **用途**：作为算法参考实现，把检测部分移植到 small_gicp 的 Hessian 上，不直接部署。
- 同组的 L3E（https://github.com/leggedrobotics/L3E）README 写 "code will be published upon publication"，**代码未发布**。

#### f3. drpm（Probabilistic Degeneracy Detection for Point-to-Plane Error Minimization）

- **职责**：从 LiDAR 数据手册的噪声参数出发，把点和法向噪声传播到 Hessian，给出每个方向"退化的概率"，再平滑地抑制该方向上的更新。
- **链接**：
  - 仓库 https://github.com/ntnu-arl/drpm（`b39a540c94`，2024-10-15）
  - 论文 RA-L（已接收），arXiv https://arxiv.org/abs/2410.10784
- **形态**：单头文件 `src/degeneracy.h` 加示例，依赖少。
- **许可证**：MIT。
- **Humble / ARM**：与 ROS 无关，纯 C++，ARM 应无障碍（**未实测**）。
- **结论**：进入短名单 (4)。

#### f4. DCReg

- **职责**：用 Schur 补解耦旋转和平移，表征退化方向，并做预条件求解。
- **链接**：
  - 仓库 https://github.com/JokerJohn/DCReg（`8ce8451b15`，2026-06-22）
  - 论文 arXiv https://arxiv.org/abs/2509.06285 ；README 称已被 IJRR 接收（2026-05-26）
- **依赖**：Eigen + PCL。作者已向 Open3D、PCL 提交上游 PR，合并状态**未核实**。
- **许可证**：**仓库未声明许可证**（GitHub API 返回空），默认保留所有权利，不能商用。
- **结论**：只作算法参考。如 PCL 或 Open3D 合入，可通过它们的宽松许可使用。

#### f5. Autoware 的 LAPLACE / MULTI_NDT 协方差（功能级，见 b3）

- 多初值 NDT 的收敛分布直接反映"沿走廊方向不可观"，可作为数据驱动的退化代理指标。
- 只覆盖 2D。

#### f6. 其他 2026 新工作（仅论文）

- "Degenerate in Whose Frame? An Equivariance Condition for Degeneracy Detection in LiDAR Registration"（arXiv https://arxiv.org/abs/2608.15532 ，2026-08-16，投 RA-L，**无代码**）。
- 它指出逐轴退化标签依赖机体坐标系，提议用点位移度量构造与坐标系无关的广义特征问题。
- 启示：我们的退化指标应以"点位移度量"或在标准化坐标系下计算，并在报告中固定坐标系。

### (g) 多传感器融合 / 状态估计（含 RTK）

#### g1. robot_localization（EKF/UKF + `navsat_transform_node`）

- **链接**：
  - 仓库 https://github.com/cra-ros-pkg/robot_localization
  - 论文 Moore & Stouch, IAS 2014（**未打开核实**）
- **版本**：
  - `humble-devel` `7ebaee2b7b`（2026-11-02）
  - Humble 二进制 3.5.5，**arm64 有包**〔索引〕
  - GitHub "latest release" 显示 3.5.1（2023），与 rosdistro 版本不同步
- **许可证**：BSD-3（Charles River Analytics 部分，LICENSE 对其他贡献另有说明）。
- **用途**：RTK（NavSatFix）+ 轮/腿里程计 + IMU + LiDAR 定位位姿的松耦合融合。门限用 Mahalanobis rejection 参数。
- **限制**：滤波器单假设，不能处理多模态。

#### g2. MOLA `mola_state_estimation`（smoother）+ `mola_georeferencing`

- 见 b1。支持 GNSS、轮里程计、IMU 与 LO 平滑融合，以及 `gnss_mode:=relocalize` 自动重定位（需要地理参考地图）〔`localization.rst`〕。
- GPL-3.0。Humble arm64 二进制 smoother 为 3.4.0〔索引〕。

#### g3. GTSAM

- **链接**：https://github.com/borglab/gtsam
- **版本**：release `4.3.0`（2026-09-18）；Humble 二进制 4.2.0，**arm64 有包**〔索引〕。
- **许可证**：简化 BSD，含第三方库（各自许可见 LICENSE）。
- **用途**：自研因子图（GPSFactor / 先验位姿因子 / 腿里程计因子）。工程量大，适合作为长期方案。

#### g4. fuse（locusrobotics）

- **链接**：https://github.com/locusrobotics/fuse
- **版本**：`devel` `8e3f0a1fef`（2026-06-18）。
- **Humble**：rosdistro **没有** Humble 条目（Jazzy 有 1.1.6）；`rolling` 分支 README 仍写 "work in progress … not expected to work"。
- **许可证**：BSD-3。
- **淘汰理由**：没有 Humble 发布，ROS 2 成熟度存疑。

#### g5. 其他 RTK 融合途径

- Autoware NDT 的 GNSS 正则项（b3，默认关闭，README 提醒在隧道、室内和高楼旁有负面作用），配合 `autoware_ekf_localizer`（在 autoware_core 内）。
- GLIM glim_ext 的 `libgnss_global.so`：只用于建图期的全局约束，不能做在线定位。
- LIO-SAM GPS 因子：受 9 轴 IMU 前提阻断。

### (h) 地图可区分性 / 歧义分析

调研结论：**没有找到成熟、独立、可直接部署的开源工具**。可用的都是功能级组件，或需要自研离线分析：

| 组件 | 来源 | 性质 |
|---|---|---|
| h1. 候选 mode 聚类 + 质量 margin + `unambiguous` | MOLA `select_relocalization_candidate`（d6，GPL-3.0） | 在线判别 |
| h2. 多初值收敛分布 / 协方差 | Autoware MULTI_NDT（b3，Apache-2.0） | 在线，只有 2D |
| h3. 双次查询一致 + `ambiguous_registration_retry` + NMS 半径 | lidar_localization_ros2（b2，BSD-2） | 在线 |
| h4. 地图难度 / 位置可定位性图 | "Map as The Hidden Sensor: Fast Odometry-Based Global Localization"（arXiv https://arxiv.org/abs/1910.00572 ，2019；作者和代码**未核实**），提出按位置统计定位误差得到地图难度指标 | 思路，离线 |

**建议的自研离线工具**（不依赖 GPL，用 small_gicp 加任一 BSD/MIT 描述子实现）：

1. 在地图可通行区域按 0.5 m × 15° 网格合成虚拟扫描（用地图的 ray-cast，或用历史 bag 的真实扫描）。
2. 对每个格点计算"自相似度"：
   - 描述子距离（SOLiD/BEV）的 top-2 比值
   - 多起点 ICP 的次优 mode 质量差
   - Hessian 最小特征值
3. 输出"歧义热力图"和"退化热力图"，标出类似 F3 那个 6 m 歧义的区域。
4. 在这些区域内强制提高接受门槛，或要求运动积累后再接受。

---

## 3. 许可证与分发义务汇总（商用视角，需法务最终确认）

| 等级 | 组件 | 说明 |
|---|---|---|
| 禁止商用 | Scan Context（CC BY-NC-SA 4.0）、FAST-LIO-Localization-QN / SC-QN（CC BY-NC-SA 4.0）、STD（GPL-2.0 + "仅个人/学术"声明）、glim_ext 的 ScanContext 模块 | 直接淘汰 |
| 无许可证 | DCReg、glim_ext 仓库根目录 | 未获授权前不得使用 |
| 闭源付费 | GLIL | 需商务谈判 |
| GPL-3.0 | Super-LIO、mola_lidar_odometry、mola_relocalization、mola_state_estimation、Quatro（原仓库） | 随产品分发二进制时须向接收方提供完整对应源码，链接进同一程序的自研代码也受约束。MOLA 可购买商业许可 |
| GPL-2.0 | FAST-LIO2、Faster-LIO、iG-LIO、FAST_LIO_LOCALIZATION | 同上；GPL-2.0-only 与 GPL-3.0 混用有兼容性问题 |
| 不清 | Point-LIO（LICENSE 为 LOAM BSD 文本，代码源自 GPL 项目）、ROBIN（GitHub 识别为 NOASSERTION）、Scan Context++ | 需法务核查 |
| 宽松 | Autoware（Apache-2.0）、lidar_localization_ros2 / hdl_* / ndt_omp（BSD-2）、mp2p_icp / fast_gicp / robot_localization / fuse / SOLiD / LIO-SAM / GTSAM（BSD）、KISS-ICP / KISS-Matcher / TEASER++ / small_gicp / 3D-BBS / RKO-LIO / GLIM 本体 / MapClosures / GenZ-ICP / DLIO / drpm / perfectlyconstrained / BEVPlace++（MIT） | 保留版权声明即可；Apache-2.0 另需 NOTICE 和变更说明 |

现状风险：自研打分与 FFT 如果和 Super-LIO 编译进同一进程，整体即为 GPL-3.0 衍生作品。建议把验证与全局搜索做成**独立进程**，通过 ROS 话题或服务通信（是否足以构成"独立程序"需法务判断）。

---

## 4. "已知初值 + 验证" vs "全局重定位兜底" 匹配表

| 候选 | 已知初值 + 验证 | 全局兜底 | 说明 |
|---|---|---|---|
| Super-LIO reloc | 弱（只有 fitness ≤ 1.5） | 无 | 基线 |
| MOLA-LO + mola_relocalization (≥3.4) | 强（Mahalanobis 门限、quality、严格 ICP 精化） | 中（局部区域网格搜索 + margin；也可整图搜索但很慢，**未核实**耗时） | GPL |
| Autoware ndt_scan_matcher | 强（NVTL/TP、去地面得分、MULTI_NDT 协方差、TPE `ndt_align`） | 弱到中（TPE 只在初值协方差范围内） | Apache-2.0 |
| lidar_localization_ros2 | 中到强（逐帧门限、里程计桥接、启动后多帧验证） | 强（整图 BBS_2D 加双次一致，歧义时请求人工） | BSD-2，变动快 |
| 3D-BBS | 无 | 强（整图最优解） | 需要补 top-K 和歧义判定 |
| SOLiD / MapClosures | 无 | 中（只出候选，需配准精化） | 宽松许可 |
| KISS-Matcher / TEASER++ | 可作二次验证 | 中（子图对子图） | MIT |
| 现有 2D FFT | 无 | 中（基线） | 自研 |

---

## 5. 公平测试协议（通用部分）

### 5.1 控制变量

1. **同一张地图**：所有候选用同一份预建点云（PCD）。格式转换（如 MOLA `.mm`）的步骤与参数要记录；转换后点数和体素尺寸保持一致，或分别报告。
2. **同一输入**：前后两台 LiDAR 先用同一合并节点合并，保留逐点时间，同一外参。原生支持多 LiDAR 的（MOLA）额外跑一组"原生双雷达"，单独报告，不与合并组混排。IMU 统一选一个（例如前雷达 IMU），另一个只在专项测试中使用。
3. **固定版本**：记录 commit 或二进制版本。MOLA 必须同时测 3.2.0 与 ≥3.6.0。
4. **调参与评测分离**：bag 分成调参集和留出集，留出集上不再改参数。每个候选的调参预算相同（例如同样的网格点数或同样的工时）。
5. **同一平台**：最终数据在 Orin 上以 1× 回放测得，记录功耗模式（nvpmodel）和温度。另附 x86 数据仅供参考。
6. **独立评估器**：不用各候选自报的得分。统一用一个独立评估器（small_gicp 点到面残差，参数固定）计算 scan-to-map 指标：
   - inlier 比例（0.1 / 0.3 / 0.5 m 三档）
   - 残差中位数与 p90
   - 重叠率

### 5.2 无真值时的指标（每条都要标注"不是真值"）

| 测试 | 做法 | 能说明什么 | 局限 |
|---|---|---|---|
| T1 地图一致性 | 对输出位姿逐帧算独立评估器指标 | 配准质量下界 | 在走廊里，错误位姿也可能得分高（正是 F2/F3） |
| T2 静止漂移 | 用厂商里程计零速加 IMU 静止检测切出静止段，统计位姿漂移速率和抖动 | 稳定性 | 不能反映运动中的误差 |
| T3 重访重复性 | 选人工标记的固定点（充电桩、门口、停靠点），统计多次经过时的位姿散布 | 重复精度 | 系统性偏差检测不到 |
| T4 前后雷达交叉 | 同一 bag 分别只用前雷达、只用后雷达跑，统计两条轨迹差异分布 | 与传感器无关的不一致上界提示 | 两者共享地图误差 |
| T5 LiDAR-only 对照 | KISS-ICP（无 IMU）对比 LIO 的相对运动（RPE 形式） | 检查 IMU 相关故障 | KISS-ICP 自身也有漂移 |
| T6 收敛域 | 见 6.2 | 初值鲁棒性 | 参考位姿是伪真值 |
| T7 冷启动 | 在 bag 中 K 个时刻（每 30 s 一个）冷启动，初值加扰动 | F1 复现 | 同上 |
| T8 资源 | Orin 上 1× 回放：延迟 p50/p95/p99、CPU 核数、RSS、丢帧数、热降频 | 可部署性 | 和 bag 内容有关 |
| T9 共识差异 | 多个方法的轨迹两两比较 | **只用来发现分歧点，不能当真值** | 多个方法可能一起错 |

伪参考位姿（用于 T6/T7）的生成：取各候选在长时间稳定跟踪段（T1 指标高，且 T4 前后一致）上的结果。只有多方法一致时才采用，并在报告中标为"伪参考"。歧义区域（F3）内不生成伪参考，改用人工标注（例如该区域的已知特征点）。

### 5.3 有真值之后

- **室外**：RTK 固定解（记录杆臂，只用 fix 状态的数据），用 evo 计算 ATE/RPE。
- **室内**：在若干检查点用全站仪测量地面标记，机器人停在标记上记录位姿；或在小范围内用动捕。
- **关键区域**：在 F3 歧义走廊两端和中段布置检查点，专门统计"错误接受率"。
- 有了真值以后，T6/T7 的结论用真值复核，并回头检查伪参考的偏差。

---

## 6. 短名单与专项协议

### 6.1 连续跟踪后端（选 3 个，加基线）

| 候选 | 选择理由 | 阻断条件检查 |
|---|---|---|
| **MOLA-LO 定位模式（≥3.6.0）** | 原生多 LiDAR、逐点时间、IMU 重力初始化、Mahalanobis 门限、可用腿/轮里程计去畸变 | Humble arm64 二进制 3.6.0 ✅；GPL-3.0 ⚠️（商用需买许可或只作参照）；MRPT 3.x 升级 ⚠️ |
| **lidar_localization_ros2 v1.14.0 + RKO-LIO 0.4.2** | BSD-2 和 MIT；状态机完整（Tracking/Weak/Odometry only/Lost）；里程计桥接 | Humble 源码构建 ✅（README 声称）；Orin 未实测 ⚠️；变动极快 ⚠️ |
| **Autoware ndt_scan_matcher 1.9.0** | Apache-2.0；arm64 二进制；协方差与诊断成熟 | 依赖 Autoware 消息和 EKF 接线 ⚠️（需写薄适配层）；需要外部去畸变 |
| 基线：Super-LIO reloc（`c13c5de`） | 现状 | GPL-3.0 |

专项协议：

- 每个留出 bag 跑 3 次，检查确定性和多线程带来的非确定性。
- 报告 T1–T5、T8。
- 额外统计"跟踪丢失后自恢复"：在 bag 中人为制造 2/5/10 s 的 LiDAR 断流，看能否恢复，以及恢复后是否落到错误 mode。
- 按区域分别统计：走廊、开阔区、动态人流区（需要人工标注区域）。

### 6.2 重定位 / 初值验证

| 候选 | 选择理由 |
|---|---|
| **Autoware `ndt_align`（TPE，200 粒子）+ NVTL 门限 + MULTI_NDT 协方差** | 宽松许可，机制完整 |
| **MOLA `RelocalizationICP_SE2` + `refine_relocalization_candidates` + `select_relocalization_candidate`（≥3.4）** | 显式处理"搜索用宽松 ICP、判定用严格 ICP"的二阶段问题，正对 F2 |
| **自研验证器（small_gicp，MIT）** | 多指标：多档 inlier 比例、重叠率、Hessian 最小特征值（接 6.4）、多起点收敛一致性（≥N 个扰动初值收敛到同一位姿）、与里程计的 Mahalanobis 一致性、连续 M 帧确认 |

收敛域协议（T6）：

- 初值扰动网格：
  - Δxy ∈ {0.25, 0.5, 1, 2, 3, 5} m
  - Δyaw ∈ {2, 5, 10, 20, 45, 90, 180}°
  - Δz ∈ {0, ±0.1, ±0.3, ±0.5} m
  - Δroll/Δpitch ∈ {0, ±2, ±5, ±10}°（单独扫描 z/roll/pitch，对应 F4）
- 每档 ≥20 个随机种子，在 ≥30 个位置执行，位置要覆盖走廊、开阔区和 F3 区域。
- 指标：
  - 收敛率：最终位姿与伪参考相差 <0.1 m 且 <1°
  - **错误接受率**：被接受但偏离 >0.5 m 或 >5°。这是**主指标**
  - 拒绝率
  - 耗时
- 用各候选的接受得分画 ROC（正确收敛 vs 错误收敛），在错误接受率 ≤0.1% 处取门限，比较此时的召回率。要求门限只在调参集上标定。
- F1 专项：在 T7 冷启动中，故意给出偏 1–3 m、偏 20–45° 的初值，记录"接受错误后是否发散"和"发散检测延迟"。

阻断条件：Autoware 适配层工作量（**未核实**）；MOLA 为 GPL；自研验证器需要开发时间。

### 6.3 全局候选生成与歧义检测

| 候选 | 选择理由 |
|---|---|
| 基线：现有 2D FFT 全局搜索 | 现状 |
| **3D-BBS v1.3.7（CPU 版和 GPU 版都测）** | MIT，结果可证最优；需要补 top-K 输出 |
| **lidar_localization_ros2 的 G1/G2（BBS_2D + NMS + NDT 精化 + 双次一致）** | BSD-2，自带歧义处理 |
| **SOLiD v2.1.0（地图关键帧描述子库 + top-K 检索 + small_gicp 精化）** | BSD-3，CPU 轻量，ARM 有 CI |
| 备选：MapClosures、KISS-Matcher | 只在前三者不达标时启用 |

所有候选的输出统一套上 MOLA 式的 mode 聚类加 margin 判定（自研实现，参数用 MOLA 默认值 1.0 m / 15° / 0.05–0.1 作起点），这样歧义判定的比较才公平。

协议：

- 查询集：从留出 bag 中按 5 s 间隔抽帧，跨会话使用（地图来自 A 日，查询来自 B 日）。
- 指标：
  - top-1/5/10 召回（相对伪参考，阈值 1 m / 10°，**标注为伪参考**）
  - 单次查询耗时（Orin）
  - 内存
  - **歧义标记的正确性**：在人工标注的歧义区（如 F3 走廊），期望输出"歧义"；在非歧义区，期望"唯一"。报告混淆矩阵
- **强调**：多方法 top-K 一致**不等于**正确，不能用共识当真值。
- 地图自相似度热力图（第 2 节 h 部分的离线工具）与在线歧义标记做相关性分析，检验离线图能否预测在线歧义。

阻断条件：3D-BBS GPU 版的 CUDA 版本与 JetPack 是否匹配（**未核实**）；3D-BBS 改为输出 top-K 需要改源码。

### 6.4 退化检测

| 候选 | 选择理由 |
|---|---|
| **特征值 / 条件数基线**（在 small_gicp Hessian 上实现，按 f6 的建议用点位移度量或标准化坐标系） | 必备基线 |
| **drpm（MIT，单头文件）** | 概率化，噪声参数取自数据手册，免调参 |
| **X-ICP 风格的 localizability**（参考 perfectlyconstrained 的 MIT 实现，移植到 small_gicp，不引入 ROS1 依赖） | 实地对比论文结论支持"优化前或优化中约束" |
| 对照：Autoware MULTI_NDT 协方差（数据驱动的 2D 代理） | 免实现 |

协议：

- 人工标注 bag 中的走廊段和开阔段作为"退化 / 非退化"标签（标签本身不是真值，要记录标注规则）。
- 合成退化：把扫描裁成只剩两侧墙的扇区，或去掉端墙，制造已知方向的退化，得到确定标签，计算 AUROC。
- 一致性检验：检测为退化的方向，应与 T6 收敛域中最宽的方向一致，也应与 T4 前后雷达差异的主方向一致。报告方向夹角分布。
- 实用性：检测到退化时，把该方向交给里程计先验或在优化中约束（参照 f2 的结论），比较 T1/T4 的改善程度和错误接受率。

阻断条件：drpm 和 perfectlyconstrained 没有 ROS 2 包，需要集成工作；DCReg 无许可证，只能参考。

---

## 7. 淘汰清单

| 候选 | 理由 |
|---|---|
| Scan Context / SC++、FAST-LIO-Localization-QN / SC-QN、STD | 非商用许可 |
| DCReg | 无许可证（只作参考） |
| GLIL | 闭源付费（可选商务询价） |
| FAST_LIO_LOCALIZATION | 2021 年后无维护、ROS1、GPL |
| hdl_localization / hdl_global_localization | ROS1，维护停滞，能力已被覆盖 |
| Faster-LIO、iG-LIO、Point-LIO | 没有官方 ROS2；GPL 或许可证不清；与基线能力重叠 |
| LIO-SAM | 需要 9 轴 IMU（待核对我方 IMU 规格）、需要 ring 字段，没有先验地图定位 |
| fuse | 没有 Humble 发布 |
| GLIM（在线定位用途） | 开源版没有先验地图定位，仅保留离线建图用途 |
| BEVPlace++ | 需要训练和 GPU 推理，第一批不纳入 |
| Kinematic-ICP | 平面运动学假设与腿式步态冲突，只在轮式模式下考虑 |
| TEASER++、Quatro（单独评测） | 作为 KISS-Matcher 的组件，不单独评测 |

---

## 8. 未核实事项与后续动作

1. 我方两台 LiDAR 内置 IMU 是 6 轴还是 9 轴，以及频率（影响 LIO-SAM 和各 LIO 的 IMU 设置）。
2. JetPack 6.x 的 CUDA 版本与 3D-BBS（CUDA ≥12.0）、GLIM 是否匹配；Orin 上各候选的实测算力（本文没有任何 Orin 实测数据）。
3. Autoware ndt_scan_matcher 在非 Autoware 系统中单独运行需要的最小接线，以及 `autoware_ndt_scan_matcher` Humble 1.9.0 与 GitHub 1.10.1 的行为差异。
4. MOLA 3.7.0 何时同步到 Humble arm64 主仓库（当前为 3.6.0）；从 3.2.0 升级时 MRPT 3.x 带来的依赖变化。
5. FAST-LIO 系列的 GPL-2.0 是否为 "or later"；Point-LIO 和 ROBIN 的实际许可；Scan Context++ 的许可证。
6. lidar_localization_ros2 在 Humble 上源码构建的实际情况（README 写支持）；多 LiDAR 输入需要外部合并。
7. KISS-Matcher 在 Linux aarch64 上能否构建；3D-BBS 有没有 top-K 接口。
8. MOLA 整图全局搜索（不限区域）在我方地图规模下的耗时。
9. FAST-LIO2 的 arXiv 号 2107.06829、Zhang & Singh 2016、robot_localization 论文（IAS 2014）这几条引用凭文献常识给出，本次未打开核实。

---

## 9. 主要来源（本次实际访问或读取）

- Super-LIO：https://github.com/Liansheng-Wang/Super-LIO（`ros2`@`c13c5de`：`src/super_lio/src/lio/super_lio_reloc.cpp`、`config/relocation.yaml`、`include/lio/params.h`）；https://arxiv.org/abs/2509.05723
- MOLA：
  - `docs/source/localization.rst`、`docs/source/ros2api.rst`
  - `mola_relocalization/include/mola_relocalization/relocalization.h`、`mola_relocalization/CHANGELOG.rst`（MOLAorg/mola @develop 与 tag 3.2.0 / 3.7.0）
  - mola_lidar_odometry `pipelines/blocks/{acceptance,initial-localization,adaptive-threshold,inputs}.yaml`（@develop、3.4.0、3.6.0、3.7.0；3.2.0 的 `pipelines/lidar3d-default.yaml`）
  - https://docs.mola-slam.org/latest/ ；https://arxiv.org/abs/2407.20465
- Autoware：https://github.com/autowarefoundation/autoware_core/tree/main/localization/autoware_ndt_scan_matcher（README、`schema/sub/initial_pose_estimation.json`、`package.xml`）
- lidar_localization_ros2：README、`docs/global_localization.md`、`docs/mid360_legged_jetson.md`
- GLIM：README；issue #53、#84、#249；glim_ext README；https://koide3.github.io/glil_pubdoc/
- 退化相关：https://arxiv.org/abs/2408.11809 ；https://arxiv.org/abs/2211.16335 ；https://github.com/leggedrobotics/perfectlyconstrained ；https://github.com/leggedrobotics/L3E ；https://arxiv.org/abs/2410.10784 ；https://github.com/ntnu-arl/drpm ；https://arxiv.org/abs/2509.06285 ；https://github.com/JokerJohn/DCReg ；https://arxiv.org/abs/2608.15532
- 其余候选：第 2 节所列各仓库 README、LICENSE，以及 `.github/workflows`（用于 ARM CI 证据）
- ROS 索引：
  - https://github.com/ros/rosdistro（`humble/distribution.yaml`、`jazzy/distribution.yaml`）
  - http://packages.ros.org/ros2/ubuntu/dists/jammy/main/binary-arm64/Packages.gz（2026-12-05 读取）
