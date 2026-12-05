# 候选算法安装登记（第 2 阶段评审 §5「有条件批准」，2026-12-05）

> 条件（评审原文要点）：
> - 外置盘、独立环境、钉版本；
> - 登记依赖、许可证、占盘、Humble + ARM64 兼容性；
> - 先修盘；
> - 3.6 之前先用现有 MOLA 做基线；
> - NDT 只是配准模块，不是完整导航系统；
> - 不批完整 Autoware；
> - 禁止改系统 ROS 环境；
> - 禁止清理其他 Agent 的文件。
>
> 12-05 下午用户第 3 阶段指令（算法横向研究，尽量跑原版实现）之后，按下面第 4 节**实际安装**了一批。全部装在外置盘 E 的独立目录里，没有用 sudo，没有改 `/opt/ros` 和系统 Python。

## 0. 环境现状（只读）

| 项 | 现状 |
|---|---|
| 根盘 | 93–95%（`disk-inventory-2026-12-05.md`）。**不在根盘装任何东西**；pip / colcon 缓存也指向外置盘 |
| 外置盘 E | 约 56 G 可用，文件系统是 **NTFS（ntfs3）**。<br>· Python venv 放在上面能用：两个修复分支的 venv 都在 E 上，测试通过。<br>· pytest 临时目录不行：含 `?*`、`..` 的文件名会出错，AF_UNIX 路径也会超长，已改用 tmpfs。<br>· colcon build 在 ntfs3 上**没验证过**（权限位、符号链接），装之前先用一个小包试；不行再申请 ext4 工作区 |
| 系统 ROS | `/opt/ros/humble`；**现有 MOLA 3.2.0**（`ros-humble-mola*` 系列，apt 安装）。不动 |

## 1. 登记表

| 候选 | 用途（对应实验） | 版本（钉死） | 许可证 | 依赖 | 预计占盘 | Humble | ARM64（Orin） | 安装方式 | 状态 |
|---|---|---|---|---|---|---|---|---|---|
| **MOLA 3.2.0（现有）** | B02 定位基线：先拿现有版本跑基线（评审要求） | 3.2.0（apt，已装） | GPL-3.0 | 已装 | 0 | 是 | 有 apt 包（待核对） | 不装，直接用；在独立 `ROS_DOMAIN_ID` 下跑 | 可用 |
| MOLA 3.6 | 与 3.2 对比 | 待定（3.6.x 的 tag） | GPL-3.0 | mrpt 2.x（版本要和 3.6 匹配，**可能和系统 apt 的 mrpt 冲突**） | 约 3–5 G（源码 + build） | 需核对 | 需核对 | colcon overlay，**不 source 进系统环境**，只在实验子进程里 source | **未装**；先完成 3.2 基线 |
| NDT 配准（`ndt_omp` 或 Autoware 单独的 `autoware_ndt_scan_matcher` 依赖链） | B02 配准组件对比（只是配准，**不是导航系统**） | 待定 | BSD-2 / Apache-2.0 | PCL（系统已有） | < 1 G | `ndt_omp` 是 | 是 | colcon overlay | 未装；**不装完整 Autoware** |
| Patchwork++ | B01 地面分割对比 | 待定 tag | BSD-2 | Eigen、（可选）Open3D | < 0.5 G | 是 | 是 | pip wheel 或 colcon | 未装 |
| KISS-Matcher（+ Quatro） | B02 全局重定位 R05 | 待定 | MIT | Eigen、TBB、ROBIN | < 0.5 G | 不依赖 ROS | 需核对 | Python 绑定的 venv（放 ext4） | 未装 |
| Scan Context++ | B02 全局重定位 R04 | 参考实现，钉 commit | 需核对（原始仓库的许可证要先读） | numpy / scipy | < 0.1 G | 不依赖 ROS | 是（纯 Python） | venv | 未装 |

## 2. 装之前的检查单（每个候选）

1. 许可证核对，并记下与产品分发的关系（GPL 类只作研究对照，不进产品）。
2. 版本钉到 tag 或 commit，记 sha。
3. 记录装之前、装之后外置盘的可用空间。
4. 实验子进程里打印实际加载的库路径，确认没有混进系统的版本（评审：「在实际子进程中核对源代码版本及路径」）。
5. 与定位 Agent 协调：它的 Super-LIO 回放和 Phase 6 用 CPU 时不装、不跑。
6. 卸载办法：删除 overlay 目录即可，不碰 `/opt/ros`。

## 3. 需要用户批准的

1. **（只在小包试验失败时）ext4 工作区**。如果 colcon 在 NTFS 上 build 不过，有两个选项：
   - ① 在 E 上建一个 ext4 镜像文件并 loop 挂载（需要 sudo）；
   - ② 用户腾出根盘空间后，在根盘上划 10 G 给研究用。
