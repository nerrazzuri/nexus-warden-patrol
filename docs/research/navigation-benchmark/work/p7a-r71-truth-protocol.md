# P7A R71：新现场数据初检、身份与真值协议（交 D66 直接使用）

- 日期：2026-12-07。性质：**只读研究文档 / 协议草案**。没有新现场数据，没有跑回放、U3、GICP，没有连接机器人。
- 状态：**DRAFT / PROVISIONAL**。文中所有数值容限都是**暂定值，未标定**，必须在 CAL 冻结步骤（§7）里由所有者确认后才生效；在那之前任何报告只能写 PROVISIONAL。
- 目的：给 D66（D57 现场数据验收）一份可以逐字段照填的收件表、判定规则、独立性规则、真值与不确定度口径、CAL / ACC / DIAG 冻结流程和统计报告模板。
- 依据（只读）：
  - 研究线：`研究线第6阶段汇报-20261206.md`（A2 第 5 条、E 节 RES-REQ 2/3/4）；`work/p6-results.md`（R68 `:18-32`、R62 `:34-81`、R63 `:83-108`、R62wm `:188-211`）；`work/p6-prereg.md` §1–§2；`work/p5-results.md`（R51.1 `:13-28`、R51.2 `:30-63`、R51.4 `:92-116`）；`work/p0-results.md` §0；`01-dataset-manifest.json`（`ground_truth`、`split_summary`、`missing`）；`work/map-replay-defect-impact.md`。
  - 开发线固定工作树 `/media/liang/E/navbench-wt/p7a-dev`（`fbbcaf2a`）：`docs/开发线第6阶段执行指令-20261206.md`（D66 `:102-110`、交接 `:133`）；`docs/开发线第6阶段汇报-20261206.md`；`docs/开发线第6阶段-D65-定位链回放-20261206.md`；`docs/现场卡-L1L2-20261207.md`（§1 `:57-93`、§3、§6、§7、§9、§11）；`docs/定位架构-详细设计-V0.2.1-最终评审.md`（§3、I02–I04）；`docs/d56-handover/manifest-20261206.json` 与 `manifest.py`；D63 分支文档 `59ae1278:docs/开发线第6阶段-D63-U3真影子-20261206.md`。
  - 只读元数据核对：`/media/liang/E/navbench-wt/d63-runs/{r1,r2}/summary.json`。

---

## 0. 一页结论

1. **收件按"事件"为单位，不按帧。** 每个独立统计样本 = 一次"定位尝试事件"（一个 `event_id`），它绑定唯一的录包片段、唯一的地图身份、唯一的真值记录。连续帧、同一次静止 60 s 内的多次输出都只是同一事件的重复观测。
2. **真值只能来自外部测量**（胶带十字 + 测距 / 卷尺，见现场卡 §1）。被测算法、U3、KISS、生产 `pose_track`、GICP 参考窗口、Super-LIO / MOLA 轨迹都**不能**当真值，只能作 proxy 列。
3. **位置和朝向分开判、分开统计**；每个事件按"正确 / 灰区 / 错误 / 不可判定"四档归类，灰区和不可判定单列，不并入分子也不偷偷丢出分母。
4. **FAR 目标 = 0**，报告格式固定为"x / N 事件 + 单侧 95% Clopper–Pearson 上界"；x = 0 时上界 = 1 − 0.05^(1/N)。只有**独立事件**才能做这种推断。R62 的 L 形式错图 0 / 105 是 105 个查询、只覆盖 3 个场地组合方向，**不是** 105 个独立地理样本，不给上界。
5. **地图身份 ≠ 地理负例**。同一栋楼的另一张图（不同建图、不同版本、坐标系差一个刚体变换）只能测"地图身份 / 版本校验"，不能算"机器人不在这张图里"的地理错图。证据：R62wm 两对 INVALID（`work/p6-results.md:193-194`），以及本次元数据核对发现 D63 `r1` 的"错图"用的就是同楼的 `1120/mapkf/out`，U3 照样接受（§3.3）。
6. **CAL 用于候选选择和标定，ACC 只做一次性锁定验证，DIAG 不计验收**。冻结顺序：现场当晚 ACC/DIAG sha256 → D66 收件清单冻结提交 → 研究线 CAL 上的规则 / 阈值冻结提交（预注册）→ 所有者批准后解封 ACC，一次性评估。任何顺序违规，被污染的 ACC 一律降为 DIAG。
7. 旧 12-03 证据（录包、站点库、两张 POC 图、D65 输出）**只读、不可覆盖**；新数据另起目录和清单，旧清单只追加勘误。

---

## 1. 交接边界：D66 / D56 / R68 未结项

