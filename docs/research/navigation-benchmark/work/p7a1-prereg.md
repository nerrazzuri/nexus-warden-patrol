# 第 7A.1 阶段预注册（RES，2026-12-07 起，只追加）

## 0. 启动核对（2026-12-07 20:49）

**基线**：指令 §1 的 15 个 SHA 都存在。RES 起点是 `e5297ce1`（已推送）。DEV 只读用 `dev-phase7a@cbe7aba5`（代码回归 `c78bc3c1`），新建分离工作树 `/media/liang/E/navbench-wt/p7a1-dev`。

**研究工作树**：继续用专属隔离工作树 `navigation_research`（分支 `research/navigation-benchmark`，其他 Agent 不用它），以新提交前进，保留 `e5297ce1`。

**D1 EDU**：
- 本地 `nexwar-d1edu@268159b`，即 `main` = `origin/main`。
- 雷达是 **N10P**（USB 串口），不是 M10，见提交 `fed563a`。
- PR #398 = 主仓库分支 `feat/w80-d1edu-model@8d416731`（本地 ref），只当源码候选。
- 本机断网，GitHub 上 PR 的实际状态 / SHA 是 **UNKNOWN**。

**DEV 交付**：D81–D89 都没有交付，`dev-phase7a` 最新是 `cbe7aba5`。

**资源**：可用内存 11 GiB，PSI some / full = 0，swap 已用 9.8 / 16 GiB，`/` 剩 45 GB，E 盘剩 35 GB。并发任务：X2_Movement `ub1a` 评估（多个约 2 GB 进程）和 `demo37k`，都不碰。

**本轮立即做（轻量）**：
- R81 / R82 / R89：只读审计；
- R84 / R86：可运行的独立逐拍裁判和合成自检；
- R83：确定性最小反例，在 `r76_freespace.py` 基础上扩展，沿用射线投射方案，先测峰值；
- R87：已有日志复核；
- R88：实验准备；
- R90：契约自检设计。

**要等的**：
- D85 / D86 → R84 实测；
- D87 → R86；
- D88 → R83 候选复核；
- D89 → R87 / R88；
- D83 / D84 → R89；
- D81 / D82 → R90。

**R85**：只做触发器 / 裁判自检和预注册，**不注入**。

**重负载**：真实引擎回放、Nav2 批量、整包点云，都先向所有者申请排他窗口。

**等待方式**：不用会匹配到自身的 `pgrep` 循环。用 `systemd-run --wait` 或持有已知 PID，设有界超时，停止时核对本线子进程。
