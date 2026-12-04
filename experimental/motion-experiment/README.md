# 受控运动实验许可（独立构建，不进生产包）

依据：定位架构 V0.2.1 §6.1「实验许可」、`docs/定位实施-Phase3评审与Phase4启动.md`。

生产运动许可在误差界和安全余量参数标定之前签不出来（这是预期行为）。标定本身要机器人动起来采数据，
所以要一份**受控运动实验许可**：

- 速度、转向、累计距离、持续时间都有上限，而且不能超过代码里写死的硬上限（`HARD_CEILING`）；
- 要有现场负责人（`Supervision`，到期就停）；
- 急停要正常（`estop_ok`），独立停车保护要在（`stop_guard_ok`，旁路进程 vel_gate 的命令有效期自停）；
- 定位可信、有已提交的会话、没有锁存这些条件照旧；误差界可以是 provisional（未标定），unknown 不行。

## 跟生产的隔离

- 代码在仓库顶层 `experimental/`，不在发布包的打包清单里（`engine/release.py` 的 `_PACK_INCLUDE`）。
- 打包时再查一遍：包里出现 `nexwar_experiment` 的任何痕迹（文件名或 import）就拒绝打包。
- 生产代码（`packages/`、`src/`）不 import 它；测试 `tests/test_experiment_build.py` 守着。
- 生产代码里没有任何配置开关能换成它。用它要单独的启动器调用 `install()`。

## 现在的状态（Phase 6，12-04）

- 许可骨架、测试，以及**启动器** `nexwar_experiment/launcher.py`（评审批准编写；**只认仿真**）：
  - 测试单（JSON）校验：编号、阶梯级别（只有 `sim-L5`）、`target: sim`、现场负责人（角色/工号）、上限不过硬上限、监督时长 ≤ 900 s；
  - 代理参数要明写 `--hal sim`，装出来的 HAL 也要是仿真机器人，否则退出码 2、什么都不起；
  - 没有任何「真机」开关、环境变量或配置；真机启动要用户另行批准，改判据并过评审；
  - 结束（到时长/距离、监督过期、急停、Ctrl-C）写 `runs/experiments/<编号>/record.json`。
- `install()` 换许可时把生产那一份的空间证据（P5-I1）、导航回执（P5-I5）接过来。

用法：

```
PYTHONPATH=<各包 src>:experimental/motion-experiment \
  python -m nexwar_experiment.launcher --card card.json -- --transport memory:// --hal sim …
```