| # | 项 | 现状（证据） | D66 要做的事 | 不允许的做法 |
|---|---|---|---|---|
| H-1 | 12-03 旧证据 | 研究线 R51.1 已核对两张 POC 图与站点库 `maps.files` 10/10 一致（`p5-results.md:15-19`）；D65 输出在 `d65-runs/poc-*`；录包 `nav-20261203-145355`（`01-dataset-manifest.json` datasets[0]） | 原件只读；新收件另建目录；旧记录发现问题只追加勘误条目 | 覆盖、改名、重新打时间戳、重新压缩旧包或旧图 |
| H-2 | SD1203 机器人侧哈希 | 研究与开发两侧 12 / 12 图逐文件一致，但**机器人上实际那份**的 `superlio_map.pcd` / `floor.pgm` 摘要仍缺（`p6-results.md:30`；RES-REQ 4） | 现场人员只读取得（`sha256sum`），回执写明取自哪个路径、哪台设备、何时 | 用站点库或台式机的副本代替机器人侧哈希；前 16 位比对（只能展示，比对必须完整 64 位，见开发指令 `:107`） |
| H-3 | 3 张研究用图未登记 | `1120/mapkf/out` `80e317cb…`、`1127 indoor-lc` `fa573c2a…`、`office-c40221/3` `31fda0f9…`（`p6-results.md:23-26`） | 用同一 `docs/d56-handover/manifest.py` 重算并登记；回执列完整摘要 | 用别的算法重算后宣称"一致" |
| H-4 | 地图摘要算法不一 | **本次元数据发现**：同一目录 `w70-dn/mall3`，D56 清单 `manifest_digest = 0e205cd7…`（全部文件），D63 影子的 `map_digest = 6528ac46…`（只含 pcd / pgm / yaml / frames / build 五个文件）；两者逐文件 sha256 相同（pcd `605ad92d…`、pgm `c82e18d4…`） | 收件表必须带 `map_digest_algo` 字段（§2.B），跨工具比对只比逐文件 sha256 | 拿不同算法的两个摘要直接比"相同 / 不同" |
| H-5 | 额外地图注册与坐标系 | 1120 两组录包和 `1120/mapkf/out` 实为 MALL3 同一栋楼（`p6-results.md:198`）；floor.pgm 与 superlio_map.pcd 坐标一致性未核（RES-REQ 3；R63 POC 局部寻优中位 x −12.5 cm，`p6-results.md:103`） | 对每张新图登记：建筑 / 楼层标签（`site_building_id`）、与已知图的刚体变换（若同楼）、pgm↔pcd 一致性核对结果 | 不核坐标系就把两张图的位姿直接比较 |
| H-6 | 同楼不同图 | R62wm：ROUTE2→M1120 刚体残差中位 0.04 m，NARROW-1120→MALL3 0.54 m → INVALID（`p6-results.md:193-194`）；第 1 阶段"5 个场地"实际 3 个在同楼（`:198`）；`01-dataset-manifest.json` `split_summary` 把 1120 三组标 CAL、1105 五组标 VALIDATION，二者同楼 | 负例分两类登记：`G-NEG` 地理负例 / `M-ID` 地图身份负例（§4.3）；历史 split 标签按 §4.4 降级 | 把同楼另一张图的拒绝 / 接受计入"错图 FAR" |

---

## 2. 收件字段表（D66 直接照填）

**必填级别**：`M` = 缺则该组 BLOCKED（不能进 CAL / ACC）；`C` = 条件必填（条件见说明），缺则相关指标 UNKNOWN；`O` = 可选，缺不影响判定。

**通用约定**：
- 时间一律记三套：设备报文头时间（`*_hdr_ns`）、录包接收时间（`*_bag_ns`）、单调钟（`*_mono_ns`，若有）。不改任何原始时间戳。
- 哈希一律 sha256 完整 64 位小写十六进制；"摘要"= 按文件名排序后逐文件 `name\tsha256\tbytes\n` 拼接的 sha256（与 `manifest.py` 一致；若 D66 另定，写入 `*_digest_algo`）。
- 不收、不写任何口令 / 密钥 / 令牌字段；环境文件只记哈希（现场卡 §0.10 口径）。

### 2.A 录包身份（每个录包一行）

| 字段 | 类型 / 单位 | 级别 | 来源 | 校验 | 缺项处理 |
|---|---|---|---|---|---|
| `bag_id` | 字符串，现场组号 `L1-A-P3-1-CAL` 格式（现场卡 §3.2 `:128`） | M | 记录表 | 组号里的 CAL/ACC 与 §2.I 点位归属一致 | BLOCKED |
| `bag_path_orig` | 绝对路径（原件） | M | 录包机 | 原件只读；拷贝另记 `bag_path_copy` | BLOCKED |
| `bag_files[]` | `{name, bytes, sha256}` | M | `sha256sum` | ACC / DIAG 组与当晚 `ACC/SHA256.txt`、`DIAG/SHA256.txt` 逐行一致 | BLOCKED；不一致 → REJECT（疑似篡改 / 传输损坏） |
| `bag_digest` / `bag_digest_algo` | sha256 / 字符串 | M | 计算 | 同上 | BLOCKED |
| `recorder_host` | 主机名（M9 / 笔记本） | M | 记录表 | 与现场卡 §0a 分工一致 | BLOCKED |
| `rosbag2_storage` / `rosbag2_version` / `compression` | 字符串 / 整数 | M | `metadata.yaml` | — | BLOCKED |
| `start_bag_ns` / `end_bag_ns` / `duration_s` | 整数 ns / 秒 | M | `metadata.yaml` | `time_basis` 注明是录包机系统钟（`01-dataset-manifest.json` datasets[0].time_basis） | BLOCKED |
| `topics[]` | `{name, type, count, rate_hz}` | M | `metadata.yaml` | 必须含前雷达点云、前雷达 IMU、`/odom/mc_odom`；后雷达按 C 级 | BLOCKED（缺前雷达或里程） |
| `lidar_frame_loss` | `{expected, received, loss_pct, method}` | M | `lio_frame_match.py` + §3.4 传输快照 | 区分"源端缺失 / 传输丢失 / 录包丢失"三项分别报（开发指令 `:106`） | 缺 → 该组只能 DIAG |
| `valid_windows[]` | `[t0_bag_ns, t1_bag_ns, reason]` | M | D66 计算 | 断档 > 0.25 s（与 D63 站定证明一致）切窗 | BLOCKED |
| `control_owner_log` | 文件路径 + sha256 | M（L2） / C（L1） | 控制权监视（现场卡 §2） | 运动段内控制权必须全程在 Orin 或明确记录为遥控；变红的组作废 | L2 缺 → REJECT；L1 缺 → 不能证明"未被厂家遥控移动" → 该组 DIAG |
| `operator_notes_photo` | 记录表照片 sha256 | M | 现场 | 照片里的组号、起止时刻与 `bag_id` 一致 | BLOCKED |

