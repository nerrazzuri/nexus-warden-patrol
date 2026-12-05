# 技术调研 B01（环境感知）+ B06（轮腿运动与地形）

- 检查日期：2026-12-05
- 目标平台：商用安防巡逻机器人，轮腿四足（步态由厂商控制，导航层只能下发速度/模式指令），NVIDIA Orin（ARM64），ROS 2 Humble，前后两台 3D LiDAR（内置 IMU）。
- 现有栈：合并 LiDAR 点云 → 地面拟合 → 自研高度带（height-band）障碍栅格 → 滚动障碍记忆；另有独立近场守护（near-field guard）；Nav2 costmap。
- 方法：版本、日期、许可证、分支均通过 GitHub API（`gh api repos/...`）、ROS humble `distribution.yaml`（ros/rosdistro master）和官方文档直接读取。论文信息来自 arXiv / IEEE / 出版方页面。
- 标注约定：
  - **【上游自报】**：算力或精度数字来自 README 或论文，本次没有复现。
  - **【未核实】**：本次没有找到一手证据，需要后续确认。
  - "head"：默认分支或指定分支最新提交（短 SHA + 提交日期，UTC）。
  - "rosdistro humble"：ROS 官方 Humble 发布的二进制版本号（即 `apt install ros-humble-*` 能拿到的版本）。
- 本文不涉及任何安装，也没有运行任何候选代码。

---

## 0. 结论速览

1. **地面分割**：首选 **Patchwork++**（BSD-2，主仓库原生支持 ROS 2，CI 覆盖 Humble/Jazzy，2026-05 仍在发版），并对比 DFKI **GSeg3D**（BSD-3，ROS 2，支持 IMU 重力对齐，配套 Nav2 插件）和 **GroundGrid**（BSD-3，ROS 2 只有 Jazzy 分支）。TRAVEL 效果好，但它是 GPL-3，只能作研究参照，或者在法务确认后以独立进程方式使用。学习型方法（GndNet 等）需要 GPU，而且已停更，不进入短名单。
2. **局部障碍层 / costmap**：用 **STVL**（LGPL-2.1，rosdistro humble 2.3.4）、**DFKI ground_consistency 层**（BSD-3，基于"地面/障碍证据竞争"，与现有思路最接近）和 Nav2 原生 **voxel_layer**（基线），同现有自研高度带栅格做 A/B 对比。**nvblox** 只作为 GPU 备选：Humble/JetPack 6 只能固定在 Isaac ROS **v3.2-15**（4.x 起改为 JetPack 7 / Ubuntu 24.04，5.x 起改为 ROS 2 Lyrical），它的 LiDAR 输入还假设是规则扫描（`lidar_width/height`）。
3. **动态目标**：用 **Autoware euclidean_cluster + multi_object_tracker**（Apache-2.0，有 humble 分支）和 **SS47816/lidar_obstacle_detector**（MIT，CI 覆盖 Humble，纯 CPU 模式）。AB3DMOT（仅限非商用）、M-detector（GPL-2 且声明仅限学术用途）直接淘汰。
4. **动态点剔除（离线建图）**：用 **DUFOMap**（BSD-3）和 **ERASOR2**（GPL-3。只在内部离线使用、不随产品分发时，copyleft 义务一般不触发，需法务确认），用 KTH **DynamicMap_Benchmark** 统一评测。Removert（CC BY-NC-SA）、BeautyMap（无 LICENSE）淘汰。
5. **高程 / 可通行性**：用 **elevation_mapping_cupy**（MIT；Humble 用 v2.0.0 或 iit-DLSLab 的 Humble/Orin 分叉）和 **CMU terrain_analysis / terrain_analysis_ext**（CPU，成熟参照；仓库没有 LICENSE 文件，只在 package.xml 中声明 BSD）。另外加一条"grid_map + 几何滤波（坡度/台阶/粗糙度）+ 能力档案"的自研对照线。ANYbotics elevation_mapping 已标注"不再积极维护"，其 ros2 分支停在 2022-02。
6. **负障碍 / 路沿 / 玻璃**：没有成熟的 ROS 2 开箱包。建议用"规则 + 地图"方法对比：CMU `considerDrop`/`noDataObstacle`、高程图台阶/缺失检测、"期望地面回波缺失"射线检测。玻璃方面，以多回波/强度峰值 + 视角感知记忆（VisAGGE 思路）+ 地图先验禁行区为主，并接受"无法完全靠 LiDAR 解决"的结论。
7. **轮腿地形导航**：厂商控制步态，所以 B06 的核心是**模式感知的能力档案（capability profile）+ 地形感知 costmap**，而不是落足点规划。ArtPlanner、ViPlanner、TRG-planner 作研究参照（后两者有许可证问题）。

---

## 1. 平台约束与评估维度

| 约束 | 对选型的影响 |
|---|---|
| ROS 2 Humble（Ubuntu 22.04 / JetPack 6） | 只支持 Jazzy 的分支（GroundGrid ros2-jazzy、elevation_mapping_cupy v2.1+、Isaac ROS 4.x+）需要回移或固定旧版本。Humble 生命周期至 2027-05【未核实具体日期，按 ROS 惯例 5 年】。 |
| Orin ARM64 + CUDA | 纯 C++/PCL/Eigen 的方法一般能直接编译。CuPy、PyTorch、MinkowskiEngine、TensorRT 在 Jetson 上的轮子和版本匹配是主要风险。GPU 应优先留给可能存在的视觉感知。 |
| 两台 LiDAR 前后安装、合并点云 | 合并后点云失去 ring/扫描结构。依赖距离图（range image）或 ring 索引的方法（DipG-Seg、nvblox LiDAR 投影、部分 linefit 变体）要么逐台处理，要么不适用。以传感器原点为中心的极坐标分区方法（Patchwork/Patchwork++/TRAVEL）在合并点云上需要设定"虚拟传感器原点"，或逐台处理后再合并，两种方式都要测。 |
| 内置 IMU | GSeg3D 可直接订阅 IMU 做重力对齐。去畸变（deskew）和姿态补偿应放在统一预处理里完成，保证各候选输入一致。 |
| 厂商控制步态 | 导航层只能约束"去哪里、以什么速度、用什么模式"，不能决定落足点。地形信息必须转换成**每种模式下的可通行约束**（最大台阶上/下、坡度、沟宽、离地间隙、速度上限），再写入 costmap 或规划器。 |
| 商业分发 | GPL/LGPL/MPL/非商用/无许可证条款直接影响能否装车分发，见第 9 节汇总。 |

---

## 2. 地面分割（ground segmentation）

### 2.1 汇总表

| 候选 | 最新版本 / head | ROS 2 Humble | ARM64 / GPU | 许可证 | 结论 |
|---|---|---|---|---|---|
| Patchwork++ | release v1.4.1（2026-05-23）；head 3e6903a 2026-05-23 | 是（主仓库 `ros/`，README 写明 CI 覆盖 Humble、Jazzy） | CPU；依赖 Eigen；ARM64 构建【未核实，无架构相关代码迹象】 | BSD-2-Clause（主仓库）；**旧 ROS 1 包 patchwork-plusplus-ros 为 GPL-3** | **短名单** |
| Patchwork（经典） | 独立仓库 head 70a2854 2026-05-21（README：Jazzy 测试）；tag v0.2（2024-10，ROS Noetic）；自 Patchwork++ v1.1.0 起作为 `algorithm:=patchwork` 内置 | 通过 Patchwork++ 包使用 | CPU（TBB） | 独立仓库 MIT；内置版随 Patchwork++ BSD-2 | 作为 Patchwork++ 内的对照参数，不单列 |
| TRAVEL | tag v1.1.0（2026-05-10）；head 95dc2fb 2026-05-19 | 是（v1.0 起 `ros/` 只支持 ROS 2，README 写明 Humble、Jazzy CI） | CPU；PCL + Boost | **GPL-3.0** | 研究参照；用于产品需法务确认 |
| GroundGrid（Steinke et al., RA-L 2023/2024） | main head 7d6a5d7 2026-01-18（ROS Noetic）；`ros2-jazzy` 分支 head ab0f093 2026-03-21 | 只有 Jazzy 分支，需回移 Humble | CPU；依赖 grid_map | BSD-3-Clause | 可选第三候选（同时输出地形高程） |
| GSeg3D（DFKI，ICRCV 2025） | core head 2441404 2026-11-25；ROS 2 封装 head c0d60fd 2026-09-03 | ROS 2 封装（README 未写具体发行版，Humble【未核实】） | CPU | BSD-3-Clause | **短名单** |
| linefit_ground_segmentation（Himmelsbach 线拟合实现） | head e6b9418 2022-12-21 | 官方只有 ROS 1；社区 ROS 2 移植（如 baiyeweiguang/linefit_ground_segmentation_ros2，BSD-3）【未评估质量】 | CPU | BSD-3-Clause | 基线备选 |
| DipG-Seg（T-ITS 2023） | head 182e348 2024-03-04 | 否（ROS 1） | CPU；依赖距离图 | **GPL-3.0** | 淘汰（距离图与合并点云不匹配 + GPL + 停更） |
| GndNet（IROS 2020，学习型） | head 2432860 2021-06-04 | 否（ROS 1，PyTorch 1.4 / CUDA 10.1） | **需 GPU** | MIT | 淘汰（停更、旧 CUDA、需 GPU、域迁移风险） |
| RANSAC / 平面拟合基线（PCL `SACSegmentation`、Autoware `ransac_ground_filter`/`scan_ground_filter`/`ray_ground_filter`） | Autoware universe release 0.53.2（2026-11-01），humble 分支已同步（62a5739，2026-10-31） | 是 | CPU；Autoware 另有 `autoware_ground_segmentation_cuda` | PCL BSD；Autoware Apache-2.0 | **作为基线必测** |
| 其它学习型语义分割（Autoware `lidar_frnet`、`ptv3`、`centerpoint` 等） | 同上 | 是（Autoware） | **需 GPU + TensorRT** | Apache-2.0（模型权重许可另计【未核实】） | 暂不进入短名单（训练数据为车载场景，域差大） |

