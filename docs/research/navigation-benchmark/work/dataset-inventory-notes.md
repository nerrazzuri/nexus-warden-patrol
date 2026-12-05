# 数据集盘点说明(导航基准 · 只读盘点)

生成时间:2026-12-05T09:07:14+08:00。机器可读清单:`docs/research/navigation-benchmark/01-dataset-manifest.json`(本文由它生成,数字以 JSON 为准)。

## 1. 结论先说

- **真机原始数据集 9 个,共 176.8 GiB**(12-03 Sime Darby 88G 原包 1 个、11-05 C40221 五个、11-20 C40221 三个);另有 12-03 派生的瘦身包、B02 切片(4.5 GiB),以及若干只含位姿的派生包和仿真包。
- **前后雷达 + 两路雷达 IMU + `/odom/mc_odom` + `/tf`**:9 个原始数据集全都有(12-03 原包、11-05 lidar 包、11-05 people 包、11-20 三个)。12-03 瘦身包去掉了点云。
- **中心 IMU(`/imu_driver/imu_central`)**:任何包都没有数据(12-03 登记了话题但 0 条)。**`/cmd_vel`**:12-03 登记但 0 条;只有 11-05 的 nav 包有 `/cmd_vel_nav`、costmap、plan。**相机**:只有 11-05 两个 people 包(前后压缩图像约 10 Hz + 热成像 / 载荷 TS 流)。
- **独立真值:本地没有**。所有地图 build.json 都写「录包里没有 RTK 解」;没有测量点、没有地面标记记录;真机验证 E01(标记 + 卷尺)未执行。唯一的卷尺标量(10-28 turn-144620 转完挪 0.13 m)源包在 OneDrive。第一批真值要等 12-07 L1/L2(P1–P8 胶带十字)。
- **消息头钟**:所有真机包消息头 = 厂家板钟,比接收钟慢约 19.88 Ms,且逐日变化(11-05 −19,880,199.0 s;11-20 约 −19,880,169 s(推算);12-03 −19,880,142.9 s)。换算必须用当天值。
- **切分建议**:12-03 → DEV;11-20 → CAL(视野表已用它标定、patrol3 正在做建图对照);11-05 → VALIDATION;**ACCEPTANCE 本地暂无合格数据**,建议用 12-07 L1/L2 的 ACC 组。

## 2. 数据集总表

| id | 类型 | 开始(+08,接收钟) | 时长 s | 大小 | 格式 | 前雷达 | 后雷达 | 前 IMU | 后 IMU | 中心 IMU | mc_odom | cmd_vel | tf | 相机 | 哈希 | ODD | split |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| SD1203-FULL | raw_field | 2026-12-03 14:53 | 2107 | 87.7 GiB | db3 | 有 | 有 | 有 | 有 | 0 条 | 有 | 0 条 | 有 | 无 | 已记录 | C,A,E? | DEV |
| SD1203-SMALL | derived_partial | 2026-12-03 14:53 | 2107 | 1.0 GiB | db3 | 无 | 无 | 有 | 有 | 0 条 | 有 | 0 条 | 有 | 无 | 已记录 | C,A,E? | DEV |
| SD1203-B02 | derived_slice | 2026-12-03 15:11 | 86 | 3.5 GiB | db3 | 有 | 有 | 有 | 有 | 0 条 | 有 | 0 条 | 有 | 无 | 已记录 | C,A,E? | DEV |
| C40221-1105-AVOIDP1 | raw_field | 2026-11-05 14:55 | 420 | 17.7 GiB | db3 | 有 | 有 | 有 | 有 | 无 | 有 | nav 有 | 有 | 无 | 已记录 | C,D? | VALIDATION |
| C40221-1105-AVOIDR2 | raw_field | 2026-11-05 15:05 | 215 | 9.0 GiB | db3 | 有 | 有 | 有 | 有 | 无 | 有 | nav 有 | 有 | 无 | NOT_COMPUTED | unknown | VALIDATION |
| C40221-1105-PLAZA | raw_field | 2026-11-05 15:29 | 303 | 10.9 GiB | db3 | 有 | 有 | 有 | 有 | 无 | 有 | nav 有 | 有 | 无 | NOT_COMPUTED | C | VALIDATION |
| C40221-1105-PEOPLE-THERMAL | raw_field | 2026-11-05 16:43 | 63 | 2.9 GiB | db3 | 有 | 有 | 有 | 有 | 无 | 有 | 无 | 有 | 有 | NOT_COMPUTED | E | VALIDATION |
| C40221-1105-PEOPLE-W74 | raw_field | 2026-11-05 16:09 | 63 | 2.8 GiB | db3 | 有 | 有 | 有 | 有 | 无 | 有 | 无 | 有 | 有 | NOT_COMPUTED | E | VALIDATION |
| C40221-1120-FOV | raw_field | 2026-11-20 17:07 | 192 | 8.0 GiB | mcap | 有 | 有 | 有 | 有 | 无 | 有 | 无 | 有 | 无 | NOT_COMPUTED | unknown | CAL |
| C40221-1120-NARROW | raw_field | 2026-11-20 17:56 | 546 | 22.7 GiB | mcap | 有 | 有 | 有 | 有 | 无 | 有 | 无 | 有 | 无 | NOT_COMPUTED | C? | CAL |
| C40221-1120-PATROL3 | raw_field | 2026-11-20 17:34 | 364 | 15.1 GiB | mcap | 有 | 有 | 有 | 有 | 无 | 有 | 无 | 有 | 无 | NOT_COMPUTED | unknown | CAL |
| TG1117-LIO | derived_pose | 2026-11-17 15:35 | 866 | 3.1 MiB | mcap | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 本次算 | B?,C? | DEV |
| MALL3-1102-LIO | derived_pose | 2026-11-17 23:59 | 775 | 2.5 MiB | mcap | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 本次算 | A | DEV |
| OFFICE1-1102-ODOM | derived_pose | 2026-11-02 18:02 | 212 | 142.6 MiB | db3 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 无 | 部分 | A,F? | DEV |
| LOCIMPL-B02-REPLAYS | derived_pose_group | 2026-12-05(回放日) | — | 约 112–572 KB / 个 | 见各自 metadata.yaml | — | — | — | — | — | — | — | — | — | NOT_COMPUTED | C,A | DEV |
| PATROL-LOCAB-LIO | derived_pose_group | 2026-10-28 ~ 2026-11-04(原始);回放 11 月 | — | 约 0.2–3.4 MB / 个 | — | — | — | — | — | — | — | — | — | — | NOT_COMPUTED | A,C,F? | DEV |
| SIM-NAV-ORACLE-1109 | sim | 2026-11-09 | — | 888 KB + 996 KB | db3 | — | — | — | — | — | — | — | — | — | NOT_COMPUTED | sim | N/A(SIM) |

