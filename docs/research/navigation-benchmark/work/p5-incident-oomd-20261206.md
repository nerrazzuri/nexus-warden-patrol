# 第5阶段内存事故记录（2026-12-06）

状态：事故已记录；受影响实验保持 NOT_RUN / 中断，**不重跑**（用户 2026-12-06 指示：暂不重跑 PATROL3 等高内存任务，不改系统 OOM/Swap/资源配置）。

## 事实（systemd-oomd 日志，原文见本地证据目录）
| 时间 | 被杀单元 | user@1000 PSI |
|---|---|---|
| 12:30:52 | 终端 scope vte-spawn-81e2b4c9（本会话） | 61.30% |
| 12:46:07 | 终端 scope vte-spawn-7b516313（本会话） | 71.91% |
| 12:52:13 | 终端 scope vte-spawn-7da2541b（本会话） | 67.17% |
| 12:58:01 | 终端 scope vte-spawn-4d49025a（**非本会话，内容未知**，由我的单独测量诱发） | 65.87% |
| 12:58:16 | r58probe.service（我的 8 GB 上限测量单元） | 76.63% |

规则：user@1000.service 内存 PSI > 50% 持续 > 20 s 即整 scope 击杀；setsid 不能逃出终端 cgroup。
诱因：R58 PATROL3（16 GB 包）5 s 内 RSS 约 4.2 GB，叠加 Swap 已用约 10 GB 及其他会话负载。

## 受影响实验
- R58 PATROL3：三次中断（.interrupted-1233/1250/1252），结论 NOT_RUN。
- R55 B-FP：三次中断，之后在 MemoryMax=3G 单元 + PSI>40 守护下完成。
- R53 PATROL1：一次中断（.interrupted-1233），之后在同样受限单元中完成。
- R53 SD1203-POC：.error-bagmeta 为 bag 元数据缺 storage_identifier 的错误行（非内存事故，一并保留）。

## 证据（本地，runs/ 不入库）
`runs/navigation-benchmark/p5/incident-oomd-20261206/`：journal-systemd-oomd.txt、journal-oom-grep.txt、journal-user-units.txt、
MANIFEST.sha256（91 个文件：上述中断目录、lane_r53*/r55*/r58* 日志与本目录导出）。证据文件已设为只读，未删除或改写任何原始记录。

## 之后的执行约束
GPU / 大包任务先单独测内存；一律 `systemd-run --user -p MemoryMax=3G` 独立单元 + PSI 守护；不改系统级 oomd / Swap 配置。
