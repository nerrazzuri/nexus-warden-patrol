// 1.1-9 建图走太快提醒：黄条什么时候出、什么时候收、多久才再震；出图结论那句话。
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nexwar_patrol/l10n.dart';
import 'package:nexwar_patrol/ui/map_wizard.dart';

import 'site_page_test.dart' show FakeApi;

void main() {
  test('快了出黄条并震；还快着不连着震，10 秒后才再震；慢下来 3 秒收掉', () {
    var t = DateTime(2026, 11, 30, 9);
    final w = FastWarner(now: () => t);
    expect(w.update(null), isFalse);
    expect(w.shown, isNull);
    expect(w.update('speed'), isTrue, reason: '第一次：震');
    expect(w.shown, 'speed');
    t = t.add(const Duration(seconds: 3));
    expect(w.update('speed'), isFalse, reason: '不连着震');
    t = t.add(const Duration(seconds: 1));
    expect(w.update(null), isFalse);
    expect(w.shown, 'speed', reason: '刚慢下来：黄条还在');
    t = t.add(const Duration(seconds: 3));
    w.update(null);
    expect(w.shown, isNull, reason: '慢了 3 秒：收掉');
    t = t.add(const Duration(seconds: 1));
    expect(w.update('speed'), isFalse, reason: '离上次震不到 10 秒');
    expect(w.shown, 'speed');
    expect(w.update('turn'), isTrue, reason: '另一种提醒：照震');
    t = t.add(const Duration(seconds: 10));
    expect(w.update('speed'), isTrue);
  });

  test('出图结论那句：没快过不写；快过写几段、多少米', () {
    appLang.value = AppLang.zh;
    expect(fastSummary(0, 0), isNull);
    expect(fastSummary(2, 7.4), contains('2 段走太快，共 7 米'));
    appLang.value = AppLang.en;
    expect(fastSummary(1, 3), contains('1 stretch(es) were too fast, 3 m'));
    appLang.value = AppLang.zh;
  });

  testWidgets('走那一步：机器人说快了 → 顶上黄条「走慢一点」；出图有问题时结论第一句写快了几段', (t) async {
    appLang.value = AppLang.zh;
    FakeApi api() => FakeApi('admin')
      ..mapsCount = 0
      ..wizard = <String, dynamic>{'step': 'walk', 'robot_id': 'A', 'site_type': 'indoor', 'drive': 'remote',
        'map_id': 'main', 'version': '20261130-1', 'tried': <dynamic>[], 'label': '', 'by': 'eng', 'started_ms': 0};
    final a = api()
      ..previewReplies.addAll(<Object>[
        for (var i = 0; i < 3; i++)
          <String, dynamic>{'live': true, 'recording': true, 'fast': 'speed', 'fast_count': 2, 'fast_m': 6.0},
      ]);
    await t.pumpWidget(MaterialApp(home: MapWizardPage(api: a, poll: const Duration(milliseconds: 200))));
    for (var i = 0; i < 5; i++) {
      await t.pump(const Duration(milliseconds: 200));
    }
    expect(find.byKey(MapWizardPage.fastKey), findsOneWidget);
    expect(find.textContaining('走慢一点'), findsOneWidget);
    await t.pumpWidget(const SizedBox());
    await t.pump(const Duration(seconds: 1));
  });
}
