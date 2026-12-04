// retake_policy.hpp 的行为测试(用户 12-05「Sidecar 每 6 秒申请」决定):不链接厂商 SDK。
//   g++ -std=c++17 -o test_retake_policy test_retake_policy.cpp && ./test_retake_policy
#include <cstdio>

#include "retake_policy.hpp"

static int g_fail = 0;
#define CHECK(c)                                                    \
  do {                                                              \
    if (!(c)) {                                                     \
      std::printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #c);      \
      ++g_fail;                                                     \
    }                                                               \
  } while (0)

int main() {
  const auto P = RetakeTrigger::kPeriodic;
  const auto R = RetakeTrigger::kVendorReleased;
  {  // 默认:定时再试关 → 状态未知不拿,要人工
    RetakeInputs in;
    CHECK(!RetakeWhyNot(P, in).empty());
    CHECK(RetakeWhyNot(P, in).find("人工") != std::string::npos);
  }
  {  // 厂家明确释放:可以拿
    RetakeInputs in;
    CHECK(RetakeWhyNot(R, in).empty());
  }
  {  // 维护锁:厂家释放了也不拿
    RetakeInputs in;
    in.maintenance_lock = true;
    CHECK(!RetakeWhyNot(R, in).empty());
    in.periodic_enabled = true;
    CHECK(!RetakeWhyNot(P, in).empty());
  }
  {  // 已经握着:什么都不做
    RetakeInputs in;
    in.held = true;
    CHECK(!RetakeWhyNot(R, in).empty());
  }
  {  // 台架开了定时:新鲜的 App / 其他 → 不拿;SDK / 未知 / 过期 → 试
    RetakeInputs in;
    in.periodic_enabled = true;
    in.ctrl_source_age_s = 0.1;
    in.last_ctrl_source = 1;
    CHECK(!RetakeWhyNot(P, in).empty());
    in.last_ctrl_source = 3;
    CHECK(!RetakeWhyNot(P, in).empty());
    in.last_ctrl_source = 0;
    CHECK(RetakeWhyNot(P, in).empty());
    in.last_ctrl_source = 1;
    in.ctrl_source_age_s = 5.0;
    CHECK(RetakeWhyNot(P, in).empty());
  }
  if (g_fail) {
    std::printf("%d 条失败\n", g_fail);
    return 1;
  }
  std::printf("test_retake_policy: 全过\n");
  return 0;
}
