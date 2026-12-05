# CI-1 site 组 94 个失败的分类（2026-12-05）

> 第 2 阶段评审 §5、§六：原始 FAIL 记录保留，**不改写为 PASS**；92 个疑似磁盘耦合要用可注入的磁盘采样做受控对照；2 个控制权测试先对照已批准的策略。

## 1. 原始记录（保留）

| 项 | 内容 |
|---|---|
| 运行 | `CI1-site`，研究基线 `61adc848`，`run_ci1.sh`（`env -i`，去掉 ROS 环境），台账里有对应条目 |
| 结果 | site 组 2737 个测试，**94 FAIL**，状态 FAIL（不改） |
| 证据 | `runs/navigation-benchmark/ci1-r2/site/junit.xml`；stdout 里「起飞前检查未通过: storage(盘已用 90% …)」共出现 1691 次 |

## 2. 受控对照：只换磁盘采样

| 项 | 内容 |
|---|---|
| 方法 | 同一批 94 个失败测试的 ID，同一个 `env -i` 环境，同一块根盘上的 basetemp。只换 `shutil.disk_usage`：由研究插件 `research/navbench/ci/fake_disk_plugin.py` 注入（不在仓库测试树里） |
| 脚本 | `research/navbench/ci/run_disk_ab.sh` |
| 台账 | `CI1-site-diskab-0.50`、`CI1-site-diskab-0.95` |

| 注入的盘占用 | 通过 | 失败 | 失败的是哪些 |
|---|---|---|---|
| 50% | 92 | 2 | `test_site_w73_r4::test_外审r4_6_…`、`test_site_w73_r5::test_reclaim_is_bounded_…` |
| 95% | 0 | 94 | 全部；日志 638 次 storage 拒绝 |

**结论**：92 个失败的原因是测试读到宿主机的真实磁盘：起飞前检查 `engine/preflight.py:239` 直接调 `shutil.disk_usage`，没有注入点；开发机根盘达到 90% 时，这 92 个测试一起失败。同一份代码换一台机器结果就不同，这是**测试隔离缺陷**。

生产行为本身正确：盘 ≥ 90% 拒绝出发，正是规范要的。

## 3. 两个控制权测试

| 项 | 内容 |
|---|---|
| 已批准的策略 | 用户 12-05 决定，提交 `1d9e2ca4`「Control retake: manual confirm when control state is unknown」：<br>· 控制权状态说不清时不自动反复拿；重连后只试一次，没成就等人工确认（或厂家明确释放）；<br>· 定时再拿只在 `NEXWAR_CTRL_RETAKE=periodic`（台架 / 仿真）时打开；<br>· 拿回控制权**不**恢复任务；<br>· 不抢厂家 App |
| 运行代码 | `runtime.py` 的 `_reclaim`：`_reclaim_left = HAL_RECLAIM_TRIES if AUTO_RETAKE else 0`。与策略一致 |
| 两个测试 | 期望的是「重连后接着再拿」「有上限地重拿 7 次」，即 periodic 模式的行为。`1d9e2ca4` 更新了 robot-agent 的测试，但漏了这两个 site 测试 |
| 为什么必过 CI 没发现 | 这两个测试需要真 mosquitto。CI 里 site 组装不上 mosquitto 就跳过；本机有 `/usr/sbin/mosquitto`，所以跑到了 |
| 结论 | 测试过时，代码符合已批准的策略（「先对照策略再改测试」已做） |

## 4. 修复（分支 `ci/site-test-isolation`，基于 `61adc848`；只改测试，不改生产代码，不合并）

| 改动 | 内容 |
|---|---|
| `packages/site-node/tests/conftest.py` | autouse 夹具 `_测试盘`：只替换 `preflight` 模块里的 `shutil`，固定为「盘用 50%」。夹具 `盘用量(比例)` 测低空间；标记 `real_disk` 量真盘。生产的起飞前检查照旧量真盘 |
| `test_site_schedule.py` | 新增 `test_盘用到95_起飞前检查拒绝出发_原因写storage`：低空间必须拒绝（反例）。「盘够照常派、走完」由原有用例覆盖 |
| `test_site_w73_r4.py` | 新增默认策略的反例：`test_用户1205_重连后第一次拿控制权失败_默认不再自己拿_等人确认`（只试一次、不拿控制权）。原测试改名为「台架定时再拿模式」，用 `monkeypatch` 打开 `AUTO_RETAKE` |
| `test_site_w73_r5.py` | 新增默认策略的反例：`test_用户1205_人工接管不重拿_断线重连只试一次_急停保持`。原测试只在 `AUTO_RETAKE` 下测上限 |

验证：

- 改过的三个模块 46 个测试全部通过（盘仍是 95% 的开发机上）。
- **变异检查**：设 `NEXWAR_CTRL_RETAKE=periodic`（相当于代码改回自动重拿）后，两条新默认策略测试**失败**，说明它们能抓住「自动抢回控制权」这类回归。
- **整个 site 组在修复分支上完整重跑**（宿主根盘当时 93%，仍高于 90% 门槛）：
  - 2740 个测试，2736 个一次通过；
  - 另外 4 个失败，原因是 basetemp 放在外置盘 E 上：E 是 NTFS，不接受 `?*` 等文件名，AF_UNIX 路径也超长。这 4 个改到 tmpfs 上单独重跑全部通过（`runs/navigation-benchmark/cifix/site-junit.xml`、`site-rerun4-tmpfs-junit.xml`）。
  - **修复分支上 site 组 0 个真实失败**，基线是 94 个。
  - 教训：basetemp 要放在 Linux 文件系统上（tmpfs 或 ext4），不能放 NTFS。

## 5. 仍然存在的问题（不在这个分支里解决）

| 问题 | 建议 |
|---|---|
| 必过 CI 的 site 组没有 mosquitto，W00c1 strict xfail 和依赖 broker 的测试在 PR 上被跳过（SF8） | 给 site 组装 mosquitto（apt），或单独设一个必跑的 broker 作业。缺依赖时应报 SKIP / NOT_RUN，不能当作全过 |
| 别的测试是否也读宿主机状态（时钟、网卡、CPU） | 已知只有磁盘；没有系统排查 |
| ruff 版本：CI 钉 0.16.5，本研究的 venv 装到 0.17.6，后者在旧文件上多报 I001 | 只检查了改动文件 |