「—」= 派生 / 组条目没有逐包话题表;「0 条」= 话题登记了但没有消息;「nav 有」= 只有 `/cmd_vel_nav`(Nav2 输出)。哈希:「已记录」= 沿用文档 / 冻结清单记录值;NOT_COMPUTED = 大于阈值且无记录。

## 3. 各数据集要点

### SD1203-FULL

- 路径:`/media/liang/E/nexwar-bags-2026-12-03/nav-20261203-145355`
- 场地 / 日期 / 机器人:Sime Darby(马来西亚,12-03 POC 演讲会现场) / 2026-12-03 / C40221(推断:Orin homes.json 含 office/mall/plaza-c40221 全部历史图,现场 Wi-Fi XG2WIFI_C40221;文档未逐字写明)
- 用途:POC 自主巡逻 / 故障取证原包(冻结)
- 已知事件:
  - 14:55:28 巡逻「临时路线13点」受理(图 20261203-1-dn1);14:55:57–14:58:19 定位丢(off_map)
  - 14:58:14/27/41 遥控接管 ×3
  - 15:03:33–15:04:40 loc_wrong_solution ×5,位置约 (-46,-12);15:04–15:08 全图找位置连续被拒(歧义 0.47/0.44)
  - 15:11:49、15:12:18 人给位置 (-1.0,-0.91,0.14) → 15:13:14 loc_not_found(B02 切片即此段)
  - 15:13:38–15:17:40 控制权在厂家 App 端,Orin 接管被拒;15:13:47–15:14:03 手动约 5 m、15:14:54–15:15:05 手动约 4.6 m(74 条 Move 全部来自 [robot_remote])
  - 15:14:04.459 Super-LIO 断档约 49 s 后重新输出并立即发散(三维最大约 16 km);录包里没有「55 万」
  - 15:14:06 操作员切图到 20261202-1-dn1-dn1-dn1-dn1(map-2);15:17:08 在 map-2 人给位置;15:18:59 起 nav_blocked
  - 前雷达录包链路缺帧约 1.6%(86 s 缺 14 帧,现场卡 L1L2);/robot_control_server/nav_pose 没录上;定位桥/定位器状态不在包里(不走 ROS)
  - 时刻均为站点钟/录包接收钟(+08)
- 时钟:RK3588 厂家板钟(雷达、雷达 IMU、/odom/mc_odom、/odom/current_pose 消息头同一个钟);消息头 − 接收 = -19880142.9 s(来源:docs/定位后端离线对照-计划.md §0(tools/bag_slice.py 抽查 B02 切片首帧);本次只读复核切片首帧:/odom/mc_odom 与 /front_lidar/imu 均 19,880,142.9 s)
- 相关地图:MAP-SD1203-1(20261203-1-dn1), MAP-SD1202-1(20261202-1-dn1-dn1-dn1-dn1,map-2)
- 真值:none found(无 RTK、无测量点、无标记;build.json geo「录包里没有 RTK 解」;MOLA/Super-LIO 在 B02 段一致收敛到 A 点 (-0.82,-5.83) 也不是真值)
- 能力(假设编号):B02, B03, B04, B05, B08, B09, B10。B05 只有原始点云、无 costmap;B08/B09/B10 需配合 field-diag(site.db、厂家板日志、robot-logs 到 15:06);/cmd_vel 0 条、中心 IMU 0 条
- ODD:C,A,E?(POC-1203-演讲会-路上画面.md:起点到舞台「远,室外进室内,中间墙多、转弯多」;地图 build.json 路沿格 85163 → 室外结构化 + 室内;演讲会现场人多(E 为推断))
- split:**DEV** — 12-03 POC 数据已大量用于排障(H1–H5、B01–B03、E00–E04),规则要求只进 DEV

### SD1203-SMALL

- 路径:`/home/liang/nexwar-bags/2026-12-03/DERIVED_PARTIAL/nav-20261203-small`
- 场地 / 日期 / 机器人:Sime Darby(马来西亚,12-03 POC 演讲会现场) / 2026-12-03 / C40221(推断:Orin homes.json 含 office/mall/plaza-c40221 全部历史图,现场 Wi-Fi XG2WIFI_C40221;文档未逐字写明)
- 用途:POC 取证瘦身包(笔记本 12-03 15:33 生成,ros2 bag convert,配置 field-diag/small.yaml)
- 已知事件:
  - 同 SD1203-FULL;没有点云,只能看位姿 / 里程 / IMU / tf
