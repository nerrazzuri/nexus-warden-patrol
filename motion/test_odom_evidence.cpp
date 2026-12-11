// odom_evidence.hpp 的行为测试(SRC-01):不链接厂商 SDK。
//   make test_odom_evidence && ./test_odom_evidence
#include <cstdio>
#include <string>

#include "odom_evidence.hpp"

static int g_fail = 0;
#define CHECK(c)                                                    \
  do {                                                              \
    if (!(c)) {                                                     \
      std::printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c);      \
      ++g_fail;                                                     \
    }                                                               \
  } while (0)

int main() {
  {  // 100 Hz 回调、50 ms 节流:约每 5 个发 1 个;cb == fwd + thr 恒成立
    odomev::Counter c(50);
    int sent = 0;
    for (int i = 0; i < 1000; ++i) {
      if (c.OnCallback(1000 + i * 10)) ++sent;
      auto s = c.Snapshot();
      CHECK(s.cb == s.fwd + s.thr);
    }
    auto s = c.Snapshot();
    CHECK(s.cb == 1000);
    CHECK(s.fwd == static_cast<uint64_t>(sent));
    CHECK(s.fwd == 200);
    CHECK(s.thr == 800);
  }
  {  // 第一帧一定发(不管钟从几开始,包括 0 和负数)
    odomev::Counter c(50);
    CHECK(c.OnCallback(0));
    odomev::Counter d(50);
    CHECK(d.OnCallback(-5));
  }
  {  // 跟原来的节流判据一致:间隔 < 50 不发,== 50 发
    odomev::Counter c(50);
    CHECK(c.OnCallback(100));
    CHECK(!c.OnCallback(149));
    CHECK(c.OnCallback(150));
  }
  {  // 报文片段:字段齐、厂家时间原样(不截成毫秒)
    odomev::Counter c(50);
    c.OnCallback(0);
    std::string j = odomev::EvJson("d1max-sdk@10.0.0.1", "abc", c.Snapshot(),
                                   1234567890123456789ULL, 42, "steady@host", 50);
    CHECK(j.find("\"vendor_ns\":1234567890123456789") != std::string::npos);
    CHECK(j.find("\"cb_seq\":1,\"fwd_seq\":1,\"throttled\":0") != std::string::npos);
    CHECK(j.find("\"inst\":\"d1max-sdk@10.0.0.1\"") != std::string::npos);
    CHECK(j.front() == '{' && j.back() == '}');
  }
  {  // 转义
    CHECK(odomev::Escape("a\"b\\c\n") == "a\\\"b\\\\c");
  }
  {  // 每次启动的身份不一样
    CHECK(odomev::MakeEpoch() != odomev::MakeEpoch());
    CHECK(odomev::MakeEpoch().size() == 16);
  }
  if (g_fail == 0) std::printf("ok\n");
  return g_fail == 0 ? 0 : 1;
}
