# B10 可观测性与部署：独立审计

- 审计对象：worktree `navigation_research`，提交 `61adc848`（分支 `research/navigation-benchmark`）
- 日期：2026-12-05；方式：只读代码、配置、文档和 git 历史。没有跑 ROS、构建或全量测试。
- 只跑过三项轻量检查：
  1. `tools/import_provenance.py`：用本 worktree 的 `.venv` 起子进程，输出「ok：子进程加载的都是本检出」。
  2. 列出 `tools/loc_baseline.py` 里登记的合成用例（只 import，不运行）。
  3. 在 scratchpad 里用 `nexwar_evidence_collect.sh` 的打码正则处理样例 JSON，复现了脱敏漏洞（见 §8 R3）。
- 依据：规范 `docs/自主导航能力规范-V0.1.md` §7、§8、§12 P0-B。
- 状态取值：
  - **代码**：有实现
  - **单测**：有自动测试
  - **现场使用过**：有文档或数据证明在真机或现场用过
  - **缺失**：没有实现

---

## 1. B10 子项总表

| # | 子项 | 状态 | 证据 | 缺口 |
|---|---|---|---|---|
| 1 | 统一日志格式（ISO 时间 + 时区、`[req/robot/task/pt/map/cmd]` 编号、按天切、90 天、总量上限、后台队列不阻塞） | 代码 + 单测 + 现场使用过 | `packages/contract/src/nexwar_contract/logsetup.py`；`test_logsetup.py` | 机器人代理调用 `logsetup.setup(name="agent", log_dir=None, …)`（`robot-agent/.../main.py:1121`），**只写 stderr**，也就是只进 journald，机器人上没有自己的按天日志文件。另外 `logsetup.py` 的 docstring 写「默认 30 天」，与 `KEEP_DAYS=90` 不一致（小问题） |
| 2 | 机器人 journal 落盘 | 代码 + 部署测试；现场**失败过** | build 39 的 `deploy/install.sh:612-621` 已经写 `/etc/systemd/journald.conf.d/nexwar.conf`（`Storage=persistent`、500M、14 天），用 `git show 7ef68c0e:deploy/install.sh` 核过。12-05 另备 `deploy/journald/90-nexwar-persistent.conf`（2G、30 天、`SystemKeepFree=8G`），还没装 | ① 12-03 当天 Orin journal 一行都没有（H1–H5 §0.1），而 11-20、11-25、12-02、12-04 的文件都在，所以「journald 不落盘」这个诊断和代码对不上，根因没有查清（候选：开机钟是 1970 年；盘满时 journald 自己裁掉文件）。② 两份 drop-in 按文件名排序，`nexwar.conf` 排在 `90-…` 之后，会覆盖它的 `SystemMaxUse`/`MaxRetentionSec`（见 §8 R9）。③ 盘用到 99% 时 `SystemKeepFree=8G` 意味着几乎不留日志 |
| 3 | 机器人日志传到站点（`logship`：每 5 分钟按 journal 游标收一次，打码 + gzip 后经发件箱 mTLS 上传，断网先攒在本机，最多 300 MB） | 代码 + 单测 + 现场使用过 | `robot-agent/.../logship.py`、`main.py:955-971`；`test_logship.py`；12-03 站点收到三批 robot-logs | 12-03 **15:06 之后没有批次**（H1–H5 §0.1、§0.6），机器人回网后也没补上。按设计，断网期间的批次应攒在 `outbox/logs` 里、回网后补传，现场没有补到，原因没查（疑似，见 §8 S1）。另外最长有 5 分钟窗口没收；断电时最后一批会丢 |
| 4 | 任务中每 5 秒记一行位置（坐标、地图、可信与否、质量） | 代码；现场是否有效未核实 | `runtime.py:4060` `_maybe_pose_log`，`POSE_LOG_MS=5000` | 只在有任务时记，只进 journal；journal 丢了这一行也就没了 |
| 5 | 事件簿（`(boot_id, seq)`，落盘，断线补发，跨 boot 补发） | 代码 + 单测 + 现场使用过 | `events.py`；站点 `events` 表，12-03 时间线就是靠它拼出来的 | 事件种类以任务、地图、定位异常（`loc_not_found`、`loc_wrong_solution`、`loc_conflict_resolved`）为主。**没有**定位状态机每次转换的结构化记录（V0.2 设计 §「Localization Diagnostics」写了环形缓冲加转换记录，代码里搜不到），也没有许可撤销、恢复决策这类事件 |
| 6 | 站点诊断包（`GET /api/support-bundle`，`site/ robots/ records/ clients/ host/`） | 代码 + 单测 + 现场使用过 | `site-node/.../health.py:554`；12-04 现场导出过 | 需要管理员密码；内容只覆盖站点在线期间收到的东西 |
| 7 | 故障时间线（站点 `site_events`、`loc_history`、`pose_track`、`commands`） | 代码 + 单测 + 现场使用过 | `loc_history.py`、`pose_track.py`；H1–H5 §0.2 的时间线就是从 `site.db` 手工拼的 | 没有自动出时间线的工具；钟差靠 `events.stamp` 对 `received_at` 事后推算（H1–H5 §0.3）；定位不可信那段 `pose_track` 不记位置 |
| 8 | 一条命令出 §7 证据包（`tools/nexwar_evidence.py collect/verify`） | 代码 + 单测（`tests/test_evidence.py` 12 条）；**现场没用过** | `f9559607` 提交；仓库、`runs/` 和文档里都找不到任何一次产出（没有 manifest）。12-03、12-04 的证据都是手工取的（H1–H5 §0.6） | 覆盖缺口见 §2；字段级缺陷见 §8 R3–R5、R10、R12 |
| 9 | 时钟偏差记录 | 代码 + 单测；现场是另一套工具在用 | 证据工具：每台机器量 3 次 `date`，取往返最短那次，写进 `manifest.clocks`。`field_control_watch.py`：厂家板钟差。现场卡 §3.1：开工、午饭后、收工各量一次 | 证据工具量的是**采集那一刻**的钟差，不是出事那一刻的。厂家板（慢约 230 天）不在证据工具的采集范围里。机器人开机时钟是 1970 年，之后跳变那段没有记录 |
| 10 | 缺失项报告 | 代码 + 单测 | `missing[]`、`complete`，不齐时退出码 2 | 某个服务在时间窗里**一条日志都没有**不会记为缺失：journalctl 往 stdout 打 `-- No entries --`，文件不是空的，`run()` 就不报（§8 R4）。12-03 正是这种情况，工具会把它当成「齐了」 |
| 11 | 脱敏 | 代码 + 单测；**有漏洞** | 在机器人上用 sed 打码；`FORBIDDEN_PARTS` 兜底；单测只用了字符串型的值 | RTSP 地址里带的口令（`/etc/nexwar/cameras.json`）、数值型的 PIN 不会被打码。已在 scratchpad 复现（§8 R3）。现场卡里的 `field_transport_snapshot.sh` 对 rtsp 做了打码，证据工具没做 |
| 12 | 巡逻黑匣子（循环录 + 出事冻结 + Orin 开销实测） | **缺失** | 搜 `黑匣子`、`blackbox`、`snapshot`、`max-bag-duration`、`PRE_S`、`mark_issue`，只在设计文档里出现；进度评估也标 🔴 | 见 §3 |
| 13 | 定位与许可统计（`loc_stats`，每 60 秒一条事件） | 代码 + 单测 | `loc_stats.py` | 只有计数和不签原因的分类；没有现场数据 |
| 14 | 规划路径上报（`nav_report`，抽稀到 ≤64 点，进遥测） | 代码 + 单测 | `nav_report.py` | 只给站点实时画；站点不落库（`pose_track` 只记位姿）。事后拿不回全局路径 |
| 15 | 现场每组检查（话题、频率、断档、控制权）和传输完整性快照 | 代码 + 单测；准备 12-07 首次使用 | `field_run_check.py`、`field_control_watch.py`、`field_transport_snapshot.sh/delta.py`、`lio_frame_match.py`；`test_field_tools.py`、`test_field_transport.py` | 只覆盖笔记本录包这一条链；结果不进证据包的 manifest |
| 16 | 版本指纹（`release.json` 的 `content_sha256`；发行闸 `gate.json` 对提交和指纹；装的时候 `verify_package`、切换前 `verify_slot`） | 代码 + 单测 + 现场使用过（装包） | `engine/release.py:203-299`、`tools/make_release.py:155-195`、`release.yml` | build 39 槽里 **VERSION 文件不存在**（H1–H5 §0.1）；证据工具只拷 `VERSION*`/`BUILD*`，**不拷 `release.json`**（collect.sh:50）。运行中不会周期性复核指纹，只在 precheck、activate 时核。Super-LIO 二进制和参数没有进入指纹体系（H1–H5 §1「部署版本没核」） |
| 17 | 配置一致性（能力里的 `running_config`：地图、区域摘要；站点对不上就不派任务） | 代码 + 单测 | `runtime.py:1249-1273`；`docs/版本兼容与升级顺序.md` | 只管地图和区域。运行参数（`/etc/nexwar/env` 开关、Super-LIO yaml、Nav2 params、外参、标定）没有摘要；证据包拷的是**采集时**的配置，不是出事时的 |
| 18 | 双槽升级 / 回滚 / 开机守卫自动回退 | 代码 + 单测 + 现场使用过 | `engine/release.py`（`pending.json`、`previous.json`）、`release_ops.py`、`nexwar_agent.service` 的 `ExecStartPre … boot-guard`；代码注释记了 11-20 C40221 现场「退」错槽，后来改成 `previous.json` | 修好之后有没有在现场再走过一遍回滚，没有记录。12-05 的上机预案「只准备、未执行」 |
| 19 | 上机前只读检查、备份、磁盘盘点 | 代码；**没有测试**；没用过 | `tools/robot_preflight.sh`、`robot_backup_pull.sh`、`robot_disk_inventory.sh`（`tests/` 里搜不到引用） | preflight 打出来的命令依赖 `nexwar_patrol.cli` 和 `/opt/nexwar/current/venv`，没验证过 |
| 20 | 正式发行（离线签名、发行闸、指纹比对） | 代码 + 单测 | `make_release.py`、`test_make_release.py` | 手册里还有旧名 `d1max_patrol.cli`、`d1max_contract/product.py`（`docs/正式发行手册.md:22,97`）。`版本兼容与升级顺序.md` 也到处是 `d1max-*` 旧名，照抄会失败 |
| 21 | CI-1（状态机、合成故障、接口，每个 PR 跑） | 代码 + 在 CI 中 | `ci.yml` 的 py-contract/agent/site/core；`tests/test_loc_baseline.py` 16 个合成用例当前都登记为 PASS | 见 §5 |
| 22 | CI-2（小型固定真实录包，`replay.py`） | **缺失**（工具有，没接进 CI） | `tools/loc_baseline.py` 的 `chain` 用例只在台式机上手工跑；`loc_baseline_cases.json` 用的是绝对路径 `/home/liang/...` | 见 §5 |
| 23 | CI-3（全量录包库，定期或手动） | **缺失** | 没有定时或带录包库的 workflow | — |
| 24 | 子进程源码版本检查 | 代码 + 单测 + 在 CI 中 | 根目录 `conftest.py` 加 `tools/import_provenance.py`；`test_import_provenance.py` | 见 §5.5 |
| 25 | 已知失败标 strict xfail（W00c1） | 代码；PR 上**实际不生效** | `site-node/tests/test_site_acceptance.py:160` | 见 §5.4 |
| 26 | 站点部署（`install-site.sh`，chrony 给机器人对时，诊断包） | 代码 + 部署测试 + 现场使用过 | `deploy/site/install-site.sh:81-101`；现场站点跑在笔记本上 | — |
| 27 | 时间同步（机器人 timesyncd/chrony 对站点；开机钟不对就等；站点估钟差，>2 s 报警，>30 s 不派任务） | 代码 + 单测 + 现场使用过 | `deploy/nexwar_timesync_conf`、`nexwar_wait_clock`、`site-node/.../clockskew.py` | 12-03 推算机器人比站点慢 0.60–0.82 s（H1–H5 §0.3），比「局域网毫秒级」差两到三个数量级，但没到 2 s 报警线（疑似，见 §8 S2）；厂家板不对时 |
| 28 | 长跑测试（仿真站点 72 h） | 代码 + 单测 | `tools/soak.py`、`test_soak.py` | 只在仿真里跑；规范 §9 的 72 h 真机运行没有数据 |