### 2.2 逐项说明

**Patchwork++**
- 论文：Lee, Lim, Myung, "Patchwork++", IROS 2022，https://arxiv.org/abs/2207.11919
- 仓库：https://github.com/url-kaist/patchwork-plusplus（ROS 1 版：https://github.com/url-kaist/patchwork-plusplus-ros）
- 职责：基于同心区域模型（CZM）的逐区块平面拟合。自适应高程/平坦度阈值，RNR（基于强度的反射噪声去除），RVPF（抑制竖直结构被误判为地面），TGR（基于概率的地面回填）。
- 局限：假设传感器位于原点附近且地面在下方（`sensor_height`）。对台阶、路沿、陡坡的"可通行性"不做判断，只区分地面和非地面。合并的前后两台 LiDAR 需要设定统一的虚拟原点。低矮草地可能被判为地面，也可能被判为非地面，取决于阈值。
- 依赖：Eigen（主仓库 README："You should not need any extra dependency"），可选 Open3D 用于可视化。
- 维护：2026-05 连续发布 v1.1.0 至 v1.4.1，新增 PyPI 包和 SemanticKITTI 可复现评测脚本。
- 算力：没有找到明确数字【未核实】。Patchwork 独立仓库自报"引入 TBB 后由 50 Hz 提升到 100 Hz"【上游自报，硬件未说明】。
- 许可：BSD-2，只需保留版权声明。**注意不要误用 GPL-3 的旧 ROS 1 包。**
- 测试：用自有标注帧计算点级 P/R/F1，按距离和地形类别分桶统计。分别测"逐台 LiDAR 处理后合并"和"合并后以 base_link 为虚拟原点"两种接法。可以复用仓库内的 SemanticKITTI 评测脚本，对齐指标定义。

**TRAVEL**
- 论文：Oh et al., "TRAVEL: Traversable Ground and Above-Ground Object Segmentation Using Graph Representation of 3D LiDAR Scans", RA-L 2022（README 称获 RA-L 2022 最佳论文）。
- 仓库：https://github.com/url-kaist/TRAVEL
- 职责：用图搜索做可通行地面分割（TGS），同时做地面以上物体分割（AOS）。它直接考虑相邻区块之间的连通性和高度差，比纯平面拟合更贴近"可通行"的语义。
- 局限：**GPL-3.0**。如果把它链接进同一可执行文件并分发，整体需按 GPL-3 开源。以独立 ROS 节点进程运行、通过话题通信时，是否构成"聚合"需要法务判断。另外 GPL-3 对"用户产品"有安装信息条款，需确认安防机器人是否属于这一范畴【未核实，需法务】。
- 依赖：PCL、Boost（核心）；ROS 2 封装为 ament_cmake。
- 处理方式：作为精度上限参照纳入离线评测（内部评测不分发，不触发 copyleft），默认不装车。

**GroundGrid**
- 论文：Steinke, Goehring, Rojas, "GroundGrid: LiDAR Point Cloud Ground Segmentation and Terrain Estimation", IEEE RA-L, DOI 10.1109/LRA.2023.3333233
- 仓库：https://github.com/dcmlr/groundgrid（`ros2-jazzy` 分支）
- 职责：基于栅格的地面分割，同时输出地形高程估计（grid_map），可以直接服务 B06。
- 精度：README 给出 SemanticKITTI 00 序列 Precision 96.05%、Recall 98.70%、F1 97.35%【上游自报】。
- 局限：ROS 2 只有 Jazzy 分支，回移 Humble 需要评估（grid_map 在 Humble 上有 2.0.1 二进制，接口差异【未核实】）。依赖 `velodyne_pointcloud`（ROS 1 版）等车载假设【ROS 2 分支依赖未逐一核实】。

**GSeg3D（DFKI）**
- 论文：Lodhi et al.【作者全名未核实】, "GSeg3D: A High-Precision Grid-Based Algorithm for Safety-Critical Ground Segmentation in LiDAR Point Clouds", ICRCV 2025, DOI 10.1109/ICRCV67407.2025.11349133
- 仓库：https://github.com/dfki-ric/ground_segmentation（核心库），https://github.com/dfki-ric/ground_segmentation_ros2（ROS 2 节点）
- 职责：两阶段栅格分割（粗栅格 → 细栅格）。逐格做协方差特征分解，分为 LINE/PLANE/NOISE，再做表面梯度分析。设计目标是"高精度优先"，即尽量少把地面误判为障碍。节点可选订阅 IMU 做重力对齐，并在机器人下方注入合成地面种子。
- 配套：**nav2_ground_consistency_costmap_plugin**（见第 4 节）。
- 局限：较新（2025），社区验证少。精度对比图只在 README 里给出【上游自报】。Humble 兼容性【未核实】。
- 许可：BSD-3。

**RANSAC / 平面拟合基线**
- 包括：PCL `pcl::SACSegmentation`（单平面）、分扇区或分区块 RANSAC，以及 Autoware `autoware_ground_segmentation` 中的 `scan_ground_filter`、`ransac_ground_filter`、`ray_ground_filter`。
- 仓库：https://github.com/autowarefoundation/autoware_universe/tree/main/perception/autoware_ground_segmentation
- 意义：现有栈的"地面拟合"本质上就是这一类，必须作为基线，证明新方案确有增益。

**GndNet / 学习型地面分割**
- 论文：Paigwar et al., "GndNet: Fast Ground Plane Estimation and Point Cloud Segmentation for Autonomous Vehicles", IROS 2020，https://hal.inria.fr/hal-02927350/document
- 仓库：https://github.com/anshulpaigwar/GndNet（MIT，2021 年后无更新）
- 需要 CUDA + PyTorch（README 测试环境为 CUDA 10.1 / PyTorch 1.4）。在 Orin 上需要重建环境并重新训练（SemanticKITTI 车载域与巡逻场景差异大）。
- 淘汰理由：停更、需 GPU、需重新标注训练、不可解释，在安全场景中难以论证。

---

## 3. 3D 占据 / 体素地图 / ESDF

### 3.1 汇总表

