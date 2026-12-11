#!/usr/bin/env bash
# 编 bbs_cli(T5 用的 3D-BBS 命令行;源码与研究线 6e456d62 的 research/navbench/p0/bbs_cli.cpp 逐字节相同,
# sha256 5358013571f2b066…)。上游库 KOKIAOKI/3d_bbs 固定在 41529a34a2fb9618b5ff560fb3c2363f1615666d(MIT),
# 只编 CPU 版(BUILD_CUDA=OFF,Release)。不在 CI 里跑;Orin 上编译和实测要单独批准(见测试卡)。
# 只编前端(库已装好):ONLY_CLI2=1 native/build_bbs.sh <源码> <前缀> <输出>
# 用法:native/build_bbs.sh <3d_bbs 源码目录> <安装前缀> <输出目录>
set -euo pipefail
SRC=${1:?3d_bbs 源码目录}; PREFIX=${2:?安装前缀}; OUT=${3:?输出目录}
want=41529a34a2fb9618b5ff560fb3c2363f1615666d
got=$(git -C "$SRC" rev-parse HEAD)
[ "$got" = "$want" ] || { echo "3d_bbs 版本不对:$got(要 $want)" >&2; exit 1; }
here=$(cd "$(dirname "$0")" && pwd)
echo "5358013571f2b06609a131481f6ddc79f3c88233716977e942002de08ab33e4a  $here/bbs_cli.cpp" | sha256sum -c -
if [ -z "${ONLY_CLI2:-}" ]; then
cmake -S "$SRC" -B "$OUT/3d_bbs" -DBUILD_CUDA=OFF -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX"
cmake --build "$OUT/3d_bbs" -j "${JOBS:-4}"
cmake --install "$OUT/3d_bbs"
g++ -O3 -std=c++17 -fopenmp "$here/bbs_cli.cpp" -I"$PREFIX/include" -I"$SRC/bbs3d/include" \
  -I"$SRC/thirdparty/Eigen" -L"$PREFIX/lib" -lcpu_bbs3d -Wl,-rpath,"$PREFIX/lib" -o "$OUT/bbs_cli"
sha256sum "$OUT/bbs_cli"
fi
# 工程模式(第 3 轮):每个查询自带范围 / 超时的 bbs_cli2(冻结的 bbs_cli 不动)
g++ -O3 -std=c++17 -fopenmp "$here/bbs_cli2.cpp" -I"$PREFIX/include" -I"$SRC/bbs3d/include" \
  -I"$SRC/thirdparty/Eigen" -I/usr/include/eigen3 -L"$PREFIX/lib" -lcpu_bbs3d -lboost_filesystem \
  -Wl,-rpath,"$PREFIX/lib" -o "$OUT/bbs_cli2"
sha256sum "$OUT/bbs_cli2"