- 时钟:RK3588 厂家板钟(雷达、雷达 IMU、/odom/mc_odom、/odom/current_pose 消息头同一个钟);消息头 − 接收 = -19880142.9 s(来源:docs/定位后端离线对照-计划.md §0(tools/bag_slice.py 抽查 B02 切片首帧);本次只读复核切片首帧:/odom/mc_odom 与 /front_lidar/imu 均 19,880,142.9 s)
- 相关地图:MAP-SD1203-1, MAP-SD1202-1
- 真值:none found
- 能力(假设编号):B03, B04, B08, B09。无点云 → 不能做 B02 重定位 / B05 感知;适合时间线与 Super-LIO 输出发散分析
- ODD:C,A,E?(POC-1203-演讲会-路上画面.md:起点到舞台「远,室外进室内,中间墙多、转弯多」;地图 build.json 路沿格 85163 → 室外结构化 + 室内;演讲会现场人多(E 为推断))
- split:**DEV** — 派生自 SD1203-FULL,同源同 split

### SD1203-B02

- 路径:`/home/liang/nexwar-bags/2026-12-03/slices/b02-151149`
- 场地 / 日期 / 机器人:Sime Darby(马来西亚,12-03 POC 演讲会现场) / 2026-12-03 / C40221(推断:Orin homes.json 含 office/mall/plaza-c40221 全部历史图,现场 Wi-Fi XG2WIFI_C40221;文档未逐字写明)
- 用途:实验 B / B02 用例:人给位置后「差 1.7 m」段;定位后端离线对照(Super-LIO vs MOLA)
- 已知事件:
  - 机器人全程静止;人给初值 (-1.0,-0.91,0.14),地图 20261203-1-dn1
  - MOLA 扫初值发现两个相距 6 m、朝向相同的稳定解 A(-0.93,-5.79,5°)/B(-1.69,0.20,4.5°) → 定位歧义
  - Super-LIO ICP 分数 0.25–0.58 全被 1.5 门槛放行;高度 ±0.3 m / 俯仰 −3° 即发散
  - 台式机回放曾因 ROS_LOCALHOST_ONLY + rmem 208KB 丢帧,955ce1ff 前的 Super-LIO 回放作废
- 时钟:RK3588 厂家板钟(雷达、雷达 IMU、/odom/mc_odom、/odom/current_pose 消息头同一个钟);消息头 − 接收 = -19880142.9 s(来源:docs/定位后端离线对照-计划.md §0(tools/bag_slice.py 抽查 B02 切片首帧);本次只读复核切片首帧:/odom/mc_odom 与 /front_lidar/imu 均 19,880,142.9 s)
- 相关地图:MAP-SD1203-1
- 真值:none found(A 点是两个后端一致的解,不是真值)
- 能力(假设编号):B02, B03, B04, B08。定位后端对照的固定输入;只能比「发不发散 / 重复性 / 是否照初值收敛」
- ODD:C,A,E?(POC-1203-演讲会-路上画面.md:起点到舞台「远,室外进室内,中间墙多、转弯多」;地图 build.json 路沿格 85163 → 室外结构化 + 室内;演讲会现场人多(E 为推断))
- split:**DEV** — 12-03 同源;已反复用于调试(E00–E04)

### C40221-1105-AVOIDP1

- 路径:`/media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-patrol1-cut-145530-150230`
- 场地 / 日期 / 机器人:C40221 现场(11-05,巡逻路线 Patrol1,草坪边;具体场地名文档未写) / 2026-11-05 / C40221
- 用途:巡逻 + 避障实测(POC 分支)
- 已知事件:
  - 11-05 问题清单 #13:P2 草坪边误报,我们前 0.5 m 挡 317 s(厂家同时 1.8 m),「包 avoid-patrol1-144720,回放查」;已修(门槛 0.10→0.15、机头窄条自滤、后雷达拟合地面)
  - #15:Patrol1 第 1 点 (0.06,-1.00) 太贴墙,原地转被守卫拦,Nav2 规划不出
- 时钟:厂家板钟(推断,同 12-03 机制);消息头 − 接收 = -19880199.0 s(来源:本次只读读取各包 /odom/mc_odom、/front_lidar/imu 首条消息头(sqlite immutable=1,只读一行))
- 相关地图:plaza-c40221 / office-c40221 当天在用版本未在本地(见 missing)
- 真值:none found
- 能力(假设编号):B03, B04, B05, B06, B07。nav 包有 costmap、obs_occ/obs_free、plan、cmd_vel_nav、speed_limit;lidar 包有 /pers/state、/laser_scan、前后雷达、两 IMU、mc_odom
- ODD:C,D?(问题清单「草坪边误报」→ 室外结构化 + 草地边缘(D 为推断))
- split:**VALIDATION** — 11-05 整日一组(与 12-03 DEV、11-20 CAL 不同日期);注意本包已用于避障误报排查,对感知(B05)不是盲测

### C40221-1105-AVOIDR2

- 路径:`/media/liang/E/archive/D1_Max/field-c40221/bags-1105/avoid-route2-150512`
- 场地 / 日期 / 机器人:C40221 现场(11-05,避障路线 2;场地未写明) / 2026-11-05 / C40221
- 用途:避障路线实测
- 已知事件:
  - 录包日志 lidar.log 开头「ros2: error: unrecognized arguments: sqlite3」后重录成功;无文档记录的专门事件
- 时钟:厂家板钟(推断,同 12-03 机制);消息头 − 接收 = -19880199.0 s(来源:本次只读读取各包 /odom/mc_odom、/front_lidar/imu 首条消息头(sqlite immutable=1,只读一行))
- 相关地图:当天在用图未在本地
- 真值:none found
- 能力(假设编号):B03, B04, B05, B07。同 AVOIDP1 话题集
- ODD:unknown(文档无场地描述(可能与 Patrol1 同一室外场地,未核))
- split:**VALIDATION** — 11-05 组