| 候选 | 最新版本 / head | ROS 2 Humble | ARM64 / GPU | 许可证 | 结论 |
|---|---|---|---|---|---|
| OctoMap（库） | 上游 release v2.0.1（2026-11-27）；rosdistro humble **1.9.8** | 是（二进制） | CPU | octomap BSD；**octovis GPL**（不要分发 octovis） | 全局 3D 地图基线 |
| octomap_mapping / octomap_server（ROS 2） | tag 2.3.1（2026-01-22），rosdistro humble 2.3.1；ros2 分支 head 62910ce 2026-11-14 | 是 | CPU | BSD（package.xml；仓库 API 显示无 LICENSE 文件【未核实具体文本】） | 基线 |
| Voxblox（TSDF/ESDF） | head c8066b0 2021-11-22 | **否**（ROS 1） | CPU | BSD-3 | 淘汰（停更、无 ROS 2；作为 nvblox 的算法祖先引用） |
| nvblox / isaac_ros_nvblox | 核心 nvblox release v0.0.10（2026-05-07），head 5bd2d73 2026-10-23；isaac_ros_nvblox 最新 v5.1-0（2026-11-18）；**Humble 可用的最后一线：v3.2-15（2025-10-09）** | 只有 v3.2.x（JetPack 6.x / Ubuntu 22.04）支持；4.0 起改为 JetPack 7 / Ubuntu 24.04，5.0 起改为 ROS 2 Lyrical | **必须 CUDA GPU**；Orin 支持 | nvblox Apache-2.0（LICENSE.md）；isaac_ros_nvblox Apache-2.0；Isaac ROS 其它依赖（NITROS 等）的许可【未逐一核实】 | 条件性短名单（GPU 备选） |
| UFOMap | head 5b0a45d 2021-05-05；tag v1.0.0（2021-03-16）；仓库 pushed 2025-06 | 否（ufomap_ros 为 ROS 1，2021） | CPU | BSD-2（ufomap）/ BSD-3（ufomap_ros） | 不进入短名单；新框架 UFO（UnknownFreeOccupied/ufo、uforos，BSD-3）处于早期、文档极少，持续观察 |
| Bonxai | release v0.8.0（2026-09-29） | 仓库含 `bonxai_ros`（README 勾选"integration with ROS 2"），不在 rosdistro humble 中 | CPU，header-only 核心 | **MPL-2.0**（文件级 copyleft） | 可选：自研记忆层的数据结构替换候选 |
| FIESTA（ESDF） | head d01ce1b 2019-09-10 | 否 | CPU | MIT | 淘汰（停更） |

### 3.2 逐项说明

**OctoMap / octomap_server**
- 论文：Hornung et al., "OctoMap: An efficient probabilistic 3D mapping framework based on octrees", Autonomous Robots 2013
- 仓库：https://github.com/OctoMap/octomap，https://github.com/OctoMap/octomap_mapping（ros2 分支）
- 职责：概率八叉树，带射线清除（free / occupied / unknown）。
- 局限：大量射线投射时 CPU 开销高。对局部滚动窗口不友好，需要定期裁剪。没有时间衰减，所以动态物体靠射线清除。
- 适用：全局静态地图、未知空间统计。不建议作为 10 Hz 局部避障层。

**nvblox / isaac_ros_nvblox**
- 论文：Millane et al., "nvblox: GPU-Accelerated Incremental Signed Distance Field Mapping", ICRA 2024，arXiv 2311.00626
- 仓库/文档：https://github.com/nvidia-isaac/nvblox，https://github.com/NVIDIA-ISAAC-ROS/isaac_ros_nvblox，https://nvidia-isaac-ros.github.io/
- 职责：GPU 上的 TSDF/占据 + ESDF。输出 2D ESDF 切片作为 Nav2 costmap 插件。有动态模式，集成了 Dynablox 思路（Dynablox README 自述）。
- **LiDAR 支持**：v3.2-15 的 `nvblox_base.yaml` 中有 `use_lidar`、`lidar_width: 1800`、`lidar_height: 31`、`use_non_equal_vertical_fov_lidar_params` 等参数。这说明 LiDAR 被当作规则扫描的深度图使用。官方示例为 Ouster OS1。对**非重复扫描 LiDAR**、**两台 LiDAR 合并**的支持【未核实，风险高】。
- 人员/动态模式依赖彩色图像分割（官方技术细节页），纯 LiDAR 下可用的只有通用动态检测【未核实其 LiDAR 下的效果】。
- 算力：README 表格（Replica / Redwood 深度相机数据集，体素 0.05 m）中，AGX Orin 上 TSDF 0.5–0.8 ms，ESDF 1.5–1.7 ms，Dynamics 1.2–2.0 ms【上游自报；非 LiDAR 数据】。
- Humble 路线：只能固定 Isaac ROS v3.2-15（2025-10-09）及配套 isaac_ros_common v3.2，不会再获得新功能。Isaac ROS 4.6 发布说明提到在 JetPack 7.2 上"Added support for Jetson Orin"，即 Orin 也可走 JetPack 7 + 新版本线，但那意味着离开 Humble/22.04。
- 淘汰条件：如果 LiDAR 型号无法映射为规则深度图，或 GPU 预算被视觉占用，则淘汰。

**Bonxai**
- 仓库：https://github.com/facontidavide/Bonxai（作者 Davide Faconti）
- 职责：受 OpenVDB 启发的稀疏、无界体素网格数据结构，含 `bonxai_map`（概率占据）。
- 算力：README 初步基准为 Create 1165 µs（OctoMap 25522 µs），Update 851 µs（OctoMap 3824 µs）【上游自报，作者说明"take with a grain of salt"】。
- 许可：MPL-2.0。修改过的 MPL 文件需要以 MPL 公开，未修改的头文件可随闭源产品分发（保留声明即可）。
- 定位：如果保留自研高度带栅格和滚动记忆，Bonxai 可作为内部 3D 记忆的数据结构候选，不必引入完整建图框架。

---

## 4. Nav2 costmap 插件

| 候选 | 版本 | Humble | 许可证 | 结论 |
|---|---|---|---|---|
| Nav2 `obstacle_layer` | rosdistro humble navigation2 1.1.20（tag 提交 2025-11-17）；humble 分支 head 3c3db59 2026-06-03 | 是 | Nav2 仓库混合 SPDX：LGPL-2.1-or-later / Apache-2.0 / BSD-3 | 2D 基线（不建模高度） |
| Nav2 `voxel_layer` | 同上 | 是 | 同上 | **基线必测** |
| Spatio-Temporal Voxel Layer（STVL） | rosdistro humble **2.3.4**（tag 2025-04-15）；humble 分支 head 357ce43 2026-10-02；最新 tag 2.7.0（2026-08-05，非 Humble 线） | 是（二进制） | **LGPL-2.1** | **短名单** |
| nonpersistent_voxel_layer | rosdistro humble 2.3.1；仓库 pushed 2026-11-26 | 是 | BSD-3 | 可选：不累积记忆的对照 |
| DFKI nav2_ground_consistency_costmap_plugin | 仓库 pushed 2026-05-15 | 【未核实具体发行版】 | BSD-3 | **短名单** |
| nvblox Nav2 costmap 插件 | 随 isaac_ros_nvblox v3.2-15 | 是 | Apache-2.0 | 条件性 |
| pointcloud_to_laserscan | rosdistro humble 2.0.1；humble 分支 head 2022-06 | 是 | BSD-3 | 只作为近场守护的辅助输入 |
| Nav2 `collision_monitor` | 随 Nav2 Humble | 是 | 同 Nav2 | **只做备注**：主归属是安全调研；与本节的近场守护有接口关系 |

**STVL**
- 论文：Macenski et al., "Spatio-temporal voxel layer: A view on robot perception for the dynamic world", IJARS 2020
- 仓库：https://github.com/SteveMacenski/spatio_temporal_voxel_layer
- 职责：基于 OpenVDB 的 3D 体素层，按时间衰减（voxel_decay）。支持按视锥（frustum）清除，适合动态环境和"看不到就逐渐遗忘"的语义。
- 局限：时间衰减与"盲区障碍应被记住"互相冲突。前后 LiDAR 之间存在侧向盲区，衰减时间设短会遗忘盲区障碍，设长会留下动态物体的拖影。标记基于点高度，不做地面分割，所以斜坡和路沿需要上游先剔除地面点。OpenVDB 在 ARM64 上的构建与性能【未核实】。
- 许可：LGPL-2.1。以 pluginlib 共享库形式动态加载即可满足要求（需提供该库源码和修改，并允许重新链接）。
- 测试：衰减参数与"盲区记忆保持时间"、"动态拖影清除时间"共同扫描。

**DFKI Ground Consistency Layer**
- 仓库：https://github.com/dfki-ric/nav2_ground_consistency_costmap_plugin
- 文档：Nav2 教程 https://docs.nav2.org/tutorials/docs/navigation2_with_ground_consistency_layer.html（README 给出的链接，本次未打开核对内容）
- 职责：每个栅格维护"地面证据"和"障碍证据"，两者竞争。障碍证据足够且明显强于地面证据时才标记占据。基于高度过滤处理隧道/悬挑物（在机器人高度以上视为可通过），证据随时间衰减。
- 与现有栈关系：几乎就是现有"高度带栅格 + 滚动记忆"的参数化开源版本，适合做直接 A/B 对比，也可以借鉴证据竞争机制改进自研栅格。
- 局限：不处理负障碍（地面缺失只表现为"无证据"）。2025–2026 年的新项目，生产验证少。

