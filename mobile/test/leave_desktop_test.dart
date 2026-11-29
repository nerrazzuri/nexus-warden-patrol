// 易用性 37 第十二轮 P2-4：测试反映 Linux 正式版点「退出」后站点列表被一层暗色盖住、什么都点不动。
// 第十三轮查明：外壳退场那几百毫秒里注销了 → 事件流断 → 机器人列表当「登录过期」又 pop 了一次根导航，
// 把站点列表也退掉了（根导航一页不剩）。
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nexwar_patrol/net/site_client.dart' show SiteError;
import 'package:nexwar_patrol/store/site_store.dart';
import 'package:nexwar_patrol/ui/nw/nw_shell.dart';
import 'package:nexwar_patrol/ui/nw/nw_site_dir.dart';
import 'package:nexwar_patrol/ui/site_list.dart';
import 'package:nexwar_patrol/ui/site_tabs.dart' show leaveConfirmKey, switchAccountKey;

import 'site_page_test.dart' show FakeApi;
import 'support/fake_site.dart';

/// 跟真客户端一样：注销以后会话没了、事件流断了（第十三轮：测试里假的不清会话，复现不出来）。
class _RealLogout extends FakeApi {
  _RealLogout(super.role);
  @override
  Future<void> logout() async {
    await super.logout();
    session = null;
    await sse.close();
  }

  // 第十五轮 P2：真客户端关了以后再请求是 `Bad state: Client is closed`
  bool closed = false;
  @override
  void close() => closed = true;
  @override
  Future<List<Map<String, dynamic>>> robots() async {
    await Future<void>.delayed(const Duration(milliseconds: 400));   // 在路上的那次刷新
    if (closed) throw const SiteError(0, 'Signed out of this site', kind: 'closed');   // 真客户端 _wrapped 收成这样
    return super.robots();
  }
}

void main() {
  for (final size in const [Size(1280, 800), Size(400, 1400)]) {
    for (final role in ['admin', 'guard']) {
      testWidgets('易用性 37 第十二轮 P2：Linux 上「退出站点」回站点列表，不留暗层、列表能点 [$role] $size', (t) async {
        debugDefaultTargetPlatformOverride = TargetPlatform.linux;
        await t.binding.setSurfaceSize(size);
        final api = _RealLogout(role);
        final store = MemorySiteStore([
          SiteEntry(name: '庄园', url: 'https://h:1', fingerprint: 'ab' * 32, username: 'gina')
        ]);
        await t.pumpWidget(MaterialApp(home: SiteListPage(store: store, apiFactory: (_) => api)));
        await t.pumpAndSettle();
        await t.tap(find.text('庄园'));
        await t.pumpAndSettle();
        await t.enterText(find.byKey(const Key('site-password')), 'pw');
        await t.tap(find.text('登录'));
        await t.pumpAndSettle();
        expect(find.byType(NwShell), findsOneWidget);
        // 第十四轮 P2：来一条要响的报警，「无人确认」提示条挂着时退出 —— 不能跟到站点列表
        final f = siteFixture('site_alert_frame');
        api.sse.add(<String, dynamic>{...f, 'alert': <String, dynamic>{...(f['alert'] as Map<String, dynamic>), 'channel': 'sound'}});
        await t.pump();
        await t.pump(const Duration(milliseconds: 800));
        expect(find.byType(SnackBar), findsOneWidget);
        await t.tap(find.byKey(NwShell.siteKey));
        await t.pumpAndSettle();
        await t.scrollUntilVisible(find.byKey(SiteDirectory.leaveKey), 200,
            scrollable: find.descendant(of: find.byType(SiteDirectory), matching: find.byType(Scrollable)).first);
        await t.pumpAndSettle();
        await t.tap(find.byKey(SiteDirectory.leaveKey));
        await t.pumpAndSettle();
        await t.scrollUntilVisible(find.byKey(leaveConfirmKey), 200,
            scrollable: find.descendant(of: find.byType(SiteDirectory), matching: find.byType(Scrollable)).first);
        await t.pumpAndSettle();
        // 第十五轮 P2：退出那一下正好有一次刷新在路上（站点列表关了连接它才回来）
        api.sse.add(<String, dynamic>{'kind': 'robot', 'robot_id': 'A'});
        await t.pump(const Duration(milliseconds: 600));
        await t.tap(find.byKey(leaveConfirmKey));
        for (var i = 0; i < 40; i++) {
          await t.pump(const Duration(milliseconds: 50));
        }
        await t.pumpAndSettle();
        expect(t.takeException(), isNull);
        expect(find.byType(SnackBar), findsNothing, reason: '这个站点的提示条跟着外壳收掉');
        expect(find.byType(NwShell), findsNothing);
        final barriers = t.widgetList<ModalBarrier>(find.byType(ModalBarrier)).where((b) => b.color != null && b.color!.a > 0);
        expect(barriers, isEmpty);
        await t.tap(find.text('庄园'));
        await t.pumpAndSettle();
        expect(find.byKey(const Key('site-password')), findsOneWidget, reason: '站点列表还能点');
        debugDefaultTargetPlatformOverride = null;
        await t.binding.setSurfaceSize(null);
      });
    }
  }

  testWidgets('1.1-15 第 5 条：换个账号登录 —— 注销这次，直接回这个站点的登录页，账号框空着，站点还在列表里', (t) async {
    final apis = <_RealLogout>[];
    final store = MemorySiteStore([
      SiteEntry(name: '庄园', url: 'https://h:1', fingerprint: 'ab' * 32, username: 'gina')
    ]);
    await t.pumpWidget(MaterialApp(home: SiteListPage(store: store, apiFactory: (_) {
      final a = _RealLogout('guard');
      apis.add(a);
      return a;
    })));
    await t.pumpAndSettle();
    await t.tap(find.text('庄园'));
    await t.pumpAndSettle();
    await t.enterText(find.byKey(const Key('site-password')), 'pw');
    await t.tap(find.text('登录'));
    await t.pumpAndSettle();
    expect(find.byType(NwShell), findsOneWidget);
    await t.tap(find.byKey(NwShell.siteKey));
    await t.pumpAndSettle();
    await t.scrollUntilVisible(find.byKey(switchAccountKey), 200,
        scrollable: find.descendant(of: find.byType(SiteDirectory), matching: find.byType(Scrollable)).first);
    await t.pumpAndSettle();
    final first = apis.last;
    await t.tap(find.byKey(switchAccountKey));
    for (var i = 0; i < 40; i++) {
      await t.pump(const Duration(milliseconds: 50));
    }
    await t.pumpAndSettle();
    expect(t.takeException(), isNull);
    expect(first.pushLog, contains('logout'), reason: '上一个人的登录注销了');
    expect(find.byType(NwShell), findsNothing);
    expect(find.byKey(const Key('site-password')), findsOneWidget, reason: '直接是这个站点的登录页');
    expect(find.widgetWithText(TextField, 'gina'), findsNothing, reason: '账号框空着');
    expect((await store.load()).single.name, '庄园', reason: '站点还在列表里');
  });
}
