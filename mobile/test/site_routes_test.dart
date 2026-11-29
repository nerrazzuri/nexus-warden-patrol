// 巡检路线（手机，2026-10-14）：路线列表、编辑页（点图加点、挪点、调序、删、动作、存）、逐点校验的错、
// 冲突、派给狗；地图栏点图「去这里 / 在这里设位置」。
// 点图的位置：测试用图自己的渲染框 `localToGlobal`（转角、缩放都算进去）算出屏上哪儿，点下去，
// 存下去 / 发出去的地图坐标要跟想点的那一处对上 —— 图不转、转 23° 都测。
import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;

import 'package:nexwar_patrol/l10n.dart';
import 'package:nexwar_patrol/net/site_client.dart';
import 'package:nexwar_patrol/ui/map_view.dart';
import 'package:nexwar_patrol/ui/pose_marker.dart';
import 'package:nexwar_patrol/ui/site_maps.dart';
import 'package:nexwar_patrol/ui/site_pose_pick.dart';
import 'package:nexwar_patrol/ui/refusal.dart' show refusalActionKey;
import 'package:nexwar_patrol/ui/site_routes.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'site_page_test.dart' show FakeApi;
import 'support/fake_site.dart' show siteFixture;
import 'support/fake_map.dart' show Rot23Api, rot23Preview;

Map<String, dynamic> _route(String id, List<List<Object>> pts, {int rev = 3}) => <String, dynamic>{
      'id': id, 'map_id': 'estate-1', 'map_version': '8', 'revision': rev, 'bound': true,
      'policy': <String, dynamic>{},
      'waypoints': [
        for (var i = 0; i < pts.length; i++)
          <String, dynamic>{'name': 'P${i + 1}', 'x': pts[i][0], 'y': pts[i][1], 'yaw': 0.0},
      ],
    };

/// 转了 23° 的图，管理员，路线库里有一条 loop。
class RoutesApi extends Rot23Api {
  RoutesApi(super.role) {
    routesBody = <String, dynamic>{
      'revision': 2, 'timezone': 'UTC', 'schedules': <dynamic>[],
      'routes': [_route('loop', [[-3.0, 6.0], [-1.0, 8.0], [0.0, 9.0]])],
    };
  }
}

/// 图（画布）上地图坐标 ([x], [y]) 米在屏幕上的位置，和反过来：画布本地一点对应的地图米。
class _Canvas {
  final WidgetTester t;
  final Key key;
  final MapGeo geo;
  _Canvas(this.t, this.key, this.geo);

  RenderBox get box => t.renderObject<RenderBox>(find.byKey(key));

  /// 画布一个本地点（单位：图的像素 × 缩放比 [k]）→ 屏幕。
  double get k => box.size.width / geo.width;
  Offset global(double x, double y) => box.localToGlobal(geo.toPx(x, y) * k);
}

/// 面板是个 ListView，屏外的行没建出来：滚到看得见再点。
Future<void> _reveal(WidgetTester t, Key key) async {
  await t.scrollUntilVisible(find.byKey(key), 120, scrollable: find.descendant(of: find.byType(ListView), matching: find.byType(Scrollable)).first);
  await t.pumpAndSettle();
}

/// 面板里的按钮现在能不能按（滚到看得见再读）。
Future<bool> _enabled(WidgetTester t, Key key, Type kind) async {
  await _reveal(t, key);
  final b = t.widget(find.byKey(key));
  expect(b.runtimeType, kind);
  return (b is FilledButton ? b.onPressed : (b as OutlinedButton).onPressed) != null;
}

Future<void> _tapKey(WidgetTester t, Key key) async {
  await _reveal(t, key);
  await t.tap(find.byKey(key));
  await t.pumpAndSettle();
}

Future<void> _enter(WidgetTester t, Key key, String text) async {
  await _reveal(t, key);
  await t.enterText(find.byKey(key), text);
  await t.pumpAndSettle();
}

Future<void> _tapMap(WidgetTester t, _Canvas c, double x, double y) async {
  await t.tapAt(c.global(x, y));
  await t.pumpAndSettle();
}

Future<void> _open(WidgetTester t, SiteApi api, {Map<String, dynamic>? route, String? newName}) async {
  await t.binding.setSurfaceSize(const Size(900, 700));
  addTearDown(() => t.binding.setSurfaceSize(null));
  await t.pumpWidget(MaterialApp(
      home: SiteRouteEditorPage(
          api: api, mapId: 'estate-1', version: '8', route: route, newName: newName,
          allRoutes: [?route])));
  await t.pumpAndSettle();
}