### C40221-1105-PLAZA

- 路径:`/media/liang/E/archive/D1_Max/field-c40221/bags-1105/plaza-v4-152945-cut`
- 场地 / 日期 / 机器人:C40221 广场(plaza-c40221,地图第 4 版) / 2026-11-05 / C40221
- 用途:广场图 v4 上的巡逻 / 导航实测
- 已知事件:
  - 雷达 / IMU 速率偏低(前雷达 8.4 Hz、IMU 169 Hz,其他包约 9.8 Hz / 199 Hz)→ 录包链路或剪辑边界问题,未核
  - W75 出图提速设计用「广场那包」量出图时间(docs/W75-出图提速-设计.md:141)
  - 真机验证 F04:11-05 广场 1.3 m 宽通道没过(后 11-24 复测通过)
- 时钟:厂家板钟(推断,同 12-03 机制);消息头 − 接收 = -19880199.0 s(来源:本次只读读取各包 /odom/mc_odom、/front_lidar/imu 首条消息头(sqlite immutable=1,只读一行))
- 相关地图:MAP-PLAZA-V1 / MAP-PLAZA-V2(同一广场,由 11-04 plaza-163427 建,源包在 OneDrive);plaza-c40221@4 本身不在本地
- 真值:none found
- 能力(假设编号):B02, B03, B04, B05, B07。可在 plaza v1/v2 上做跨日(11-04 建图 → 11-05 定位)回放
- ODD:C(路径名 plaza / 广场)
- split:**VALIDATION** — 11-05 组;与建图包(11-04)不同日

### C40221-1105-PEOPLE-THERMAL

- 路径:`/media/liang/E/archive/D1_Max/field-c40221/bags-1105/people-thermal-164338`
- 场地 / 日期 / 机器人:C40221 现场(11-05,场地未写明) / 2026-11-05 / C40221
- 用途:人员检测采集(W74 人员检测 / 热成像载荷),约 63 s
- 已知事件:
  - 前后相机 CompressedImage 各约 10 Hz;/pers/state 约 10 Hz;无 /nexwar_loc/lio/odom
- 时钟:厂家板钟(推断,同 12-03 机制);消息头 − 接收 = -19880199.0 s(来源:本次只读读取各包 /odom/mc_odom、/front_lidar/imu 首条消息头(sqlite immutable=1,只读一行))
- 相关地图:无
- 真值:none found(无人员标注;是否有人工标注未找到)
- 能力(假设编号):B05, B06。本地唯一带相机图像的数据
- ODD:E(目的为人员检测(动态目标);场地未知)
- split:**VALIDATION** — 11-05 组(感知验证);同日与 AVOID/PLAZA 同 split

### C40221-1105-PEOPLE-W74

- 路径:`/media/liang/E/archive/D1_Max/field-c40221/bags-1105/people-w74-160950`
- 场地 / 日期 / 机器人:C40221 现场(11-05,场地未写明) / 2026-11-05 / C40221
- 用途:人员检测采集(W74 人员检测 / 热成像载荷),约 63 s
- 已知事件:
  - 前后相机 CompressedImage 各约 10 Hz;/pers/state 约 10 Hz;有 /nexwar_loc/lio/odom
- 时钟:厂家板钟(推断,同 12-03 机制);消息头 − 接收 = -19880199.0 s(来源:本次只读读取各包 /odom/mc_odom、/front_lidar/imu 首条消息头(sqlite immutable=1,只读一行))
- 相关地图:无
- 真值:none found(无人员标注;是否有人工标注未找到)
- 能力(假设编号):B05, B06。本地唯一带相机图像的数据
- ODD:E(目的为人员检测(动态目标);场地未知)
- split:**VALIDATION** — 11-05 组(感知验证);同日与 AVOID/PLAZA 同 split

### C40221-1120-FOV

- 路径:`/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/fov-1120-170709`
- 场地 / 日期 / 机器人:C40221 现场 11-20(真机测试单「商场 + 广场」;具体哪段未核) / 2026-11-20 / C40221
- 用途:雷达视野表自学习(真机验证 F31),192 s
- 已知事件:
  - fov-learn-report:学了 476 帧(包里 0–100 s),得 fov-c40221-1120.json(1272 格)
- 时钟:厂家板钟(推断);消息头 − 接收 = -19880169 s(来源:推算:patrol3 metadata 起始(接收钟)对 wt-locimpl M01 build.json first_scan(消息头钟),±1 s;mcap 未直接读取)
- 相关地图:MAP-1120-2(20261120-2,mapkf)
- 真值:none found
- 能力(假设编号):B03, B04, B05。已作为视野表标定输入
- ODD:unknown(文档未写场地)
- split:**CAL** — 11-20 组;本包已用于视野表标定

### C40221-1120-NARROW

- 路径:`/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/narrow-1120-175638`
- 场地 / 日期 / 机器人:C40221 现场 11-20(真机测试单「商场 + 广场」;具体哪段未核) / 2026-11-20 / C40221
- 用途:窄处通过测试(推断:测试单第 4 节「广场:建图、窄处」/ F04),546 s
- 已知事件:
  - occ-narrow.txt:用视野表看 2680 帧(0–546 s)
  - 自动测试摘要 1120/auto-narrow-1120-175638.txt