---

## 2. 证据包工具和规范 §7 目录逐项对照

工具：`tools/nexwar_evidence.py` 加上 `tools/nexwar_evidence_collect.sh`，后者在机器人、站点、笔记本上各跑一遍。

| §7 目录或文件 | 规范要求 | 工具实际收什么 | 覆盖 | 缺口 |
|---|---|---|---|---|
| `raw_bags/` | 雷达、IMU、里程、定位输出、运动指令、TF | `raw_bags/<role>/bags.tsv`（只扫 `/var/lib/nexwar/agent/mapbags` 和 `outbox/bags`）加各包的 `metadata.yaml`；`--bags copy` 时 rsync 拷**机器人**上的这些包（限速、断点续传） | 部分 | ① 只认建图录包的目录。`record_bag.sh` 默认写 `~/nexwar_bags`，现场卡把录包放在笔记本上，12-03 那个 88 GB 手工录包也不在扫描目录里，这三类都收不到。② 巡逻期间根本没有录包（§3），所以多数故障时这一项是空的 |
| `maps/` | 原始地图、定位地图、build.json、建图轨迹 | 机器人：`agent/maps` 下的 json、yaml、pgm、pbm、txt（每个 <64 MB；`--maps full` 再加 pcd）；站点：build/coverage/frames/manifest/geo.json | 大体覆盖 | 建图轨迹只有写进 json 的部分才有；站点侧不拷 pcd、pgm |
| `logs/` | 机器人、代理、站点、笔记本日志 | 每台机器按自己的钟取 `journalctl -u <unit>`（机器人 9 个单元，再加 ssh、chrony、timesyncd、wg、tailscaled、NM、wpa）、内核日志、`--list-boots`；站点诊断包 `logs/site/support-bundle.tar.gz` | 部分 | ① 时间窗里 0 条日志不报缺（R4）。② journal 已经丢了的，工具也取不回来（12-03 就是）。③ 厂家板 `/userdata/log/robot-launch-log-*`、`field_control_watch` 的 `ctl-*.jsonl`、现场实时拉下来的 `orin-*.log` 都不收 |
| `config/` | 运行参数、阈值、标定、TF | `/etc/nexwar/*.json\|*.yaml\|env`、`/etc/nexwar_ops.json`、`/tmp\|/run/nexwar_localizer/*.yaml`、`agent/*.json` 状态、站点 `site.json/settings.json` | 部分 | 拷的是采集那一刻的文件，不是出事时的；没有 Nav2 params，没有 Super-LIO 安装目录里的参数；TF 只能从地图或 frames 间接拿；`cameras.json` 会把口令一起带进来（R3） |
| `versions/` | git 提交、SDK、固件、软件与依赖版本 | `readlink /opt/nexwar/current`（槽名里有提交号）、`superlio/current`、`VERSION*`/`BUILD*`、`dpkg-query ros-humble-* mosquitto* tailscale*`、uname、units、systemctl show | 部分 | **不拷 `release.json`**，所以没有 `content_sha256`；build 39 上 VERSION 不存在；没有 SDK、厂家固件版本；没有 venv 的 pip 依赖清单；没有 Super-LIO 二进制哈希；没有笔记本或工具自己的 git 提交 |
| `network/` | 掉线、延迟、连接与重连 | `ip -s addr`、`ip route`、`iw wlan0 link`、`tailscale status/netcheck`、`nmcli`（都是快照）；NM、wpa、tailscaled 的 journal 进了 `logs/` | 弱 | 没有延迟或丢包的时间序列，没有断线时刻表。站点的上线、离线事件只在诊断包里有，不在这里 |
| `ground_truth/` | 人工参考点、已知位姿、现场视频 | 只建空目录和 README | 骨架 | 全靠人往里放；不核格式 |
| `events.json` | 故障时间、现象、操作员动作 | `--events` 给了就拷，没给就建模板并记缺 | 骨架 | 不和站点 `site_events` 或 commands 合并，不自动生成 |
| `manifest.json` | 文件清单、校验值、时间基准、缺失项 | 每个文件的路径、字节数、sha256；`window`（笔记本钟）；`clocks`；`missing`；`complete`；`dropped_for_safety`；`redaction` 说明；`args` | 覆盖 | `verify` 用 `read_bytes()` 一次把整个文件读进内存，大录包会撑爆内存（R10）；钟差是采集时的值 |
| 三条硬要求：钟对齐 | 三处设备 | 机器人、站点、笔记本 | 部分 | 厂家板不在范围内；没有出事时刻的钟差 |
| 三条硬要求：采集失败要报 | — | 有 | 部分 | R4 |
| 三条硬要求：不影响控制、不带密码 | nice/ionice、只读 | 有 nice/ionice、只读 | 部分 | 打包前先在机器人的 `${TMPDIR:-/tmp}` 里落一份（collect.sh:9）；Orin 盘 99% 时，`--maps full` 可能把盘写满（R12，疑似影响定位器和数据库写盘）；脱敏有漏洞（R3） |

