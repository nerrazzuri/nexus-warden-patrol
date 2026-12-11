# 3D-R01：冻结 U3 工程交接包（研究线 → 开发线，2026-12-11）

> - **性质**：交接的是研究原型的**确切行为**，供开发线复现并做工程化。它**不是**生产候选。
> - 研究工作点 τ = 0.7 / 歧义比 0.9 一律标成 `RESEARCH_FROZEN_NOT_PRODUCTION`，只用于复现历史结果。
> - 现有 2D 生产规则不变，三维只作 Shadow。
> - 预注册见 `p3d-prereg.md` §1；复现结果见本文 §7。

## 1. U3 实际是什么（读源码确认，2026-12-11）

U3 **不是一个独立程序**。它是两段研究代码组合出来的：

1. `research/navbench/p0/run_methods.py` 用 `--methods T1,T3,T5` 跑三路候选：
   - 三路各自把**全部候选**送进同一个 `verify3d`（small_gicp 精配 + 3D 内点率）；
   - 每路只保留前 12 个精配解。保留时会四舍五入：内点率 3 位小数，位姿 2 位小数。
2. `research/navbench/p0/evaluate.py::pool` 把三路的解合并：
   - 按内点率排序，取最高的为最优；
   - 歧义比 = 「离最优 > 2 m **或** > 20° 的最佳解」的内点率 ÷ 最优内点率；
   - 合并解集最多保留 36 个；
   - 耗时 = 三路的候选耗时加精配耗时之和，按顺序执行计。

本轮新增的薄入口 `research/navbench/p3d/u3_ref.py` **不重写**以上任何逻辑：它调用未修改的 `run_methods.py` 和 `evaluate.pool`，每个（形式，查询）输出一行规范 JSON，含全部中间结果。

```
查询点云（已调平的基座系） ──┬─ T1 生产 2D 搜索（globalloc.Matcher.search，墙层）── 候选 ─┐
                              ├─ T3 2.5D 高程相关（研究代理）──────────────────── 候选 ─┼─ 每路各自：small_gicp 精配 → 内点率
                              └─ T5 3D-BBS（上游 CPU 版，外部 CLI，20 s 超时）─── 候选 ─┘   → 前 12 个解
                                                         ↓
                              合并（evaluate.pool）：最优 = 内点率最高；歧义比用 > 2 m / 20° 的对手
                                                         ↓
                              研究门（仅复现用）：内点率 ≥ 0.7 且 歧义比 ≤ 0.9
```

## 2. 各组件接口与参数（全部冻结，本轮不改）

| 组件 | 实现 | 输入 | 输出 | 冻结参数 |
|---|---|---|---|---|
| **T1** 生产 2D 搜索 | `nexwar_agent.globalloc.Matcher.from_dir(map).search(pts)`，然后 `decide(soft=False)`（研究包装在 `p0/prod2d.py`） | 墙点 `pts`：`nexwar_localizer.obstacles.wall_cells`（离地 0.4–1.8 m 带，0.1 m 格，200 × 200，离车体 ≥ 0.7 m），取格心，单位 m，基座系 | 候选列表 `(x, y, yaw, fit)`；原生 decide 的接受 / 原因只作记录 | 生产常量，不改。blob：`globalloc.py` `8d06b71d`、`prior_verify.py` `62ad0fc7`、`obstacles.py` `b927b8eb`，与开发线 `62a0a1c8` 相同 |
| **T3** 高程相关（**研究代理**） | `p0/run_methods.py::Elev` | 已调平点云（地面在 z = −0.5） | 前 12 个 `(x, y, yaw, score)` | 0.3 m 格；每格取离地 ≤ 2.5 m 的最高点（去天花板）；半径 30 m；航向步长 5°；σ = 0.6；用掩膜 SSD 的 FFT 相关；只在地图自由格上取峰，峰之间要求 > 2 m 或 > 20°。参数**只用地图合成扫描选过** |
| **T5** 3D-BBS | 上游 `KOKIAOKI/3d_bbs` @ `41529a34`（MIT，CPU 版），薄 CLI `p0/bbs_cli.cpp`，重建脚本 `p3d/build_t5.sh` | 地图：0.2 m 体素，float32 xyz（`bbs_map_*.bin`）；查询：40 m 内，0.5 m 体素 | 每个查询 1 个解 `T`（4 × 4）、`ok`、`score_pct`、`timeout`、耗时 | `min_level_res` 1.0、`max_level` 6、`score_pct` 0.5、`timeout` 20000 ms、`threads` 4、`roll_pitch_deg` 2.0 |
| **精配 / 内点率** | `p0/common.py::Map.refine` / `inlier`（small_gicp 1.0.1） | 候选初值 `T0`；查询点云 | 精配后的 `T` 和内点率 | 查询先做 0.2 m 下采样；GICP 最大对应距离先 1.0 m 再 0.3 m；目标是整图 0.2 m 体素；内点率 = 查询点 0.2 m 内有图点（scipy cKDTree）的比例 |
| **合并** | `p0/evaluate.py::pool` | 三路的 `sols` | `best`、`inlier`、`amb`、`sols` | 对手判定 > 2 m 或 > 20° |