- 时钟:厂家板钟(推断);消息头 − 接收 = -19880169 s(来源:推算:patrol3 metadata 起始(接收钟)对 wt-locimpl M01 build.json first_scan(消息头钟),±1 s;mcap 未直接读取)
- 相关地图:MAP-1120-2
- 真值:none found
- 能力(假设编号):B01, B03, B04, B05, B07。无 nav 话题(无 costmap / cmd_vel),规划评估只能离线重算
- ODD:C?(推断为广场窄处(测试单第 4 节),未核)
- split:**CAL** — 11-20 组

### C40221-1120-PATROL3

- 路径:`/media/liang/New Volume/D1_Max-archive/field-c40221/1120/bags/patrol3-1120-173434`
- 场地 / 日期 / 机器人:C40221 现场 11-20(真机测试单「商场 + 广场」;具体哪段未核) / 2026-11-20 / C40221
- 用途:巡逻路线 3 录包,364 s;12-05 被用作离线建图对照输入
- 已知事件:
  - occ-patrol3.txt:视野表统计 1776 帧
  - wt-locimpl/runs/loc-backend/20261205-mapping M01/M02(及进行中的 M03)用本包建图:路长 159.5 m、首尾差 13.44 m(非闭环路线)
- 时钟:厂家板钟(推断);消息头 − 接收 = -19880169 s(来源:推算:patrol3 metadata 起始(接收钟)对 wt-locimpl M01 build.json first_scan(消息头钟),±1 s;mcap 未直接读取)
- 相关地图:MAP-1120-2, MAP-LOCIMPL-M01, MAP-LOCIMPL-M02
- 真值:none found
- 能力(假设编号):B01, B02, B03, B04, B05。本地最长的带前后雷达 + 双 IMU + mc_odom 的 11 月包之一
- ODD:unknown(文档未写场地)
- split:**CAL** — 11-20 组;正在用于建图参数对照,不宜再做验收

### TG1117-LIO

- 路径:`/media/liang/E/bags-level/topglove/regress/lio_bag-1117`
- 场地 / 日期 / 机器人:Top Glove 客户现场(POC,与竞品同录) / 2026-11-17 / C40221
- 用途:map-level 回归(笔记本 v6–v15 建图复用此位姿);同目录 lidars-1117.json(后雷达外参,857 帧残差 1.1 cm)、check/imu_odom.npz
- 已知事件:
  - v15 回放:可信 99%、跟踪 100%、p95 0.08 m(相对 v15 自身轨迹,非独立真值);v10 未调平可信 1–2%
- 相关地图:v15 等回归图不在本地(README:<out>/v15 路径是笔记本的)
- 真值:none found(trueheight.py「真高度」由 IMU 比力推算,不是独立真值)
- 能力(假设编号):B01。没有原始传感器数据,本地只能做建图后处理回归
- ODD:B?,C?(Top Glove 为工厂客户现场;README 提到路沿、西头高差 → 推断厂区室外,未核)
- split:**DEV** — 已在 v6–v15 反复使用;原始包若拉回也应留在 DEV

### MALL3-1102-LIO

- 路径:`/media/liang/E/bags-level/mall3-work/lio_bag`
- 场地 / 日期 / 机器人:商场(mall-c40221) / 2026-11-02(原始采集) / C40221
- 用途:Super-LIO 建图回归(bags-level)
- 已知事件:
  - 原始圈 158 m,机器人上首尾差 5.3 cm(Super-LIO现场验证-2026-11-02.md)
- 相关地图:MAP-W68-MALL3, MAP-W70-MALL3, MAP-E-SLIO-MALL3
- 真值:none found(首尾差只是闭环一致性)
- 能力(假设编号):B01。仅位姿
- ODD:A(商场室内)
- split:**DEV** — W68/W70 已反复使用

### OFFICE1-1102-ODOM

- 路径:`/media/liang/E/bags-level/superlio-office1`
- 场地 / 日期 / 机器人:办公室(office-c40221,有玻璃) / 2026-11-02(原始采集) / C40221
- 用途:LIO 前端对照(Super-LIO open / tuned vs Point-LIO)
- 已知事件:
  - 原始圈 52.8 m,首尾差 14 cm;经过玻璃段未锁错
- 相关地图:MAP-W68-OFFICE1, MAP-W70-OFFICE1*, MAP-E-SLIO-OFFICE1
- 真值:none found
- 能力(假设编号):B01, B03。仅位姿;可做前端间相对比较,不是精度真值
- ODD:A,F?(办公室室内;玻璃反射(10-28 工单 27 玻璃锁错)→ 低质量感知 F 为推断)
- split:**DEV** — W68/W70 已用

### LOCIMPL-B02-REPLAYS

- 路径:`/home/liang/Projects/D1_Max/wt-locimpl/runs/loc-backend/{20261205-b02,-b02-e01e02,-b02-e01b-rate05,-b02-e03e04,-b02-fixed}/*/lio_bag`
- 场地 / 日期 / 机器人:Sime Darby / 2026-12-05(回放日) / C40221
- 用途:定位后端对照实验输出(Super-LIO 不同初值 / 扰动)
- 已知事件:
  - 955ce1ff 之前的回放因 DDS 丢帧作废(定位后端离线对照-计划 §3)
- 时钟:RK3588 厂家板钟(雷达、雷达 IMU、/odom/mc_odom、/odom/current_pose 消息头同一个钟);消息头 − 接收 = -19880142.9 s(来源:docs/定位后端离线对照-计划.md §0(tools/bag_slice.py 抽查 B02 切片首帧);本次只读复核切片首帧:/odom/mc_odom 与 /front_lidar/imu 均 19,880,142.9 s)
- 相关地图:MAP-SD1203-1
- 真值:none found
- 能力(假设编号):B02, B03。实验结果,不是数据集;git worktree 只读
- ODD:C,A(同 SD1203)
- split:**DEV** — 12-03 派生