2. MOLA 3.6 若与系统 mrpt 冲突，是否允许在 overlay 里自带一份 mrpt（占盘约 +2 G）。

## 4. 实际安装记录（2026-12-05 下午）

| 候选 | 来源 / 版本（钉死） | 许可证 | 位置 | 占盘 | 方式 | Humble | ARM64（Orin） | 用于 |
|---|---|---|---|---|---|---|---|---|
| Patchwork++ | PyPI `pypatchworkpp` 1.4.1（url-kaist 官方 Python 绑定） | 上游仓库 BSD-2（wheel 元数据里没写，以仓库为准） | `/media/liang/E/navbench-wt/venv-b01` | venv 合计 1.4 G（与下面三项共用） | pip | 不依赖 ROS | 上游支持；Orin 未测 | E-B01-SEG-01 |
| KISS-Matcher | PyPI `kiss_matcher` 1.0.2（MIT-SPARK 官方） | MIT（上游） | 同上 | 同上 | pip | 不依赖 ROS | 需核对 | E-B02-RELOC-01 R05 |
| small_gicp | PyPI `small_gicp` 1.0.1（koide3） | MIT | 同上 | 同上 | pip | 是 | 是 | E-B02-RELOC-01 精配 |
| open3d | PyPI 0.20.0 | MIT | 同上 | 同上 | pip | — | — | 读地图 pcd |
| Scan Context | GitHub `gisbi-kim/scancontext_tro` @ `b463bb71`（只用其中 python 实现，基础版 SC，不是 SC++） | **CC BY-NC-SA 4.0（禁止商业用途）：只作研究对照，不能进产品** | `/media/liang/E/navbench-wt/src/scancontext_tro` | 75 M | git clone | — | — | E-B02-RELOC-01 R04 |
| Nav2 Graceful 控制器 | apt 包 `ros-humble-nav2-graceful-controller` 1.1.20（sha256 `7caefc17…`），与已装 Nav2 1.1.20 同版本 | Apache-2.0 | `/media/liang/E/navbench-wt/overlay-graceful`（`apt-get download` + `dpkg -x`，**只在实验子进程里**加进 `AMENT_PREFIX_PATH`） | 0.5 M | 解包，不安装 | 是 | 有 arm64 包 | E-B05-CTRL-01 |
| elevation_mapping_cupy | GitHub `leggedrobotics/elevation_mapping_cupy` main @ `20a8a26b` | MIT | `/media/liang/E/navbench-wt/src/elevation_mapping_cupy` | 12 M | git clone，只用不依赖 ROS 的 Python 核心 | 主线是 ROS1；有 `dev/jj/g1/ros2_humble` 分支 | 需要 CUDA（Orin 有，未测） | E-B06-ELEV-01 |
| CuPy、torch（elevation_mapping_cupy 的依赖） | `cupy-cuda12x` 13.3.0；torch cu121 | MIT / BSD-3 | `/media/liang/E/navbench-wt/venv-b06` | 约 3 G（安装中） | pip | — | Orin 要用 JetPack 的版本 | 同上 |

### 4.1 没装或装不上的

| 候选 | 原因 | 后续 |
|---|---|---|
| TEB 局部规划 | Humble 没有 apt 包；只能源码编译（依赖 g2o 等） | 第二轮：先看第一轮控制器对照，再决定是否值得编译 |
| NMPC 控制器 | Nav2 Humble 没有现成插件 | 第二轮：考虑 acados 之类的独立实现 |
| STVL、OctoMap | apt 有包，但依赖 openvdb 等系统库，`dpkg -x` 解包后依赖不全的风险较高 | 先试解包；不行就要 sudo 安装，需用户批准 |
| FAST-LIO2、Point-LIO、Faster-LIO、LIO-SAM | 需要 colcon 编译（livox 驱动、PCL、GTSAM 等） | 等定位 Agent 的回放空出 CPU；colcon 在 NTFS 上能不能编译要先试 |
| MOLA 3.6 | 见第 1 节 | 先用已装的 3.2 做基线 |
| ART planner | ROS1；依赖 torch 与上游训练权重 | 第二轮 |

## 5. colcon 在外置盘（NTFS）上能不能用（12-05 实测，用户批准的小包测试）

- **环境**：`/media/liang/E` 是 ntfs3 驱动，挂载选项 `windows_names`。没有改分区、没有用 sudo、没有动系统 ROS。
- **测试包**（`/media/liang/E/navbench-wt/colcon-ntfs-test`）：
  - 1 个 ament_cmake 包（共享库 + rclcpp 节点）；
  - 1 个 ament_python 包。

