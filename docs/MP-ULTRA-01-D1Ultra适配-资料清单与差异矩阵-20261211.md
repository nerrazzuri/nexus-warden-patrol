# MP-ULTRA-01：D1 Ultra 适配 —— 资料清单、适配器设计、差异矩阵（12-11）

状态：**资料收集 + 设计**。仓库里关于 D1 Ultra 只有一句（`docs/V2-路标.md:107`：「支持 D1 EDU、D1 Ultra（没有雷达，要上装带雷达）」），没有 SDK、手册、实物数据。下面矩阵里 Ultra 一列除这一条外**全部 UNKNOWN**，不推测。

---

## 1. 要向厂家 / 硬件负责人要的资料（按阻断程度排序）

| # | 资料 | 为什么要 | 阻断什么 |
|---|---|---|---|
| 1 | **SDK 包 + 版本号 + 开发指南**（跟 D1 Max 的 RobotSDK 0.2.0 是不是同一套？头文件 diff） | 决定能不能共用 SDK 客户端代码 | 适配器整体 |
| 2 | **控制接口**：运动命令形式（速度 / 步态）、下发频率要求、控制权获取 / 释放 / 丢失回调、释放后能否再抢（D1 Max 放了要重启 RK3588） | 控制权与安全停 | 自主运动 |
| 3 | **停车能力**：软急停、硬急停、断链后行为（多久自己停）、停车距离 / 时延实测或规格 | 能力档案 `braking`；运动许可 | 自主运动 |
| 4 | **里程**：数据结构、坐标系、频率、时间戳含义与**时钟域**、有没有序号 | SRC-01 证据等级 | 局部恢复、近场外推 |
| 5 | **IMU**：频率、四元数顺序（D1 Max 的 MotionData 是 wxyz、ImuData 是 xyzw）、时间戳 | 姿态、冲击判断 | 跌倒 / 倾斜保护 |
| 6 | **机身**：长宽高、重量、最大载荷、上装安装面与接口、供电 | 能力档案 `envelope` / `payload` | 路线检查、守卫 |
| 7 | **运动**：最高速度（各档）、角速度、能否横移、台阶 / 坡度 / 楼梯能力、姿态（站 / 趴 / 其他） | 能力档案 `motion` / `terrain` | 规划、限速 |
| 8 | **雷达**：本体没有（已知）。上装雷达型号、安装位置、驱动、时钟方式 | SRC-02、D71 识别 | 定位、避障 |
| 9 | 相机、灯、语音等外设接口 | 业务功能 | 非安全 |
| 10 | 故障上报方式（推一次还是快照） | `HalCapabilities.faults` | 故障锁存策略 |
| 11 | 回充 | `recharge_mode` | 非安全 |
| 12 | 一台样机（或远程可登录的样机）+ 一段静止 / 低速的原始数据 | 核实 4、5、8 | 所有 `vendor_verified` |

## 2. 差异矩阵

已知 = 仓库里有代码或文档依据；UNKNOWN = 没有资料。

| 项 | D1 Max（已知） | D1 Ultra |
|---|---|---|
| 厂家 / 系列 | 智元四足 D1 系列 | UNKNOWN（名字看是同系列，**未核实**） |
| SDK | RobotSDK 0.1.1 / 0.2.0（`refs/robot-sdk`），C++，回调式 | UNKNOWN |
| SDK 跑在哪 | 机身 RK3588，我们的旁路 `patrol_agent` 在它上面，TCP 给 Orin 上的代理 | UNKNOWN |
| 运动命令 | 速度命令，旁路限 `kMaxWalkSpeed` 0.5 m/s、单次 10 s；建议 50 Hz | UNKNOWN |
| 控制权 | 抢到后不放；`release_control` 不支持（放了要重启 RK3588）；`OnControlLost` 回调 | UNKNOWN |
| 急停 | 软急停（状态帧确认）、硬急停状态；启动时故障确认锁 | UNKNOWN |
| 里程 | `OnMcData` / `MotionData`：位姿、机体速度、`time_stamp` ns（时钟域未核实）；无序号 | UNKNOWN |
| IMU | `OnImuData`，四元数 xyzw；旁路降到 20 Hz 发 | UNKNOWN |
| 雷达 | 本体不给（HAL `lidar: False`）；上装 RS-Airy 前 + 后雷达，走 ROS | **本体无雷达，要上装**（唯一已知） |
| 横移 | 支持（`max_vy`） | UNKNOWN |
| 姿态 | 站 / 趴 | UNKNOWN |
| 档位 | 低速档（自主）、遥控临时中速档 | UNKNOWN |
| 车身 | 0.93 × 0.48 m（provisional） | UNKNOWN |
| 回充 | 不做 | UNKNOWN |
| 故障 | `fresh`（不保证快照） | UNKNOWN |
| 标定 | 外参来自 DIFOP + 每张图 `frames.json` | **无**；D1 Max 标定在 Ultra 上 → INVALID（第 4 轮已实现） |

## 3. 适配器设计

### 3.1 结构

```
packages/adapter-d1ultra/            ← 新包，独立，不 import adapter-d1max
  hal.py        D1UltraHal：实现 nexwar_contract.hal 的 HAL 接口
  profile/      D1 Ultra 能力档案（MP-CORE-01 格式；拿到资料前字段都是 unknown）
  sidecar/      若 SDK 需要机身侧进程：独立源码，不拷 D1 Max 旁路
```

### 3.2 规则

1. **不拷 D1 Max 专属逻辑**：D1 Max 的旁路、速度门、控制权处理、故障锁存、`_READY_MOTIONS` 映射都是按 D1 Max 实测写的，Ultra 一律重写并单独测。
2. **可以共享的只有两类**：
   - 契约层（`nexwar_contract`：HAL 接口、`odom_evidence`、`sensor_evidence`、`robot_profile`、`pose_evidence`、`map_identity`）—— 本来就是机型无关的；
   - 如果 §1 第 1 项证明 SDK 头文件**逐字相同**，可以把「SDK 帧 → JSON」的编解码抽成一个 `d1-family` 公共库；任何一处不同就不共享。抽公共库本身要评审（会动 D1 Max 旁路）。
3. **不复用未核实的标定**：外参、时钟域、车身尺寸、制动参数在 Ultra 上全部从 `unknown` 开始。
4. **能力上报诚实**：拿不到的能力在 `HalCapabilities` 里报 `False` / 0，不照抄 D1 Max。
5. **代理侧**：代理按 MP-CORE-01 读档案；Ultra 档案的安全必需字段是 `unknown` → 只能遥控，不签自主运动许可。代理代码里**不加** `if model == "d1ultra"` 分支，差异全部走档案和 HAL 能力。

### 3.3 验收路线（拿到资料以后）

1. SDK 头文件 diff 报告 → 决定 §3.2 第 2 条。
2. 桌面仿 HAL（不连真机）+ 契约测试。
3. 样机静态：控制权、急停、里程 / IMU 时间核实（SRC-01 §5 同方法）。
4. 样机低速：停车距离 / 时延实测 → 档案 `braking` 升 `measured`。
5. 上装雷达：D71 识别 + SRC-02 采集身份 + 标定。
6. 以上全部通过后，才谈自主运动（单独评审）。

## 4. 现在能做 / 不能做

- 能做（不依赖资料）：新包骨架 + 「全 unknown」档案 + 「缺档案只能遥控」的测试。**本轮没做**，等本设计评审。
- 不能做：任何数值、任何真机行为。