### PATROL-LOCAB-LIO

- 路径:`/home/liang/Projects/D1_Max/d1max-patrol/runs/{loc-ab/*,w70-dn/*.work,field-c40221/maps-build/plaza-c40221-v1.work}/lio_bag`
- 场地 / 日期 / 机器人:C40221 办公室 / 商场 / 广场 / 2026-10-28 ~ 2026-11-04(原始);回放 11 月 / C40221
- 用途:历史定位 A/B、建图回放输出
- 已知事件:
  - 原始包 turn-123414 / glass-160827 / turn-144620 已移到 OneDrive,本地只剩回放结果
- 相关地图:office-c40221 v3、MAP-W70-*、MAP-PLAZA-V1
- 真值:turn-144620 有一个卷尺标量真值(转完机身中心挪约 0.13 m),源包不在本地
- 能力(假设编号):B02, B03。实验结果
- ODD:A,C,F?(办公室(玻璃)、商场、广场)
- split:**DEV** — 历史调试输出

### SIM-NAV-ORACLE-1109

- 路径:`/home/liang/Projects/D1_Max/d1max-patrol/runs/nav-oracle-smoke-1109/DE3C_rg/*/s000/bag`
- 场地 / 日期 / 机器人:仿真 / 2026-11-09 / sim
- 用途:导航仿真冒烟(/scan、/odom、/nav_bench/actors、/plan)
- 相关地图:各用例自带 floor.pgm
- 真值:仿真真值(非真机)
- 能力(假设编号):B07。不属于真机数据切分
- ODD:sim(仿真)
- split:**N/A(SIM)** — 仿真,不进真机 DEV/CAL/VAL/ACC

## 4. 地图

| id | 场地 / 日期 | 来源 | 引擎 | 路长 m | 首尾差 m | 回环 | RTK | 关联数据集 |
|---|---|---|---|---|---|---|---|---|
| MAP-SD1203-1 | Sime Darby / 2026-12-03 | keyframes:20261203-1 | super-lio superlio | 408.1 | 0.9 | False | 无 | SD1203-FULL, SD1203-B02, LOCIMPL-B02-REPLAYS |
| MAP-SD1202-1 | Sime Darby / 2026-12-02 | keyframes:20261202-1 | super-lio superlio | 324.2 | 0.28 | False | 无 | SD1203-FULL |
| MAP-1120-2 | C40221 现场 11-20 / 2026-11-20 | keyframes:20261120-2 | super-lio f89f48d-8ff747753336 | 184.0 | 0.26 | False | 无 | C40221-1120-FOV, C40221-1120-NARROW, C40221-1120-PATROL3 |
| MAP-LOCIMPL-M01 | C40221 现场 11-20 / 2026-12-05(出图) | bag:patrol3-1120-173434 | super-lio f89f48d-8ff747753336 | 159.5 | 13.44 | False | 无 | C40221-1120-PATROL3 |
| MAP-LOCIMPL-M02 | C40221 现场 11-20 / 2026-12-05(出图) | bag:patrol3-1120-173434 | super-lio f89f48d-8ff747753336 | 159.6 | 13.44 | False | 无 | C40221-1120-PATROL3 |
| MAP-1127-INDOOR | 11-27 大场馆(会展中心,推断自 11-24 测试单)室内 / 2026-11-27 | bag:map-20261127-2-20261127T032502Z | super-lio f89f48d-8ff747753336 | 271.7 | 0.22 | True | 无 | — |
| MAP-1127-OUTDOOR | 11-27 大场馆室外 / 2026-11-27 | bag:map-20261127-1-20261127T031611Z | super-lio f89f48d-8ff747753336 | 258.3 | 3.77 | True | 无 | — |
| MAP-PLAZA-V1 | C40221 广场 / 2026-11-04 | bag:lidar | super-lio f89f48d-8ff747753336 | 327.9 | 0.51 | False | 无 | C40221-1105-PLAZA |
| MAP-PLAZA-V2 | C40221 广场 / 2026-11-04 | bag:lidar | super-lio f89f48d-8ff747753336 | 327.9 | 0.51 | True | 无 | C40221-1105-PLAZA |
| MAP-OFFICE-V1 | C40221 办公室 / 2026-10-08 | bag:c40221-office-1-20261008T052107Z | mola-lidar-odometry  | — | — | None | 无 | — |
| MAP-OFFICE-V2 | C40221 办公室 / 2026-10-13 | bag:c40221-office-2-20261013T035036Z | mola-lidar-odometry  | — | — | None | 无 | — |
| MAP-OFFICE-V3 | C40221 办公室 / 2026-10-26 | bag:c40221-office-2-20261013T035036Z | mola-lidar-odometry  | — | — | None | 无 | PATROL-LOCAB-LIO |
| MAP-OFFICE-V3-WORK | C40221 办公室 / 2026-10-26 | bag:c40221-office-2-20261013T035036Z | mola-lidar-odometry  | — | — | None | 无 | — |
| MAP-OFFICE-DUAL-1008 | C40221 办公室 / 2026-10-08 | bag:merged | mola-lidar-odometry 3.2.0-1jammy.20260909.230745 | — | — | None | 无 | — |
| MAP-W36-OFFICE2-AC | 办公室(office2) / 2026-10(W36) | bag:office2 | mola-lidar-odometry 3.2.0-1jammy.20260908.095746 | — | — | True | 无 | — |
| MAP-W68-MALL3 | 商场 / 2026-11-02 | superlio-mall3 | super-lio kf2sm-b | 154.2 | 0.05 | True | 无 | MALL3-1102-LIO |
| MAP-W68-OFFICE1 | 办公室 / 2026-11-02 | superlio-office1 | super-lio kf2sm-b | 51.2 | 0.14 | True | 无 | OFFICE1-1102-ODOM |
| MAP-W70-MALL3 | 商场 / 2026-11-03(出图) | bag:raw-bag | super-lio f89f48d-8ff747753336 | 154.1 | 0.05 | True | 无 | MALL3-1102-LIO |
| MAP-W70-OFFICE1 | 办公室 / 2026-11-03(出图) | bag:raw-bag | super-lio f89f48d-8ff747753336 | 51.1 | 0.13 | True | 无 | OFFICE1-1102-ODOM |
| MAP-E-SLIO-MALL3 | 商场 / 2026-11-02 | — | —  | — | — | — | — | MALL3-1102-LIO |
| MAP-E-SLIO-OFFICE1 | 办公室 / 2026-11-02 | — | —  | — | — | — | — | OFFICE1-1102-ODOM |
| MAP-NEWDOG2-LEGACY | unknown / 2026-10-07(文件时间) | — | —  | — | — | — | — | — |