**Nav2 voxel_layer / obstacle_layer**
- 文档：https://docs.nav2.org/configuration/packages/costmap-plugins/voxel.html，https://docs.nav2.org/configuration/packages/costmap-plugins/obstacle.html
- 局限：靠射线清除，没有时间衰减。不做地面分割，依赖 `min_obstacle_height` 等阈值。斜坡上会误报，需要上游先过滤出非地面点云。

**collision_monitor（备注）**
- 文档：https://docs.nav2.org/configuration/packages/configuring-collision-monitor.html
- Humble 已提供。基于多边形区域的停止/减速/接近时间检查，独立于 costmap。完整评估放在安全调研，本文只要求近场守护输出能被它消费（PointCloud2 / LaserScan）。

---

## 5. 动态目标检测与跟踪（LiDAR）及在线动态点处理

| 候选 | 版本 / head | Humble | GPU | 许可证 | 结论 |
|---|---|---|---|---|---|
| Autoware `autoware_euclidean_cluster` + `autoware_multi_object_tracker`（+ `autoware_shape_estimation`） | universe 0.53.2（2026-11-01）；humble 分支 62a5739（2026-10-31） | 是 | 聚类/跟踪为 CPU | Apache-2.0 | **短名单** |
| SS47816/lidar_obstacle_detector | release 2.0.0（2026-10-23） | 是（README：CI 覆盖 Noetic/Humble/Jazzy） | `clustering` 模式为纯 CPU；`learning`/`fused` 模式需 CUDA-CenterPoint（TensorRT） | MIT | **短名单** |
| linefit + 欧氏聚类 + 卡尔曼（自组合） | — | 需自组合 | CPU | BSD-3 组件 | 与现有栈最接近的"零依赖"对照 |
| AB3DMOT | head 61f3bd7 2023-05-24 | 否（社区 ROS 2 移植星数极少） | 依赖上游检测器 | **CMU 非商用研究许可** | **淘汰（许可）** |
| SimpleTrack | head 05c96bb 2023-07-26 | 否 | 依赖上游 3D 检测器 | MIT | 淘汰（停更、依赖检测框、面向 nuScenes/Waymo） |
| M-detector（Nature Communications 2024） | head 0645dab 2025-06-01 | 否（ROS 1，Livox 驱动） | CPU | **GPL-2.0 且 README 声明"仅限学术免费，商用需联系"** | **淘汰（许可）**；算法思想可参考（逐点、微秒级延迟【上游自报】） |
| 4DMOS / MapMOS（PRBonn） | 4DMOS v1.0.0（2024-08-27），head 2025-08-26；MapMOS v1.1.0（2024-08-27） | 否（Python 管线） | **需 GPU + MinkowskiEngine** | MIT | 淘汰（MinkowskiEngine 在 Orin 上的构建风险【未核实】，需要重新训练） |
| Dynablox（RA-L 2023） | head 44a1537 2025-03-09 | 否（ROS 1 Noetic，依赖 voxblox） | CPU | BSD-3 | 不直接用；思路已并入 nvblox（README 自述） |
| CMU terrain_analysis `clearDyObs` | 见第 7 节 | 是（humble 分支） | CPU | package.xml BSD，无 LICENSE 文件 | 作为"记忆中动态点清除"的参照 |

**Autoware 聚类 + 跟踪**
- 仓库：https://github.com/autowarefoundation/autoware_universe（`perception/autoware_euclidean_cluster`、`perception/autoware_multi_object_tracker`、`perception/autoware_shape_estimation`）
- 局限：依赖 `autoware_perception_msgs` 等 Autoware 消息与工具链，裁剪成本中等。跟踪器参数按车辆和行人设计，巡逻场景（慢速行人、推车、宠物）需要重新调参。
- 价值：可以把"动态目标"从静态记忆中分离出来（已跟踪且在运动的目标不写入长期记忆，只做短期预测膨胀）。

**SS47816/lidar_obstacle_detector**
- 仓库：https://github.com/SS47816/lidar_obstacle_detector
- 职责：地面分割 + 聚类 + 2.5D 占据 + 跟踪 + 轨迹预测，一体化节点。输出 `vision_msgs`、Autoware 消息和 Nav2 占据栅格。
- 算力：CPU `clustering` 模式在 Argoverse 2 上 10.4 ms/帧（约 95k 点，单核），nuScenes 3.4 ms【上游自报】。
- 风险：单人维护项目，2.0.0 为近期大改版，稳定性需要实测。

**在线"移动点"与记忆的关系**
- 现有滚动障碍记忆最大的风险是动态物体拖影和盲区遗忘之间的矛盾。可选机制：
  (a) STVL 式时间衰减；
  (b) 射线清除（OctoMap / voxel_layer）；
  (c) 显式动态检测后不入记忆（跟踪器 / M-detector 思想 / CMU `clearDyObs` 的视场内相对高度判据）；
  (d) 证据竞争（DFKI）。
- 这几种机制都应放在同一套"拖影清除时间 / 盲区保持时间"指标下比较（见第 11 节）。

---

## 6. 动态点剔除（离线静态地图构建）

| 候选 | 版本 / head | 形态 | 许可证 | 结论 |
|---|---|---|---|---|
| ERASOR（RA-L 2021） | head 2c36af4 2026-05-22 | ROS 1 | GPL-3.0 | 被 ERASOR2 取代 |
| ERASOR2（RSS 2023） | release v.0.1.0（2026-05-22） | 无需 ROS，CMake + conda | GPL-3.0 | **短名单（仅内部离线工具）** |
| Removert（IROS 2020） | 仓库转至 gisbi-kim/removert，head 7e76d89 2026-04-25 | ROS 1（Melodic），离线 | **CC BY-NC-SA 4.0** | **淘汰（非商用条款，内部商业用途也受限）** |
| DUFOMap（RA-L 2024） | head 9e239dd 2025-08-31；`pip install dufomap` | C++ / Python | BSD-3 | **短名单** |
| BeautyMap（RA-L 2024） | head 98bce4a 2024-07-17 | Python | **无 LICENSE**（默认保留所有权利） | **淘汰（许可）** |
| DynamicMap_Benchmark（KTH） | head 8b60f36 2025-09-22 | 评测框架 | BSD-3 | **用作统一评测工具** |

- DUFOMap 仓库：https://github.com/KTH-RPL/dufomap；论文 Duberg et al., RA-L 2024
- ERASOR2 仓库：https://github.com/url-kaist/ERASOR2；论文 PDF：https://www.ipb.uni-bonn.de/wp-content/papercite-data/pdf/lim2023rss.pdf
- Benchmark：https://github.com/KTH-RPL/DynamicMap_Benchmark（提供统一数据格式和 SA/DA 等指标）
- 说明：这类工具只在建图后处理中使用，产出是清洁的静态地图（供定位和全局先验）。只要工具本身不随机器人分发，GPL-3 的分发义务一般不触发（需法务书面确认）。

---

## 7. 高程建图与可通行性

### 7.1 汇总表