### 地图索引（运行时从地图目录生成，不另存）

- **只读 5 个文件**：`superlio_map.pcd`、`frames.json`（用 `level_matrix` 调平）、`floor.pgm` 和 `floor.yaml`（自由格、地面高度）、`coverage.json`。
- `build.json` / `map.json` 只用来登记来源；**不读 `prior.mm`**。
- 由 `reloc_bench.Map` 在加载时生成：
  - 调平后的整图 0.2 m 体素（GICP 目标和 cKDTree）；
  - 0.3 m 地面高度栅格（邻域最小值）；
  - T3 的高程栅格和它的 FFT；
  - T1 的生产 Matcher（来自 floor.pgm / yaml）。
- T5 的地图 bin 在第一次查询时写进输出目录（`bbs_map_{S,L}.bin`）。
- 预处理耗时见每个单元的 `raw/setup.json` 和 §7。

### 输入、坐标系与时间

- **坐标系**：
  - 地图系 = `superlio_map.pcd` 乘上 `frames.json` 的 `level_matrix`，原点不变；
  - 2D 位姿是**车体中心**的 `(x, y, yaw°)`；
  - 输出 `T` 是 4 × 4 的 target（地图）← source（调平基座）。
- **查询点云**（`p0/make_queries*.py`；本包已固定为 npz，不重做）：
  - **S**：单帧 `/front_lidar`。经 `frames.json` 安装外参转到生产基座系，去掉车体点，再用生产的局部地面拟合调平（地面在 z = −0.5）。
  - **L**：行进集是最近 3 s 的扫描，用 KISS-ICP 里程拼到查询帧，0.2 m 体素，再沿用 S 的调平（12-07 勘误：是 3 s，不是 1 s）；静止集是站着累积约 1 s。
- **与生产的已知差异**（R52）：
  - 生产墙层用**前加后**雷达，并且在 1 s 内取 OR；研究查询**只用前雷达**；
  - 生产只在静止时才做 2D 核对。
- **时间**：查询时刻 `t` 取该帧的接收时刻（ns）。L 用的是 [t − 3 s, t] 的扫描。U3 本身不检查输入新鲜度，那是 Shadow 侧的事（R05）。

## 3. 依赖、版本与许可

| 依赖 | 版本 | 许可 | 备注 |
|---|---|---|---|
| Python | 3.10.12 | — | 研究 venv：`/media/liang/E/navbench-wt/venv-p0` |
| numpy / scipy | 2.2.6 / 1.15.3 | BSD | |
| small_gicp | 1.0.1（pip） | MIT | 精配 |
| open3d | 0.20.0 | MIT | 只用来读 pcd |
| rosbags | 0.11.11 | Apache-2.0 | 只用于构造查询，复现不需要 |
| 3D-BBS | `KOKIAOKI/3d_bbs` @ `41529a34`，CPU，GCC 11.4，Release，`BUILD_CUDA=OFF` | MIT | 外部 CLI 子进程 |
| Eigen3 / Boost.filesystem 1.74 / OpenMP | 系统包（Ubuntu 22.04） | MPL2 / BSL / GCC | |
| 生产模块 | `globalloc` / `prior_verify` / `obstacles` / `frames` / costmap `load_floor`（研究工作树 `packages/`，只读导入） | 项目自有 | blob 与开发线 `62a0a1c8` 相同 |
| kiss_matcher / map_closures | — | MIT | **U3 不用**。`run_methods.py` 启动时会 import kiss_matcher，环境里要装着 |
| Scan Context | — | CC BY-NC-SA | **U3 不用**，也不得进入产品 |