地图小文件(build.json、floor.yaml / pgm、superlio_map.pcd、map.json 等)的 sha256 本次已算,见 JSON `maps[].files`;prior.mm(85–271 MB)只有 12-03 两张图能从 map.json 取到已记录哈希,其余 NOT_COMPUTED。12-03 两张图 map.json 记录的哈希与本次重算一致。

注意:`tools/loc_baseline_cases.json` 里 B02 的 `prior_sha256`(d06d5aaf…)不等于 20261203-1-dn1/prior.mm 的哈希(f816a632…),口径没写明(可能是目录清单哈希),使用前要确认。

## 5. 真值

- **GT-NONE-LOCAL**(none found):没有 RTK 固定解(所有 build.json geo:「录包里没有 RTK 解」)、没有全站仪 / 测量点、没有地面标记点记录;真机验证 E01(标记 + 卷尺)用户 11-24 定「不用做」,未执行
- **GT-1028-TURN144620**(exists_but_not_local):10-28 14:46 原地左转约 403°,转完机身中心挪约 0.13 m(用户卷尺量);只是一个标量,源包 turn-144620 在 OneDrive od:D1Max/现场录包/2026-10-28/
- **GT-NOT-INDEPENDENT**(not_independent):以下都不能当独立真值:11-02 mall4 竞品 Super-LIO 轨迹(同算法,4.3 cm 平均差);Top Glove trueheight(IMU 推算);12-03 B02 段 MOLA 与 Super-LIO 一致的 A 点;建图首尾差;代理「可信时间」
- **GT-PLANNED-L1L2-1207**(planned):12-07 L1/L2:地面胶带十字 P1–P8,激光测距到两面墙换算地图坐标(预期 ±3 cm、朝向 ±2°),卷尺量相邻点距离;P1–P4 = CAL,P5–P8 = ACC,ACC 录包当场 sha256 登记

## 6. 缺失 / 不在本地