### 2.B 地图身份（每张图一行；新图、旧图都要）

| 字段 | 类型 | 级别 | 来源 | 校验 | 缺项处理 |
|---|---|---|---|---|---|
| `map_key` | 字符串（例：`SD1203-1`、`MALL3-old`） | M | 登记 | 全局唯一 | BLOCKED |
| `map_version` | `map.json` 里的版本串 | M | 图目录 | 与站点库 `maps` 表同版本一致（R51.1 做法） | BLOCKED |
| `map_files[]` | `{name, bytes, sha256}` | M | `manifest.py` | 研究 / 开发 / 机器人三侧逐文件比 | BLOCKED |
| `map_digest` / `map_digest_algo` | sha256 / `d56-manifest-v1` 或 `d63-5file` 等 | M | 计算 | **不同算法的摘要不得互比**（§1 H-4） | BLOCKED |
| `map_hash_robot_side[]` | 机器人上该图 pcd / pgm 的 sha256 + 读取路径 + 时刻 | M（新图） / C（旧图：SD1203 待补） | 现场只读 | 与台式机副本完全一致 | 缺 → "机器人实际用的是哪份"= UNKNOWN，该图上的事件最多 DIAG |
| `map_build_source` | `live-kf` / `replay` / `bag:lidar` | M | `build.json` | `replay` 且早于 `955ce1ff` → 标"回放丢帧受影响"（`map-replay-defect-impact.md`） | BLOCKED |
| `site_building_id` | 建筑 / 楼层标签（人工确认） | M | D66 现场确认 | 同一建筑的不同图必须同标签 | BLOCKED；这是区分 `G-NEG` 与 `M-ID` 的唯一依据 |
| `frame_relation[]` | 与同楼已知图的刚体变换 `T(a←b)`、残差中位 / 最大、估计方法 | C（同楼有其它图时） | D66 / 研究线 | 方法写明（例：R51.1 由 11 个双方有效窗口估 `T(03←02) = (−7.85, −6.65, 90.3°)`） | UNKNOWN → 两图间不做位姿比较 |
| `pgm_pcd_consistency` | 偏移 x / y / yaw 与方法 | M（新图） | D66 / 开发 | 对应 RES-REQ 3 | 缺 → 二维核对相关指标 UNKNOWN |
| `map_in_use_intervals[]` | `[t0, t1, map_key]` | M | 站点库 `loc_episodes` / 代理日志 | 与 R51.1 做法相同 | BLOCKED（不知道当时用的是哪张图） |

### 2.C 机器人 / 传感器型号与安装

| 字段 | 级别 | 说明 / 校验 |
|---|---|---|
| `robot_id`（例：C40221）、`robot_model`（D1 Max）、`robot_fw` | M | 厂家固件版本（只读取得） |
| `lidar_front_model` / `serial` / `fw`、`lidar_rear_model` / `serial` / `fw` | M / C | 后雷达参与二维墙层时必填 |
| `lidar_mount_front`：`sensor_up`、`sensor_forward`、`sensor_in_base` | M | 取自本次所用 `frames.json`，并与 HALL-IN / SD1203 历史值比夹角（`map-replay-defect-impact.md` §2 的做法；> 1° 标注） |
| `imu_sources[]` | M | 至少注明前雷达 IMU；中心 IMU 历史上 0 条（`01-dataset-manifest.json` missing） |
| `mount_changed_since_last_cal` | M | 是 / 否 / 不知道；"不知道"→ 外参相关指标 UNKNOWN |
| `payload_config` | O | 上装改变遮挡 / 重心时填 |

### 2.D TF / 标定

