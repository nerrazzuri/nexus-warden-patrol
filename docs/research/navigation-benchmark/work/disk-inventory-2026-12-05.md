# 开发机磁盘盘点（2026-12-05 12:05，只读）

> 第 2 阶段评审 §5：根盘 96% 是 P0 环境阻断。先盘点两块盘，只清本研究自己可重建的临时数据。**别的会话、原始证据、有效回滚版本一概不动**。下面列出的「候选」只供用户决定，本研究不删。

## 1. 现状

| 盘 | 容量 | 已用 | 剩余 | 占用率 | 目标（评审：≥ 20% 可用） | 缺口 |
|---|---|---|---|---|---|---|
| 根盘 `/` | 223 G | 201 G | 12 G | 95% | ≥ 45 G 可用 | 约 33 G |
| 外置盘 E | 237 G | 182 G | 55 G | 77% | ≥ 47 G 可用 | 已满足（上午只剩 34 G，期间有人清理了约 21 G，不是本研究） |

根盘 ≥ 90% 已经造成实际影响：CI site 组 92 个失败（见 `ci1-classification.md`）。

## 2. 本研究自己的占用与清理

| 项 | 位置 | 大小 | 处理 |
|---|---|---|---|
| CI-1 site 组的 pytest 临时目录 | `/tmp/pytest-of-liang/pytest-74`（09:21–10:22，与 site 组 junit 时间一致） | 1.8 G | **已删**（可重建） |
| 上一轮 site 失败重跑的临时目录 | `/dev/shm/navbench-site-tmp` | 72 M | 上一轮已删 |
| 实验输出 | `runs/navigation-benchmark/` | 约 60 M | 保留（证据） |
| venv | `navigation_research/.venv`、`research/.venv` | 132 M + 25 M | 保留（实验要用） |
| 修复分支的 worktree 与 venv | `/media/liang/E/navbench-wt/{sf9fix,cifix}` | 500 M | 放在外置盘；分支处理完可删 |
| 会话临时目录 | `/tmp/claude-1000/s/465347536984` | 约 10 M | 保留 |

本研究今后把所有大的临时目录（pytest basetemp、worktree、venv）都放到外置盘，不再写根盘。

## 3. 根盘上的大户（都不是本研究的，只列出不动）

| 位置 | 大小 | 最近修改 | 说明 / 候选 |
|---|---|---|---|
| `/tmp/claude-1000/`（其他 Claude 会话的临时目录） | 17 G | 当天 | 其中 `-home-liang-Projects-D1-Max` 7.1 G、`-home-liang-Projects-x2-development` 5.1 G、`fz` 1.9 G、`-home-liang` 2.1 G。归各自会话；会话结束后可清 |
| `/tmp/review-1.1` | 3.0 G | 11-29 | 旧评审目录；候选 |
| `/tmp/pytest-of-liang/pytest-73`、`pytest-75` | < 1 M | 当天 | 别的进程；不动 |
| `/home/liang/Downloads` | 12 G | — | 用户自己的；不动 |
| Android 工具链（`Android`、`.android`、`.gradle`） | 约 18 G | — | App 开发要用；不动 |
| `d1max-patrol/runs` | 13 G | — | 现场数据与地图（B04 用的地图在这里）；**证据，不动** |
| 旧 worktree `wt-*`（约 25 个） | 每个 0.25–3.5 G，合计约 12 G | 11-10 至 12-05 | 已合并的可由用户清理；`wt-locimpl`（定位 Agent 在用）**不动** |
| `/home/liang/.claude`、`.codex`、`.cache`、`.npm`、`.local` | 合计约 19 G | — | 工具缓存；用户决定 |

## 4. 建议（等用户决定）

1. 根盘要回到 ≥ 20% 可用，需要腾出约 33 G。只靠本研究能清的不够，需要用户或各会话的负责人从第 3 节里挑。
2. 在根盘恢复之前：
   - 重型安装（MOLA 3.6、Autoware NDT）一律放外置盘的独立环境；
   - 全量 CI 重跑把 basetemp 放到外置盘；
   - 本研究不在根盘新增超过 100 M 的数据。
3. 外置盘 E 目前 77%，有 55 G 剩余，可以承担候选算法的独立环境（每个预计 1–3 G，安装前逐个登记）。