| 候选 | 版本 / head | Humble | GPU | 许可证 | 结论 |
|---|---|---|---|---|---|
| ANYbotics elevation_mapping | master head f4b082c 2024-11-04，**仓库已归档（archived=true）**，README："no longer actively maintained"；ros2 分支 head e0ea462 2022-02-05 | 否（实质上） | CPU | BSD-3 | 淘汰 |
| elevation_mapping_cupy（ETH RSL） | v2.0.0（2025-08-19，"ROS 2 Humble migration"）；v2.1.0（2026-02-16，Jazzy）；v2.2.0（2026-07-20，Jazzy）；ros2 分支 head d9e1c9f 2026-10-03 | **v2.0.0 支持 Humble**；当前主线只支持 Jazzy | **需 CUDA（CuPy）** | MIT | **短名单** |
| iit-DLSLab/elevation_mapping_gpu_ros2（上者的 ROS 2 分叉） | main head e08063f 2026-07-09；含 `Orin`、`cuda13` 等分支 | README：Humble/Jazzy，x64 与 Jetson Orin ARM | CUDA 12.1+ | MIT | **短名单备选（Orin 适配参考）** |
| grid_map | rosdistro humble 2.0.1（2025-01-18）；humble 分支 head d9dbb58 2025-07-26；master head 2026-11-13，tag 2.5.0（2026-11-15） | 是 | CPU | BSD-3 | **基础设施（必用）** |
| traversability_estimation（ETH，2015–2016） | head 14d24c0 2023-06-22 | 否（ROS 1） | CPU | BSD-3（LICENSE 文本，GitHub 识别为 NOASSERTION） | 算法参照（坡度/台阶/粗糙度滤波器），需移植 |
| Wild Visual Navigation（WVN，RSS 2023 / AuRo 2024） | head 3d6d9d9 2026-05-27 | 否（ROS 1 Noetic） | 需 CUDA | MIT | 淘汰（ROS 1、依赖相机、在线学习难认证） |
| TerrainNet（RSS 2023） | 未找到官方代码仓库【未核实】 | — | GPU | — | 只作文献参考（相机方案，越野高速场景） |
| LeSTA（RA-L 2024） | 官方 Ikhyeon-Cho/LeSTA pushed 2026-09-04（README：ROS 1 Noetic，"ROS2 support is coming soon"）；社区 ROS 2 Humble 移植 ezthor/LeSTA-ros2-humble（2026-11，0 星） | 社区移植 | 推理用 LibTorch CPU 版 | Apache-2.0（LICENSE 文本开头；GitHub 识别为 NOASSERTION） | 观察：用自驾轨迹自监督学习机器人专属可通行性，契合"厂商步态黑盒"的设定；不进短名单（成熟度低） |
| STEPP（UCL，2025） | RPL-CS-UCL/STEPP-Code pushed 2026-03-11 | 【未核实】 | GPU | **无 LICENSE** | 淘汰（许可） |
| CMU terrain_analysis / terrain_analysis_ext | autonomous_exploration_development_environment humble 分支 158e67b 2026-02-18；autonomy_stack_mecanum_wheel_platform humble 分支 3168d76 2026-11-18 | 是（humble 分支） | CPU | package.xml 声明 BSD，**仓库无 LICENSE 文件** | **短名单（成熟参照）** |

### 7.2 逐项说明

**elevation_mapping_cupy**
- 论文：Miki et al., "Elevation Mapping for Locomotion and Navigation using GPU", IROS 2022，https://arxiv.org/abs/2204.12876；Erni et al., "MEM: Multi-Modal Elevation Mapping for Robotics and Learning", IROS 2023，https://arxiv.org/abs/2309.16818
- 仓库/文档：https://github.com/leggedrobotics/elevation_mapping_cupy，https://leggedrobotics.github.io/elevation_mapping_cupy/
- 职责：GPU 上的机器人中心高程图。提供高度漂移补偿、可见性射线清理（处理悬挑物和拖影）、学习型可通行性滤波（在 ANYmal 数据上训练）、平滑、平面分割（凸区域）、多模态层。
- 局限：
  - 当前主线只支持 Jazzy，Humble 需固定 v2.0.0（后续的正确性与性能修复不在其中），或使用 iit-DLSLab 分叉。
  - v2.1.0 起"PointCloud2-only"，移除了图像/语义融合支持路径（release notes）。
  - 学习型可通行性滤波基于 ANYmal，用于本机需要重训或改用几何阈值。
  - CuPy 在 Jetson 上的安装（aarch64 + CUDA 12）是主要工程风险；iit 分叉自称支持 Orin【上游自报】。
- 算力：论文报告 GPU 上实时运行【具体数字本次未摘录，未核实】。
- 测试：高程误差（与静态场景高精度 TLS/多帧累积真值比较）、台阶边缘位置误差、拖影清除时间、GPU 占用（tegrastats）。

**CMU terrain_analysis / terrain_analysis_ext（成熟参照）**
- 仓库：https://github.com/HongbiaoZ/autonomous_exploration_development_environment（humble/jazzy 分支），https://github.com/jizhang-cmu/autonomy_stack_mecanum_wheel_platform（humble 分支），https://github.com/jizhang-cmu/autonomy_stack_go2（foxy-humble 分支）；项目页 https://www.cmu-exploration.com
- 职责（从 humble 分支源码 `terrainAnalysis.cpp` 参数中确认）：
  - 滚动体素地图，带时间衰减：`decayTime`、`noDecayDis`、`clearingDis`。
  - 地面高程按分位数估计：`useSorting`、`quantileZ=0.25`。
  - 下落检测：`considerDrop`。
  - 地面抬升限制：`limitGroundLift`、`maxGroundLift`。
  - 动态障碍清除：`clearDyObs`、`minDyObsDis`、`minDyObsVFOV`/`maxDyObsVFOV` 等。
  - 无数据视为障碍：`noDataObstacle`、`noDataBlockSkipNum`（可用于负障碍和盲区）。
  - `vehicleHeight` 上限。
  - `terrain_analysis_ext` 额外做地形连通性检查：`checkTerrainConn`、`terrainConnThre`、`ceilingFilteringThre`。
- `local_planner` 基于预计算路径簇和 `obstacleHeightThre` 做避障。README 说明室内可把 `obstacleHeightThre` 从 0.05 降到 0.015–0.02 m。
- 局限：
  - 仓库没有 LICENSE 文件，只在 package.xml 写 BSD，商用前需取得书面确认或自行重写。
  - Go2 README 提到 Humble 外部计算机上曾观察到 >1 s 数据延迟（该平台特有问题）。
  - 低成本 LiDAR 噪声下难以区分低矮障碍（Go2 README 要求障碍高于 0.3 m）。
- 价值：作为"规则型地形分析 + 负障碍 + 动态清除"的完整参照，与自研栅格逐项对照。

**grid_map**
- 仓库：https://github.com/ANYbotics/grid_map；论文 Fankhauser & Hutter, "A Universal Grid Map Library", ROS book 2016
- 用途：高程、坡度、粗糙度、台阶等多层 2.5D 地图的标准容器，带滤波链（grid_map_filters）和与 costmap 的转换【`grid_map_costmap_2d` 在 Humble 二进制中的可用性未核实】。
- 注意：GitHub "latest release" 1.6.4 是 2021 年的 ROS 1 版本，不要以它判断维护状态。ROS 2 以 tag 和 rosdistro 为准。

---

## 8. 四足/轮腿地形感知导航

| 候选 | 版本 / head | Humble | 许可证 | 结论 |
|---|---|---|---|---|
| ArtPlanner（Wellhausen & Hutter, 2023，期刊名【未核实】；arXiv 2303.01420） | head 2f3fde6 2023-08-09 | 否（ROS 1，OMPL + PyTorch 可达性网络） | BSD-3 | 研究参照：基于高程图的采样规划 + 学习型可达性/运动代价 |
| ViPlanner（ETH，ICRA 2024） | head 6fcf3c6 2025-02-12 | 否（ROS 1） | **README："This code belongs to Robotic Systems Lab, ETH Zurich"，无开源许可** | 淘汰（许可 + 相机 + GPU） |
| TRG-planner（KAIST，RA-L 2025） | wasahaiah/TRG-planner pushed 2025-03-14（README 指向 url-kaist/TRG-planner） | README：ROS 1 Noetic / ROS 2 Humble 已测试 | **Apache-2.0 + Commons Clause**（禁止"销售"软件本身或以其为主要价值的服务） | 淘汰（商用受限）；思想可借鉴（通行风险图） |
| CMU local_planner / far_planner / autonomy_stack_go2 | 见 7.2 | 是（humble / foxy-humble 分支） | package.xml BSD，无 LICENSE | 参照：四足（Go2）上的完整自主栈，验证"厂商步态 + 速度接口"模式可行 |
| Lee et al., "Learning robust autonomous navigation and locomotion for wheeled-legged robots", Science Robotics 9(89), 2024，DOI 10.1126/scirobotics.adi9641，arXiv 2405.01792 | 无开源代码【未核实】 | — | — | 文献参照：轮腿在行走和行驶之间切换，分层 RL 导航，城市公里级验证 |
| PiPS / QuadPiPS（arXiv 2501.00112） | 【代码未核实】 | — | — | 用户提到的"PIPS"按 Planning in Perception Space 理解【未核实是否为同一所指】；思路是在以自我为中心的感知空间内做碰撞检查/落足判断 |
| TRIP（arXiv 2411.17134，四足风险感知可通行性） | 【代码未核实】 | — | — | 文献参照 |
| "legged_planning"（用户列举） | 没有找到同名的权威仓库【未核实】 | — | — | 以 ArtPlanner、CMU 栈、elevation_mapping_cupy 平面分割 + 能力档案作为替代覆盖 |