| 字段 | 级别 | 说明 / 校验 |
|---|---|---|
| `lidars_json_sha256` + `calibrated_at` + `calib_frames` | M | 历史值：2026-10-08、326 帧（`p5-results.md:137`）；改过要写 |
| `T_front_rear` | C | 后雷达参与时必填 |
| `tf_static_snapshot` | M | 录包内 `/tf_static` 或外部导出，sha256 |
| `calib_status` | M | `unknown` / `provisional` / `calibrated`；**一天的数据不得自动升级为 calibrated**（开发指令 `:108`） |

### 2.E 版本

| 字段 | 级别 | 说明 |
|---|---|---|
| `robot_build`（例：build39 `7ef68c0e`）、`/opt/nexwar/current` 指向 | M | 现场卡 §0.10 收工前后各拍一次；两次不同要记录 |
| `superlio_config_sha256`、`agent_env_sha256`（只哈希不拷内容） | M | 同上 |
| `globalloc_blob` / `prior_verify_present` | M | build39：globalloc `8268c46e`、无 prior_verify；开发链 `d0dcb666`：globalloc `8d06b71d`、prior_verify `62ad0fc7`（`p6-prereg.md` §2 T0）。T0 必须分两列 |
| `site_server_version` | M | 站点库字段解释依赖它 |
| `shadow_u3_frozen`（若离线跑影子） | C | `6e456d62`，py 摘要 `15310a43a2ea9a29`（D63 文档 §1） |

### 2.F 时钟

| 字段 | 级别 | 说明 / 校验 |
|---|---|---|
| `clock_offsets[]`：`{pair, t_measured, offset_s, method}` | M | 现场卡 §3.1：开工 / 午饭后 / 收工三次；M9↔Orin、M9↔笔记本、笔记本↔站点 |
| `vendor_hdr_minus_bag_s` | M | 厂家报文头相对录包钟的偏差（12-03 包：报文头比录包钟慢 19 880 199 s，D63 文档 `:13`）。逐包重测，不沿用 |
| `site_minus_robot_s` | M | 站点事件时刻与机器人时刻之差（12-03：站点快 ≤ 0.6 s，D65 文档 `:79`）；用于把站点命令对到录包 |
| `clock_drift_s_per_h` | C | 三次测量间漂移 |
| `clock_jump_events[]` | M | 回拨 / 跳变（NTP 等）；有则跨跳变的窗口作废 |

### 2.G 事件 / 尝试身份（D63 共同身份）

| 字段 | 级别 | 说明 |
|---|---|---|
| `event_id` | M | **统计样本单位**（§4）；全局唯一；规则：`<日期>-<点位或段>-<事件类型>-<序号>` |
| `attempt_id` / `query_id` | M | 站点命令号（D65 `cid`）/ 离线查询号；一个 `event_id` 可含多个 `attempt_id`（重试），统计时按事件计 |
| `bag_id` / `map_digest` / `loc_session` / `src_epoch` / `src_seq` | M | RES-REQ 2；`src_seq` 是 `derived` 还是 `native` 必须注明（D65 §1：生产规则对上率 0.58%） |
| `capture_hdr_ns` / `capture_bag_ns` / `align_err_s` | M | 与 D63 相同口径（报文头精确对齐 ±2 ms 且唯一） |
| `trigger` | M | `find` / `manual_prior` / `reloc` / `map_activate` / `startup` |
| `prior_given` | C | 人给初值（含 z、姿态，H2 需要）；L1-A 给的是真值本身 → 见 §4.2 第 5 条 |
| `motion_proof` | M | 窗口、来源（`mc_odom` / KISS / Super-LIO）、最大位移、最大转角、最大断档；**至少两个独立来源**（§3.2 理由） |
| `production_outcome` / `production_why` | M | 代理日志原文；没有日志 → UNKNOWN（12-03 15:06 后日志缺失的先例） |

### 2.H 真值

| 字段 | 级别 | 说明 |
|---|---|---|
| `gt_id` | M | 标记点（P1–P8）或路线段编号 |
| `gt_level` | M | `GT-A` / `GT-B` / `GT-R`（§5.1） |
| `gt_xy_map` / `gt_yaw_map` | M（GT-A） | 地图系坐标与朝向 |
| `gt_raw_readings` | M | 量的是哪两面墙 / 柱、读数（可事后复算，现场卡 `:64`） |
| `gt_u_pos_m` / `gt_u_yaw_deg`（95%） | M | 按 §5.2 预算算，不能只抄"±3 cm / ±2°"的预期值 |
| `gt_align_method` | M | 机器人中线对十字朝向臂的方法、目测人、照片 sha256 |
| `gt_time_window` | M | 真值适用的时间窗（机器人站在该点的起止，`bag_ns`） |
| `gt_3d_feature` | O | 上方吊顶 / 悬挑 / 楼梯 / 坡（现场卡 §11） |

### 2.I 数据划分

| 字段 | 级别 | 说明 |
|---|---|---|
| `split` | M | `CAL` / `ACC` / `DIAG`，**按点位 / 路线段定，与第几次无关**（现场卡 `:91`） |
| `split_reason` | M | 例：`P2 ∈ P1–P4`、`L2-D 跨区闭环 = DIAG（X4）` |
| `cross_zone_flag` | M | 跨区段不录（X6）；录了的 → DIAG |
| `acc_sealed_sha_line` | M（ACC） | 当晚 `ACC/SHA256.txt` 对应行 |
| `acc_access_log[]` | M（ACC） | 谁、何时、为什么打开；冻结前出现任何读取 → 该 ACC 降 DIAG |
| `independence_group` | M | `{site_building_id, date, point_id}`，用于 §4 有效样本数 |