**结论**：§12 P0-B 第一项「一条命令生成 §7 证据包（含 manifest、时钟偏差、缺失项、脱敏）」的骨架齐了，单测覆盖了主路径。但证据包里最要紧的 `raw_bags` 和 `logs` 两项，正是现在系统最拿不到的东西；工具也从来没有在现场跑过。现阶段不能把这一项算作「做完」。

---

## 3. 巡逻黑匣子

**结论：不存在。** 全库搜不到任何循环录包、出事冻结、「标记问题」、`PRE_S/POST_S` 的实现。`docs/定位架构-详细设计-V0.2.md` 第 47、602 行写了「故障触发冻结」，没有落成代码。

巡逻期间现有的「记录」：

| 机制 | 内容 | 循环？ | 出事冻结？ | 出处 |
|---|---|---|---|---|
| 相机录像 `recording.py` | 每路相机用 ffmpeg 一分钟切一段，传到站点后删本机；超配额删最旧的 | 只是按配额删最旧，不是 ring buffer | 否 | 只有画面，不是传感器原始数据 |
| 建图录包 `src/nexwar_patrol/app/mapping.py:85-90` | `/front_lidar /rear_lidar /front_lidar/imu /rear_lidar/imu /tf /tf_static /odom/mc_odom /odom/current_pose`，可选 Super-LIO 位姿；mcap，2 GiB 分片 | 否 | 否 | **只在建图时录**；没有中央 IMU、`/cmd_vel`、定位桥输出 |
| `tools/field-record/record_bag.sh` | `/front_lidar /front_lidar/imu /tf /tf_static`（人工启动） | 否 | 否 | 标定、覆盖录包用 |
| 现场卡 §3.2（12-07） | 19 个话题，在**笔记本**上录 | 否 | 否 | 人工，每组一个包 |
| 12-03 POC 手工录包 `nav-20261203-145355` | 雷达、IMU、`/nexwar_loc/lio/*`、`/cmd_vel`、`/navigation_cmd`、`/tf` 等，88 GB，在 Orin 上 | 否 | 否 | H1–H5 §0.6：「定位桥、定位器的状态与日志不在录包里（不走 ROS）」 |
| 日志、事件 | journal、logship、事件簿 | journal 按大小轮转 | 否 | 不是原始数据 |