**对本项目的启示（厂商控制步态）**
- 不需要落足点规划。需要的是"**模式感知的运动模型 + 能力档案**"，即为每种厂商模式（如轮式、步行、爬楼/越障，**具体模式以厂商接口为准**）定义一组参数：
  - 最大可上台阶高度 h_up，最大可下台阶高度 h_down；
  - 最大坡度 θ_max（上坡和下坡分开）；
  - 最大可跨越沟宽 w_gap；
  - 最小离地间隙 / 机身高度（决定悬挑障碍阈值）；
  - 地表类型限制（湿滑、碎石）对应的速度上限；
  - 模式切换的停靠要求和时间。
  - **以上数值必须由厂商规格和实测标定得到，本文不预设具体值。**
- 地形感知 costmap：从高程图层（台阶高度、坡度、粗糙度、未知/缺失）按当前模式的档案阈值映射为 lethal/inflated/free。模式切换时重新计算，或维护多套层由 BT 选择。
- 规划器：Nav2 SmacPlanner 2D/Hybrid 加地形层即可覆盖大部分巡逻路线。2.5D/3D（多楼层、坡道）用全局分层地图，不建议引入 3D 规划器。

---

## 9. 玻璃 / 透明障碍

没有找到成熟的、可用于 ROS 2 的开源 LiDAR 玻璃检测包。GitHub 检索 "glass lidar" / "multi-echo glass" 只得到个人课程项目级别的结果。主要文献：

| 方法 | 来源 | 要点 | 局限 |
|---|---|---|---|
| LiDAR 玻璃检测改进占据栅格 | Tibebu et al., Sensors 2021，https://pubmed.ncbi.nlm.nih.gov/33804883/ | 摘要称可远距离检测无框玻璃且不依赖强度峰值，准确率 96.2%【上游自报】 | 2D LiDAR 场景，迁移到 3D 需验证 |
| VisAGGE | Foster et al., ICRA 2013，https://web.eecs.umich.edu/~kuipers/papers/Foster-icra-13.pdf | 占据栅格记录"在哪些视角下可见"，用于玻璃和镜面的持久化 | 需要多视角观测；在线记忆实现复杂 |
| Mapping with Reflection | Zhao, Yang, Schwertfeger, arXiv 1909.12483 | 3D 双回波 LiDAR：强度峰 + 双回波 + 平面拟合 + 边界查找 | 依赖双回波输出 |
| 强度峰值 + Cartographer | arXiv 2212.08633 | 2D 强度峰值检测玻璃 | 只在近垂直入射时出现峰值，较脆弱 |
| 3DRef 数据集 | arXiv 2403.06538 | 多回波 LiDAR + 反射标注基准 | 可用于离线验证 |

**建议**
1. 先确认两台 LiDAR 是否支持多回波/双回波输出及强度通道（硬件能力决定方法上限）【待核实传感器规格】。
2. 在线方面，在障碍记忆中对"疑似玻璃"（强度尖峰、法向近垂直入射、穿透后有远回波、同一平面在其它视角缺失）提高持久性，即视角感知的记忆，而不是靠时间衰减。
3. 地图方面，已知玻璃幕墙和玻璃门作为静态地图先验或 keepout 区，这是最可靠的手段。
4. 近场守护对低反射和透明表面的漏检风险应交给安全调研，考虑超声或 ToF 冗余。

测试：专门录制玻璃门、玻璃护栏、镜面、不锈钢场景，标注玻璃面位置，统计不同入射角下的检测率和"穿墙"误判（把玻璃后面的空间判为可通行）的比例。

---

## 10. 负障碍（下落 / 沟 / 坑 / 路沿下沿）

| 方法 | 来源 | 要点 | 状态 |
|---|---|---|---|
| CMU `considerDrop` + `noDataObstacle` | terrain_analysis（humble 分支源码） | 地面高程低于参考面视为障碍；无数据块视为障碍 | 可直接参考 / 对照 |
| 高程图台阶下沿 + 未知格 | elevation_mapping_cupy / grid_map 滤波 | 相邻格高差为负且超过 h_down，或前方地面缺失 | 需自建滤波链 |
| "期望地面回波缺失"射线法 | 文献常见思路，例如 Morton & Olson ICRA 2011（https://april.eecs.umich.edu/media/pdfs/morton2011.pdf）；arXiv 2010.16018 用概率体素占据处理负障碍，并指出近场地形会遮挡下落沿 | 按 LiDAR 几何预测地面应出现的位置，若该处没有回波或回波远低于预期，就标记为疑似负障碍 | 需自研，对合并点云需逐台处理 |
| 倾斜安装 LiDAR 检测沟坑 | Sensors 2024（果园 UGV），https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11679008/ | 报告检测成功率 92.7%【上游自报】 | 涉及硬件安装，作参考 |
| JohnTGZ/negative-obstacle-detection | GitHub，2022，无 LICENSE，ROS 1 | — | 淘汰 |

**要点**
- 负障碍是 B01 与 B06 交界处风险最高的项。前后 LiDAR 之间的盲区、近场被机身遮挡，加上下落沿的自遮挡，导致"看不见就等于有危险"的语义必须显式实现（未知 ≠ 空闲）。
- 在线评测要报告**检测距离 vs 下落深度**曲线，以及在当前速度下是否留有足够制动距离。

---

## 11. 短名单与公平测试协议

### 11.1 短名单（每个子领域 2–3 个，加基线）

| 子领域 | 基线（必测） | 短名单 | 备注 |
|---|---|---|---|
| A. 地面分割 | 现有地面拟合；PCL RANSAC 或 Autoware `scan_ground_filter` | **Patchwork++**、**GSeg3D**、GroundGrid（如回移 Humble 的成本可接受） | TRAVEL 只作离线精度参照（GPL-3） |
| B. 局部障碍层 / 记忆 | 现有高度带栅格 + 滚动记忆；Nav2 voxel_layer | **STVL**、**DFKI ground_consistency 层**、nvblox v3.2-15（仅当 LiDAR 可映射为规则深度图且 GPU 有余量） | nonpersistent_voxel_layer 作"无记忆"下界 |
| C. 动态目标 | 现有（如无则用"非地面点 + 欧氏聚类"） | **Autoware euclidean_cluster + multi_object_tracker**、**lidar_obstacle_detector（CPU 模式）** | 关注动态物体是否写入长期记忆 |
| D. 离线动态剔除 | 不做剔除的累积地图 | **DUFOMap**、**ERASOR2**（内部工具） | 用 DynamicMap_Benchmark 统一评测 |
| E. 高程 / 可通行性 | 现有高度带（视为 1 层的 2.5D） | **elevation_mapping_cupy**（v2.0.0 Humble / iit 分叉）、**CMU terrain_analysis(+ext)**、grid_map 几何滤波自研线 | 输出统一转换为 grid_map 层 → costmap |
| F. 负障碍 / 路沿 | 现有（如无则为"未处理"） | CMU `considerDrop`+`noDataObstacle`；高程台阶下沿 + 未知格；期望地面回波缺失射线法 | 方法级对比，不是包级对比 |
| G. 玻璃 | 现有 | 强度/多回波启发式 + 视角感知记忆；地图先验 keepout | 依赖传感器能力确认 |
| H. 地形感知运动 | Nav2 + 现有 costmap | 能力档案驱动的地形层（基于 E 的输出）；CMU local_planner 作为对照 | ArtPlanner 只作文献参考 |

### 11.2 数据集构建（录制 bag）

- **话题**：两台 LiDAR 原始点云、两台 IMU、里程计/定位位姿、`/tf` 与 `/tf_static`、厂商运动模式与状态、速度指令、（如有）相机。录制时开启 `ros2 bag record --use-sim-time` 所需的时钟【时钟方案需与录制规范对齐】，并统一使用 MCAP 存储。
- **场景清单**（每类至少 3 段，每段 ≥ 60 s，分训练/调参集 A 和保留测试集 B，按地点划分，避免同一地点同时出现在两个集合中）：
  1. 平地开阔场景（误报基线）。
  2. 路沿上/下，高度分档：以能力档案阈值为中心取低于、接近、高于三档。
  3. 坡道（上/下/横坡）。
  4. 沟、坑、台阶下沿、平台边缘（负障碍，按深度分档）。
  5. 草地、碎石、湿地面、积水反光。
  6. 低矮障碍（5/10/20 cm 量级）、细杆、悬挑物（桌面、栏杆横杆）。
  7. 行人横穿、跟随、推车；动态物体经过盲区后离开。
  8. 玻璃门、玻璃护栏、镜面、不锈钢。
  9. 前后 LiDAR 之间侧向盲区内的静态障碍（转向时的记忆保持）。
  10. 夜间、雨天（如条件允许）。