---

## 3. 收件判定规则：ACCEPT / ACCEPT_DIAG / REJECT / BLOCKED

### 3.1 规则（按顺序判，先命中先停）

| 编号 | 条件 | 结论 |
|---|---|---|
| I-1 | 原件哈希与当晚登记不一致，或原件被改动 | **REJECT**（保留，记事故） |
| I-2 | 任一 `M` 字段缺失 | **BLOCKED**（列出缺哪项；不猜、不补造） |
| I-3 | 运动段控制权不明，或变红（现场卡 §2） | **REJECT**（该组作废） |
| I-4 | 地图身份无法确定（`map_in_use_intervals` 或 `map_hash_robot_side` 缺） | **ACCEPT_DIAG** |
| I-5 | 时钟：三次钟差缺两次以上，或存在未解释的跳变 | 跨跳变的窗口作废；其余 **ACCEPT_DIAG**，直到补齐 |
| I-6 | 帧完整性：前雷达丢帧率超过现场卡 VIS-0 规则或彩排基线（12-03 笔记本 1.6%）明显 | **ACCEPT_DIAG**，丢帧分"源端 / 传输 / 录包"报 |
| I-7 | `split = ACC` 但 `acc_access_log` 早于冻结提交（§7） | **降为 DIAG** |
| I-8 | 跨区段、L2-D 闭环 | **DIAG**（现场卡 X4 / X6） |
| I-9 | `gt_level ≠ GT-A`，或 `gt_u_*` 超过 §6 的上限 | 该事件对绝对误差 / FAR / FRR **不可判定**（`GT_INSUFFICIENT`）；仍可作相对量（重复性、漂移） |
| I-10 | 以上都不命中 | **ACCEPT**（按 `split` 进 CAL 或 ACC） |

### 3.2 运动证明为什么要两个来源（本次元数据发现）

- D65 的 11 次尝试，`/odom/mc_odom` 的 `max_move_m` **全部恰好是 0.0**，转角 0.08–0.19°（`d65-runs/poc-attempts/attempts.jsonl`）。厂家里程在站立时是否根本不积分位移，**UNKNOWN**。
- D63 `r2` 中 ROUTE2-static q3：`mc_odom` 1 s 内 0.236 m / 10.67°（`d63-runs/r2/summary.json`），研究线 KISS 里程同一时刻 [t−1, t] 是 0.111 m / 9.32°（本次复算，见 R72 §3）。两种里程在平移上差一倍。
- 所以"站定"只用一个来源不可靠：至少 `mc_odom` + 一个激光里程（KISS 或 Super-LIO），两者都满足才判"站定"，任一不满足判 `moving`，任一缺失判 `motion_unknown`。

### 3.3 不可判定原因（枚举，报告里必须逐项计数）

`NO_GT`、`GT_INSUFFICIENT`（不确定度超限）、`GT_TIME_MISMATCH`（不在真值时间窗内）、`MOVING`、`MOTION_UNKNOWN`、`CLOCK_UNALIGNED`、`MAP_ID_UNKNOWN`、`MAP_ID_MISMATCH`（请求的摘要与当时在用的不一致）、`FRAME_UNKNOWN`（两图坐标关系未知）、`CONTROL_UNKNOWN`、`SOURCE_MISSING`（源端缺帧）、`TRANSFER_LOSS`、`NO_PRODUCTION_LOG`、`LEAKED_ACC`、`SUPERSEDED`（算的时候换图 / 换会话，D63 口径）、`TIMEOUT`、`OTHER(<文字>)`。

---

## 4. 独立性与样本单位

### 4.1 单位定义

| 层级 | 定义 | 能不能做统计推断 |
|---|---|---|
| 帧 / 位姿输出 | 一次 Super-LIO 输出、一帧扫描 | 不能。只用于描述（抖动、时延） |
| 查询 | 离线从录包取出的一个时刻 | 不能直接推断；同一静止段的多个查询高度相关 |
| **事件（`event_id`）** | 一次独立触发的定位尝试：机器人到达 / 被放到一个点位，触发一次找位置 / 设位置 / 重定位，直到收敛、拒绝或超时 | **可以**，但前提是 §4.2 的独立条件 |
| 点位 / 路段 | 同一标记点上的全部事件 | 用于聚类稳健性（按点位的聚类计数） |
| 场地 / 日期 | `site_building_id × date` | 外推到"别的场地"的唯一依据；同场同天的 ACC 只是"同场留出"（现场卡 `:73`、`:93`） |

### 4.2 事件独立的条件（全部满足才计为独立事件）

