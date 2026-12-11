#!/usr/bin/env bash
# 3D-R01: rebuild the T5 CLI exactly as used by the frozen U3 (3D-BBS CPU, upstream KOKIAOKI/3d_bbs, MIT).
# Usage: build_t5.sh PREFIX OUT_BIN [SRC_DIR]
#   SRC_DIR: an existing checkout at 41529a34 (otherwise cloned). Recorded original build (2026-12-05):
#   GCC 11.4.0 (Ubuntu 22.04), CMAKE_BUILD_TYPE=Release, BUILD_CUDA=OFF, USE_THIRDPARTY_EIGEN=OFF, system Eigen3,
#   Boost 1.74 filesystem, OpenMP; bbs_cli RUNPATH = PREFIX/lib. The exact bbs_cli compile flags were not logged in
#   2026-12; this script uses -O2 -std=c++17. Check 2026-12-11 (against the existing PREFIX library, not a fresh
#   library build or fresh clone): rebuilt bbs_cli sha256 == original 6466ba72a7d0e009..., outputs identical (6 queries).
set -euo pipefail
PREFIX=$1; OUT=$2; SRC=${3:-}
H=$(cd "$(dirname "$0")" && pwd)
REV=41529a34a2fb9618b5ff560fb3c2363f1615666d
if [ -z "$SRC" ]; then
  SRC=$(mktemp -d)/3d_bbs
  git clone -q https://github.com/KOKIAOKI/3d_bbs.git "$SRC"
  git -C "$SRC" checkout -q $REV
fi
[ "$(git -C "$SRC" rev-parse HEAD)" = "$REV" ] || { echo "3d_bbs not at $REV"; exit 2; }
if [ ! -f "$PREFIX/lib/libcpu_bbs3d.so" ]; then
  B=$(mktemp -d)
  cmake -S "$SRC" -B "$B" -DCMAKE_BUILD_TYPE=Release -DBUILD_CUDA=OFF -DUSE_THIRDPARTY_EIGEN=OFF -DCMAKE_INSTALL_PREFIX="$PREFIX"
  cmake --build "$B" -j4 && cmake --install "$B"
fi
c++ -O2 -std=c++17 -fopenmp -I"$PREFIX/include" -I/usr/include/eigen3 "$H/../p0/bbs_cli.cpp" \
  -L"$PREFIX/lib" -lcpu_bbs3d -lboost_filesystem -Wl,-rpath,"$PREFIX/lib" -o "$OUT"
echo "built $OUT"
