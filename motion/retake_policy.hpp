// 控制权丢了以后什么时候允许旁路**自己**再去拿(用户 12-05 决定「Sidecar 每 6 秒申请」):
//
//   * 只在**可靠确认空闲**时自动拿:厂家发了 OnControlAvailable(App 主动释放会发,见 2026-12-03
//     robot_remote 日志「Notified session … of master release」)。
//   * 状态未知时不自动拿:手持遥控器退出 SDK **不发**通知(W34,2026-10-08);状态字段 control_source
//     在没人控制时停在上一个值(12-03 厂家日志:master 空着时 ctrl_source 仍是 1 = App),分不清
//     「空闲」和「别人拿着」→ 按用户规则改**人工确认**(``hold`` 命令)。以前那个每 6 秒盲抢默认关,
//     要开得显式设 NEXWAR_CTRL_RETAKE=periodic(只给台架 / 仿真)。
//   * 已知外部控制(最近的 control_source = App / 其他)时任何自动拿都不做。
//   * 维护锁(锁文件在)时任何自动拿都不做;人工 ``hold`` 不受锁限制(那就是人工确认)。
//   * 拿回控制权**不恢复任何任务**:速度门作废旧目标、代理那边这一趟已中止,要新任务才动。
//
// 纯函数,不链接厂商 SDK,test_retake_policy.cpp 测。
#pragma once

#include <chrono>
#include <string>

enum class RetakeTrigger {
  kVendorReleased,  // 厂家 OnControlAvailable:对方主动释放了
  kPeriodic,        // 心跳里定时再试(状态未知)
};

struct RetakeInputs {
  bool held = false;            // 旁路现在握着没有
  bool maintenance_lock = false;  // 维护锁文件在不在
  bool periodic_enabled = false;  // NEXWAR_CTRL_RETAKE=periodic
  int last_ctrl_source = -1;    // 最近一帧 MotionData.control_source;-1 = 没收到过
  double ctrl_source_age_s = 1e9;  // 那一帧多久以前
};

/// 0 未知、1 App、2 SDK、3 其他(sdk_type.hpp CtrlSource)。
inline bool CtrlSourceExternal(int s) { return s == 1 || s == 3; }

/// 空串 = 可以自动去拿;否则是不拿的原因(写日志用)。
inline std::string RetakeWhyNot(RetakeTrigger trig, const RetakeInputs& in) {
  if (in.held) return "已经握着";
  if (in.maintenance_lock) return "维护锁在:不自动拿,要人工 hold";
  if (trig == RetakeTrigger::kVendorReleased) return "";  // 厂家说空了:这是唯一可靠的空闲信号
  if (!in.periodic_enabled) return "控制权状态未知:不自动拿,等人工确认接管(hold)";
  // 只剩台架 / 仿真开的定时再试:已知别人拿着(新鲜的 App / 其他)也不试
  if (in.ctrl_source_age_s < 2.0 && CtrlSourceExternal(in.last_ctrl_source))
    return "厂家报别的控制端拿着:不自动拿";
  return "";
}