- 12-02 map-2 建图录包 map-20261202-1-20261202T045758Z(22.4 GB) —— 笔记本;影响:H5、MAP-SD1202-1 重建
- 12-03 map-1 建图录包 map-20261203-1-20261203T001120Z(27.4 GB) —— 笔记本;影响:MAP-SD1203-1 重建、建图终点 vs 找位置(H5)
- Orin 12-03 journal —— 机器人上该日无记录(非轮转);影响:定位器 / 代理日志缺
- 12-03 15:06 之后的代理 / 定位器日志 —— 无来源(站点 robot-logs 只到 15:06);影响:H1、H3「477/1385/55 万」原行
- 11-27 大场馆建图包 map-20261127-1-20261127T031611Z、map-20261127-2-20261127T032502Z —— 1127/bags、bags-laptop 目录已不存在(可能在笔记本 / OneDrive);影响:MAP-1127-* 无源包,无法回放
- 11-17 Top Glove 原始包 tg-1117-102734(约 19 GB,10 个 mcap) —— OneDrive od:D1Max/现场录包/2026-11-17/topglove-ours/;影响:bags-level/bags.json 引用的路径为空
- 11-02 superlio-mall3 / mall4 / office1 原始包(raw-bag) —— OneDrive od:D1Max/现场录包/2026-11-02/(台式机 11-04 已删);影响:bags-level/bags.json 引用路径不存在
- bags-level/plaza/lidar —— 目录为空;影响:bags.json 引用失效
- 11-04 plaza-163427 —— OneDrive od:D1Max/现场录包/2026-11-04/;影响:MAP-PLAZA-V1/V2 源包
- 11-05 avoid-patrol1-144720 完整包 —— 本地只有剪辑 145530-150230;影响:误报发生时段(317 s)是否在剪辑内未核
- 11-05 当天在用的 plaza-c40221@4、mall-c40221@8 等站点图 —— 不在本地站点目录;影响:11-05 包无法在当天同版本图上回放
- 10-08 office-1 / rot-150934 / rotslow-151405 / dual-163338 / rearcal-merged;10-13 office-2;10-28 turn-123414 / glass-160827 / turn-144620 —— OneDrive od:D1Max/现场录包/<日期>/;影响:玻璃锁错、转身跳(F 类低质量感知)场景本地无原包;turn-144620 带卷尺标量真值
- d1max-patrol/runs/field-c40221/bags-1120 —— 空目录;影响:无
- 中心 IMU(/imu_driver/imu_central)数据 —— 12-03 有话题但 0 条;其他包无此话题;影响:没有机身中心 IMU,只有两路雷达 IMU
- /cmd_vel 实际下发 —— 12-03 有话题但 0 条;11-05 只有 nav 包 /cmd_vel_nav;影响:控制权 / 运动来源只能靠厂家板日志
- E:/archive/D1_Max/runs/*.tar(13 个,共 27.9 GB) —— E 盘;影响:为避免大 I/O 未展开;可能含旧回放输出 / 录包(nav-abc-1114 14 GB 等)

## 7. 最有用的数据集

**(a) 定位后端对照**
1. SD1203-B02:固定输入、已知歧义(A/B 两解)、两种后端已跑过,适合回归与重复性(DEV)。
2. SD1203-FULL:35 分钟、前后雷达 + 两 IMU + mc_odom,含真实发散、人给位置、切图;配 map-1 / map-2(DEV)。
3. C40221-1120-PATROL3:364 s 全传感器,同日图 MAP-1120-2;已在建图对照中使用(CAL)。
4. C40221-1120-NARROW:546 s,本地最长的 11 月全传感器包(CAL)。
5. C40221-1105-PLAZA:可做跨日回放(11-04 建图 MAP-PLAZA-V1/V2 → 11-05 定位)(VALIDATION)。

**(b) 感知**
1. C40221-1105-PEOPLE-W74:前后相机 + 前后雷达 + /pers/state + 热成像 / 载荷 TS(VALIDATION)。
2. C40221-1105-PEOPLE-THERMAL:同上,热成像载荷(VALIDATION)。
3. C40221-1105-AVOIDP1:点云 + costmap + obs_occ/obs_free,有已知「草坪边误报」事件(VALIDATION;已被用于排查,非盲测)。
4. C40221-1120-FOV:视野表自学习输入,带 lidars.json 外参(CAL)。
5. C40221-1120-NARROW:窄处通过,前后雷达(CAL)。

以上都**没有独立真值**:定位只能比发散 / 重复性 / 一致性,感知没有人工标注。

## 8. 注意事项

- B01–B10 编号本地没有找到正式定义(04-experiment-ledger.jsonl 只用到 B07–B10 = CI 合约 / 代理 / 核心 / 站点测试,B08 = agent)。本清单采用 capability_definitions_assumed 中的假设口径,待与基准总纲对齐后重映射。
- 消息头钟:所有真机包的消息头 = 厂家板钟,比录包接收钟慢约 19.88 Ms(230 天);偏差逐日变化(11-05 199.0 → 11-20 ≈169 → 12-03 142.9 s 尾数),必须按当天实测值换算。metadata.yaml 的起止时刻是接收钟。
- 11-05 的 lidar / nav 为两个同步录包(同一时刻起录),按一个数据集计、不能拆到不同 split。
- 体积统计:9 个 raw_field 原始数据集共 189,835,640,671 B(176.8 GiB);另有 12-03 派生瘦身包 + B02 切片 4,828,091,934 B(4.5 GiB),派生位姿包约 0.2 GiB。size 字段为 1024 进制(GiB)。
- 哈希规则:>1 GB 未计算;50 MB–1 GB 也未计算(只算 <50 MB 的小文件);所有 NOT_COMPUTED 的大文件只有 88G 原包、瘦身包、B02 切片、avoid-patrol1-cut 四处有已记录哈希。
- wt-locimpl/runs/loc-backend/20261205-mapping 可能正在用 patrol3-1120 做 M03 建图(另一个重活在读盘),本次只读 metadata,未打开 mcap。
- /home/liang/d1max_glim_{config,dense,lidaronly,liinit,test}:只有 GLIM 配置 JSON(9 月),无数据。/home/liang/superlio_ws:Super-LIO f89f48d 源码 + 编译产物(3.4 GB)+ d1max/airy.yaml、qos.yaml、run.sh,无数据。
- /home/liang/x2_nav_logs:21 个 cmd_*.csv(11-28 ~ 11-30,12 MB),属另一个项目 X2,超出范围;E:/archive/X2_Movement 下 44 个 takeover_*_sim 录包同属 X2,超出范围。
- /media/liang/New Volume/d1max-smoke:软件冒烟包与 wheel(9.9 MB),无录包。/media/liang/0C6A59446A592C28(Windows 系统盘):只在 Downloads 找到 d1max-patrol 源码 zip、D1 Max SDK 指南 PDF、URDF zip、STEP 模型,无录包。/home/liang/Projects/D1_Max/upper → /media/liang/E/D1_Max/upper:上装机械 / 打印件 CAD,无录包。
- /home/liang/Projects/D1_Max/runs:只有 field-c40221/video-1127 与空的 navigation-benchmark 目录。
- ODD 仅按文档与路径推断,带「?」的为推断未核。
- 11-05(VALIDATION)与 11-20(CAL)可能包含同一广场的不同日期 → 场地层面有泄漏风险,若基准要求按场地隔离需重新分组。
- 目前没有任何本地数据集适合 ACCEPTANCE(无真值且均已被使用);建议以 12-07 L1/L2 的 ACC 组(P5–P8)作为第一批验收集。

## 9. 能力编号(假设口径)

- B01:建图(出图质量、首尾差、回环)
- B02:全局定位 / 初始化 / 重定位(含歧义)
- B03:定位跟踪精度与稳定性(LIO / 图上定位)
- B04:里程 / IMU / 时钟 / 录包链路完整性
- B05:障碍感知(点云→栅格 / costmap / 视野表)
- B06:人员与动态目标感知(相机 / 热成像 / pers/state)
- B07:规划与运动控制(Nav2 plan / cmd_vel / 窄处)
- B08:代理信任链(会话、核对、FATAL 锁存、拒绝原因)
- B09:控制权与运行时安全监视(厂家 App 抢控制权等)
- B10:站点派单与系统级任务链