**Orin 开销实测：没有黑匣子本身的数据。** 现有相关数字：

- 建图录包 8 分钟 21 GB（规范 §8）；
- 笔记本侧录 19 个话题约 42 MB/s，约 150 GB/小时（现场卡 §0.1）；
- POC 那个 88 GB 的包是在 Orin 上录的，事后 Orin 盘到了 99%（上机预案「现状」）；
- Orin 推 4 路视频时整机 CPU 54–57%（`POC-竞品上装转接.md:104`）；
- Super-LIO 约 0.35 核（`Super-LIO现场验证-2026-11-02.md:11`）；
- 日志写满盘曾让代理事件循环卡住 10–20 s（`logsetup.py:176`）。

这些数字说明：如果全速率录双雷达，盘和 IO 都扛不住长时间循环录。黑匣子必须先做降采样或话题取舍，并在 Orin 上测出 CPU、IO、盘的开销再定参数，这和规范 §8 的要求一致。另外，Humble 的 rosbag2 有没有 `--snapshot-mode` 需要核实；如果没有，就要自己实现「按时长分片 + 删最旧分片 + 出事把分片硬链接到冻结目录」。

---

## 4. 规范 §7 七个问题：现在能否用记录下来的数据回答

前提：一次真实导航失败。机器人 journal 能不能留下来不确定（12-03 没留下）；没有巡逻录包，除非有人手工录。