1. 两次事件之间机器人**重新进入**该点位（离开 ≥ 3 m 再回来，或抬起重放），或者初值条件不同（L1-B 不同偏差）。同一次静止 60 s 内连续触发多次 → 同一事件，只算第一次（其余作重复性描述）。
2. 状态被重置：新 `loc_session`，或前一事件的结果已经作废。
3. 不共享"被测结果"：后一次的初值不来自前一次被测算法的输出。
4. 真值独立重新对准（每次重新对十字）；同一次对准下的多次触发共享真值误差，不独立。
5. **L1-A 用真值作为"设位置"的初值**（现场卡 `:178`）：这测的是"给了正确初值后跟踪 / 收敛的误差"，**不能**用来估计全局找位置的召回或 FAR；全局找位置的独立证据只能来自不给初值的 `find`、L1-B 偏差初值、L1-C 相似环境，以及离线影子（U3 不读初值）。
6. 有效样本数报两个：`N_events`（满足 1–4）和 `N_clusters`（按点位聚类数）。只有 `N_clusters ≥ 5` 时才报上界；否则只报计数（PROVISIONAL 口径，CAL 冻结时由所有者确认）。

### 4.3 负例分类：地理负例与地图身份负例

| 类 | 定义 | 构造真值 | 统计归属 |
|---|---|---|---|
| `G-NEG` 地理负例 | 机器人所在建筑 ≠ 地图所覆盖的建筑（`site_building_id` 不同），且无刚体变换可以把查询映射到地图（残差检验失败） | 构造真值：任何接受都是错误接受 | 计入"错图 FAR"；独立单位 = **(查询建筑, 地图建筑) 有序对**，不是查询数 |
| `M-ID` 地图身份负例 | 同一建筑，但地图版本 / 建图会话 / 坐标系不同（例：MALL3 与 `1120/mapkf/out`，SD1202 与 SD1203） | 不是"位置错"；接受后位姿可能在另一坐标系下是对的 | 只计入"地图身份 / 版本校验"指标（是否在请求摘要不符时拒绝、是否需要坐标换算）；**不计入错图 FAR** |
| `INVALID` | 原登记为错图、事后发现同楼 | — | 原样保留、标 INVALID，不删（R62wm 先例） |

**本次元数据发现（支持这条区分）**：D63 `r1/summary.json` 的 `wrong_map` 指向 `…/1120/mapkf/out`（摘要 `382aea53…`），U3 **接受**：内点率 0.915、歧义比 0.531、位姿 (0.02, −0.15, 4.2°)；同一查询在正确图上是 (−0.06, −0.18, 3.3°)、0.922 / 0.52。两张图坐标几乎重合。`r2` 才换成广场图（`plaza-c40221-v2`，拒绝，0.312）。D63 文档只报了 `r2`，并称"r1、r2 同参数"（D63 文档 `:40`）；实际两次的错图不同。这个 `r1` 结果**不是**错误接受，而是 `M-ID` 样本。

### 4.4 历史划分标签的降级

| 历史标签（`01-dataset-manifest.json`） | 问题 | 新口径 |
|---|---|---|
| CAL：C40221-1120-FOV / NARROW / PATROL3 | 与 1105 VALIDATION 同在 MALL3 楼；无外部真值（`GT-NONE-LOCAL`） | 历史 proxy / DIAG，不作新 CAL |
| VALIDATION：C40221-1105-* | 同上；ROUTE2 还是第 1 阶段调参站点（`p0-results.md` §0 第 5 条） | 历史 proxy；ROUTE2 永久 DEV |
| ACCEPTANCE：空 | `ACCEPTANCE_note` 建议 12-07 | 12-07 ACC 只是同场留出；跨场地 / 跨日独立集另需（门槛 29） |

---

## 5. 真值来源与不确定度

### 5.1 真值等级

| 等级 | 来源 | 能算什么 |
|---|---|---|
| `GT-A` | 地面胶带十字 + 激光测距到两面可在点云图中辨认的墙 / 柱，换算地图坐标；朝向由十字朝向臂 + 机身中线目测对线（现场卡 §1） | 绝对位置误差、朝向误差、FAR、FRR、召回 |
| `GT-B` | 卷尺量相邻标记点距离；原地转圈对胶带线 | 里程比例误差、朝向漂移；**不能**算绝对定位误差 |
| `GT-R`（禁止作真值） | 被测算法输出、U3、KISS、GICP 参考窗口（`ref_build.py`）、生产 `pose_track`、Super-LIO / MOLA 轨迹、建图首尾差、代理"可信时间"（`01-dataset-manifest.json` `GT-NOT-INDEPENDENT`） | 只作 proxy 列，标"非真值"，不进 FAR / FRR 分子分母 |

注意：`GT-A` 的"地图坐标"本身依赖地图墙面在点云里的位置，所以它是"相对于这张图"的真值；换图（`M-ID`）时必须重新量或给出 `frame_relation`。

### 5.2 不确定度预算（PROVISIONAL，现场实测后替换）

每个 `GT-A` 点按分量列出，合成取平方和开方，报 95%（k = 2）：