### 11.3 人工标注

- **抽帧**：每段按 1 Hz 抽取关键帧，同时人工补充事件帧（障碍首次进入视野、下落沿、玻璃）。每个场景类在集合 B 中 ≥ 150 帧【建议值】。
- **点级标签**：可通行地面、不可通行地面（台阶面/陡坡）、正障碍、悬挑（高于机身）、负障碍边缘、动态、植被软障碍、玻璃/反射、噪声。标注工具可选 PRBonn point_labeler【许可与可用性未核实】或 labelCloud【未核实】。
- **栅格级真值**：把点级标签栅格化到与 costmap 相同的分辨率（例如 0.05 m 或 0.1 m）和 ROI（例如前向 0–10 m）。负障碍和玻璃用多边形人工标出。
- **一致性**：双人独立标注 10% 帧，点级 IoU ≥ 0.9 才放行【建议阈值】。分歧由第三人仲裁。
- **静态场景高程真值**（B06）：机器人静止或慢速多帧累积，或使用外部全站仪/TLS 扫描。台阶高度用卷尺实测。

### 11.4 指标

| 子领域 | 主指标 | 辅助指标 |
|---|---|---|
| 地面分割 | 点级 Precision / Recall / F1 / IoU（按距离 0–3/3–6/6–10/>10 m 分桶，按地形类别分桶） | 低矮障碍点被误判为地面的比例（安全关键）；斜坡/草地的地面召回 |
| 局部障碍层 | 栅格级障碍召回（按障碍高度分档 × 距离分档）；首次检出距离；虚警率（走廊内虚警格数/帧，以及每分钟导致停车或绕行的虚警事件数） | **拖影清除时间**（动态物体离开后格子恢复空闲的耗时，p50/p95）；**盲区保持时间**（障碍离开视场后仍被记住的时长）；地图一致性 |
| 动态目标 | MOTA/MOTP 或 HOTA（简化：检出率、ID 切换、位置误差）；动态点写入长期记忆的比例 | 速度估计误差 |
| 离线动态剔除 | DynamicMap_Benchmark 的 SA（静态保留）/ DA（动态剔除）/ HA 等 | 运行时间 |
| 高程 / 可通行 | 高程 RMSE（按地形类别）；台阶边缘定位误差；可通行分类 P/R（相对人工标注的"按能力档案可/不可通行"） | 地图更新延迟；拖影 |
| 负障碍 | 检出率 vs 下落深度 × 距离；首次检出距离与当前速度下制动距离之比 | 平地误报 |
| 玻璃 | 按入射角分桶的检出率；"穿墙"误判率 | 记忆保持 |
| 全部 | **延迟**：传感器 header.stamp → 输出发布时刻（p50/p95/p99）；**CPU**：每节点平均/峰值核占用；内存 RSS；GPU 利用率和显存（Orin 用 tegrastats） | 丢帧率 |

### 11.5 公平性规则

1. **相同输入**：所有候选使用同一套预处理（去畸变、自身点裁剪、ROI、前后合并或逐台）。两种接法（合并/逐台）都测，并在报告中写明。
2. **相同调参预算**：只在集合 A 上调参，每个候选最多 N 组参数（例如 30 组，随机或网格搜索），按同一目标函数选优（例如在障碍召回 ≥ 目标值的前提下最小化虚警）。冻结后在集合 B 上报告。默认参数结果也一并报告。
3. **确定性回放**：离线评测使用逐帧确定性读取（不依赖实时回放速率）测精度。实时性能另以 `ros2 bag play --rate 1.0` 测延迟和 CPU，重复 3 次报告均值和方差。
4. **环境固定**：CPU 频率调速器设为 performance，记录内核/编译器/构建类型（Release）、各候选 commit SHA 和参数文件。x86 上用 taskset 限定相同核数。
5. **统计**：指标给出 bootstrap 95% 置信区间（按序列重采样），避免帧间相关性造成的置信度虚高。
6. **安全优先排序**：最终排序先看安全硬门槛（见 11.7），再看虚警和资源。

### 11.6 x86 与 Orin 的算力对照

- **首选**：直接在目标 Orin（与量产相同的 JetPack 6.x、功耗模式 nvpmodel）上回放 bag。用 `tegrastats` 和 `pidstat` 采集数据，记录功耗模式和 jetson_clocks 状态。
- **只有 x86 时的投影**：在两类平台上运行同一参考工作负载（例如 Patchwork++ C++ 离线逐帧处理同一 bag 片段），测得单核耗时比 r。其它纯 CPU 候选按 r 投影，并标注为"投影值【未在目标上核实】"。GPU 候选（nvblox、elevation_mapping_cupy）**不得投影**，必须在 Orin 上实测。
- **建议预算**（需与系统总体预算对齐，以下仅为讨论起点）：
  - 地面分割 + 障碍层，在 10 Hz 合并点云下 Orin 单核 p95 ≤ 20 ms；
  - 传感器到 costmap 更新的端到端 p95 ≤ 100 ms；
  - 感知节点合计 ≤ 2 个 Orin CPU 核；
  - GPU 方案显存 ≤ 1 GB，且与视觉任务并发时仍满足延迟。

### 11.7 闭环仿真

- **平台**：Gazebo（Humble 对应 Gazebo Fortress / Classic）或 Isaac Sim。CMU 开发环境（humble 分支）提供带地形的 Unity 场景，可作为第二套环境。
- **运动模型**：步态由厂商控制，仿真中用"速度跟踪 + 能力档案限制"的运动学模型代替（超出 h_up/h_down/θ_max 视为跌落或卡死事件），模式切换加入延迟。
- **场景**：上述 10 类场景的程序化变体（路沿高度、沟宽、坡度随机化）。动态行人用脚本驱动。
- **指标**：任务成功率、碰撞次数、"跌落/越界"事件（违反能力档案）、卡死率、路径长度比、平均速度、近场守护触发次数。
- **局限**：仿真 LiDAR 对玻璃、湿地反光、草地穿透的建模不可信，这几类只在真实 bag 和实车中评估。

### 11.8 阻断条件（任一触发即淘汰）

1. **许可**：非商用、无许可、Commons Clause、"仅学术"声明，或者 GPL 类许可且法务不接受其分发方式。
2. **平台**：无法在 Humble + JetPack 6（Ubuntu 22.04, ARM64）上构建运行，且移植工作量超过约定上限（例如 > 5 人日【建议值】）。
3. **传感器适配**：依赖 ring/规则扫描/距离图而本机 LiDAR 不满足，且无法以逐台方式绕过。
4. **安全硬门槛**（建议值，需与安全调研对齐）：
   - 0–3 m 内高度 ≥ 能力档案越障上限的正障碍，栅格召回 < 99%；
   - 深度 ≥ h_down 的负障碍，在制动距离外的检出率 < 95%；
   - 低矮障碍点被误判为地面的比例显著高于基线。
5. **资源**：在 Orin 上超出 11.6 的预算，且无法通过降采样或降频满足。
6. **记忆行为**：盲区保持时间 < 机器人原地转向扫过盲区所需时间；或拖影清除时间 p95 导致巡逻通道长时间被阻断（阈值按业务确定）。

---

## 12. 许可证与商业分发义务汇总

| 许可证 | 候选 | 分发义务 / 风险 |
|---|---|---|
| MIT / BSD-2 / BSD-3 | Patchwork（MIT）、Patchwork++（BSD-2）、GroundGrid、GSeg3D、DFKI 层、linefit、grid_map、traversability_estimation、elevation_mapping_cupy（MIT）、WVN（MIT）、GndNet（MIT）、DUFOMap、Dynablox、Voxblox、UFOMap（BSD-2）、octomap（BSD）、art_planner、SimpleTrack（MIT）、4DMOS/MapMOS（MIT）、lidar_obstacle_detector（MIT）、nonpersistent_voxel_layer | 保留版权与许可声明（随产品提供第三方声明清单） |
| Apache-2.0 | Autoware、nvblox、isaac_ros_nvblox、LeSTA（待核实）、Nav2 部分文件 | 保留 NOTICE，标注修改，包含专利授权与终止条款 |
| LGPL-2.1 | STVL；Nav2 中部分文件（LGPL-2.1-or-later） | 以动态库形式使用，提供该库源码（含修改），允许用户替换和重新链接；不要静态链接进闭源主程序 |
| MPL-2.0 | Bonxai | 文件级 copyleft：修改过的 MPL 文件需公开 |
| GPL-3.0 | TRAVEL、ERASOR、ERASOR2、DipG-Seg、patchwork-plusplus-ros（ROS 1） | 随产品分发即需按 GPL-3 提供对应源码，可能波及链接在一起的代码；"用户产品"安装信息条款需法务判断。内部离线工具不分发时一般不触发 |
| GPL-2.0 + 仅学术声明 | M-detector | 淘汰 |
| 非商用（CMU 研究许可 / CC BY-NC-SA） | AB3DMOT、Removert | 淘汰 |
| Commons Clause | TRG-planner | 淘汰（限制销售） |
| 无 LICENSE / 专有声明 | BeautyMap、STEPP、ViPlanner（"belongs to RSL ETH"）、JohnTGZ 负障碍；CMU 栈（仅 package.xml 写 BSD） | 默认保留所有权利。CMU 栈需取得书面确认或参照思想后自行重写 |
| 混合 / NVIDIA 生态 | Isaac ROS 其它依赖包 | 逐包核对【未核实】 |