| 项目 | 结果 |
|---|---|
| `colcon build`（复制安装） | PASS：两个包都构建成功，`ros2 run` 能运行 |
| `colcon build --symlink-install` | PASS：生成 20 个符号链接，能运行 |
| 区分大小写（`Abc` 和 `abc` 并存） | PASS |
| `chmod` | PASS |
| 文件名含 `:`、`?`，Windows 保留名（`aux.h`），以点结尾 | **FAIL**（`windows_names` 限制）：源码仓库如果有这类文件名，clone 或构建时会失败 |

- 首次测 Python 包报「找不到可执行文件」：原因是探针少了 `setup.cfg`，与 NTFS 无关，补上后通过。

**结论**
- 小包层面，colcon 在 NTFS 上**可用**，**暂不需要** ext4 工作区。
- 大型候选（FAST-LIO2、Point-LIO、STVL 等）clone 之后，先扫描有没有受限文件名，再构建。
- 如果遇到 NTFS 特有的问题，再向用户申请 ext4 研究工作区（loop 镜像或分区），不擅自改系统配置。

## 6. STVL（12-05 实测安装）

- 之前记录的「依赖不全」核实后：系统依赖（TBB、blosc、PCL、boost 等）**全部已装**，只缺 `ros-humble-openvdb-vendor` 和 STVL 本身。
- 做法：`apt-get download` 下载两个 deb（不需要 sudo），用 `dpkg-deb -x` 解包到 `/media/liang/E/navbench-wt/overlay-stvl/`（284 MB）。
  - openvdb 的库在 `opt/openvdb_vendor/lib`，在叠加目录的 `lib/` 里加了一个符号链接指过去，`ldd` 显示 0 个缺失。
- 研究参数：`runs/navigation-benchmark/b01-stvl/params-stvl.yaml`。只把**局部**代价地图的障碍层换成 STVL，其他与生产相同；`voxel_decay` 3 s 等是首猜值，没有调参。
- 冒烟：插件加载、激活，`c1_box`、`box_sudden` 各 1 次，都到达，不算结果。
- 正式批次脚本：`research/navbench/b01/run_stvl.sh`（ROS 域 90），等低负载再跑。

## 7. 连续 LIO 候选（R08，12-05 核查；**未编译、未运行**）

浅克隆到 `/media/liang/E/navbench-wt/src/lio/`（723 MB）。

| 候选 | 提交 | 官方 ROS 2 | 仓库 LICENSE | package.xml | NTFS 受限文件名 | 备注 |
|---|---|---|---|---|---|---|
| FAST-LIO2 | `7cc4175`；`ROS2` 分支 `cc3c9e8`（2026-10-25） | 有（`ROS2` 分支） | **GPL-2.0** | BSD（与 LICENSE 冲突） | 0 | 编译依赖 `livox_ros_driver2`（本机没有）：要么一起编译它的消息部分，要么做研究补丁去掉 |
| Point-LIO | `4b86a46` | **没有**（只有 ROS 1） | 根目录是 LOAM / Livox 的 BSD-3 文本 | BSD | 0 | 用 ROS 2 要第三方移植，或自写适配；移植版本要单独登记 |
| Faster-LIO | `8038fba` | **没有** | **GPL-2.0** | BSD（冲突） | 0 | 同上 |
| LIO-SAM | `0be1fbe`；`ros2` 分支 `237878d`（2026-11-27） | 有（`ros2` 分支） | BSD-3 | `TODO` | 0 | 依赖 GTSAM（本机是否有待查） |

**许可证**
- GPL-2.0 的是**传染性**许可证：分发时要开放衍生作品源码。它不等于绝对禁止商业使用（用户 12-05：须核查具体义务），但进入产品前必须做法律评估。
- package.xml 与 LICENSE 冲突的，以仓库 LICENSE 为准，并请上游或法务确认。
- 研究阶段只在隔离环境里做对照，不进产品。

**录包输入兼容性（实测）**
- 前 / 后雷达：96 线 × 900，字段 `x, y, z, intensity`（float32）、`ring`（uint16）、`timestamp`（float64，逐点）。
- IMU：`/front_lidar/imu`、`/rear_lidar/imu`，约 200 Hz。
- 逐点时间戳和 IMU 都齐。各候选要的时间字段格式不同（如 FAST-LIO 的 Velodyne 模式要 float32 的相对 `time`），需要一个研究用的字段转换（离线改写录包，或转换节点），**不改原始录包**。

**评价方式**
- 没有独立真值轨迹：只报一致性 / 漂移代理。例如闭环路线起终点的偏差、与 Super-LIO（生产）和 MOLA 结果的差异。**不宣布绝对精度胜出**。

**下一步**
1. 低负载窗口编译 FAST-LIO2 `ROS2` 和 LIO-SAM `ros2`（nice 19，2 个并行任务）；
2. 写字段转换；
3. 在同一段录包上以 0.5 倍速回放，与 Super-LIO、MOLA 并列比较。