## 4. 运行命令

```bash
# 0) 环境（研究 venv；开发线可按 §3 自建）
PY=/media/liang/E/navbench-wt/venv-p0/bin/python
FX=/media/liang/E/navbench-wt/p3d-fixture          # 固定样本，见 §5
# 1) T5 CLI（如需重建；p0/run_methods.py 里写死的是 /media/liang/E/navbench-wt/build/bbs_cli）
research/navbench/p3d/build_t5.sh /media/liang/E/navbench-wt/prefix /tmp/bbs_cli_rebuilt /media/liang/E/navbench-wt/src/3d_bbs
# 2) 单个单元（一张地图 + 一组查询）
OMP_NUM_THREADS=4 OPENBLAS_NUM_THREADS=2 taskset -c 4-7 $PY -B research/navbench/p3d/u3_ref.py \
   --map $FX/maps/MALL3 --queries $FX/q/ROUTE2__on__MALL3 --out OUT/ROUTE2__on__MALL3
# 3) 全部单元，每个单元单独一个 cgroup（MemoryMax 3G，禁 swap，带内存 / PSI 守护）
research/navbench/p3d/run_r01.sh $FX OUT 4-7
# 4) 与冻结结果比较
$PY -B research/navbench/p3d/u3_compare.py $FX OUT OUT/compare.jsonl
```

**每个单元的输出**（`OUT/<单元>/`）：
- `u3.jsonl`：每行一个（形式，查询），即下面的规范输出；
- `raw/rows_{S,L}.jsonl`：`run_methods` 原始行，含 T1 原生 decide、T5 原生结果、参考处的 2D / 3D 诊断；
- `raw/setup.json`：地图预处理耗时；
- `env.json`：线程、CPU 亲和性、Python 版本、退出码、墙钟；
- `run_methods.std{out,err}.txt`。

### 规范输出（`u3.jsonl` 每行）

```
{form, q, n_pts, wall_pts,
 members: {T1|T3|T5: {cands[[x,y,yaw]...], sols[[inlier,x,y,yaw]...≤12], best, inlier, amb, t_cand_s, t_verify_s, native}},
 pooled: {best[x,y,yaw], inlier, amb, sols[≤36], t_total_s, prod2d_of_owner},
 research_gate: {tau:0.7, amb_max:0.9, accept, label:"RESEARCH_FROZEN_NOT_PRODUCTION"}}
```

## 5. 固定小样本（本地，不入 git）

- **位置**：`/media/liang/E/navbench-wt/p3d-fixture/`，37 MB，同机只读访问。
- **组成**：
  - `maps/` 下 5 张图的 7 类小文件（不含 `prior.mm`）；
  - `q/` 下 11 组查询子集，共 13 个查询 × S / L = **26 个比较单元**；
  - `expected.jsonl`：冻结 U3 的期望值，由历史行经未修改的 `evaluate.pool` 算出；
  - `MANIFEST.json`：每个文件的来源路径、字节数和 sha256，复制时都和源文件逐一核对过。
- **构造脚本**：`research/navbench/p3d/build_fixture.py`。目标目录不空时拒绝覆盖。
- **为什么不入 git**：地图和点云含现场几何。git 里只登记清单摘要，见 §7。
- **交付方式**：同机路径只读访问。需要拷到别处时，按 `MANIFEST.json` 逐个核对 sha256。
- **样本都已曝光**，只用于复现，**不能**用于评估或定阈。各样本的入选理由见预注册 §1。
  - 预注册 §1 正文写的是「14 个查询，28 个单元」，但它自己的表格列的是 13 个查询，属笔误；以 13 / 26 为准，已追加勘误。

## 6. 开发线复现时的注意事项