void main() {
  // 英文界面（测试默认是中文）：断言的文字用英文写，切完切回来
  setUp(() => appLang.value = AppLang.en);

  testWidgets('易用性 37 第十一轮 P2：路线编辑器画建图走过的路和禁行区，图例写出来；老站点没有就不画', (t) async {
    final api = FakeApi('admin')
      ..previewExtra = <String, dynamic>{
        'walked': [[0.0, 0.0], [1.0, 0.0], [2.0, 1.0]],
        'zones': [<String, dynamic>{'id': 'n1', 'kind': 'nogo', 'polygon': [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]}],
      };
    await _open(t, api, newName: 'night');
    expect(find.byKey(SiteRouteEditorPage.zonesKey), findsOneWidget);
    expect(find.byKey(SiteRouteEditorPage.walkedLegendKey), findsOneWidget);
    expect(find.text('Path walked while mapping'), findsOneWidget);
    expect(find.text('No-go and speed-limit zones'), findsOneWidget);
    await t.pumpWidget(Container());
    await _open(t, FakeApi('admin'), newName: 'night');
    expect(find.byKey(SiteRouteEditorPage.zonesKey), findsNothing);
    expect(find.byKey(SiteRouteEditorPage.walkedLegendKey), findsNothing);
  });
  tearDown(() => appLang.value = AppLang.zh);

  testWidgets('1.1-15 第 1 条：图例点一下关掉那一层；点落进禁行区当场标红、写是哪个禁行区', (t) async {
    final api = FakeApi('admin')
      ..previewExtra = <String, dynamic>{
        'walked': [[0.0, 0.0], [1.0, 0.0], [2.0, 1.0]],
        'zones': [<String, dynamic>{'id': 'n1', 'kind': 'nogo', 'label': 'Pond',
          'polygon': [[-5.0, 2.0], [-3.5, 2.0], [-3.5, 3.0], [-5.0, 3.0]]}],
      };
    await _open(t, api, newName: 'night');
    await t.tap(find.byKey(SiteRouteEditorPage.zonesLegendKey));
    await t.pumpAndSettle();
    expect(find.byKey(SiteRouteEditorPage.zonesKey), findsNothing, reason: '禁行区那层关了');
    await t.tap(find.byKey(SiteRouteEditorPage.zonesLegendKey));
    await t.pumpAndSettle();
    expect(find.byKey(SiteRouteEditorPage.zonesKey), findsOneWidget);
    final geo = MapGeo.fromPreview(await api.mapPreview('estate-1', '8'));
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, geo);
    await _tapMap(t, c, -4.25, 2.5);
    await t.pumpAndSettle();
    expect(find.byKey(SiteRouteEditorPage.nogoPointKey(0)), findsOneWidget);
    expect(find.textContaining('inside no-go zone Pond'), findsOneWidget);
  });

  group('W53 临时路线（用户 10-31：保安在图上点几个点派一趟，不存）', () {
    testWidgets('保安点两个点、派出去：走的是这两个点，没有保存、删除', (t) async {
      final api = FakeApi('guard');
      String? got;
      await t.binding.setSurfaceSize(const Size(900, 700));
      addTearDown(() => t.binding.setSurfaceSize(null));
      await t.pumpWidget(MaterialApp(
          home: Builder(
              builder: (c) => TextButton(
                  onPressed: () async {
                    got = await Navigator.push<String>(c, MaterialPageRoute<String>(
                        builder: (_) => SiteRouteEditorPage(
                            api: api, mapId: 'estate-1', version: '8', newName: '', tempFor: 'A')));
                  },
                  child: const Text('open')))));
      await t.tap(find.text('open'));
      await t.pumpAndSettle();
      expect(find.byKey(SiteRouteEditorPage.saveKey), findsNothing);
      expect(find.byKey(SiteRouteEditorPage.deleteKey), findsNothing);
      final geo = MapGeo.fromPreview(await api.mapPreview('estate-1', '8'));
      final c = _Canvas(t, SiteRouteEditorPage.canvasKey, geo);
      await _tapMap(t, c, -4.25, 2.5);
      await _tapMap(t, c, 1.75, -1.25);
      await t.tap(find.byKey(SiteRouteEditorPage.tempSendKey));
      await t.pumpAndSettle();
      expect(api.calls, contains('patrolPoints A 2 estate-1:8'));
      expect(api.calls.where((x) => x.startsWith('saveRoute')), isEmpty, reason: '不存进路线库');
      expect(got, isNotNull, reason: '派出去就退回派单的地方，带一句结果');
    });
  });

  // liang-d5 A7-04：临时路线被拒「没站起来」→ 去机器人页站起来 → 回来，那句「没站起来」还挂着
  testWidgets('A7-04 没站起来被拒、去机器人页站起来回来：旧提示换成「已经站起来了，再点一次」', (t) async {
    Map<String, dynamic> view({required bool motion}) {
      final out = jsonDecode(jsonEncode(siteFixture('site_robot'))) as Map<String, dynamic>;
      final st = out['status'] as Map;
      st['task'] = null;
      st['ready'] = {'control': true, 'estop_clear': true, 'loc_ok': true, 'motion': motion};
      return out;
    }
    final api = FakeApi('guard', robotView: view(motion: false))
      ..patrolError = const SiteError(409, 'A 未就绪：没站起来（蹲着、趴着，或运动模式没就绪）',
          body: <String, dynamic>{'reason_code': 'not_standing'});
    await t.binding.setSurfaceSize(const Size(900, 700));
    addTearDown(() => t.binding.setSurfaceSize(null));
    await t.pumpWidget(MaterialApp(
        home: SiteRouteEditorPage(api: api, mapId: 'estate-1', version: '8', newName: '', tempFor: 'A')));
    await t.pumpAndSettle();
    final geo = MapGeo.fromPreview(await api.mapPreview('estate-1', '8'));
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, geo);
    await _tapMap(t, c, -4.25, 2.5);
    await t.tap(find.byKey(SiteRouteEditorPage.tempSendKey));
    await t.pumpAndSettle();
    // App V2 稿 N-refuse：不弹框，顶上一条说明；就地「让 A 站起来」（说明里先叫人看旁边有没有人）
    expect(find.byType(AlertDialog), findsNothing);
    expect(find.textContaining('Make sure no one is right next to it'), findsOneWidget);
    expect(find.text('Stand A up'), findsOneWidget);
    api.view = view(motion: true);
    await t.tap(find.byKey(refusalActionKey));
    await t.pumpAndSettle();
    expect(api.calls, contains('posture A stand'));
    expect(find.textContaining(refusalText(api.patrolError!)), findsNothing, reason: '旧提示不留着');
    expect(find.textContaining('A is standing now'), findsOneWidget);
    await t.pumpWidget(Container());
  });

  group('路线编辑页：点图加点，存下去的是点的那一处的地图坐标', () {
    for (final rotated in [false, true]) {
      testWidgets('图${rotated ? '转 23°' : '不转'}', (t) async {
        final api = rotated ? RoutesApi('admin') : FakeApi('admin');
        await _open(t, api, newName: 'night');
        final geo = MapGeo.fromPreview(rotated ? rot23Preview() : await api.mapPreview('estate-1', '8'));
        final c = _Canvas(t, SiteRouteEditorPage.canvasKey, geo);
        // 图里头挑的点：旋转图上取已知的室内点；不转图 x∈[-10,10]、y∈[-5,5]
        final want = rotated
            ? [(-3.29, 6.1), (-1.5, 8.4), (0.4, 7.7)]
            : [(-4.25, 2.5), (1.75, -1.25), (6.5, 3.0)];
        for (final (x, y) in want) {
          await _tapMap(t, c, x, y);
        }
        expect(find.byKey(SiteRouteEditorPage.pointKey(2)), findsOneWidget);
        expect(find.byKey(SiteRouteEditorPage.pointKey(3)), findsNothing);
        // 点是跟网页一样的定位箭头：中间写序号，字跟着图的转角转回正，选中的是最后加的那个
        PoseMarkerPainter mk(int i) => t
            .widget<CustomPaint>(
                find.descendant(of: find.byKey(SiteRouteEditorPage.pointKey(i)), matching: find.byType(CustomPaint)))
            .painter as PoseMarkerPainter;
        expect([for (var i = 0; i < 3; i++) mk(i).label], ['1', '2', '3']);
        expect(mk(0).labelAngle, closeTo(-geo.radians, 1e-9));
        expect([for (var i = 0; i < 3; i++) mk(i).selected], [false, false, true]);
        await _tapKey(t, SiteRouteEditorPage.saveKey);
        expect(api.savedRoutes, hasLength(1));
        final s = api.savedRoutes.single;
        expect(s['id'], 'night');
        expect(s['base_revision'], 0);
        expect(s['map_id'], 'estate-1');
        expect(s['map_version'], '8');
        final wp = (s['waypoints'] as List).cast<Map<String, dynamic>>();
        expect([for (final w in wp) w['name']], ['W1', 'W2', 'W3']);
        for (var i = 0; i < want.length; i++) {
          expect((wp[i]['x'] as double), closeTo(want[i].$1, 0.011), reason: 'x$i');
          expect((wp[i]['y'] as double), closeTo(want[i].$2, 0.011), reason: 'y$i');
        }
        // 新点的朝向 = 从上一个点走过来的方向
        expect(wp[1]['yaw'] as double,
            closeTo(math.atan2(want[1].$2 - want[0].$2, want[1].$1 - want[0].$1), 0.02));
        expect(find.textContaining('Route saved'), findsOneWidget);
      });
    }
  });

  testWidgets('挪点：先选中一个点，再点它的新位置；调序、删点、动作都进存下去的内容', (t) async {
    final api = RoutesApi('admin');
    final route = _route('loop', [[-3.29, 6.1], [-1.5, 8.4], [0.4, 7.7]]);
    await _open(t, api, route: route);
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, MapGeo.fromPreview(rot23Preview()));
    // 没改的不能存
    expect(await _enabled(t, SiteRouteEditorPage.saveKey, FilledButton), isFalse);
    // 挪第 1 个点到 (-2.0, 7.0)
    await t.tap(find.byKey(SiteRouteEditorPage.rowKey(0)));
    await t.pumpAndSettle();
    await t.tap(find.byKey(SiteRouteEditorPage.moveModeKey));
    await t.pumpAndSettle();
    await _tapMap(t, c, -2.0, 7.0);
    expect(find.byKey(SiteRouteEditorPage.pointKey(3)), findsNothing, reason: '挪点不加点');
    // 第 3 个上移一位、删掉原来的第 1 个（挪过的）：剩 P3、P2
    await t.tap(find.byKey(SiteRouteEditorPage.upKey(2)));
    await t.pumpAndSettle();
    await t.tap(find.byKey(SiteRouteEditorPage.removeKey(0)));
    await t.pumpAndSettle();
    // 选 P3(现在第 1 个)：停留 4 秒、前后拍照、开灯、检查文字、朝向 90°
    await t.tap(find.byKey(SiteRouteEditorPage.rowKey(0)));
    await t.pumpAndSettle();
    await _enter(t, SiteRouteEditorPage.dwellKey, '4');
    await _tapKey(t, SiteRouteEditorPage.photoFrontKey);
    await _tapKey(t, SiteRouteEditorPage.photoBackKey);
    await _tapKey(t, SiteRouteEditorPage.lightKey);
    await _enter(t, SiteRouteEditorPage.checkKey, 'padlock');
    await _enter(t, SiteRouteEditorPage.yawKey, '90');
    await t.pumpAndSettle();
    await _tapKey(t, SiteRouteEditorPage.saveKey);
    final s = api.savedRoutes.single;
    expect(s['base_revision'], 3);
    final wp = (s['waypoints'] as List).cast<Map<String, dynamic>>();
    expect([for (final w in wp) w['name']], ['P3', 'P2']);
    expect(wp[0]['actions'], [
      {'type': 'dwell', 'seconds': 4.0},
      {'type': 'photo', 'camera': 'front'},
      {'type': 'photo', 'camera': 'back'},
      {'type': 'light', 'on': true},
    ]);
    expect(wp[0]['check'], 'padlock');
    expect(wp[0]['yaw'] as double, closeTo(math.pi / 2, 0.001));
    expect(wp[1]['x'] as double, closeTo(-1.5, 1e-9), reason: '没碰的点原样');
    // 存好以后修订号 +1：再改再存带新的基准
    await t.tap(find.byKey(SiteRouteEditorPage.removeKey(1)));
    await t.pumpAndSettle();
    await _tapKey(t, SiteRouteEditorPage.saveKey);
    expect(api.savedRoutes.last['base_revision'], 4);
  });

  testWidgets('也能挪到被点中的第 1 个点之前先选的那个：挪点模式下点在别的点上 = 选中它，不是挪', (t) async {
    final api = RoutesApi('admin');
    await _open(t, api, route: _route('loop', [[-3.29, 6.1], [-1.5, 8.4]]));
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, MapGeo.fromPreview(rot23Preview()));
    await t.tap(find.byKey(SiteRouteEditorPage.moveModeKey));
    await t.pumpAndSettle();
    await _tapMap(t, c, -3.29, 6.1);                      // 点在第 1 个点上：选中
    await _tapMap(t, c, -1.5, 8.4);                       // 点在第 2 个点上：改选，不把第 1 个挪过去
    expect(await _enabled(t, SiteRouteEditorPage.saveKey, FilledButton), isFalse,
        reason: '没挪过，没改');
  });

  testWidgets('站点逐点校验没过：错的点标出来、原因列出来，存不下；改好再存', (t) async {
    final api = RoutesApi('admin')
      ..routeError = const SiteError(400, '2 problems', body: {
        'errors': [
          {'index': 1, 'name': 'P2', 'problem': 'P2 is not a drivable spot'},
          {'index': 2, 'name': 'P3', 'problem': 'P3 is 9.0 m from where the map was recorded'},
        ]
      });
    await _open(t, api, route: _route('loop', [[-3.29, 6.1], [-1.5, 8.4], [0.4, 7.7]]));
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, MapGeo.fromPreview(rot23Preview()));
    await _tapMap(t, c, 8.0, -10.0);                       // 加一个点才算改过
    await _tapKey(t, SiteRouteEditorPage.saveKey);
    expect(find.textContaining('P2 is not a drivable spot'), findsOneWidget);
    expect(find.textContaining('P3 is 9.0 m from where'), findsOneWidget);
    expect(find.textContaining('Not saved'), findsOneWidget);
    expect(api.savedRoutes, isEmpty);
    Color? dot(int i) => (t
            .widget<CustomPaint>(
                find.descendant(of: find.byKey(SiteRouteEditorPage.pointKey(i)), matching: find.byType(CustomPaint)))
            .painter as PoseMarkerPainter)
        .accent;
    expect(dot(1), isNot(dot(0)), reason: '有问题的点换了颜色');
    expect(dot(2), dot(1));
    api.routeError = null;
    await _tapKey(t, SiteRouteEditorPage.saveKey);
    expect(api.savedRoutes, hasLength(1));
    expect(find.textContaining('P2 is not a drivable spot'), findsNothing);
  });

  testWidgets('易用性 37 场景测试：原因按界面语言；两点走不通单独列、不说成点不能用；没存就返回先问', (t) async {
    final api = RoutesApi('admin')
      ..routeError = const SiteError(400, '2 处不能用', body: {
        'errors': [
          {'index': 0, 'name': 'W1', 'problem': 'W1 离建图时走过的地方 21.5 m(超过 5 m),那里定位不可靠:先把那里建进图'},
        ]
      });
    await t.binding.setSurfaceSize(const Size(900, 700));
    addTearDown(() => t.binding.setSurfaceSize(null));
    await t.pumpWidget(MaterialApp(
        home: Builder(
            builder: (ctx) => TextButton(
                onPressed: () => Navigator.of(ctx).push(MaterialPageRoute<void>(
                    builder: (_) => SiteRouteEditorPage(api: api, mapId: 'estate-1', version: '8', newName: 'night'))),
                child: const Text('open')))));
    await t.tap(find.text('open'));
    await t.pumpAndSettle();
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, MapGeo.fromPreview(rot23Preview()));
    await _tapMap(t, c, 8.0, -10.0);
    await _tapMap(t, c, 9.0, -10.0);
    await _tapKey(t, SiteRouteEditorPage.saveKey);
    expect(find.textContaining('21.5 m from where the robot went while mapping'), findsOneWidget);
    expect(find.textContaining('离建图时'), findsNothing);
    api.routeError = const SiteError(400, '1 处不能用', body: {
      'errors': [
        {'index': null, 'name': 'W1→W2', 'segment': [0, 1], 'problem': 'W1 到 W2 走不通(被墙或禁行区隔开)'},
      ]
    });
    await _tapKey(t, SiteRouteEditorPage.saveKey);
    expect(find.textContaining('cannot get between some points'), findsOneWidget);
    expect(find.textContaining('cannot be used'), findsNothing);
    expect(find.byKey(const Key('route-seg-problem')), findsOneWidget);
    expect(find.textContaining('No way from W1 to W2'), findsOneWidget);
    // 没存就返回：先问；点了不要才离开
    await t.binding.handlePopRoute();
    await t.pumpAndSettle();
    expect(find.byKey(const Key('route-leave-discard')), findsOneWidget);
    expect(find.byType(SiteRouteEditorPage), findsOneWidget);
    await t.tap(find.byKey(const Key('route-leave-discard')));
    await t.pumpAndSettle();
    expect(find.byType(SiteRouteEditorPage), findsNothing);
  });

  testWidgets('存下了、有点要原地转又贴墙（11-05 现场第 15、35 条）：提醒列出来、点换色，照样存了', (t) async {
    final api = RoutesApi('admin')
      ..routeWarnings = [
        {'index': 0, 'name': 'P1', 'warning': 'P1 离墙或障碍只有 0.3 m，机器人在这里要原地转'},
      ];
    await _open(t, api, route: _route('loop', [[-3.29, 6.1], [-1.5, 8.4], [0.4, 7.7]]));
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, MapGeo.fromPreview(rot23Preview()));
    await _tapMap(t, c, 8.0, -10.0);
    await _tapKey(t, SiteRouteEditorPage.saveKey);
    expect(api.savedRoutes, hasLength(1));
    expect(find.textContaining('P1 离墙或障碍只有 0.3 m'), findsOneWidget);
    Color? dot(int i) => (t
            .widget<CustomPaint>(
                find.descendant(of: find.byKey(SiteRouteEditorPage.pointKey(i)), matching: find.byType(CustomPaint)))
            .painter as PoseMarkerPainter)
        .accent;
    expect(dot(0), isNot(dot(1)), reason: '要提醒的点换了颜色');
  });

  testWidgets('别人改过（409）：提示、给重新拉取；拉取后是站点上的样子', (t) async {
    final api = RoutesApi('admin')..routeError = const SiteError(409, 'Route loop has been changed by someone else');
    final two = _route('loop', [[-3.29, 6.1], [-1.5, 8.4]]);
    api.routesBody = {...api.routesBody, 'routes': [two]};
    await _open(t, api, route: two);
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, MapGeo.fromPreview(rot23Preview()));
    await _tapMap(t, c, 8.0, -10.0);
    expect(find.byKey(SiteRouteEditorPage.pointKey(2)), findsOneWidget);
    await _tapKey(t, SiteRouteEditorPage.saveKey);
    expect(find.textContaining('changed by someone else'), findsOneWidget);
    expect(find.byKey(SiteRouteEditorPage.reloadKey), findsOneWidget);
    api.routeError = null;
    await _tapKey(t, SiteRouteEditorPage.reloadKey);
    expect(find.byKey(SiteRouteEditorPage.pointKey(2)), findsNothing, reason: '回到站点上的两个点');
    expect(find.byKey(SiteRouteEditorPage.pointKey(1)), findsOneWidget);
  });

  testWidgets('删路线先确认，带当前修订号', (t) async {
    final api = RoutesApi('admin');
    await _open(t, api, route: _route('loop', [[-3.29, 6.1]]));
    await _reveal(t, SiteRouteEditorPage.deleteKey);
    await _tapKey(t, SiteRouteEditorPage.deleteKey);
    expect(api.calls.where((c) => c.startsWith('deleteRoute')), isEmpty);
    await _tapKey(t, SiteRouteEditorPage.deleteOkKey);
    expect(api.calls, contains('deleteRoute loop base=3'));
  });

  testWidgets('手机 App 测试 M36：有机器人正在跑这条路线，删之前说删了会让它停下', (t) async {
    final api = RoutesApi('admin')
      ..today = <String, dynamic>{'date': '2026-11-08', 'utc_offset_min': 480, 'items': [
        {'at_ms': 1, 'kind': 'schedule', 'label': 'loop', 'robot': 'B', 'state': 'running'},
      ]};
    await _open(t, api, route: _route('loop', [[-3.29, 6.1]]));
    await _reveal(t, SiteRouteEditorPage.deleteKey);
    await _tapKey(t, SiteRouteEditorPage.deleteKey);
    expect(find.textContaining('B is on this route right now'), findsOneWidget);
  });

  testWidgets('保安：能看、能派，不能改（没有加点 / 存 / 删）；派的是站点上存着的那一条', (t) async {
    final api = RoutesApi('guard');
    await _open(t, api, route: _route('loop', [[-3.29, 6.1], [-1.5, 8.4]]));
    expect(find.byKey(SiteRouteEditorPage.saveKey), findsNothing);
    expect(find.byKey(SiteRouteEditorPage.deleteKey), findsNothing);
    expect(find.byKey(SiteRouteEditorPage.addModeKey), findsNothing);
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, MapGeo.fromPreview(rot23Preview()));
    await _tapMap(t, c, 8.0, -10.0);
    expect(find.byKey(SiteRouteEditorPage.pointKey(2)), findsNothing, reason: '点图不加点');
    await _reveal(t, SiteRouteEditorPage.sendKey);
    await _tapKey(t, SiteRouteEditorPage.sendKey);
    await t.tap(find.byKey(const Key('route-send-A')));
    await t.pumpAndSettle();
    // POC 第 5 项:派之前先看预计多久、派给谁、要不要排队,确认了才派
    expect(api.calls, contains('patrolPlan A loop'));
    expect(api.calls, isNot(contains('patrol A loop')));
    expect(find.textContaining('10 min'), findsWidgets);
    await t.tap(find.byKey(const Key('route-send-go')));
    await t.pumpAndSettle();
    expect(api.calls, contains('patrol A loop'));
    expect(find.textContaining('Patrol sent to A'), findsOneWidget);
  });

  testWidgets('派之前有没存的修改：不让派', (t) async {
    final api = RoutesApi('admin');
    await _open(t, api, route: _route('loop', [[-3.29, 6.1], [-1.5, 8.4]]));
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, MapGeo.fromPreview(rot23Preview()));
    await _tapMap(t, c, 8.0, -10.0);
    await _reveal(t, SiteRouteEditorPage.sendKey);
    expect(await _enabled(t, SiteRouteEditorPage.sendKey, OutlinedButton), isFalse);
  });

  testWidgets('易用性 37 第十二轮 P2：路线列表默认开机器人在用的那一版（不是最新的），下拉里标「在用」', (t) async {
    final api = RoutesApi('admin')
      ..catalog = <String, dynamic>{'maps': <dynamic>[
        <String, dynamic>{'map_id': 'estate-1', 'version': '8', 'created_ms': 1, 'loaded_on': <dynamic>['A']},
        <String, dynamic>{'map_id': 'estate-1', 'version': '9', 'created_ms': 2, 'loaded_on': <dynamic>[]},
      ]};
    await t.binding.setSurfaceSize(const Size(900, 700));
    addTearDown(() => t.binding.setSurfaceSize(null));
    await t.pumpWidget(MaterialApp(home: SiteRoutesPage(api: api)));
    await t.pumpAndSettle();
    expect(api.calls, contains('routes estate-1:8'));
    expect(find.textContaining('v8 · In use'), findsWidgets);
  });

  testWidgets('路线列表：按地图版本列，管理员有「新路线」，点一条进编辑页', (t) async {
    final api = RoutesApi('admin');
    await t.binding.setSurfaceSize(const Size(900, 700));
    addTearDown(() => t.binding.setSurfaceSize(null));
    await t.pumpWidget(MaterialApp(home: SiteRoutesPage(api: api)));
    await t.pumpAndSettle();
    expect(api.calls.any((c) => c.startsWith('routes estate-1:')), isTrue);
    expect(find.byKey(SiteRoutesPage.routeKey('loop')), findsOneWidget);
    expect(find.byKey(SiteRoutesPage.newKey), findsOneWidget);
    await t.tap(find.byKey(SiteRoutesPage.routeKey('loop')));
    await t.pumpAndSettle();
    expect(find.byType(SiteRouteEditorPage), findsOneWidget);
    expect(find.byKey(SiteRouteEditorPage.pointKey(2)), findsOneWidget);
  });

  // 手机 App 测试 M19：路线名边输边说哪里不对，对话框不关、字不丢。
  // 第 8 轮 W8-11 起：名字能写中文、带空格 —— 当显示名，编号自动给；只用字母数字的当编号（重名要说）
  testWidgets('M19 / W8-11：中文名当显示名、编号自动给；字母数字名重名要说', (t) async {
    final api = RoutesApi('admin');
    await t.binding.setSurfaceSize(const Size(900, 700));
    addTearDown(() => t.binding.setSurfaceSize(null));
    await t.pumpWidget(MaterialApp(home: SiteRoutesPage(api: api)));
    await t.pumpAndSettle();
    await t.tap(find.byKey(SiteRoutesPage.newKey));
    await t.pumpAndSettle();
    await t.enterText(find.byKey(const Key('route-new-name')), 'loop');
    await t.pump();
    expect(find.text('A route with this name already exists'), findsOneWidget);
    await t.tap(find.byKey(const Key('route-new-go')));
    await t.pump();
    expect(find.byKey(const Key('route-new-name')), findsOneWidget, reason: '对话框还开着');
    expect(find.text('loop'), findsWidgets, reason: '字没丢');
    await t.enterText(find.byKey(const Key('route-new-name')), '一楼 夜巡');
    await t.pump();
    expect(find.text('A route with this name already exists'), findsNothing);
    await t.tap(find.byKey(const Key('route-new-go')));
    await t.pumpAndSettle();
    final ed = t.widget<SiteRouteEditorPage>(find.byType(SiteRouteEditorPage));
    expect(ed.newTitle, '一楼 夜巡');
    expect(ed.newName, matches(RegExp(r'^route-\d+$')));
  });

  testWidgets('第 11 轮 W11-01：自动给的编号跳过删掉过的（旧记录还指着，站点不让再用）', (t) async {
    final api = RoutesApi('admin');
    api.routesBody = {...api.routesBody, 'retired_routes': <dynamic>['route-1', 'route-2']};
    await t.binding.setSurfaceSize(const Size(900, 700));
    addTearDown(() => t.binding.setSurfaceSize(null));
    await t.pumpWidget(MaterialApp(home: SiteRoutesPage(api: api)));
    await t.pumpAndSettle();
    await t.tap(find.byKey(SiteRoutesPage.newKey));
    await t.pumpAndSettle();
    await t.enterText(find.byKey(const Key('route-new-name')), '一楼 夜巡');
    await t.pump();
    await t.tap(find.byKey(const Key('route-new-go')));
    await t.pumpAndSettle();
    expect(t.widget<SiteRouteEditorPage>(find.byType(SiteRouteEditorPage)).newName, 'route-3');
  });

  testWidgets('W8-11：显示名存下去；列表写显示名', (t) async {
    final api = FakeApi('admin');
    await t.binding.setSurfaceSize(const Size(900, 700));
    addTearDown(() => t.binding.setSurfaceSize(null));
    await t.pumpWidget(MaterialApp(
        home: SiteRouteEditorPage(api: api, mapId: 'estate-1', version: '8', newName: 'route-1', newTitle: '一楼夜巡')));
    await t.pumpAndSettle();
    expect(find.text('一楼夜巡'), findsWidgets, reason: '标题写显示名');
    final geo = MapGeo.fromPreview(await api.mapPreview('estate-1', '8'));
    final c = _Canvas(t, SiteRouteEditorPage.canvasKey, geo);
    await _tapMap(t, c, -4.25, 2.5);
    await _tapMap(t, c, 1.75, -1.25);
    await _tapKey(t, SiteRouteEditorPage.saveKey);
    expect(api.savedRoutes.single['id'], 'route-1');
    expect(api.savedRoutes.single['title'], '一楼夜巡');
    final lib = RoutesApi('admin');
    (lib.routesBody['routes'] as List).cast<Map<String, dynamic>>().first['title'] = '外围一圈';
    await t.pumpWidget(MaterialApp(home: SiteRoutesPage(api: lib)));
    await t.pumpAndSettle();
    final first = '${(lib.routesBody['routes'] as List).cast<Map>().first['id']}';
    expect(find.descendant(of: find.byKey(SiteRoutesPage.routeKey(first)), matching: find.text('外围一圈')), findsOneWidget);
  });

  testWidgets('路线列表：管理员 / 保安没有「新路线」；没有路线时说没有', (t) async {
    final api = RoutesApi('guard')..routesBody = <String, dynamic>{'revision': 1, 'routes': <dynamic>[], 'schedules': <dynamic>[]};
    await t.pumpWidget(MaterialApp(home: SiteRoutesPage(api: api)));
    await t.pumpAndSettle();
    expect(find.byKey(SiteRoutesPage.newKey), findsNothing);
    expect(find.byKey(SiteRoutesPage.emptyKey), findsOneWidget);
  });

  test('路线名的规矩跟站点一样', () {
    for (final ok in ['night', 'a.b-c_1', 'A' * 64]) {
      expect(routeNameRe.hasMatch(ok), isTrue, reason: ok);
    }
    for (final bad in ['', 'a b', '../x', '路线', 'x' * 65, '.hidden']) {
      expect(routeNameRe.hasMatch(bad), isFalse, reason: bad);
    }
    expect(nextPointName([RoutePt('P2', 0, 0, 0), RoutePt('P3', 0, 0, 0)]), 'W3');
    expect(nextPointName([RoutePt('W1', 0, 0, 0)]), 'W2', reason: 'M26：不叫 P1 P2，免得跟报警级别撞名');
  });

  // ------------------------------------------------------------------ 地图栏：去这里 / 设位置

  group('地图栏：点图选位置，发出去的就是点的坐标和朝向', () {
    Future<_Canvas> pumpTab(WidgetTester t, FakeApi api) async {
      await t.binding.setSurfaceSize(const Size(900, 800));
      addTearDown(() => t.binding.setSurfaceSize(null));
      await t.pumpWidget(MaterialApp(home: Scaffold(body: SiteMapTab(api: api))));
      await t.pumpAndSettle();
      return _Canvas(t, SiteMapTab.canvasKey, MapGeo.fromPreview(rot23Preview()));
    }

    testWidgets('保安点一处、拖把手朝正上方：去这里 = goto 那个坐标、90°', (t) async {
      final api = Rot23Api('guard');
      final c = await pumpTab(t, api);
      expect(find.byKey(PoseBar.barKey), findsOneWidget);
      await t.tapAt(c.global(-3.5, 4.25));
      await t.pumpAndSettle();
      final text = t.widget<Text>(find.byKey(PoseBar.textKey)).data!;
      expect(text, contains('x -3.5 m, y 4.25 m'));
      // 把手拖到图钉正上方（地图 +y 方向）
      final handle = t.getCenter(find.byKey(PoseLayer.handleKey));
      await t.timedDragFrom(handle, c.global(-3.5, 4.25 + 3) - handle, const Duration(milliseconds: 300));
      await t.pumpAndSettle();
      expect(t.widget<Text>(find.byKey(PoseBar.textKey)).data, contains('heading 90°'));
      // 图钉是跟网页一样的定位箭头，朝向跟着拖（这一层没转：地图 +y = 画布 -y）
      final pin = t.widget<CustomPaint>(find.byKey(PoseLayer.pinKey)).painter as PoseMarkerPainter;
      expect(pin.heading, closeTo(-math.pi / 2, 0.05));
      expect(pin.label, isNull);
      await t.tap(find.byKey(PoseBar.goKey));
      await t.pumpAndSettle();
      final g = api.gotos.single;
      expect(g['robot'], 'A');
      expect([g['map_id'], g['version']], ['estate-1', '8']);
      expect(g['x'] as double, closeTo(-3.5, 0.011));
      expect(g['y'] as double, closeTo(4.25, 0.011));
      expect(g['yaw'] as double, closeTo(math.pi / 2, 0.05));
      expect(find.textContaining('Go-to sent to A'), findsOneWidget);
      await t.pump(const Duration(seconds: 7)); // 盯这一趟的那几秒（M06）：没消息就留着「已派」
      expect(find.textContaining('Go-to sent to A'), findsOneWidget);
    });

    testWidgets('手机 App 测试 M06：狗收下了、出发前检查没过 —— 原地说没出发、为什么', (t) async {
      final api = Rot23Api('guard');
      api.view = <String, dynamic>{
        ...api.view,
        'events': <dynamic>[
          <String, dynamic>{'kind': 'task_failed', 'seq': 9, 'stamp': 1,
            'data': <String, dynamic>{'task_id': 't1', 'reason': "起飞前检查未通过: home(地图 'estate-1' 未标原点)"}},
        ],
      };
      final c = await pumpTab(t, api);
      await t.tapAt(c.global(-3.5, 4.25));
      await t.pumpAndSettle();
      await t.tap(find.byKey(PoseBar.goKey));
      await t.pump();
      await t.pump();
      expect(find.textContaining('Checking that it starts'), findsOneWidget);
      await t.pump(const Duration(seconds: 2));
      await t.pumpAndSettle();
      expect(find.textContaining("A didn't go: Pre-departure check failed: the map has no origin yet"), findsOneWidget);
      expect(find.textContaining('Go-to sent'), findsNothing);
    });

    testWidgets('易用性 37 第十一轮 P2：保安的地图上有「去这里」、没有「在这里设位置」', (t) async {
      final c = await pumpTab(t, Rot23Api('guard'));
      await t.tapAt(c.global(-3.5, 4.25));
      await t.pumpAndSettle();
      expect(find.byKey(PoseBar.goKey), findsOneWidget);
      expect(find.byKey(PoseBar.setKey), findsNothing);
    });

    testWidgets('站点拒了：原因原样显示', (t) async {
      final api = Rot23Api('admin')..routeError = const SiteError(409, 'A needs on-site supervision: turn it on in the app first');
      final c = await pumpTab(t, api);
      await t.tapAt(c.global(-3.5, 4.25));
      await t.pumpAndSettle();
      await t.tap(find.byKey(PoseBar.goKey));
      await t.pumpAndSettle();
      expect(find.textContaining('A needs on-site supervision: turn it on in the app first'), findsOneWidget);
    });

    testWidgets('±15° 按钮转朝向；设位置先弹确认，确认后 relocalize 的 x/y/yaw 就是选的', (t) async {
      final api = Rot23Api('admin');
      final c = await pumpTab(t, api);
      await t.tapAt(c.global(2.5, -3.75));
      await t.pumpAndSettle();
      await t.tap(find.byKey(PoseBar.turnLeftKey));
      await t.tap(find.byKey(PoseBar.turnLeftKey));
      await t.pumpAndSettle();
      expect(t.widget<Text>(find.byKey(PoseBar.textKey)).data, contains('heading 30°'));
      await t.tap(find.byKey(PoseBar.setKey));
      await t.pumpAndSettle();
      expect(find.byType(AlertDialog), findsNothing, reason: 'App V2：页内问');
      expect(find.textContaining("Set A's position to x 2.5 m, y -3.75 m, heading 30°"), findsOneWidget, reason: '确认那一条写着坐标');
      expect(api.calls.where((x) => x.startsWith('relocalize')), isEmpty);
      await t.tap(find.text('Cancel'));
      await t.pumpAndSettle();
      expect(api.calls.where((x) => x.startsWith('relocalize')), isEmpty, reason: '取消不发');
      await t.tap(find.byKey(PoseBar.setKey));
      await t.pumpAndSettle();
      await t.tap(find.byKey(PoseBar.setOkKey));
      await t.pumpAndSettle();
      final call = api.calls.lastWhere((x) => x.startsWith('relocalize'));
      final p = call.split(' ');
      expect(p[1], 'A');
      expect(double.parse(p[2]), closeTo(2.5, 0.011));
      expect(double.parse(p[3]), closeTo(-3.75, 0.011));
      expect(double.parse(p[4]), closeTo(math.pi / 6, 0.001));
      expect(api.relocalizeMaps.last, 'estate-1/8', reason: '带上点的那张图，站点核对（外审 W39-I2）');
      expect(find.textContaining('Position set for A'), findsOneWidget);
    });

    for (final (ack, why) in [
      (<String, dynamic>{'result': 'rejected', 'reason': 'moving'}, 'rejected moving'),
      (<String, dynamic>{'result': 'expired'}, 'expired'),
      (<String, dynamic>{}, '没回执结果'),
    ]) {
      testWidgets('设位置机器人没收下（$why）：不说已设（外审 W39-I3）', (t) async {
        final api = Rot23Api('admin')..relocalizeAck = ack;
        final c = await pumpTab(t, api);
        await t.tapAt(c.global(2.5, -3.75));
        await t.pumpAndSettle();
        await t.tap(find.byKey(PoseBar.setKey));
        await t.pumpAndSettle();
        await t.tap(find.byKey(PoseBar.setOkKey));
        await t.pumpAndSettle();
        expect(api.calls.where((x) => x.startsWith('relocalize')), hasLength(1));
        expect(find.textContaining('Position set'), findsNothing);
        expect(find.byKey(PoseBar.messageKey), findsOneWidget);
        if (ack['reason'] != null) expect(find.textContaining('moving'), findsOneWidget);
      });
    }

    testWidgets('回包回来时已经换了图：不把结果说成新图的（外审 W39-I2）', (t) async {
      final api = Rot23Api('admin')..relocalizeGate = Completer<void>();
      final ctl = PosePickController()..pick(const Offset(1, 2));
      final robots = [
        <String, dynamic>{'robot_id': 'A', 'capabilities': {'tasks': {'goto': {}, 'relocalize': {}}}},
      ];
      Widget bar(String version) => MaterialApp(
          home: Scaffold(
              body: PoseBar(api: api, controller: ctl, mapId: 'estate-1', version: version, robots: robots)));
      await t.pumpWidget(bar('8'));
      await t.tap(find.byKey(PoseBar.setKey));
      await t.pumpAndSettle();
      await t.tap(find.byKey(PoseBar.setOkKey));
      await t.pump();
      expect(api.relocalizeMaps.single, 'estate-1/8');
      await t.pumpWidget(bar('9'));                          // 换了图
      api.relocalizeGate!.complete();
      await t.pumpAndSettle();
      expect(find.textContaining('Position set'), findsNothing);
      expect(find.byKey(PoseBar.messageKey), findsNothing);
    });

    testWidgets('确认框开着时图换了：不发', (t) async {
      final api = Rot23Api('admin');
      final ctl = PosePickController()..pick(const Offset(1, 2));
      final robots = [
        <String, dynamic>{'robot_id': 'A', 'capabilities': {'tasks': {'goto': {}, 'relocalize': {}}}},
      ];
      Widget bar(String version) => MaterialApp(
          home: Scaffold(
              body: PoseBar(api: api, controller: ctl, mapId: 'estate-1', version: version, robots: robots)));
      await t.pumpWidget(bar('8'));
      await t.tap(find.byKey(PoseBar.setKey));
      await t.pumpAndSettle();
      await t.pumpWidget(bar('9'));
      await t.pumpAndSettle();
      await t.tap(find.byKey(PoseBar.setOkKey));
      await t.pumpAndSettle();
      expect(api.calls.where((x) => x.startsWith('relocalize')), isEmpty);
      expect(find.textContaining('choose again'), findsOneWidget);
    });

    testWidgets('管理员：没有这套工具，点图也不选位置', (t) async {
      final api = Rot23Api('owner');
      final c = await pumpTab(t, api);
      expect(find.byKey(PoseBar.barKey), findsNothing);
      await t.tapAt(c.global(-3.5, 4.25));
      await t.pumpAndSettle();
      expect(find.byKey(PoseLayer.pinKey), findsNothing);
    });
  });
}