| # | 问题 | 能否回答 | 数据从哪来 | 缺什么 |
|---|---|---|---|---|
| 1 | 机器人认为自己在哪、可信度多少、处于哪个定位状态 | **部分** | 站点 `loc_history`（丢或变差的时段和原因）、`pose_track`（只记可信时的位姿，≥1 m 或 10 s 一点）、事件 `loc_not_found/loc_wrong_solution`；journal 里每 5 s 一行位置（`runtime.py:4060`）和 `bridge_localizer.py` 的会话、锁存、重置日志；手工录包里的 Super-LIO 原始输出 | 没有结构化的状态转换记录（V0.2 的 Diagnostics 没实现）；代理采纳的位姿和信任状态不走 ROS，不在任何录包里；journal 一丢，断网那段就没有来源（12-03 15:06 以后就是这样） |
| 2 | 看到了哪些障碍 | **基本不能** | 只有任务失败原因文字（`nav_blocked`「扫过区有挡」）、`planned_nav.py` 的「被挡」日志；如果手工录了包，可以从原始点云重算 | 障碍栅格和感知输出不记录、不录包 |
| 3 | 全局规划给了什么路径 | **基本不能** | `nav_report` 抽稀后的路径只进实时遥测，站点不落库；12-03 包里有 `/meb/pred_path`、`/uni_best_nav`（厂家导航） | Nav2 的 `/plan` 不录；自家规划器的路径不落盘 |
| 4 | 局部规划为什么选这个动作 | **不能** | 无 | Nav2 controller 的评分、critic 没有日志也不录包 |
| 5 | 安全模块为什么阻止 | **部分** | journal：`motion_permit.py:220/229/460` 的撤回、撤销、不签原因；`loc_stats` 每 60 s 一条事件，按原因归类不签时长；任务失败码（`motion_not_authorized`、`nav_blocked`、`localization_unreliable`）进站点 | 每一次阻止的明细只在 journal 里；守卫、仲裁拒绝原因没有事件化 |
| 6 | 下发速度与实际速度是否一致 | **只有手工录包时才能** | 手工录包里的 `/cmd_vel`、`/navigation_cmd`、`/odom/mc_odom`；厂家板 `robot_remote` 的 Move 日志（12-03 就是靠它确认运动来自厂家 App） | 代理不记它发给 HAL 的速度；没有对比指令和实际速度的工具或报警 |
| 7 | 为什么没有启动恢复 | **基本不能** | 定位层有 `bridge_localizer.py:1169-1212` 的「丢定位后的重置」决策日志；导航层有「被挡 N s 放弃」日志 | 规范 §6 要的「试过什么、为什么不试第 4 次」没有记录；Nav2 行为树的恢复不记 |

**小结**：7 题里只有 1、5 能部分回答，而且主要依赖 journal，这正是 12-03 丢掉的东西；6 依赖人工录包；2、3、4、7 基本答不了。要做到可观测，至少需要三样：机器人日志可靠落盘、巡逻黑匣子、定位和导航决策事件化（结构化记录状态转换、许可、恢复）。

---

## 5. CI

### 5.1 工作流和作业

| 工作流 | 什么时候跑 | 作业 | 必过？ |
|---|---|---|---|
| `ci.yml` | `pull_request`、`push` 到 **master**、手动、被 `release.yml` 调用 | `lint`（ruff，10 min）；`py-contract`（contract + adapter-sim + adapter-d1max + localizer）、`py-agent`、`py-site`、`py-core`（`tests/`）各 40 min，运行器上**不装** mosquitto、ffmpeg、ROS；`flutter`；`web`；`android`；`desktop`（PR 上不跑）；`integration`（装 mosquitto、ffmpeg、g++，跑全量，60 min，`continue-on-error: ${{ !inputs.strict }}`，PR 和 push 时**不挡**） | lint 和 py-* 是「必过候选」。分支保护实际怎么设的无法从仓库确认 |
| `release.yml`（发行闸） | 手动、`v*`/`rc*` 标签 | 以 `strict: true` 调一遍 ci（integration 在这里必过）；点名再跑 14 个恢复、升级、回退、兼容测试文件；`make_release.py --write-gate` 出 `gate.json`，保留 90 天 | 是 |
| `experimental.yml` | 手动 | macOS 桌面版、iOS | 否 |
| `windows-tools.yml` | 改了相关路径时 | PowerShell 自检；用的是**没钉提交哈希**的 `actions/checkout@v4`，违反 ci.yml 开头写的钉死规则（小问题） | 否 |

注意：`ci.yml` 只在 PR 和 master push 时触发。`nav-foundation`、`research/*` 这类长期分支如果不开 PR，push 上去**一个 CI 作业都不跑**。

### 5.2 每个 PR 实际跑什么、要多久

- 跑 lint 加四组 pytest（不含真 broker、ffmpeg、ROS 的测试，它们会自动跳过）、flutter、web、android，再加不挡的 integration。
- 测试规模：按 `def test_` 计数（参数化展开前）：

  | 目录 | 文件数 | `def test_` 数 |
  |---|---|---|
  | `tests` | 116 | 2038 |
  | `packages/site-node/tests` | 150 | 2313 |
  | `packages/robot-agent/tests` | 106 | 1757 |
  | `packages/localizer/tests` | 29 | 569 |
  | `packages/contract/tests` | 44 | 344 |
  | `packages/adapter-d1max/tests` | 6 | 156 |
  | `packages/adapter-sim/tests` | 1 | 15 |

  展开后按《定位实施-问题关闭记录》最后一次照 CI 装包的全量：contract 组 1396、agent 2000、site 2736 + 1 xfail、core 2453，合计约 8,585 条。
- 运行时间：仓库里没有记录。CI 每组超时 40 min；W00b 时期全量约 12 min，当时测试只有现在的一小部分。估计按 CI 四组串行跑在开发机上要 **20–45 min**，未实测。

### 5.3 层级现状和真实录包回放