1. **T5 有 20 s 超时**，结果跟机器负载、线程数有关；有超时的单元**不保证逐位复现**（见 §7）。工程版应把 T5 的超时当成「该来源无结果」，不能静默丢掉，要上报（R62 A 轴）。
2. **合并的取整和截断属于冻结行为的一部分**：每路只留前 12 个解，并且四舍五入。工程版如果改成全精度、不截断，歧义比可能变，要单列比较。
3. **T1 用的是生产墙层，但只取前雷达、单个查询点云**，跟机器人上前加后雷达、1 s OR 的做法不同（R52）。工程版接入真实墙层后，T1 的候选会变，要和本包分开报。
4. **T3 是研究代理**，参数只用合成扫描选过。工程版保留它还是换掉，要单列对比，不能直接沿用研究结论。
5. **研究门（0.7 / 0.9）不得进入生产判定**。工程版的质量证据见 R03 设计。
6. 3D 输出**只能**作 Shadow 记录：不能写位姿、许可、MapFit 状态（D54 接口草案，R05 裁判会检查）。

## 7. 复现结果（3D-R01-1，按预注册 §1 判）

**判定**：两遍都是 **26 / 26 MATCH**，主判 20 个单元、T5 超时 6 个单元。最优位姿、内点率、歧义比的差**全部为 0**，研究门的判定也全部一致。

**T5 超时**：历史上超时的 6 个单元，两遍复现里都再次超时，结果仍逐位一致。原因是 T5 超时后输出的是到当时为止的结果，而超时单元的最终最优解来自 T1 或 T3（假设，未逐一核对）。**不能据此保证**负载更高时也逐位复现。

| 单元（地图） | 墙钟（第 1 / 2 遍） | 峰值 RSS | 地图加载 |
|---|---|---|---|
| ROUTE2 → MALL3 | 10.8 / 10.6 s | 490 MB | 0.73 s |
| PATROL1-static → MALL3 | 20.1 / 20.2 s | 493 MB | 0.76 s |
| PATROL3-1120 → M1120 | 15.5 / 15.5 s | 482 MB | 0.82 s |
| NARROW-1120 → M1120 | 37.8 / 37.7 s | 478 MB | 0.79 s |
| PLAZAV4 → PLAZA2 | 67.6 / 67.2 s | 651 MB | 1.35 s |
| ROUTE2 → PLAZA2（错图） | 28.7 / 28.3 s | 652 MB | 1.34 s |
| PLAZAV4 → MALL3（错图） | 138.8 / 138.5 s | 487 MB | 0.72 s |
| SD1203-POC-amb → SD03 | 60.6 / 60.0 s | 977 MB | 1.33 s |
| SD1203-POC → SD03 | 72.8 / 72.6 s | 975 MB | 1.33 s |
| SD1203-POC-static → SD03 | 53.5 / 53.2 s | 977 MB | 1.37 s |
| SD1203-POC-vs1202 → SD02 | 16.1 / 16.2 s | 704 MB | 0.98 s |

- **单次查询**：U3 合计耗时，26 个单元中位 9.1 s、最大 75.6 s。
  - 台式机，4 核，`OMP_NUM_THREADS=4`；**不外推到 Orin**。
  - 历史第 1 阶段全量的中位 / p95 是 14.7 / 33.7 s，样本不同，不可直接比较。
- **资源**：峰值 RSS ≤ 0.98 GB，全程可用内存 24 GiB，PSI full 为 0，swap 没有增长。
- **T5 重建**：`build_t5.sh` 用现有的 3D-BBS 库重新编译 `bbs_cli`：
  - sha256 和原二进制相同（`6466ba72a7d0e009…`）；
  - 6 个查询的输出完全一致。
  - **没有验证**：从头克隆上游、重新编译库这两步，因为涉及外网，本轮不做。
- **清单摘要**：
  - `fixture_MANIFEST.json`（git 里的副本）sha256 `7395da364842c491…`；
  - `expected.jsonl` sha256 `3344e4ae01ea3668…`；
  - 样本包共 37,943,161 字节。
- **结论**：研究冻结 U3 可以在固定样本上**逐位复现**。开发线可以用 §4 的命令和 §5 的样本包，作为工程版的对照基线。

**限制**：
- 样本只有 13 个查询、5 张图，而且都已曝光，只用于复现，**不证明**性能。
- 研究门 0.7 / 0.9 **不是生产判据**。
