// 3D-P0 round 3 (engineered mode): thin CLI around the upstream 3D-BBS CPU library (KOKIAOKI/3d_bbs @41529a3, MIT).
// Unlike the frozen bbs_cli.cpp (research reproduction, unchanged), every query carries its own search range and
// timeout, so a local query only searches its window and the caller can bound the wait by the overall deadline.
// Args:   MAP min_level_res max_level score_pct threads roll_pitch_deg     (queries on stdin)
// Map:    float32 little-endian xyz triples.
// Query:  int32 n, int32 mode (0 = whole map, 1 = window), int32 timeout_ms,
//         float64 x0, y0, x1, y1, yaw0, yaw1 (window box in the map frame, yaw range in rad; ignored for mode 0),
//         then n * 3 float32 points (gravity-aligned base frame).
// Output: one JSON line per query: {"i","ok","score_pct","ms","timeout","mode","T":[16 row-major]}.
#include <cpu_bbs3d/bbs3d.hpp>
#include <cmath>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

static std::vector<Eigen::Vector3d> read_xyz(std::istream& f, int n) {
  std::vector<float> b(3 * static_cast<size_t>(n));
  f.read(reinterpret_cast<char*>(b.data()), sizeof(float) * 3 * n);
  std::vector<Eigen::Vector3d> p(n);
  for (int i = 0; i < n; ++i) p[i] = Eigen::Vector3d(b[3 * i], b[3 * i + 1], b[3 * i + 2]);
  return p;
}

int main(int argc, char** argv) {
  if (argc < 7) {
    std::cerr << "usage: MAP min_level_res max_level score_pct threads roll_pitch_deg  (queries on stdin)\n";
    return 2;
  }
  std::ifstream fm(argv[1], std::ios::binary | std::ios::ate);
  const int nm = static_cast<int>(fm.tellg() / (3 * sizeof(float)));
  fm.seekg(0);
  auto map = read_xyz(fm, nm);
  const double res = std::stod(argv[2]);
  const int lev = std::stoi(argv[3]);
  const double pct = std::stod(argv[4]);
  const int thr = std::stoi(argv[5]);
  const double rp = std::stod(argv[6]) * M_PI / 180.0;

  cpu::BBS3D b;
  auto t0 = std::chrono::steady_clock::now();
  b.set_tar_points(map, res, lev);
  b.set_trans_search_range(map);
  const auto whole = b.get_trans_search_range();
  double build_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
  std::cerr << "{\"map_points\":" << nm << ",\"build_ms\":" << build_ms << "}\n";
  b.set_score_threshold_percentage(pct);
  b.set_num_threads(thr);
  b.enable_timeout();

  int i = 0;
  while (true) {
    int32_t hdr[3];
    double box[6];
    if (!std::cin.read(reinterpret_cast<char*>(hdr), sizeof(hdr))) break;
    if (!std::cin.read(reinterpret_cast<char*>(box), sizeof(box))) break;
    const int n = hdr[0], mode = hdr[1], tmo = hdr[2];
    auto src = read_xyz(std::cin, n);
    if (!std::cin) break;
    if (mode == 1) {
      b.set_trans_search_range(Eigen::Vector3d(box[0], box[1], whole.first.z()),
                               Eigen::Vector3d(box[2], box[3], whole.second.z()));
      b.set_angular_search_range(Eigen::Vector3d(-rp, -rp, box[4]), Eigen::Vector3d(rp, rp, box[5]));
    } else {
      b.set_trans_search_range(whole.first, whole.second);
      b.set_angular_search_range(Eigen::Vector3d(-rp, -rp, 0.0), Eigen::Vector3d(rp, rp, 2 * M_PI));
    }
    b.set_timeout_duration_in_msec(tmo > 0 ? tmo : 1);
    b.set_src_points(src);
    b.localize();
    Eigen::Matrix4d T = b.get_global_pose();
    std::printf("{\"i\":%d,\"ok\":%s,\"score_pct\":%.4f,\"ms\":%.1f,\"timeout\":%s,\"mode\":%d,\"T\":[", i,
                b.has_localized() ? "true" : "false", b.get_best_score_percentage(), b.get_elapsed_time(),
                b.has_timed_out() ? "true" : "false", mode);
    for (int r = 0; r < 4; ++r)
      for (int c = 0; c < 4; ++c) std::printf("%s%.6f", (r || c) ? "," : "", T(r, c));
    std::printf("]}\n");
    std::fflush(stdout);
    ++i;
  }
  return 0;
}