| 层 | 规范要求 | 现状 |
|---|---|---|
| CI-1 | 状态机、合成故障、接口，每个 PR | **有**：四组 pytest；`tests/test_loc_baseline.py` 把 runner v2.2 的 16 个合成用例（S00–S16，当前都登记为 PASS，契约层都是 NOT_RUN）放进 py-core 跑 |
| CI-2 | 小型固定真实录包，`replay.py` | **没接进 CI**。`packages/localizer/.../replay.py` 和 `tools/loc_baseline.py run`（`chain` 用例）只在台式机上手工跑。用例清单 `tools/loc_baseline_cases.json` 写死了绝对路径（`superlio_root: /home/liang/superlio_ws` 等）；录包库是 `NEXWAR_BAG_STORE`（默认 `~/nexwar-bags`）；还需要 ROS Humble 加 Super-LIO 构建。GitHub 托管的运行器做不到 |
| CI-3 | 全量录包库，定期或手动 | **没有** |
| HW / Site | L3 / L4 | 现场卡（人工） |

「git 只放清单、大录包不进 git」这一条已经做到：用例 JSON 加 sha256，录包放在仓库外。

### 5.4 xfail 清单（「已知失败标预期失败、不放行」）

- pytest 层只有 **1 个** `xfail` 标记：`packages/site-node/tests/test_site_acceptance.py:160` 的 `test_W00c1_端到端`，`strict=True`，原因是「标定之前生产运动许可签不出（T22）」。
- 历史上登记过的 strict xfail（`test_loc_fatal.py:546`、`test_loc_session.py:132`、工单 10 的 4 m 用例）都已经关闭，改成了普通测试。
- runner 层：loc_baseline 的 XFAIL、XPASS、NOT_RUN 六类判法；合成用例现在没有 `known_gap`。`--gate release` 下 XFAIL 和 NOT_RUN 都会挡。

**W00c1 strict xfail 在 PR 上实际不起作用**（已确认）：

1. `现场` 这个 fixture 找不到 mosquitto 就 `pytest.skip`（`test_site_acceptance.py:78`）。py-site 作业没装 mosquitto，所以这条测试是**跳过**，xfail 根本不判。
2. 只有 `integration` 作业会真跑它，而这个作业在 PR 和 push 时是 `continue-on-error`。
3. 只有发行闸（strict）会真正执行「意外通过就红」。
4. 这个标记没有写 `raises=`，也没有断言失败的具体原因。端到端流程里**任何**环节回归（登录、区域确认、broker、钟差、abort）都会被当成「预期失败」吞掉。`strict=True` 只防意外通过，不防失败原因变了。

建议：把许可签发之前的部分拆成普通测试；剩下的 xfail 断言具体原因，即日志里出现「定位误差界是 provisional」。

### 5.5 子进程源码版本检查

- 机制：根目录 `conftest.py` 的 `pytest_sessionstart` 加载 `tools/import_provenance.py`，用 `sys.executable` 和当前环境、在 `/` 目录下起一个子进程，import 8 个顶层包，核对每个包的 `__file__` 都在本检出里。
  - 有一个不在就 `pytest.exit(returncode=3)`，并报告外部那份文件和本检出同名文件的 sha256 是否一致；内容一致也算错。
  - xdist 的 worker 不重复检查。
  - 由来：W00c1 曾经在开发 venv 里「通过」，实际上子进程跑的是主检出的代码。
- 局限：
  - import 失败的包算「没装」，直接放过。如果一个包可编辑安装坏了，这项检查发现不了。
  - 只核顶层 `__init__` 的位置，不核子模块；混装时（例如 `PYTHONPATH` 只盖住一部分）可能漏掉。
  - 只用会话启动时的环境；测试里自己构造 `env=` 起子进程的情况不在检查范围内。
  - `loc_baseline.py` 自己另做了一套更严的检查：`git archive` 导出被测提交，核对所有已加载的 `nexwar_*` 模块文件都在导出目录里，否则整次 INVALID。

### 5.6 研究用 benchmark runner 怎么接进 CI 而不削弱门禁

1. **新开工作流，不碰现有作业**：
   - 例如 `nav-bench.yml`：`workflow_dispatch` 加 `schedule`（CI-3），以及 PR 上加 label 才触发（CI-2）。
   - `runs-on: [self-hosted, nexwar-bags]`：自托管机器装 ROS Humble、Super-LIO 和录包库。
   - 不改 `ci.yml` 的 matrix、`continue-on-error`、xfail 标记，不用 `-k`/`--deselect` 去掉测试。
2. **被测代码钉住**：
   - 照 `loc_baseline.py run --rev $GITHUB_SHA` 的做法用 `git archive` 加显式 `PYTHONPATH`；或者在新建的 venv 里可编辑安装，并依靠根 `conftest.py` 的检查。
   - 结果里写上提交号、录包 sha256、Super-LIO 二进制和参数的 sha256。
3. **判法沿用六类结果**：
   - PR 层用 `--gate diagnostic`（FAIL、XPASS、INVALID 就红）。
   - 发行闸用 `--gate release`（XFAIL、NOT_RUN 也挡）。
   - XPASS 只能人工改登记，不能自动更新基线。
