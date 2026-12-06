// D52 安全联锁确认入口（App）：锁着才显示；类别分开说；机器人说不能确认 / 离线 / 没权限 → 按钮灰着、写原因；
// 能确认 → 先弹声明再发（带世代、实例号）；机器人拒了原样说。
import 'package:nexwar_patrol/ui/site_page.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'site_page_test.dart' show FakeApi;
import 'support/fake_site.dart';

Map<String, dynamic> _view(Map<String, dynamic> fa, {bool fresh = true}) {
  final v = Map<String, dynamic>.of(siteFixture('site_robot'));
  final caps = Map<String, dynamic>.of(v['capabilities'] as Map<String, dynamic>);
  final tasks = Map<String, dynamic>.of(caps['tasks'] as Map<String, dynamic>);
  tasks['fault_ack'] = fa;
  caps['tasks'] = tasks;
  v['capabilities'] = caps;
  v['fresh'] = fresh;
  return v;
}

const _ready = <String, dynamic>{
  'latched': true, 'gen': 4, 'instance': 'abc', 'category': 'first_install',
  'ack_ready': true, 'blockers': <String>[], 'items': '', 'store_error': '', 'source': 'fresh',
};

Future<void> _open(WidgetTester t, FakeApi api) async {
  await t.pumpWidget(MaterialApp(home: SiteRobotPage(api: api, robotId: 'A', light: true, settings: true)));
  await t.pumpAndSettle();
}

OutlinedButton _btn(WidgetTester t) => t.widget<OutlinedButton>(find.byKey(SiteRobotPage.interlockKey));

void main() {
  testWidgets('没锁：不显示', (t) async {
    await _open(t, FakeApi('admin', robotView: _view(<String, dynamic>{'latched': false})));
    expect(find.byKey(const Key('robot-interlock')), findsNothing);
  });

  testWidgets('能确认：先弹声明，确认后带世代、实例号发', (t) async {
    final api = FakeApi('admin', robotView: _view(_ready));
    await _open(t, api);
    expect(find.byKey(const Key('robot-interlock')), findsOneWidget);
    expect(find.textContaining('装好后第一次启动'), findsOneWidget);
    expect(find.byKey(const Key('interlock-ready')), findsOneWidget);
    await t.ensureVisible(find.byKey(SiteRobotPage.interlockKey));
    await t.tap(find.byKey(SiteRobotPage.interlockKey));
    await t.pumpAndSettle();
    expect(api.calls.where((c) => c.startsWith('faultAck')), isEmpty, reason: '没确认之前不发');
    expect(find.textContaining('这不是对它位置的核对'), findsOneWidget);
    expect(find.textContaining('不会自己接着走'), findsOneWidget);
    await t.tap(find.byKey(const Key('interlock-go')));
    await t.pumpAndSettle();
    expect(api.calls, contains('faultAck A 4 abc'));
    expect(find.textContaining('联锁已解除'), findsOneWidget);
  });

  testWidgets('机器人拒了：原样说', (t) async {
    final api = FakeApi('admin', robotView: _view(_ready))
      ..faultAckReply = <String, dynamic>{
        'ack': <String, dynamic>{'result': 'rejected', 'reason': 'not_stopped: 机器人还在动'},
      };
    await _open(t, api);
    await t.ensureVisible(find.byKey(SiteRobotPage.interlockKey));
    await t.tap(find.byKey(SiteRobotPage.interlockKey));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('interlock-go')));
    await t.pumpAndSettle();
    expect(find.textContaining('拒绝了'), findsOneWidget);
    expect(find.textContaining('not_stopped'), findsOneWidget);
  });

  for (final (name, fa, fresh, role, words) in [
    ('故障还在', <String, dynamic>{..._ready, 'ack_ready': false, 'blockers': ['fault_present']}, true, 'admin', '故障还在'),
    ('没停稳', <String, dynamic>{..._ready, 'ack_ready': false, 'blockers': ['not_stopped']}, true, 'admin', '等它停稳'),
    ('存储坏', <String, dynamic>{..._ready, 'ack_ready': false, 'blockers': ['store_error']}, true, 'admin', '磁盘写不进'),
    ('没有故障接口', <String, dynamic>{..._ready, 'ack_ready': false, 'blockers': ['no_fault_source']}, true, 'admin', '没有故障证据'),
    ('离线', _ready, false, 'admin', '机器人离线'),
    ('保安', _ready, true, 'guard', '只有管理员、工程师'),
  ]) {
    testWidgets('不能确认：按钮灰着、写原因（$name）', (t) async {
      await _open(t, FakeApi(role, robotView: _view(fa, fresh: fresh)));
      expect(find.byKey(const Key('robot-interlock')), findsOneWidget);
      expect(find.textContaining(words), findsOneWidget);
      expect(_btn(t).onPressed, isNull);
    });
  }

  testWidgets('类别：故障时带上故障内容', (t) async {
    await _open(t, FakeApi('admin',
        robotView: _view(<String, dynamic>{..._ready, 'category': 'fault', 'items': '7: 左前腿过流'})));
    expect(find.textContaining('报过致命故障'), findsOneWidget);
    expect(find.textContaining('左前腿过流'), findsOneWidget);
  });
}
