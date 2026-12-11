// SRC-01 里程源端证据:旁路这一侧的计数与报文片段(诊断版用;默认编译不启用)。
//
// 在厂家 OnMcData 回调**入口**(节流之前)发号:
//   cb  = 这次启动里第几个厂家回调(节流掉的也占号)
//   fwd = 第几个真正发出去的里程帧
//   thr = 累计被节流掉的回调数         —— 恒有 cb == fwd + thr
// 接收端据此分得清「旁路节流」和「链路上丢了」(fwd 跳号),不用拿最小发送间隔去猜。
// 厂家 MotionData.time_stamp 原样(纳秒)发,不截断、不平移;它的时钟域没核实之前只是
// vendor_unverified,不能当源端时间用。旁路收到时刻用 steady_clock(单调),不用墙钟。
// 不链接厂商 SDK(test_odom_evidence.cpp)。
#pragma once

#include <cstdint>
#include <cstdio>
#include <mutex>
#include <random>
#include <sstream>
#include <string>

namespace odomev {

class Counter {
 public:
  /// min_interval_ms:节流间隔(跟旁路原来的 kOdomMinIntervalMs 同一个数)。
  explicit Counter(int64_t min_interval_ms) : min_(min_interval_ms) {}

  /// 回调入口调一次。now_ms 用旁路原来判节流的同一个钟(保持原节流行为不变)。
  /// 返回 true = 这一帧要发;发号结果在 Snapshot 里。
  bool OnCallback(int64_t now_ms) {
    std::lock_guard<std::mutex> lk(m_);
    ++cb_;
    if (have_last_ && now_ms - last_ms_ < min_) {
      ++thr_;
      return false;
    }
    have_last_ = true;
    last_ms_ = now_ms;
    ++fwd_;
    return true;
  }

  struct Snap {
    uint64_t cb, fwd, thr;
  };
  Snap Snapshot() {
    std::lock_guard<std::mutex> lk(m_);
    return Snap{cb_, fwd_, thr_};
  }
  int64_t MinIntervalMs() const { return min_; }

 private:
  std::mutex m_;
  int64_t min_;
  bool have_last_ = false;
  int64_t last_ms_ = 0;
  uint64_t cb_ = 0, fwd_ = 0, thr_ = 0;
};

/// 这次启动的身份:16 位十六进制随机数。重启就换。
inline std::string MakeEpoch() {
  std::random_device rd;
  char e[24];
  std::snprintf(e, sizeof(e), "%08x%08x", rd(), rd());
  return e;
}

inline std::string Escape(const std::string& s) {
  std::string o;
  for (char c : s) {
    if (c == '"' || c == '\\') o += '\\';
    if (static_cast<unsigned char>(c) < 0x20) continue;
    o += c;
  }
  return o;
}

/// 里程帧里的 "ev" 对象(不带外层逗号)。字段名跟 nexwar_contract.odom_evidence.parse_wire 一致。
inline std::string EvJson(const std::string& inst, const std::string& epoch, const Counter::Snap& s,
                          uint64_t vendor_ns, int64_t side_rx_ns, const std::string& side_clock,
                          int64_t fwd_min_ms) {
  std::ostringstream os;
  os << "{\"inst\":\"" << Escape(inst) << "\",\"epoch\":\"" << Escape(epoch) << "\""
     << ",\"cb_seq\":" << s.cb << ",\"fwd_seq\":" << s.fwd << ",\"throttled\":" << s.thr
     << ",\"vendor_ns\":" << vendor_ns << ",\"side_rx_ns\":" << side_rx_ns
     << ",\"side_clock\":\"" << Escape(side_clock) << "\",\"fwd_min_ms\":" << fwd_min_ms << "}";
  return os.str();
}

/// 诊断原始记录的一行(每个回调一行,不节流):给离线核实厂家时钟用。
inline std::string RawLine(const std::string& epoch, uint64_t cb, uint64_t vendor_ns,
                           int64_t steady_ns, int64_t wall_ns) {
  std::ostringstream os;
  os << "{\"epoch\":\"" << Escape(epoch) << "\",\"cb_seq\":" << cb << ",\"vendor_ns\":"
     << vendor_ns << ",\"steady_ns\":" << steady_ns << ",\"wall_ns\":" << wall_ns << "}";
  return os.str();
}

}  // namespace odomev
