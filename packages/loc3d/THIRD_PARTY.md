# nexwar_loc3d 第三方依赖与许可(3D-P0 专项,2026-12-11)

| 组件 | 版本 / 来源 | 许可 | 怎么用 | 商用 |
|---|---|---|---|---|
| 3D-BBS(KOKIAOKI/3d_bbs) | `41529a34a2fb9618b5ff560fb3c2363f1615666d`,CPU 版 | MIT | 链接进 `bbs_cli`(独立进程) | 可;发布时要带 MIT 版权声明 |
| Eigen(3D-BBS 自带 thirdparty) | 3d_bbs 子目录 | MPL-2.0(头文件) | 编进 `bbs_cli` | 可;MPL 文件改了要开源那些文件(我们不改) |
| Boost.Filesystem(系统包) | 1.74 | BSL-1.0 | `libcpu_bbs3d` 动态链接 | 可 |
| small_gicp(Python 轮子) | 1.0.1 | MIT | 精配 | 可;带声明 |
| numpy / scipy | 研究环境实测 2.2.6 / 1.15.3 | BSD-3 | 计算 | 可 |
| rosbags | 研究环境版本 | Apache-2.0 | 只在离线回放机读录包 | 可;不进机器人 |
| `bbs_cli.cpp` | 研究线 `6e456d62` 原样(sha256 `53580135…`) | 本公司代码 | T5 命令行 | — |

**不用**:Scan Context(CC BY-NC-SA,非商用,研究线只作对照)、KISS-Matcher(U3 不用)、MapClosures(不适用)。

**注意**:worker 是独立进程,但**进程隔离不等于许可义务自动解决**。发布包里要带上面 MIT / MPL / BSL 的
版权和许可文本(`tools/third_party.py` 的清单要补这几项,本轮没改发布流程,登记为发布前待办)。
Orin(aarch64)上 3D-BBS 和 small_gicp 的编译 / 轮子还没做过(要批准,见测试卡)。
