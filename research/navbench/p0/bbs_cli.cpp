// P0 T5: thin CLI around the upstream 3D-BBS CPU library (KOKIAOKI/3d_bbs, MIT). Research only.
// Map:     float32 little-endian xyz triples (file MAP).
// Queries: file QUERIES = repeated [int32 n][n * 3 float32] blocks, already in a gravity-aligned base frame.
// Output:  one JSON line per query on stdout: {"i", "ok", "score_pct", "ms", "timeout", "T": [16 row-major]}.
// Args: MAP QUERIES min_level_res max_level score_pct timeout_ms threads roll_pitch_deg [voxel_dir]
#include <cpu_bbs3d/bbs3d.hpp>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

static std::vector<Eigen::Vector3d> read_xyz(std::ifstream& f, int n) {
  std::vector<float> b(3 * n);
  f.read(reinterpret_cast<char*>(b.data()), sizeof(float) * 3 * n);
  std::vector<Eigen::Vector3d> p(n);
  for (int i = 0; i < n; ++i) p[i] = Eigen::Vector3d(b[3 * i], b[3 * i + 1], b[3 * i + 2]);
  return p;
}

int main(int argc, char** argv) {
  if (argc < 9) {
    std::cerr << "usage: MAP QUERIES min_level_res max_level score_pct timeout_ms threads roll_pitch_deg [voxel_dir]\n";
    return 2;
  }
  std::ifstream fm(argv[1], std::ios::binary | std::ios::ate);
  const int nm = static_cast<int>(fm.tellg() / (3 * sizeof(float)));
  fm.seekg(0);
  auto map = read_xyz(fm, nm);
  const double res = std::stod(argv[3]);
  const int lev = std::stoi(argv[4]);
  const double pct = std::stod(argv[5]);
  const int tmo = std::stoi(argv[6]);
  const int thr = std::stoi(argv[7]);
  const double rp = std::stod(argv[8]) * M_PI / 180.0;

  cpu::BBS3D b;
  auto t0 = std::chrono::steady_clock::now();
  if (argc > 9 && b.set_voxelmaps_coords(argv[9])) {
    std::cerr << "voxelmaps loaded\n";
  } else {
    b.set_tar_points(map, res, lev);
    b.set_trans_search_range(map);
    if (argc > 9) b.save_voxelmaps_pcd(argv[9]), b.save_voxel_params(argv[9]);
  }
  double build_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
  std::cerr << "{\"map_points\":" << nm << ",\"build_ms\":" << build_ms << "}\n";
  b.set_angular_search_range(Eigen::Vector3d(-rp, -rp, 0.0), Eigen::Vector3d(rp, rp, 2 * M_PI));
  b.set_score_threshold_percentage(pct);
  if (tmo > 0) {
    b.enable_timeout();
    b.set_timeout_duration_in_msec(tmo);
  }
  b.set_num_threads(thr);

  std::ifstream fq(argv[2], std::ios::binary);
  int i = 0;
  while (true) {
    int32_t n = 0;
    if (!fq.read(reinterpret_cast<char*>(&n), sizeof(n))) break;
    auto src = read_xyz(fq, n);
    b.set_src_points(src);
    b.localize();
    Eigen::Matrix4d T = b.get_global_pose();
    std::printf("{\"i\":%d,\"ok\":%s,\"score_pct\":%.4f,\"ms\":%.1f,\"timeout\":%s,\"T\":[", i,
                b.has_localized() ? "true" : "false", b.get_best_score_percentage(), b.get_elapsed_time(),
                b.has_timed_out() ? "true" : "false");
    for (int r = 0; r < 4; ++r)
      for (int c = 0; c < 4; ++c) std::printf("%s%.6f", (r || c) ? "," : "", T(r, c));
    std::printf("]}\n");
    std::fflush(stdout);
    ++i;
  }
  return 0;
}