---

## 13. 与现有栈的衔接建议（供后续设计讨论）

1. 自研"高度带栅格 + 滚动记忆"不必推倒重来。用短名单方案做 A/B，重点看三件事：
   - 地面分割能否降低斜坡/草地虚警（Patchwork++ / GSeg3D）；
   - 证据竞争和视角感知记忆能否同时改善拖影与盲区（DFKI 层、STVL 衰减、CMU `clearDyObs`）；
   - 负障碍和未知空间是否被显式建模（`noDataObstacle` 思路）。
2. B06 新增一条 2.5D 高程线（elevation_mapping_cupy 或 CPU 版 grid_map 滤波），经"能力档案"映射成 Nav2 层，并由 BT 按厂商模式切换参数。
3. 近场守护保持独立，与 collision_monitor 的分工在安全调研中确定。

---

## 14. 未核实事项清单

- Patchwork++、GSeg3D、GroundGrid 在 Orin 上的实测耗时；GSeg3D / DFKI 层是否已在 Humble 上测试。
- nvblox v3.2-15 对本机 LiDAR 型号（是否为非重复扫描）以及双 LiDAR 输入的支持；LiDAR 下动态模式的效果。
- elevation_mapping_cupy v2.0.0 与 iit 分叉在 JetPack 6 + CuPy aarch64 上的可构建性和性能。
- STVL / OpenVDB 在 ARM64 上的性能。
- `grid_map_costmap_2d` 在 Humble 二进制中的可用性。
- CMU 栈的许可证（仅 package.xml 写 BSD）。
- LeSTA LICENSE 是否有附加条款（GitHub 识别为 NOASSERTION）。
- octomap_mapping 仓库许可证文本（API 未识别到 LICENSE 文件）。
- TerrainNet、Lee et al. 2024（Science Robotics）、QuadPiPS、TRIP 是否开源代码。
- 用户列举的 "PIPS"、"legged_planning" 的确切所指。
- 本机 LiDAR 是否支持多回波/双回波（玻璃检测前提）。
- ROS 2 Humble 的确切 EOL 日期。
- 所有标注【上游自报】的算力和精度数字。

---

## 15. 主要来源

- Patchwork++：https://github.com/url-kaist/patchwork-plusplus ；https://arxiv.org/abs/2207.11919
- Patchwork：https://github.com/LimHyungTae/patchwork ；https://arxiv.org/abs/2108.05560
- TRAVEL：https://github.com/url-kaist/TRAVEL
- GroundGrid：https://github.com/dcmlr/groundgrid ；DOI 10.1109/LRA.2023.3333233
- GSeg3D：https://github.com/dfki-ric/ground_segmentation ；https://github.com/dfki-ric/ground_segmentation_ros2 ；DOI 10.1109/ICRCV67407.2025.11349133
- DFKI Nav2 层：https://github.com/dfki-ric/nav2_ground_consistency_costmap_plugin
- linefit：https://github.com/lorenwel/linefit_ground_segmentation
- DipG-Seg：https://github.com/EEPT-LAB/DipG-Seg
- GndNet：https://github.com/anshulpaigwar/GndNet
- Autoware universe：https://github.com/autowarefoundation/autoware_universe
- OctoMap：https://github.com/OctoMap/octomap ；https://github.com/OctoMap/octomap_mapping
- Voxblox：https://github.com/ethz-asl/voxblox
- nvblox：https://github.com/nvidia-isaac/nvblox ；https://github.com/NVIDIA-ISAAC-ROS/isaac_ros_nvblox ；https://nvidia-isaac-ros.github.io/releases/index.html ；https://arxiv.org/abs/2311.00626
- UFOMap：https://github.com/UnknownFreeOccupied/ufomap ；https://arxiv.org/abs/2003.04749
- Bonxai：https://github.com/facontidavide/Bonxai
- FIESTA：https://github.com/HKUST-Aerial-Robotics/FIESTA
- Nav2：https://github.com/ros-navigation/navigation2 ；https://docs.nav2.org
- STVL：https://github.com/SteveMacenski/spatio_temporal_voxel_layer
- nonpersistent_voxel_layer：https://github.com/SteveMacenski/nonpersistent_voxel_layer
- pointcloud_to_laserscan：https://github.com/ros-perception/pointcloud_to_laserscan
- ROS Humble 发行索引：https://github.com/ros/rosdistro/blob/master/humble/distribution.yaml
- ERASOR：https://github.com/LimHyungTae/ERASOR ；ERASOR2：https://github.com/url-kaist/ERASOR2
- Removert：https://github.com/gisbi-kim/removert
- DUFOMap：https://github.com/KTH-RPL/dufomap ；BeautyMap：https://github.com/MKJia/BeautyMap ；Benchmark：https://github.com/KTH-RPL/DynamicMap_Benchmark
- M-detector：https://github.com/hku-mars/M-detector ；https://www.nature.com/articles/s41467-023-44554-8
- 4DMOS：https://github.com/PRBonn/4DMOS ；MapMOS：https://github.com/PRBonn/MapMOS
- Dynablox：https://github.com/ethz-asl/dynablox
- AB3DMOT：https://github.com/xinshuoweng/AB3DMOT ；SimpleTrack：https://github.com/tusen-ai/SimpleTrack
- lidar_obstacle_detector：https://github.com/SS47816/lidar_obstacle_detector
- elevation_mapping（ANYbotics）：https://github.com/ANYbotics/elevation_mapping
- elevation_mapping_cupy：https://github.com/leggedrobotics/elevation_mapping_cupy ；https://arxiv.org/abs/2204.12876 ；https://arxiv.org/abs/2309.16818
- iit 分叉：https://github.com/iit-DLSLab/elevation_mapping_gpu_ros2
- grid_map：https://github.com/ANYbotics/grid_map
- traversability_estimation：https://github.com/leggedrobotics/traversability_estimation
- Wild Visual Navigation：https://github.com/leggedrobotics/wild_visual_navigation
- TerrainNet：https://arxiv.org/abs/2303.15771 ；https://roboticsproceedings.org/rss19/p103.html
- LeSTA：https://github.com/Ikhyeon-Cho/LeSTA ；https://github.com/ezthor/LeSTA-ros2-humble
- STEPP：https://github.com/RPL-CS-UCL/STEPP-Code ；https://arxiv.org/abs/2501.17594
- ArtPlanner：https://github.com/leggedrobotics/art_planner ；https://arxiv.org/abs/2303.01420
- ViPlanner：https://github.com/leggedrobotics/viplanner
- TRG-planner：https://github.com/wasahaiah/TRG-planner ；https://arxiv.org/abs/2501.01806
- CMU：https://github.com/HongbiaoZ/autonomous_exploration_development_environment ；https://github.com/jizhang-cmu/autonomy_stack_mecanum_wheel_platform ；https://github.com/jizhang-cmu/autonomy_stack_go2 ；https://www.cmu-exploration.com
- 轮腿导航：https://arxiv.org/abs/2405.01792（Science Robotics DOI 10.1126/scirobotics.adi9641）
- QuadPiPS：https://arxiv.org/abs/2501.00112 ；TRIP：https://arxiv.org/abs/2411.17134
- 玻璃：https://pubmed.ncbi.nlm.nih.gov/33804883/ ；https://web.eecs.umich.edu/~kuipers/papers/Foster-icra-13.pdf ；https://arxiv.org/abs/1909.12483 ；https://arxiv.org/abs/2212.08633 ；https://arxiv.org/abs/2403.06538
- 负障碍：https://april.eecs.umich.edu/media/pdfs/morton2011.pdf ；https://arxiv.org/abs/2010.16018 ；https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11679008/