4. **数据路径参数化**：先把用例清单里的绝对路径（`superlio_root`、`superlio_config`）改成相对于 `NEXWAR_BAG_STORE` 或 `NEXWAR_SUPERLIO_ROOT` 的路径；清单和 sha256 进 git，录包不进 git。
5. **CI-1 的合成或纯 Python 指标**：照 `tests/test_loc_baseline.py` 的样子写成参数化 pytest，放进 py-core。要求确定性种子、单条几秒以内、不依赖 ROS。
6. **先观察后升级**：新作业先单独作为状态检查展示，稳定后再列入必过。永远不要用新作业的绿去替代 W00c1 这类安全相关的 xfail。仿真成功率和真机成功率分开报告（规范 §8）。

---

## 6. 部署、回滚、版本指纹

| 机制 | 怎么做 | 验证状态 |
|---|---|---|
| 指纹 | `pack()` 用 `tree_sha256` 算 `content_sha256`，写进 `release.json`，同时写 `name`（日期加提交号）、`version`、`compat_level`、`built_at`。装的时候 `verify_package`，切换前 `verify_slot`（`release_ops.check_package`，在 precheck 和 activate 时调用）。签名用 `relsign`，公钥在 `deploy/release-pub.pem` | 单测（`test_release_ops`、`test_make_release`、`test_releases_contract`）；发行闸有点名测试。现场：build 39 槽在，但 VERSION 文件缺失；POC 实际部署的二进制和启动参数「没核」（H1–H5 §1） |
| 发行闸 | `release.yml` → `gate.json`（提交加包指纹）；离线的发行机上 `make_release.py --gate` 对比，对不上就不发；`--no-gate` 会在记录里写明 | 单测；build 39 有没有过闸，在文档里**查不到**记录 |
| 双槽与回滚 | 只留两份；`current` 符号链接；先落 `pending.json` 再换链；`previous.json` 记上一版；`release activate/rollback`；代理单元的 `ExecStartPre` 数在途次数，数够就退回；连上站点才提交 | 单测；11-20 C40221 现场出过「退到错槽」（已改用 `previous.json`），修好之后没有现场回滚记录 |
| 上机预案（12-05） | preflight（只读）→ backup_pull（只拉到笔记本，写 SHA256SUMS）→ install.sh 装新槽 → activate → 只做 Shadow → rollback → 再 preflight 核对 | **只准备没执行**。preflight 已知一定判 FAIL（Orin 盘 99%）；三个脚本都没有测试 |
| 系统级配置的漂移 | install.sh 写的 journald、timesyncd/chrony、路由配置，**只在手动跑 install.sh 时生效**；站点远程升级（`release_ops.install`）只装槽和 venv，不重跑这些 | 疑似：远程升级过的机器人，系统配置可能停在最初装机时的样子。这一点可能和 journal 问题有关，需要用 preflight 的「日志是否落盘」核实 |
| 兼容级别 | schema 1.0、代理级别 3、旁路协议 9、库结构 60、App 接口级别 1 | 单测；文档里很多 `d1max` 旧名 |

---

## 7. 在隔离环境里跑全量测试（没有执行）

CI 的做法：GitHub 运行器上 `actions/setup-python` 装 3.10，**不建 venv**，直接 `pip install -e` 7 个包，按四组跑。本地照着复现：

```bash
# 1) 干净的检出（不要在流动的工作树上跑；要有 .git，否则 5 条 git 相关测试会失败）
git -C /home/liang/Projects/D1_Max/navigation_research worktree add /tmp/claude-1000/s/465347536984/scratchpad/ci-wt 61adc848
cd /tmp/claude-1000/s/465347536984/scratchpad/ci-wt
# 2) 新建 venv，照 ci.yml 装
python3.10 -m venv .venv-ci && . .venv-ci/bin/activate
python -m pip install -e ".[dev]" -e "packages/contract[mqtt]" -e packages/adapter-sim \
  -e packages/adapter-d1max -e "packages/localizer[build]" -e packages/robot-agent -e packages/site-node
# 3) 去掉 ROS 环境变量（当前 shell 已 source /opt/ros/humble；W00b 全量跑时就剥掉了）
env -u ROS_VERSION -u ROS_PYTHON_VERSION -u AMENT_PREFIX_PATH -u ROS_DISTRO -u PYTHONPATH -u LD_LIBRARY_PATH \
  python -m pytest -p no:cacheprovider --tb=short --durations=15 \
    packages/contract/tests packages/adapter-sim/tests packages/adapter-d1max/tests packages/localizer/tests
#    依次再跑 packages/robot-agent/tests、packages/site-node/tests、tests
#    或者不带路径直接 `python -m pytest`（pyproject testpaths 包含全部 7 个目录）
```

- 现成的 `/home/liang/Projects/D1_Max/navigation_research/.venv`（Python 3.10.12）是可编辑安装，指向本 worktree，`import_provenance` 检查通过，可以直接用：`.venv/bin/python -m pytest`。但它会跟着工作区里的改动一起变；严格复现 CI 还是用上面的新 venv。
- 本机有 `/usr/sbin/mosquitto`、`ffmpeg`、`g++`，所以本地全量等同 CI 的 `integration` 层，`test_W00c1_端到端` 会真跑，结果是 xfail。
- 预计约 8,600 条，串行估计 20–45 min，没实测。测试会起多个子进程和真实的 TLS broker，CPU 占用不低；有别的实验在跑时不要并行跑。

---

## 8. 主要风险和缺陷

### 已确认（读代码、跑轻量检查或看文档能直接证实）