| 分量 | 符号 | 暂定 1σ | 依据 / 怎么实测 |
|---|---|---|---|
| 测距读数 | σ_r | 0.01 m | 测距仪标称；同点重复量 3 次取离散 |
| 墙面在地图中的位置（墙厚、栅格 / 点云化） | σ_w | 0.03 m | R63 干净场景墙点与图墙系统差 5–7 cm（`p6-results.md:102`）；按 CAL 上同墙多点拟合残差实测 |
| 两墙不垂直 / 选错墙 | σ_g | 0.01 m | 记录量的是哪两面墙；事后在点云里复算夹角 |
| 机器人中心对十字 | σ_c | 0.02 m | 照片复核；重复对准 3 次 |
| 朝向对线 | σ_θ | 1.0°（现场卡标称 ±2° 视作 2σ） | 重复对线离散 |
| 时间对齐（静止时） | v·Δt | ≈ 0 | 仅静止事件；运动事件不进绝对误差统计 |

暂定合成：U_pos(95%) ≈ 2·√(0.01² + 0.03² + 0.01² + 0.02²) ≈ **0.08 m**；U_yaw(95%) ≈ **2.0°**（σ_θ 为主）。每个点按实测重算，写入 `gt_u_pos_m` / `gt_u_yaw_deg`。

---

## 6. 误差容限、灰区与判定（PROVISIONAL，未标定）

### 6.1 暂定阈值

| 维度 | 正确上限 T_ok | 错误下限 T_bad | 远错（单列） | 理由（全部是暂定，非标定） |
|---|---|---|---|---|
| 位置 | 0.30 m | 1.00 m | > 2.0 m | R53 对比口径 0.5 m（`p5-results.md` R53）；Super-LIO 重定位要"远小于 1 m"的种子（R53：3 m / 15° 不收敛）；R51 远误接受口径 > 2 m |
| 朝向 | 5° | 15° | > 45° | R53 对比口径 5°；R53 收敛试验 15° 已失败；H2 人给错 94°（D65 §2.1） |

### 6.2 四档判定（位置、朝向**各自**判）

设误差 e，真值不确定度 U（95%）：

| 档 | 条件 | 统计去向 |
|---|---|---|
| 正确 | e + U ≤ T_ok | 正确接受 / 正确拒绝分母 |
| 错误 | e − U > T_bad | 若被接受 → FAR 分子 |
| 灰区 | 其余 | 单列计数，不进 FAR 分子，也不算正确；报告必须同时给"灰区全算错"的敏感性结果 |
| 不可判定 | §3.3 任一原因，或 U > T_ok / 2（位置 U > 0.15 m，朝向 U > 2.5°） | 单列，按原因计数 |

事件整体结论：位置、朝向**任一**为"错误"即事件为错误；两者都"正确"才为正确；其余为灰区或不可判定。但报告中位置、朝向的分布与计数**分别**列出。

### 6.3 冻结要求

- 上述 T_ok / T_bad / U 上限在 CAL 冻结提交中由所有者确认（可改，但必须在看 ACC 之前改）。
- 冻结后不能根据 ACC 结果回调；要改只能写带时间的勘误，且被改动影响的 ACC 结论降为 PROVISIONAL。

---

## 7. CAL / ACC / DIAG 冻结流程

| 步骤 | 时间点 | 谁 | 冻结什么 | 产物 |
|---|---|---|---|---|
| F0 | 现场每组 PASS 后立即 | 现场人员 | ACC / DIAG 录包逐文件 sha256 | `ACC/SHA256.txt`、`DIAG/SHA256.txt`（现场卡 §5 `:167`） |
| F1 | 当晚拉回台式机后 | D66 | 原件复核：与 F0 逐行一致；全部组的 §2 字段表 | `intake-manifest-<日期>.json` + sha256；提交到开发分支，记 SHA |
| F2 | F1 之后 | 研究线（只读回执） | 用同一 `manifest.py` 逐文件复算 F1；回执列完整摘要 | `res-intake-receipt-<日期>.json`（研究分支提交） |
| F3 | 只用 CAL | 研究线 / D66 | 候选选择、规则族中的阈值（R62 §1 程序）、§6 的容限与 U 上限 | **预注册追加**（研究分支提交 SHA）：写明规则、阈值、统计口径、ACC 判据 |
| F4 | F3 提交后、ACC 解封前 | 所有者 | 批准 F3；确认 ACC 访问日志为空 | 批准记录（引用 F3 SHA） |
| F5 | F4 之后，一次性 | 研究线 / D66 | 在 ACC 上运行冻结版本；结果原样提交 | ACC 报告（引用 F1/F3/F4 SHA） |
| F6 | 任意时刻发现泄漏 | 发现者 | 被污染的 ACC 组降 DIAG；记录事故 | 勘误条目 |

**ACC 封存规则**：F4 之前，ACC 目录只允许哈希校验，不允许解包、可视化、回放；`acc_access_log` 记录每一次读取。哈希校验本身不算读取。

**DIAG**：可以随时看，但其结果不能进验收结论、不能用来定阈值（现场卡 X4）。

---

## 8. 统计报告口径（位置 / 朝向分开）

### 8.1 指标定义