- **R1 没有巡逻黑匣子**：故障那一刻的原始传感器数据只能靠人工录包。12-03 的教训原样还在（§3）。§12 P0-B 这一项完全没开始。
- **R2 证据工具从没在现场用过**：12-03、12-04 的证据都是手工拼的；工具对着真实 Orin（权限、`systemd-journal` 组、盘满、钟错）有什么问题都不知道。
- **R3 脱敏漏洞**：collect.sh 对 JSON 只按键名打码字符串值。
  - 在 scratchpad 里复现：`{"pin": 123456}` 原样保留；`cameras.json` 的 `"url": "rtsp://admin:<口令>@…"` 原样保留。
  - `/etc/nexwar/cameras.json` 属于 `*.json`，权限 0640 root:robot，robot 账号读得到，会被收进 `config/`。
  - 日志里的 `rtsp://user:pass@` 也不打码。
  - 违反规范 §7「不打包密码」。单测只用了字符串型的秘密，漏掉了这两种。
- **R4 时间窗里 0 条日志不报缺**：`journalctl` 无匹配时往 stdout 打 `-- No entries --`，`run()` 只在退出码非 0、权限报错或「stdout 空且 stderr 非空」时记缺（collect.sh:15-23）。12-03 Orin journal 恰好 0 行，工具会给出 `complete: true` 的假象。
- **R5 版本和录包的覆盖缺口**：
  - 不拷 `release.json`（`content_sha256`），只拷 `VERSION*`，而 build 39 上 VERSION 不存在。
  - 不扫 `~/nexwar_bags`、笔记本上的录包、厂家板日志、`runs/field-logs/*`。
- **R6 代理日志只有 journal 一份**：`log_dir=None`。`logship` 会丢最后最多 5 分钟，断网时的批次也没补上来。定位桥和许可的状态不在任何录包里。七个问题里 1、5 的唯一来源都很脆弱（§4）。
- **R7 W00c1 strict xfail 在 PR 上不生效**：py-site 作业里被跳过；integration 不挡；没写 `raises=`，任何端到端回归都会被吞成「预期失败」（§5.4）。
- **R8 CI-2、CI-3 不存在**：真实录包回放只在台式机上手工跑，用例清单写死绝对路径；CI 只在 PR 和 master push 时触发，长期分支不开 PR 就完全没有 CI。
- **R9 journald 配置冲突**：
  - build 39 的 install.sh 已经设了 `Storage=persistent`，和预案里「journald 不落盘」的诊断矛盾，12-03 journal 消失的根因没定。
  - 新准备的 `90-nexwar-persistent.conf` 排序在 `nexwar.conf` 前面，`SystemMaxUse=2G`、`30day` 会被 `500M`、`14day` 覆盖。
  - `SystemKeepFree=8G` 加上 99% 的盘，等于几乎不落盘。
- **R10 `verify` 一次读进整个文件**：`hashlib.sha256(q.read_bytes())`。证据包带了 GB 级录包时，核对会耗尽内存。
- **R11 文档旧名**：`正式发行手册.md:22,97`、`版本兼容与升级顺序.md` 里还是 `d1max_patrol.cli`、`d1max_contract`、`d1max-site`，照抄命令会失败。
- **R12 采集在机器人上先落一份**：collect.sh 先在 Orin 的 `${TMPDIR:-/tmp}` 落完整副本再打包（maps、pcd、配置）。Orin 盘 99% 时，`--maps full` 可能写满盘，和「不影响机器人正常控制」冲突。实际影响程度要看 `/tmp` 是不是 tmpfs，未核。

### 疑似（需要现场或进一步数据确认）

- **S1** 12-03 15:06 以后 logship 的批次没到站点：按设计，断网期间应攒在 `outbox/logs`、回网后补传。可能原因：代理没在 systemd 下跑所以 `ship_units` 为空、journal 本身缺了、300 MB 上限被裁掉、开机钟是 1970 年导致游标错乱。需要看 Orin 上的 `/var/lib/nexwar/outbox/logs` 和 `logship-state.json`。
- **S2** 12-03 推算机器人钟比站点慢 0.6–0.8 s，说明对时可能没有真正生效（局域网 NTP 应在毫秒级），对多源时间线对齐有影响；厂家板慢约 230 天，完全不对时。
- **S3** `import_provenance` 把 import 失败当成「没装」放过，只核顶层包，可能漏掉部分错装（§5.5）。
- **S4** 运行参数（`env` 开关、Super-LIO yaml、Nav2 params、外参）没有运行时摘要；证据包里的配置是采集时的，不是出事时的，回放「现场同版本」无从核实（H1–H5 §1「部署版本没核」）。
- **S5** 站点远程升级不重跑 install.sh 的系统级配置（journald、对时、路由），远程升级过的机器人系统配置可能漂移。
- **S6** 小问题：`windows-tools.yml` 用了没钉哈希的 `actions/checkout@v4`；`logsetup.py` 的 docstring 写 30 天，实际 90 天。

### 修复优先级建议（只给顺序，不改代码）

1. 先查清 journal 和 logship 为什么丢（R9、S1），再按 R9 的排序问题修正 drop-in；这是七个问题能回答的前提。
2. 证据工具修 R3、R4、R5、R10、R12，然后在 12-07 现场先跑一次只读采集，并把 manifest 归档。
3. 黑匣子：先在 Orin 上测话题、降采样和盘的开销，再实现分片循环录、冻结和取走（R1）。
4. 定位、许可、恢复决策事件化，补 §4 第 1、5、7 题。
5. CI：修 W00c1 的判法（R7）；用自托管运行器接 CI-2（R8，按 §5.6）。