| 指标 | 分子 / 分母 | 单位 | 说明 |
|---|---|---|---|
| FAR（错误接受率） | 被接受且判"错误"的事件 / 合格事件（有 GT-A、非不可判定） | 事件 | 目标 0；灰区另报 |
| 错图 FAR（`G-NEG`） | 被接受的地理负例 / 地理负例 | **(查询建筑, 地图建筑) 对**为独立单位；查询数只描述 | `M-ID` 不进此项 |
| FRR（错误拒绝率） | 判"正确"可得（真值位置在图覆盖内）但被拒绝或超时的事件 / 同分母 | 事件 | 超时单列为 `TIMEOUT` 再并入 |
| 召回（候选充分性） | 真值位置（T_ok 内）出现在候选 top-K 的事件 / 合格事件 | 事件 | 与接受与否无关；K 写明（例：K = 1, 3, 12） |
| 误差 P50 / P95 / 最大 | 正确接受事件的位置误差、朝向误差 | 事件 | N < 20 时**不报 P95**，只报全部值或最大值 |
| 恢复时间 | 触发 → 进入可信状态 | 事件 | 超时或从未恢复 = 右删失；报中位、P90 和删失数；不得丢删失样本 |
| 可用率 | 可信时长 / 合格时长（排除控制权不明、录包断档） | 时间 | 时间加权，单列"不可判定时长" |
| 计算时间 | 每次尝试墙钟 / CPU | 事件 | 台式机数字只作相对比较，不外推 Orin |

### 8.2 0 / N 与上界

- 单侧 95% Clopper–Pearson 上界：x = 0 时 **p_U = 1 − 0.05^(1/N)**（≈ 3/N）；x > 0 时 p_U = Beta⁻¹(0.95; x + 1, N − x)。
- 参考值：

| N（独立事件） | 5 | 10 | 20 | 30 | 50 | 59 | 100 | 300 |
|---|---|---|---|---|---|---|---|---|
| 0 / N 上界 | 45.1% | 25.9% | 13.9% | 9.5% | 5.8% | 4.95% | 2.95% | 0.99% |

  例：x = 1 / 50 → 9.1%；2 / 50 → 12.1%。
- 只在满足 §4.2 条件的事件上计算；`N_clusters < 5` 只报计数、不报上界。
- **R62 错图 L 形式 0 / 105**：105 是查询数，场地组合只有 3 个方向（`p6-results.md:211`），不能写成"0 / 105，上界 2.8%"。新数据上同样按建筑对计数。

### 8.3 报告模板（D66 / 研究线共用）

```
# <日期> 现场数据 <CAL|ACC|DIAG> 定位报告（PROVISIONAL / 冻结 SHA: F1=…, F3=…, F4=…）

## 1. 版本与身份
- robot_build / globalloc_blob / prior_verify_present / superlio_config_sha256
- 地图：map_key, map_version, map_digest(algo), map_hash_robot_side, site_building_id
- 收件清单 intake-manifest sha256；研究回执 sha256

## 2. 数据完整性
| bag_id | split | 时长 | 前雷达丢帧(源/传输/录包) | 有效窗口数 | 控制权 | 钟差(3次) | 判定(ACCEPT/DIAG/REJECT/BLOCKED) |

## 3. 样本与独立性
- N_events / N_clusters / N_sites / N_days；不可判定按原因计数（§3.3 枚举）

## 4. 结果（位置、朝向分开）
| 臂 | N | 正确接受 | 错误接受 x/N (95%上界) | 灰区 | FRR | 召回@K | 位置误差 P50/P95/max | 朝向误差 P50/P95/max | 恢复时间 中位/P90/删失 | 计算时间 |
- 灰区全算错误的敏感性结果
- 错图：G-NEG（建筑对计数）与 M-ID（地图身份校验）分开两表

## 5. proxy 列（非真值）
- 生产 pose_track / U3 / KISS 的一致性，仅描述

## 6. 失败、阻塞、勘误
- 确认 / 假设 / 未知 三栏

## 7. 不能下的结论
- 同场留出 ≠ 跨场地；一天数据 ≠ calibrated；离线 ≠ FIELD_VERIFIED
```

---

## 9. 不做 / 禁止

- 新现场数据未到：本文件只是准备，**不制造数据、不预填结果**。
- 不用被测算法、U3、KISS、生产轨迹、GICP 自证真值。
- 不把连续帧、同一静止段多次输出当独立样本。
- 不把 R62 L 形式错图 0 / 105 当 105 个独立地理样本。
- 不把同楼不同图（`M-ID`）计入错图 FAR。
- 不改 12-03 旧证据；不改生产阈值（0.55、0.4、U3 冻结 0.7 / 0.9、MapFit 原值）。
- 不打印、不收集任何口令类字段。

## 10. 给 D66 的待确认项

1. `site_building_id`：1120 场地是否就是 MALL3（RES-REQ 3），以及 12-07 场地的建筑标签。
2. SD1203 机器人侧 `superlio_map.pcd` / `floor.pgm` 的完整 sha256（RES-REQ 4）。
3. 地图摘要算法统一（或至少每个摘要都带 `map_digest_algo`）。
4. `mc_odom` 在站立时是否积分位移（§3.2）；若不积分，站定证明必须加激光里程。
5. §6 暂定容限与 §5.2 不确定度预算的现场实测替换值，在 F3 前由所有者确认。
