// 站点模式的几屏（W00c4）：按角色显示按钮、列表与单狗页用真站点的夹具、首屏二选一、站点列表存取。
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:nexwar_patrol/main.dart';
import 'package:nexwar_patrol/model/alert.dart';
import 'package:nexwar_patrol/net/push.dart';
import 'package:nexwar_patrol/net/site_client.dart';
import 'package:nexwar_patrol/store/site_store.dart';
import 'package:nexwar_patrol/ui/app_settings.dart';
import 'package:nexwar_patrol/ui/patrol_dispatch.dart';
import 'package:nexwar_patrol/ui/refusal.dart';
import 'package:nexwar_patrol/ui/site_page.dart';
import 'package:nexwar_patrol/ui/site_tabs.dart' show leaveConfirmKey;
import 'package:nexwar_patrol/ui/site_teleop.dart' show SiteTeleopPage;
import 'package:nexwar_patrol/ui/site_video.dart';
import 'package:nexwar_patrol/ui/widget/live_video.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nexwar_patrol/ui/face_enrol.dart';

import 'support/fake_site.dart';
import 'support/shell_nav.dart';
import 'package:nexwar_patrol/ui/nw/nw_now.dart';
import 'package:nexwar_patrol/ui/nw/nw_site_dir.dart';

/// 1×1 的 PNG：照片解得出来（测试里的图片解码认真的）。
final Uint8List onePixelPng = Uint8List.fromList(<int>[
  0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0x00, 0x00, 0x00, 0x0D, 0x49, 0x48, 0x44, 0x52,
  0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x01, 0x08, 0x06, 0x00, 0x00, 0x00, 0x1F, 0x15, 0xC4,
  0x89, 0x00, 0x00, 0x00, 0x0D, 0x49, 0x44, 0x41, 0x54, 0x78, 0x9C, 0x63, 0xF8, 0xCF, 0xC0, 0x00,
  0x00, 0x03, 0x01, 0x01, 0x00, 0xC9, 0xFE, 0x92, 0xEF, 0x00, 0x00, 0x00, 0x00, 0x49, 0x45, 0x4E,
  0x44, 0xAE, 0x42, 0x60, 0x82,
]);

class FakeTeleopLink implements TeleopLink {
  final StreamController<Map<String, dynamic>> ctl =
      StreamController<Map<String, dynamic>>.broadcast();
  final List<List<double>> sent = <List<double>>[];
  /// 每帧的横移（跟 [sent] 一一对应；老测试只看前后、转向）。
  final List<double> sentVy = <double>[];
  /// 每帧带的速度档（POC 11-05；null = 没带）。
  final List<double?> sentVmax = <double?>[];
  bool released = false;
  bool isClosed = false;
  @override
  Stream<Map<String, dynamic>> get messages => ctl.stream;
  @override
  bool get closed => isClosed;
  @override
  void send(double vx, double wz, {double vy = 0, double? vmax}) {
    sent.add(<double>[vx, wz]);
    sentVy.add(vy);
    sentVmax.add(vmax);
  }
  /// 「我在现场」开关发了几次、开还是关（POC 11-05）。
  final List<bool> inSight = <bool>[];
  @override
  void setInSight(bool on) => inSight.add(on);
  @override
  void release() => released = true;
  @override
  Future<void> close() async => isClosed = true;
}

class FakeApi implements SiteApi {
  FakeApi(String role, {Map<String, dynamic>? robotView})
      : session = SiteSession('tok', 'u', role),
        view = robotView ?? siteFixture('site_robot');
  @override
  SiteSession? session;
  Map<String, dynamic> view;

  /// 给了就从第二次起换成它（模拟页面上的旧状态、站点上的新任务）。
  Map<String, dynamic>? laterView;
  int robotCalls = 0;
  int robotsCalls = 0;
  SiteError? patrolError;
  SiteError? robotsError;
  final List<String> calls = <String>[];
  StreamController<Map<String, dynamic>> sse = StreamController.broadcast();
  int eventsOpened = 0;

  /// 给了就登录时扔它（证书变了、连不上）。
  SiteError? loginError;
  @override
  Future<SiteSession> login(String n, String p) async {
    if (loginError != null) throw loginError!;
    return session!;
  }

  /// 指纹登录（用户 11-20）：记下调了哪个、登记的公钥；[bioError] 给了指纹登录就抛它。
  final List<String> bioCalls = <String>[];
  SiteError? bioError;
  @override
  Future<String> bioEnrollNonce() async {
    bioCalls.add('enrollNonce');
    return 'n-enroll';
  }

  @override
  Future<Map<String, dynamic>> bioEnroll(List<int> pub, String label, String nonce, List<int> sig) async {
    bioCalls.add('enroll $label $nonce ${sig.length}');
    return <String, dynamic>{'key_id': '0123456789abcdef0123456789abcdef', 'expires_at': 4102444800000};
  }

  @override
  Future<String> bioLoginNonce(String keyId) async {
    bioCalls.add('loginNonce $keyId');
    return 'n-login';
  }

  @override
  Future<SiteSession> bioLogin(String keyId, String nonce, List<int> sig) async {
    bioCalls.add('login $keyId $nonce');
    if (bioError != null) throw bioError!;
    return session!;
  }

  @override
  Future<void> bioRevoke({String? keyId}) async {
    bioCalls.add('revoke ${keyId ?? 'all'}');
  }
  /// 站点体检（C-B4）：给了就用它；[healthError] 给了就抛。诊断包同理。
  Map<String, dynamic> healthBody = <String, dynamic>{
    'ok': true, 'critical_ok': true, 'version': '1.4.0', 'now_ms': 1,
    'checks': <String, dynamic>{
      'db': <String, dynamic>{'ok': true, 'detail': '库能写'},
      'disk': <String, dynamic>{'ok': true, 'detail': '站点盘还剩 62%', 'value': 0.62},
      'certs': <String, dynamic>{'ok': true, 'detail': '证书都没到期'},
    },
  };
  Object? healthError;
  Map<String, dynamic> versionsBody = <String, dynamic>{
    'site': <String, dynamic>{'version': '1.4.0', 'schema': 54, 'api_level': 1, 'min_app_level': 1},
    'robots': <dynamic>[
      <String, dynamic>{'robot_id': 'A', 'online': true, 'agent': '1.4.0', 'level': 2, 'verdict': 'ok'},
    ],
    'clients': <dynamic>[
      <String, dynamic>{'name': 'gina', 'kind': 'app', 'version': '1.0.0', 'api_level': 1, 'platform': 'android', 'last_used': 1},
    ],
  };
  Object? versionsError;
  /// 诊断包取不到时抛的：不只是包好的 SiteError，也可以是别的（页面什么都得接住）。
  Object? bundleError;
  Completer<void>? healthGate;
  Completer<void>? versionsGate;
  @override
  Future<Map<String, dynamic>> health() async {
    calls.add('health');
    if (healthGate != null) await healthGate!.future;
    if (healthError != null) throw healthError!;
    return healthBody;
  }
  @override
  Future<Map<String, dynamic>> versions() async {
    if (versionsGate != null) await versionsGate!.future;
    if (versionsError != null) throw versionsError!;
    return versionsBody;
  }
  @override
  Future<Map<String, dynamic>> uploadProblem(Uint8List gz,
      {String note = '', String robot = '', String device = '', String app = ''}) async {
    calls.add('problem:$note:$robot');
    return <String, dynamic>{'code': 'NW-1110-7F3A', 'at_ms': 1, 'token': 'tk'};
  }
  @override
  Future<Uint8List> problemBundle(String code, String token) async {
    calls.add('problem-bundle:$code:$token');
    return Uint8List.fromList(List<int>.filled(100, 1));
  }
  @override
  Future<Uint8List> supportBundle() async {
    calls.add('support-bundle');
    if (bundleError != null) throw bundleError!;
    return Uint8List.fromList(List<int>.filled(3000, 7));
  }
  /// W55 远程运维、错误记录、App 更新。
  final List<(String, String, Map<String, dynamic>?, Map<String, String>?)> opsCalls =
      <(String, String, Map<String, dynamic>?, Map<String, String>?)>[];
  Map<String, dynamic> Function(String action, Map<String, dynamic>? body)? opsReply;
  SiteError? opsError;
  @override
  Future<Map<String, dynamic>> robotOps(String robotId, String action,
      {Map<String, dynamic>? body, Map<String, String>? query}) async {
    opsCalls.add((robotId, action, body, query));
    if (opsError != null) throw opsError!;
    return opsReply?.call(action, body) ?? <String, dynamic>{};
  }
  final List<List<Map<String, dynamic>>> errorReports = <List<Map<String, dynamic>>>[];
  SiteError? errorReportError;
  @override
  Future<void> reportClientErrors(List<Map<String, dynamic>> items) async {
    if (errorReportError != null) throw errorReportError!;
    errorReports.add(items);
  }
  Map<String, dynamic> appUpdateBody = <String, dynamic>{'available': false};
  final List<(String, int)> appUpdateAsks = <(String, int)>[];
  @override
  Future<Map<String, dynamic>> appUpdate(String platform, int build) async {
    appUpdateAsks.add((platform, build));
    return appUpdateBody;
  }
  List<int> appBytes = <int>[];
  @override
  Future<void> downloadAppUpdate(String platform, File dest,
      {required int size, required String expectSha256, void Function(int got)? progress}) async {
    await dest.writeAsBytes(appBytes);
    progress?.call(appBytes.length);
  }
  /// 商业化 A6：推送号登记、注销、注销会话的先后。
  final List<String> pushLog = <String>[];
  @override
  Future<void> logout() async => pushLog.add('logout');
  @override
  Future<void> pushRegister(String id, String platform, {String provider = 'jpush'}) async => pushLog.add('+$id/$platform');
  @override
  Future<void> pushUnregister(String id) async => pushLog.add('-$id');
  /// 运营可视化：`runViz` / `locEpisodes` 的内容；[vizError] 给了就抛。
  Map<String, dynamic> vizBody = <String, dynamic>{'robots': <String, dynamic>{}};
  List<Map<String, dynamic>> episodesBody = <Map<String, dynamic>>[];
  SiteError? vizError;
  @override
  Future<Map<String, dynamic>> runViz() async {
    calls.add('runViz');
    if (vizError != null) throw vizError!;
    return vizBody;
  }

  @override
  Future<List<Map<String, dynamic>>> locEpisodes(
      {String? mapId, String? mapVersion, String? robot, int? sinceMs, int limit = 200}) async {
    calls.add('locEpisodes $mapId:$mapVersion');
    if (vizError != null) throw vizError!;
    return episodesBody;
  }

    /// 新人 11-28：卡住读机器人列表，看「现在」页读到之前显示什么。
  Completer<void>? robotsGate;
  @override
  Future<List<Map<String, dynamic>>> robots() async {
    robotsCalls++;
    if (robotsGate != null) await robotsGate!.future;
    if (robotsError != null) {
      if (robotsError!.status == 401) session = null;
      throw robotsError!;
    }
    return robotsOverride ??
        (siteFixture('site_robots')['robots'] as List).cast<Map<String, dynamic>>();
  }

  /// 给了就叫停（abort）时扔它（站点联系不上、证书变了）。
  SiteError? abortError;

  /// 给了就用它当狗列表（比如一台没报能力的狗）。
  List<Map<String, dynamic>>? robotsOverride;
  @override
  Future<Map<String, dynamic>> robot(String id) async {
    robotCalls++;
    return robotCalls > 1 && laterView != null ? laterView! : view;
  }
  @override
  Future<Map<String, dynamic>> patrol(String id, String m, {int loops = 1}) async {
    calls.add('patrol $id $m${loops == 1 ? '' : ' loops=$loops'}');
    if (patrolError != null) throw patrolError!;
    return patrolReply ?? siteFixture('site_dispatch');
  }
  @override
  Future<Map<String, dynamic>> abort(String id, String t) async {
    calls.add('abort $id $t');
    if (abortError != null) throw abortError!;
    return {'ack': {'result': 'accepted'}};
  }
  @override
  Future<Map<String, dynamic>> returnToStandby(String id, {String? name, bool abort = false}) async {
    calls.add((name == null ? 'standby $id' : 'standby $id $name') + (abort ? ' abort' : ''));
    return {'ack': {'result': 'accepted'}};
  }
  @override
  Future<Map<String, dynamic>> mute(String id, bool on) async {
    calls.add('mute $id $on');
    return {'muted': on};
  }
  bool standbyCancelled = true;
  @override
  Future<Map<String, dynamic>> cancelStandbyReturn(String id) async {
    calls.add('standby-cancel $id');
    return {'cancelled': standbyCancelled};
  }
  Map<String, dynamic> alertTestMode = <String, dynamic>{'active': false};
  @override
  Future<Map<String, dynamic>> alertTest() async => alertTestMode;
  Completer<void>? homeGate;
  @override
  Future<Map<String, dynamic>> returnHome(String robotId, {bool abort = false, String? after, int? waitMin}) async {
    calls.add((abort ? 'home $robotId abort' : 'home $robotId') +
        (after == null ? '' : ' $after') + (after == 'wait' ? ' ${waitMin ?? 10}' : ''));
    if (homeGate != null) await homeGate!.future;
    return {'ack': {'result': 'accepted'}};
  }
  @override
  Future<Map<String, dynamic>> posture(String robotId, String mode) async {
    calls.add('posture $robotId $mode');
    return {'ack': {'result': 'accepted'}, 'mode': mode};
  }
  /// 固定摄像头（W19）。
  List<Map<String, dynamic>> cameraRows = <Map<String, dynamic>>[];
  SiteError? camerasError;
  @override
  Future<List<Map<String, dynamic>>> cameras() async {
    calls.add('cameras');
    if (camerasError != null) throw camerasError!;
    return cameraRows;
  }
  /// 连续录像（W18）：测试改它；下载、标留着记在 [calls] 里。
  List<Map<String, dynamic>> recordingRows = <Map<String, dynamic>>[];
  SiteError? recordingsError;
  @override
  Future<List<Map<String, dynamic>>> recordings(
      {String? robotId, String? camera, int? since, int? until, int? limit}) async {
    calls.add('recordings ${robotId ?? '*'} ${camera ?? '*'} ${since ?? '-'} ${until ?? '-'}');
    if (recordingsError != null) throw recordingsError!;
    return [for (final r in recordingRows) if (camera == null || r['camera'] == camera) r];
  }
  @override
  Future<Uint8List> recordingBytes(int id) async {
    calls.add('recording-bytes $id');
    return Uint8List.fromList([1, 2, 3]);
  }
  @override
  Future<Map<String, dynamic>> setChargerHere(String robotId) async {
    calls.add('charger-here $robotId');
    return <String, dynamic>{'robot_id': robotId, 'x': 2.0, 'y': 0.5};
  }
  @override
  Future<Map<String, dynamic>> setRunKeep(int id, bool keep) async {
    calls.add('run-keep $id $keep');
    return <String, dynamic>{'id': id, 'keep': keep};
  }
  @override
  Future<Map<String, dynamic>> setRecordingKeep(int id, bool keep) async {
    calls.add('keep $id $keep');
    for (final r in recordingRows) {
      if (r['id'] == id) r['keep'] = keep ? 1 : 0;
    }
    return <String, dynamic>{'recording': recordingRows.firstWhere((r) => r['id'] == id)};
  }
  /// 值守令牌（W17）。
  SiteError? watchTokenError;
  @override
  Future<Map<String, dynamic>> watchToken() async {
    calls.add('watch-token');
    if (watchTokenError != null) throw watchTokenError!;
    return <String, dynamic>{'token': 'watch-tok', 'expires_at': 1};
  }
  /// 拦截点与防区（W16）：测试改它；设、绑、取消、删都记在 [calls] 里、照着改它。
  Map<String, dynamic> intercepted = <String, dynamic>{
    'intercepts': <Map<String, dynamic>>[], 'zones': <Map<String, dynamic>>[]};
  SiteError? interceptError;
  @override
  Future<Map<String, dynamic>> intercepts() async => intercepted;
  @override
  Future<Map<String, dynamic>> interceptHere(String robotId, String name) async {
    calls.add('intercept-here $robotId $name');
    if (interceptError != null) throw interceptError!;
    (intercepted['intercepts'] as List).add(<String, dynamic>{'name': name, 'map_id': 'estate-1',
      'map_version': '8', 'x': 1.0, 'y': 2.0, 'yaw': 0.0});
    return intercepted;
  }
  @override
  Future<Map<String, dynamic>> mapZone(String zone, String intercept) async {
    calls.add('zone $zone $intercept');
    (intercepted['zones'] as List).add(<String, dynamic>{'zone': zone, 'intercept': intercept});
    return intercepted;
  }
  @override
  Future<Map<String, dynamic>> unmapZone(String zone) async {
    calls.add('unzone $zone');
    (intercepted['zones'] as List).removeWhere((z) => (z as Map)['zone'] == zone);
    return intercepted;
  }
  @override
  Future<Map<String, dynamic>> removeIntercept(String name) async {
    calls.add('rm-intercept $name');
    (intercepted['intercepts'] as List).removeWhere((z) => (z as Map)['name'] == name);
    return intercepted;
  }
  /// 分级驱离（W22）：默认没有；测试改 [deterRows]。
  List<Map<String, dynamic>> deterRows = <Map<String, dynamic>>[];
  SiteError? deterrenceError;
  bool deterDogRefuses = false;
  /// 给了就等它完成再回（模拟一直读不回来）。
  Completer<void>? deterrenceGate;
  @override
  Future<List<Map<String, dynamic>>> deterrence() async {
    if (deterrenceGate != null) await deterrenceGate!.future;
    if (deterrenceError != null) throw deterrenceError!;
    return deterRows;
  }
  @override
  Future<Map<String, dynamic>> deterLevel(String robotId, int level) async {
    calls.add('deter-level $robotId $level');
    final have = deterRows.first['outputs'];
    final s = <String, dynamic>{
      ...deterRows.first, 'level': level, 'auto': false, 'by': 'u', 'next_in_s': null,
      // 站点第 3 级起才开警笛；狗有这一路、接受了才算开着（[deterDogRefuses] = 狗没接受）
      if (deterRows.first.containsKey('active'))
        'active': <String>[
          'strobe',
          if (level >= 3 && !deterDogRefuses && (have is! List || have.contains('siren'))) 'siren',
        ],
    };
    deterRows = [s];
    return <String, dynamic>{'session': s};
  }
  @override
  Future<void> deterRelease(String robotId) async {
    calls.add('deter-release $robotId');
    deterRows = <Map<String, dynamic>>[];
  }
  @override
  Future<Map<String, dynamic>> deterStart(String robotId) async {
    calls.add('deter-start $robotId');
    return <String, dynamic>{'session': <String, dynamic>{'robot_id': robotId, 'level': 1}};
  }
  /// 上装（W21）：记在 [calls] 里；[deterAck] 是狗回的回执。
  Map<String, dynamic> deterAck = <String, dynamic>{'result': 'accepted'};
  /// 1.1-5 值班簿：[obList] 是站点回的一本；写的记在 [calls]。
  List<Map<String, dynamic>> obList = <Map<String, dynamic>>[];
  @override
  Future<List<Map<String, dynamic>>> occurrenceBook(int since, int until) async => obList;
  @override
  Future<Map<String, dynamic>> addOccurrence(String category, String text, {int? atMs, int? corrects, String? alert}) async {
    calls.add('ob $category $text ${atMs ?? '-'} ${corrects ?? '-'} ${alert ?? '-'}');
    return <String, dynamic>{'id': 99, 'category': category, 'text': text};
  }
  @override
  Future<Uint8List> incidentReport(String alertKey) async {
    calls.add('report $alertKey');
    return Uint8List.fromList(utf8.encode('<!doctype html><title>r</title>'));
  }
  /// 1.1-4 按住说话：传上来的录音（字节数、格式）；最近的对讲。
  final List<(int, String)> talked = <(int, String)>[];
  List<Map<String, dynamic>> talkList = <Map<String, dynamic>>[];
  @override
  Future<Map<String, dynamic>> talk(String robotId, Uint8List audio, String mime) async {
    talked.add((audio.length, mime));
    calls.add('talk $robotId');
    return <String, dynamic>{'ack': deterAck, 'talk': <String, dynamic>{'id': '0123456789abcdef'}};
  }
  @override
  Future<Map<String, dynamic>> listen(String robotId, {int seconds = 10}) async {
    calls.add('listen $robotId $seconds');
    return <String, dynamic>{'ack': deterAck, 'talk': <String, dynamic>{'id': 'fedcba9876543210'}};
  }
  @override
  Future<List<Map<String, dynamic>>> talks(String robotId) async => talkList;
  Completer<void>? talkAudioGate;
  @override
  Future<Uint8List> talkAudio(String id) async {
    await talkAudioGate?.future;
    return Uint8List.fromList(const [82, 73, 70, 70]);
  }
  /// 常用喊话（第三档 #41）；null = 老站点没有这个接口（抛错）。
  List<Map<String, String>>? voicePresetList = <Map<String, String>>[];
  @override
  Future<List<Map<String, String>>> voicePresets() async {
    final v = voicePresetList;
    if (v == null) throw SiteError(404, 'not found');
    return v;
  }
  @override
  Future<Map<String, dynamic>> deter(String robotId, String output, bool on,
      {double? maxS, String? clip, String? side, String? color, double? pan, double? tilt, String? alert}) async {
    lastDeterAlert = alert;
    calls.add('deter $robotId $output $on${maxS == null ? '' : ' $maxS'}${clip == null ? '' : ' $clip'}'
        '${side == null ? '' : ' side=$side'}${color == null ? '' : ' color=$color'}'
        '${pan == null ? '' : ' pan=$pan'}${tilt == null ? '' : ' tilt=$tilt'}');
    return <String, dynamic>{'ack': deterAck};
  }
  /// 最后一次警示带的报警号（易用性 37 场景测试）。
  String? lastDeterAlert;
  /// 天气（W29）：默认用真站点的夹具（手动切成下雨）；切记在 [calls] 里。
  Map<String, dynamic> weatherView = Map<String, dynamic>.from(siteFixture('site_weather'));
  @override
  Future<Map<String, dynamic>> weather() async => weatherView;
  @override
  Future<Map<String, dynamic>> setWeather(String condition, {int? hours}) async {
    calls.add('weather $condition${hours == null ? '' : ' $hours'}');
    weatherView = <String, dynamic>{...weatherView, 'condition': condition, 'source': 'manual',
      'label': {'normal': '正常', 'rain': '下雨', 'storm': '雷暴'}[condition] ?? condition,
      'patrols_paused': condition == 'storm'};
    return weatherView;
  }
  /// 布防模式（W20）：默认用真站点的夹具（临时撤防）；切、改防区记在 [calls] 里、照着改它。
  Map<String, dynamic> modeView = Map<String, dynamic>.from(siteFixture('site_mode'));
  SiteError? modeError;
  /// 布防向导（用户 11-13）：布防时机器人会不会自己巡逻；默认都齐了。
  Map<String, dynamic> readinessView = <String, dynamic>{'missing': <String>[], 'robots': <dynamic>[]};
  @override
  Future<Map<String, dynamic>> guardReadiness() async => readinessView;
  List<Map<String, dynamic>> notes = <Map<String, dynamic>>[];
  @override
  Future<List<Map<String, dynamic>>> shiftNotes({int recent = 50}) async => notes;
  @override
  Future<void> postShiftNote(String text) async {
    calls.add('note $text');
    notes = [<String, dynamic>{'text': text, 'author': 'u', 'at_ms': 1794119713298}, ...notes];
  }

  @override
  Future<Map<String, dynamic>> mode() async {
    if (modeError != null) throw modeError!;
    return modeView;
  }
  @override
  Future<Map<String, dynamic>> setMode(String mode, {List<String>? zones, int? minutes}) async {
    calls.add('mode $mode${zones == null ? '' : ' ${zones.join(',')}'}${minutes == null ? '' : ' $minutes'}');
    if (modeError != null) throw modeError!;
    modeView = <String, dynamic>{...modeView, 'mode': mode, 'visitor_zones': zones ?? <String>[],
      'until_ms': minutes == null ? null : 1791313273350};
    return modeView;
  }
  @override
  Future<Map<String, dynamic>> setZoneHome(String zone, bool homeArmed) async {
    calls.add('zone-home $zone $homeArmed');
    modeView = <String, dynamic>{...modeView, 'zones': [
      for (final z in (modeView['zones'] as List).cast<Map<String, dynamic>>())
        z['zone'] == zone ? <String, dynamic>{...z, 'home_armed': homeArmed} : z,
    ]};
    return modeView;
  }
  /// 待命点与原点（W13a）：测试改它；设、设默认、删都记在 [calls] 里、照着改它。
  Map<String, dynamic> standby = <String, dynamic>{'points': <Map<String, dynamic>>[], 'homes': <Map<String, dynamic>>[]};
  SiteError? standbyError;
  @override
  Future<Map<String, dynamic>> standbyPoints(String id) async => standby;
  @override
  Future<Map<String, dynamic>> standbyHere(String id, String name, {bool? isDefault}) async {
    calls.add('standby-here $id $name ${isDefault ?? '-'}');
    if (standbyError != null) throw standbyError!;
    final pts = (standby['points'] as List).cast<Map<String, dynamic>>();
    if (isDefault == true) {
      for (final p in pts) {
        p['default'] = false;
      }
    }
    pts.add(<String, dynamic>{'name': name, 'map_id': 'm', 'map_version': '1', 'x': 1.0, 'y': 2.0,
      'yaw': 0.0, 'default': isDefault ?? false});
    return {'ack': {'result': 'accepted', 'data': {'target': 'standby'}}};
  }
  @override
  Future<Map<String, dynamic>> setStandbyDefault(String id, Map<String, dynamic> point) async {
    calls.add('standby-default $id ${point['name']}');
    for (final p in (standby['points'] as List).cast<Map<String, dynamic>>()) {
      p['default'] = p['name'] == point['name'];
    }
    return standby;
  }
  @override
  Future<Map<String, dynamic>> removeStandby(String id, String name) async {
    calls.add('standby-remove $id $name');
    (standby['points'] as List).removeWhere((p) => (p as Map)['name'] == name);
    return standby;
  }
  /// 排程那份视图（A6-03 测试改 missions）。
  Map<String, dynamic>? scheduleBody;
  @override
  Future<Map<String, dynamic>> schedule() async => scheduleBody ?? siteFixture('site_schedule');
  @override
  Future<List<Map<String, dynamic>>> incidents() async =>
      (siteFixture('site_incidents')['incidents'] as List).cast<Map<String, dynamic>>();
  /// 录包轨迹（W00c6h）：一次回一条；[trailSince] 记下每次的 since。回完了就说「没在录」。
  List<Map<String, dynamic>> trailReplies = <Map<String, dynamic>>[];
  final List<int> trailSince = <int>[];
  @override
  Future<Map<String, dynamic>> mappingTrail(String robotId, {int since = 0}) async {
    trailSince.add(since);
    if (trailReplies.isEmpty) {
      return <String, dynamic>{'points': <dynamic>[], 'since': since, 'total': since,
        'full': false, 'recording': false};
    }
    return trailReplies.removeAt(0);
  }

  /// 建图预览（W09f）：一次回一条（[SiteError] 就抛）；[previewSince] 记下每次的 since。回完了就说
  /// 「没在边走边建」。
  List<Object> previewReplies = <Object>[];
  final List<int> previewSince = <int>[];
  @override
  Future<Map<String, dynamic>> mappingPreview(String robotId, {int since = 0}) async {
    previewSince.add(since);
    if (previewReplies.isEmpty) return <String, dynamic>{'live': false};
    final r = previewReplies.removeAt(0);
    if (r is SiteError) throw r;
    return r as Map<String, dynamic>;
  }

  /// 地图预览（W00c6h）。[previewMissing]：这张图没有栅格（站点回 404）；[previewWarning] 给了就带上。
  bool previewMissing = false;
  String? previewWarning;
  @override
  Future<Map<String, dynamic>> mapPreview(String mapId, String version) async {
    calls.add('mapPreview $mapId:$version');
    if (previewMissing) {
      throw SiteError(404, '$mapId:$version 没有栅格(.yaml + .pgm),没法预览');
    }
    return <String, dynamic>{'width': 200, 'height': 100, 'm_per_px': 0.1, 'left_x': -10.0,
      'top_y': 5.0, 'source': 'yard.yaml', if (previewWarning != null) 'warning': previewWarning,
      'standby': <dynamic>[
        {'robot_id': 'A', 'name': 'dock', 'x': 1.5, 'y': 2.0, 'yaw': 0.5, 'default': true},
      ], ...previewExtra};
  }

  /// 易用性 37 第十一轮：预览里再带的（建图走过的路 walked、区域 zones）。
  Map<String, dynamic> previewExtra = <String, dynamic>{};

  /// 区域（W10）：站点那一份；[zonesConflict] 给了就让下一次存回 409。
  Map<String, dynamic> zonesView = <String, dynamic>{
    'revision': 0, 'zones': <dynamic>[], 'confirmed': null,
    'confirm_text': '水池、高楼楼梯、陡坡、落差(路缘、池边)都已画成禁行区'};
  bool zonesConflict = false;
  final List<List<Map<String, dynamic>>> savedZones = <List<Map<String, dynamic>>>[];
  @override
  Future<Map<String, dynamic>> mapZones(String mapId, String version) async {
    calls.add('mapZones $mapId:$version');
    return zonesView;
  }

  @override
  Future<Map<String, dynamic>> saveZones(String mapId, String version,
      List<Map<String, dynamic>> zones, int baseRevision) async {
    calls.add('saveZones $mapId:$version base=$baseRevision');
    if (zonesConflict) {
      zonesConflict = false;
      throw const SiteError(409, '区域已经被改过(现在是第 5 版,你看到的是第 0 版):重新拉一下再改');
    }
    savedZones.add(zones);
    final rev = (zonesView['revision'] as int) + 1;
    zonesView = <String, dynamic>{...zonesView, 'revision': rev, 'zones': zones};
    return <String, dynamic>{...zonesView, 'auto_confirmed': autoConfirm};
  }

  /// 决策 66：这一次存是不是只收紧、当场算确认了（站点回的 `auto_confirmed`）。
  bool autoConfirm = false;

  /// 给了就让下一次确认回这个错（R2：空的区域集没说 empty_ok 回 409）。
  SiteError? confirmError;
  Map<String, dynamic>? lastAdopt;
  bool? lastEmptyOk;
  @override
  Future<Map<String, dynamic>> confirmZones(String mapId, String version, int revision,
      {bool emptyOk = false, Map<String, dynamic>? adopt}) async {
    calls.add('confirmZones $mapId:$version rev=$revision');
    lastAdopt = adopt;
    lastEmptyOk = emptyOk;
    final err = confirmError;
    if (err != null) {
      confirmError = null;
      throw err;
    }
    zonesView = <String, dynamic>{...zonesView, 'proposal': null, 'confirmed': <String, dynamic>{
      'revision': revision, 'by': 'u', 'at_ms': 1, 'current': true}};
    return zonesView;
  }

  @override
  Future<Map<String, dynamic>> discardZoneProposal(String mapId, String version) async {
    calls.add('discardZoneProposal $mapId:$version');
    zonesView = <String, dynamic>{...zonesView, 'proposal': null};
    return zonesView;
  }

  @override
  Future<Uint8List> mapPreviewPng(String mapId, String version) async {
    calls.add('mapPreviewPng $mapId:$version');
    return fakePreviewPng;
  }

  /// 平面图（2026-10-14 地图好看一点）：[planError] 给了就抛（模拟取不到）。
  SiteError? planError;
  Uint8List planBytes = fakePlanPng;
  @override
  Future<Uint8List> mapPlanPng(String url) async {
    calls.add('mapPlanPng $url');
    if (planError != null) throw planError!;
    return planBytes;
  }

  /// 建图进程日志（W00c6g）。给了列表就用它；给了错误就抛。
  List<Map<String, dynamic>>? procLogRows;
  SiteError? procLogError;
  @override
  Future<Map<String, dynamic>> procLogs(String robotId) async {
    calls.add('procLogs $robotId');
    return <String, dynamic>{
      'logs': procLogRows ??
          <Map<String, dynamic>>[
            {'name': 'slam', 'size': 5 * 1024 * 1024, 'mtime_ms': 1790400000000},
            {'name': 'bagrecord', 'size': 900, 'mtime_ms': 1790300000000},
          ],
    };
  }

  /// 给了就用它当尾巴；[procLogGate] 给了就等它完成再回（模拟慢网）。
  String? procLogText;
  Completer<void>? procLogGate;
  @override
  Future<Map<String, dynamic>> procLog(String robotId, String name, {int bytes = 0}) async {
    calls.add('procLog $robotId $name');
    if (procLogGate != null) await procLogGate!.future;
    if (procLogError != null) throw procLogError!;
    return <String, dynamic>{'name': name, 'size': 5 * 1024 * 1024, 'bytes': 65000,
      'truncated': true, 'text': procLogText ?? '[slam_toolbox] 回环 12 次\n[slam_toolbox] 存图\n'};
  }

  /// 告警（W00c5a）。给了就用它，不给用真站点的夹具。
  List<Map<String, dynamic>>? alertRows;

  /// 给了就原样交给 `alertsFromWire`（模拟站点回了一份读不懂的东西）。
  Map<String, dynamic>? alertsBody;
  SiteError? alertsError;
  SiteError? summaryError;
  int alertsCalls = 0;
  /// 给了就等它完成再回（模拟还没读回来）。
  Completer<void>? alertsGate;
  @override
  Future<List<Alert>> alerts({bool all = false}) async {
    alertsCalls++;
    if (alertsGate != null) await alertsGate!.future;
    if (alertsError != null) throw alertsError!;
    return alertsFromWire(alertsBody ??
        (alertRows != null ? <String, dynamic>{'alerts': alertRows} : siteFixture('site_alerts')));
  }
  @override
  Future<Map<String, dynamic>> ackAlert(String key) async {
    calls.add('ack $key');
    return _acked(key);
  }
  @override
  Future<Map<String, dynamic>> resolveAlert(String key, {String verdict = '', String note = ''}) async {
    calls.add([verdict.isEmpty ? 'resolve $key' : 'resolve $key $verdict', if (note.isNotEmpty) 'note=$note'].join(' '));
    return _acked(key);
  }
  @override
  Future<Map<String, dynamic>> backupAlert(String key) async {
    calls.add('backup $key');
    return <String, dynamic>{};
  }
  @override
  Future<Map<String, dynamic>> reopenAlert(String key) async {
    calls.add('reopen $key');
    return <String, dynamic>{};
  }
  @override
  Future<Map<String, dynamic>> arriveAlert(String key) async {
    calls.add('arrive $key');
    return <String, dynamic>{};
  }

  /// 站点回的是**问的那一条**确认之后的样子（真站点的夹具，换成问的那一条、确认人是登录的这个人）。
  Map<String, dynamic> _acked(String key) {
    final a = Map<String, dynamic>.from(siteFixture('site_alert_ack')['alert'] as Map);
    if (a['key'] == key) return <String, dynamic>{'alert': a};
    return <String, dynamic>{
      'alert': <String, dynamic>{...a, 'key': key, 'robot': key.split('/').first, 'acked_by': session?.name ?? ''}
    };
  }
  /// 给了就用它，不给用真站点的夹具。
  Map<String, dynamic>? summaryBody;
  @override
  Future<Map<String, dynamic>> watchSummary() async {
    if (summaryError != null) throw summaryError!;
    return summaryBody ?? siteFixture('site_watch_summary');
  }
  /// 遥控（W00c5c）。
  FakeTeleopLink? link;
  SiteError? teleopError;

  /// 给了就只拒前几次（之后照常给连接）；没给（null）[teleopError] 次次都拒。
  int? teleopErrorTimes;
  int teleopCalls = 0;
  String? lastTakeover;
  /// 给了就等它完成再回连接（模拟连接、授权还在路上）。
  Completer<void>? teleopGate;
  @override
  Future<TeleopLink> teleop(String robotId, {String takeoverReason = ''}) async {
    lastTakeover = takeoverReason;
    if (teleopGate != null) await teleopGate!.future;
    teleopCalls++;
    final times = teleopErrorTimes;
    if (teleopError != null && (times == null || times > 0)) {
      if (times != null) teleopErrorTimes = times - 1;
      throw teleopError!;
    }
    return link = FakeTeleopLink();
  }
  /// 运行记录（W00c5d）：真站点的夹具。
  SiteError? runsError;
  @override
  Future<List<Map<String, dynamic>>> runs({String? robotId, String? mission}) async {
    calls.add(mission == null ? 'runs ${robotId ?? '*'}' : 'runs mission=$mission');
    if (runsError != null) throw runsError!;
    final all = (siteFixture('site_runs')['runs'] as List).cast<Map<String, dynamic>>();
    return mission == null ? all : [for (final r in all) if (r['mission'] == mission) r];
  }
  @override
  Future<Map<String, dynamic>> run(int id) async {
    calls.add('run $id');
    return siteFixture('site_run');
  }
  /// 前几次拿照片失败（模拟 4G 抖）。
  int photoErrors = 0;
  @override
  Future<Uint8List> runPhoto(int id, String name) async {
    calls.add('photo $id $name');
    if (photoErrors > 0) {
      photoErrors--;
      throw const SiteError(0, '连不上站点');
    }
    return onePixelPng;
  }
  /// 给了就用它当站点地图目录（不用夹具）。
  Map<String, dynamic>? catalog;
  @override
  Future<Map<String, dynamic>> maps() async => catalog ?? siteFixture('site_maps');
  @override
  Future<Map<String, dynamic>> releases() async => siteFixture('site_releases');
  @override
  Future<Map<String, dynamic>> releaseAction(String robotId, String action,
      {String name = ''}) async {
    calls.add('release $robotId $action $name');
    return <String, dynamic>{'ack': <String, dynamic>{'result': 'accepted'}};
  }
  /// 给了就当这台狗在这张图上没有原点（W13a）：不带 withoutHome 的下发回 409 no_home。
  bool noHome = false;
  @override
  Future<Map<String, dynamic>> activateMap(String robotId, String mapId, String version,
      {bool withoutHome = false}) async {
    calls.add('map $robotId $mapId:$version${withoutHome ? ' without_home' : ''}');
    if (noHome && !withoutHome) {
      throw const SiteError(409, 'A 在 estate-1:8 上还没有原点',
          body: <String, dynamic>{'reason': 'no_home'});
    }
    return <String, dynamic>{'ack': <String, dynamic>{'result': 'accepted'}};
  }
  /// 录包命令的回执（W54：模拟机器人拒停录）；不给就是收下。
  Map<String, dynamic>? mappingAck;

  /// 易用性 37 场景测试：开始录制被站点拒一次（版本号被占）。
  SiteError? mappingStartError;
  @override
  Future<Map<String, dynamic>> mapping(String robotId, String action,
      {String name = '', String mapId = '', String version = ''}) async {
    calls.add('mapping $robotId $action $name${mapId.isEmpty ? '' : ' $mapId:$version'}');
    final err = mappingStartError;
    if (action == 'start' && err != null) {
      mappingStartError = null;          // 只拒一次
      throw err;
    }
    return <String, dynamic>{'ack': mappingAck ?? <String, dynamic>{'result': 'accepted'}};
  }
  @override
  Future<Map<String, dynamic>> buildMap(
      String robotId, String bag, String mapId, String version) async {
    calls.add('build $robotId $bag $mapId:$version');
    return <String, dynamic>{'ack': <String, dynamic>{'result': 'accepted'}};
  }
  @override
  Future<Map<String, dynamic>> judgeRun(int id) async {
    calls.add('judge $id');
    return <String, dynamic>{'findings': <dynamic>[]};
  }
  @override
  Future<Map<String, dynamic>> reviewPhoto(int id, String photo, String verdict, String note) async {
    calls.add('review $id $photo $verdict $note');
    return <String, dynamic>{'photo': photo, 'verdict': verdict, 'reviewed': 1};
  }
  /// W42：等待批准加入的机器人（测试往里塞）。
  List<Map<String, dynamic>> binds = <Map<String, dynamic>>[];
  SiteError? approveError;

  @override
  Future<List<Map<String, dynamic>>> bindRequests() async {
    calls.add('bindRequests');
    return binds;
  }

  // ------------------------------------------------------------ W53 / W52

  /// 派之前看（W53）：按路线给；没给的回「马上走、约 10 分钟」。
  Map<String, Map<String, dynamic>> plans = <String, Map<String, dynamic>>{};
  Map<String, dynamic>? patrolReply;
  Map<String, dynamic> today = <String, dynamic>{'date': '2027-03-15', 'timezone': 'UTC', 'items': <dynamic>[]};
  Object? todayError;
  Map<String, dynamic> setupBody = <String, dynamic>{
    'items': <dynamic>[
      <String, dynamic>{'id': 'robots', 'done': true, 'skipped': false, 'count': 1},
      <String, dynamic>{'id': 'zones', 'done': false, 'skipped': false, 'maps': <dynamic>['m1:3']},
    ],
    'done': 1, 'total': 2,
  };
  Map<String, dynamic> guide = <String, dynamic>{'tour': 99, 'setup_hidden': false, 'skip': <dynamic>[]};
  List<Map<String, dynamic>> acctReqs = <Map<String, dynamic>>[];
  SiteError? applyError;

  @override
  Future<Map<String, dynamic>> patrolPoints(
      String robotId, List<(double, double)> points, String mapId, String version) async {
    calls.add('patrolPoints $robotId ${points.length} $mapId:$version');
    if (patrolError != null) throw patrolError!;
    return patrolReply ?? siteFixture('site_dispatch');
  }

  /// W76：站点认不认圈数（老站点的「先看会怎样」里没有 `loops`）。
  bool sitesLoops = true;

  @override
  Future<Map<String, dynamic>> patrolPlan(String robotId, String missionId, {int loops = 1}) async {
    calls.add('patrolPlan $robotId $missionId${loops == 1 ? '' : ' loops=$loops'}');
    if (loops == 0) {
      return <String, dynamic>{'estimate_s': 12000, 'start_ms': 0, 'queued': false, 'because': '',
        'forever': true, 'return_pct': 30, 'interrupted_by': '22:00 日程「loop」', 'label': missionId, 'loops': 0};
    }
    return plans[missionId] ??
        <String, dynamic>{'estimate_s': 600, 'start_ms': 0, 'queued': false, 'because': '', 'label': missionId,
          if (sitesLoops) 'loops': loops};
  }

  @override
  Future<Map<String, dynamic>> patrolsToday() async {
    calls.add('patrolsToday');
    if (todayError != null) throw todayError!;
    return today;
  }

  @override
  Future<void> cancelAdhoc(String id) async => calls.add('cancelAdhoc $id');

  @override
  Future<Map<String, dynamic>> setup() async {
    calls.add('setup');
    return setupBody;
  }

  @override
  Future<Map<String, dynamic>> me() async => <String, dynamic>{
        'name': session?.name, 'role': session?.role, 'display_name': '', 'guide': guide};

  // ---- W54 建图向导：假的站点向导（照站点的规矩走步）

  /// 站点上的向导（null 是没有）；[mapsCount] 站点上有几版图（0 = 弹「开始建图」）。
  Map<String, dynamic>? wizard;
  int mapsCount = 1;

  /// 1.1-15 第 7 条：站点给的名字框预填（老站点没有 = null）。
  Map<String, dynamic>? labelHint;

  /// 建图那一步站点说的结果（`{state: pending|ready|failed, quality?, reason?}`）。
  Map<String, dynamic> wizardBuild = <String, dynamic>{'state': 'pending'};
  SiteError? wizardError;
  final List<Map<String, dynamic>> wizardBodies = <Map<String, dynamic>>[];

  @override
  Future<Map<String, dynamic>> mapWizard() async {
    calls.add('mapWizard');
    final w = wizard;
    return <String, dynamic>{'wizard': w == null ? null : <String, dynamic>{...w, 'build': wizardBuild}, 'maps': mapsCount, if (labelHint != null) 'label_hint': labelHint};
  }

  @override
  Future<Map<String, dynamic>> mapWizardAction(Map<String, dynamic> body) async {
    final a = body['action'];
    wizardBodies.add(body);
    calls.add('wizard $a${body['step'] != null ? ' ${body['step']}' : ''}${body['drive'] != null ? ' ${body['drive']}' : ''}');
    final err = wizardError;
    if (err != null) {
      wizardError = null;
      throw err;
    }
    switch (a) {
      case 'start':
        wizard = <String, dynamic>{
          'id': 'w-${wizardBodies.length}', 'step': 'prepare', 'robot_id': body['robot_id'], 'site_type': body['site_type'], 'drive': body['drive'],
          'map_id': 'main', 'version': '20261031-1', 'tried': <dynamic>[], 'label': body['label'] ?? '',
          'by': session?.name ?? 'alice', 'started_ms': 0,
        };
      case 'step':
        wizard = <String, dynamic>{...?wizard, 'step': body['step'], if (body['drive'] != null) 'drive': body['drive']};
      case 'rewalk':
        wizard = <String, dynamic>{...?wizard, 'step': 'walk', 'version': '20261031-2'};
        wizardBuild = <String, dynamic>{'state': 'pending'}; // 新版本还没建
      case 'retry_site':
        wizardBuild = <String, dynamic>{'state': 'pending', 'where': 'site', 'stage': 'queued', 'pct': 0};
      case 'optimize':
        wizard = <String, dynamic>{...?wizard, 'step': 'build', 'version': '20261031-2'};
        wizardBuild = <String, dynamic>{'state': 'pending', 'where': 'site', 'stage': 'queued', 'pct': 0};
      case 'finish':
        final done = <String, dynamic>{...?wizard, 'step': 'done'};
        wizard = null;
        return <String, dynamic>{'wizard': done};
      case 'abandon':
        wizard = null;
        return <String, dynamic>{'wizard': null};
    }
    return <String, dynamic>{'wizard': <String, dynamic>{...?wizard, 'build': wizardBuild}};
  }

  Map<String, dynamic> overview = <String, dynamic>{'maps': <dynamic>[], 'robots': <dynamic>[]};

  @override
  Future<Map<String, dynamic>> mapsOverview() async {
    calls.add('mapsOverview');
    return overview;
  }

  @override
  Future<Map<String, dynamic>> deleteMapVersion(String mapId, String version) async {
    calls.add('deleteMap $mapId:$version');
    return <String, dynamic>{'ok': true};
  }

  @override
  Future<Map<String, dynamic>> rollbackMap(String robotId) async {
    calls.add('rollback $robotId');
    return <String, dynamic>{'ok': true};
  }

  @override
  Future<Map<String, dynamic>> setGuide(Map<String, dynamic> patch) async {
    calls.add('setGuide ${patch.keys.join(',')}');
    guide = <String, dynamic>{...guide, ...patch};
    return guide;
  }

  Map<String, dynamic> schedules = <String, dynamic>{'timezone': 'UTC', 'revision': 1, 'schedules': <dynamic>[]};
  SiteError? saveScheduleError;
  void Function(Map<String, dynamic> body)? onSaveSchedule;

  @override
  Future<Map<String, dynamic>> routeSchedules() async {
    calls.add('routeSchedules');
    return schedules;
  }

  @override
  Future<Map<String, dynamic>> saveSchedule(String id, Map<String, dynamic> body) async {
    calls.add('saveSchedule $id ${body['mission']} ${body['at']} ${body['robot'] ?? ''}');
    onSaveSchedule?.call(body);
    if (saveScheduleError != null) throw saveScheduleError!;
    final rows = (schedules['schedules'] as List).where((e) => (e as Map)['id'] != id).toList()
      ..add(<String, dynamic>{...body, 'id': id, 'revision': 1});
    schedules = <String, dynamic>{...schedules, 'schedules': rows};
    return schedules;
  }

  @override
  Future<void> deleteSchedule(String id, int baseRevision) async {
    calls.add('deleteSchedule $id');
    schedules = <String, dynamic>{
      ...schedules,
      'schedules': (schedules['schedules'] as List).where((e) => (e as Map)['id'] != id).toList(),
    };
  }

  @override
  Future<Map<String, dynamic>> applyAccount(String name, String display, String password) async {
    calls.add('applyAccount $name $display');
    if (applyError != null) throw applyError!;
    return <String, dynamic>{'request_id': 'r1', 'expires_ms': 1};
  }

  List<Map<String, dynamic>> accountRows = <Map<String, dynamic>>[
    {'name': 'admin', 'role': 'admin', 'disabled': false, 'display_name': '', 'expires_ms': null, 'last_login_ms': 1},
  ];
  SiteError? passwordError;
  @override
  Future<void> changeOwnPassword(String oldPassword, String newPassword) async {
    calls.add('password $oldPassword $newPassword');
    if (passwordError != null) throw passwordError!;
  }

  // 1.1-1：人脸登记
  Map<String, dynamic> faces = <String, dynamic>{'photos': 0, 'max_photos': 5, 'engine': true};
  SiteError? faceError;
  @override
  Future<Map<String, dynamic>> myFaces() async => faces;
  @override
  Future<Map<String, dynamic>> addFacePhoto(String jpegB64) async {
    calls.add('face-photo ${jpegB64.length}');
    if (faceError != null) throw faceError!;
    return faces = <String, dynamic>{...faces, 'photos': (faces['photos'] as int) + 1};
  }

  @override
  Future<Map<String, dynamic>> removeMyFaces() async {
    calls.add('face-remove');
    passList = <Map<String, dynamic>>[];
    return faces = <String, dynamic>{...faces, 'photos': 0};
  }

  List<Map<String, dynamic>> passList = <Map<String, dynamic>>[];
  @override
  Future<List<Map<String, dynamic>>> guardPasses(int since, int until) async {
    calls.add('passes ${until - since}');
    return passList;
  }

  @override
  Future<List<Map<String, dynamic>>> accounts() async {
    calls.add('accounts');
    return accountRows;
  }

  @override
  Future<List<Map<String, dynamic>>> accountRequests() async {
    calls.add('accountRequests');
    return acctReqs;
  }

  @override
  Future<Map<String, dynamic>> approveAccount(String id, String role, String password) async {
    calls.add('approveAccount $id $role $password');
    acctReqs = acctReqs.where((r) => r['id'] != id).toList();
    return <String, dynamic>{'name': id, 'role': role};
  }

  @override
  Future<void> rejectAccount(String id) async {
    calls.add('rejectAccount $id');
    acctReqs = acctReqs.where((r) => r['id'] != id).toList();
  }

  @override
  Future<Map<String, dynamic>> approveBind(String id, String password, {String name = ''}) async {
    calls.add('approveBind $id $password $name');
    if (approveError != null) throw approveError!;
    binds = binds.where((b) => b['id'] != id).toList();
    return <String, dynamic>{'id': id, 'state': 'approved'};
  }

  @override
  Future<Map<String, dynamic>> rejectBind(String id) async {
    calls.add('rejectBind $id');
    binds = binds.where((b) => b['id'] != id).toList();
    return <String, dynamic>{'id': id, 'state': 'rejected'};
  }

  @override
  Future<Map<String, dynamic>> confirmRobotWifi(String robotId, String changeId, bool approve) async {
    calls.add('confirmRobotWifi $robotId $changeId $approve');
    return <String, dynamic>{'ack': <String, dynamic>{'result': 'accepted'}};
  }

  @override
  Future<Map<String, dynamic>> halt(String robotId) async {
    calls.add('halt $robotId');
    return <String, dynamic>{'ack': <String, dynamic>{'result': 'accepted'}};
  }
  Map<String, dynamic>? armingScheduleView;
  @override
  Future<Map<String, dynamic>> armingSchedule() async {
    final v = armingScheduleView;
    if (v == null) throw const SiteError(404, 'not found');
    return v;
  }
  @override
  Future<Map<String, dynamic>> renameRobot(String robotId, String name) async {
    calls.add('rename $robotId $name');
    return <String, dynamic>{'robot_id': robotId, 'name': name};
  }
  @override
  Future<Map<String, dynamic>> setManualOnly(String robotId, bool on) async {
    calls.add('manual $robotId $on');
    return <String, dynamic>{'robot_id': robotId, 'manual_only': on};
  }
  SiteError? revokeError;
  @override
  Future<Map<String, dynamic>> revokeRobot(String robotId, String password) async {
    calls.add('revoke $robotId');
    if (revokeError != null) throw revokeError!;
    return <String, dynamic>{'robot_id': robotId};
  }
  @override
  Future<Map<String, dynamic>> resume(String robotId) async {
    calls.add('resume $robotId');
    return <String, dynamic>{'robot_id': robotId, 'was_held': true};
  }
  /// 监护心跳（W00c6i）。给了就按它回（模拟狗不接），不给回收下；[superviseGate] 给了就等它
  /// 完成再回（模拟慢网）；[superviseSeqs] 记下每次的（动作、会话、序号）。
  Map<String, dynamic>? superviseAck;
  SiteError? superviseError;
  Completer<void>? superviseGate;
  final List<(String, String, int)> superviseSeqs = <(String, String, int)>[];
  @override
  Future<Map<String, dynamic>> supervise(String robotId, String action,
      {required String session, required int seq}) async {
    calls.add('supervise $robotId $action');
    superviseSeqs.add((action, session, seq));
    if (superviseGate != null && action == 'renew') await superviseGate!.future;
    if (superviseError != null && action == 'renew') throw superviseError!;
    return <String, dynamic>{'robot_id': robotId,
      'ack': superviseAck ?? <String, dynamic>{'result': 'accepted'}};
  }

  /// 标原点不带 replace 时抛它（W54：名字在旧版本上登记过，站点回 409 带 name_taken）。
  SiteError? markHomeError;

  @override
  Future<Map<String, dynamic>> markHome(String robotId,
      {String name = '', bool replace = false}) async {
    calls.add('markHome $robotId${name.isEmpty ? '' : ' $name'}${replace ? ' replace' : ''}');
    final err = markHomeError;
    if (err != null && !replace) throw err;
    return <String, dynamic>{
      'ack': <String, dynamic>{
        'result': 'accepted',
        'data': <String, dynamic>{'map_id': 'm', 'map_version': '1', 'x': 1.5, 'y': -2.0,
          'yaw': 0.0, 'sigma_m': 0.2},
      },
      'standby': <String, dynamic>{'name': 'home', 'default': true},
    };
  }

  /// 巡检路线库（2026-10-14）：[routesBody] 是站点那份视图；存、删、去某个点都记在 [calls] 里。
  /// [routeError] 给了就让存 / 删 / goto 抛它（模拟站点的 400 逐点错误、409 冲突、监护拒绝）。
  Map<String, dynamic> routesBody = <String, dynamic>{
    'revision': 1, 'timezone': 'Asia/Kuala_Lumpur', 'routes': <dynamic>[], 'schedules': <dynamic>[]};
  SiteError? routeError;
  /// 11-05 现场第 15、35 条：存下了，站点回的「要原地转又贴墙」提醒。
  List<Map<String, dynamic>> routeWarnings = const [];
  final List<Map<String, dynamic>> savedRoutes = <Map<String, dynamic>>[];
  final List<Map<String, dynamic>> gotos = <Map<String, dynamic>>[];
  @override
  Future<Map<String, dynamic>> routes({String? mapId, String? version}) async {
    calls.add('routes $mapId:$version');
    return routesBody;
  }
  @override
  Future<Map<String, dynamic>> saveRoute(String id, Map<String, dynamic> body) async {
    calls.add('saveRoute $id base=${body['base_revision']}');
    if (routeError != null) throw routeError!;
    savedRoutes.add(<String, dynamic>{'id': id, ...body});
    return <String, dynamic>{'id': id, 'revision': (body['base_revision'] as int) + 1, 'bound': true,
      'map_id': body['map_id'], 'map_version': body['map_version'], 'waypoints': body['waypoints'],
      'policy': body['policy'] ?? <String, dynamic>{}, 'warnings': routeWarnings};
  }
  @override
  Future<void> deleteRoute(String id, int baseRevision) async {
    calls.add('deleteRoute $id base=$baseRevision');
    if (routeError != null) throw routeError!;
  }
  @override
  Future<Map<String, dynamic>> goto(String robotId,
      {required String mapId, required String version, required double x, required double y, required double yaw}) async {
    calls.add('goto $robotId $mapId:$version');
    if (routeError != null) throw routeError!;
    gotos.add(<String, dynamic>{'robot': robotId, 'map_id': mapId, 'version': version, 'x': x, 'y': y, 'yaw': yaw});
    return <String, dynamic>{'ack': <String, dynamic>{'result': 'accepted'}, 'task_id': 't1'};
  }

  /// 设位置带的图号版本（外审 W39-I2）；回执可以换（[relocalizeAck]），能挂起（[relocalizeGate]）。
  final List<String?> relocalizeMaps = [];
  Map<String, dynamic> relocalizeAck = <String, dynamic>{'result': 'accepted'};
  Completer<void>? relocalizeGate;
  @override
  Future<Map<String, dynamic>> relocalize(String robotId,
      {bool atHome = false,
      bool global = false,
      double x = 0,
      double y = 0,
      double yaw = 0,
      String? mapId,
      String? version}) async {
    calls.add(global
        ? 'relocalize $robotId global'
        : atHome
        ? 'relocalize $robotId home'
        : 'relocalize $robotId $x $y $yaw');
    relocalizeMaps.add(mapId == null ? null : '$mapId/$version');
    if (relocalizeGate != null) await relocalizeGate!.future;
    return <String, dynamic>{'ack': relocalizeAck};
  }

  /// 视频（W00c5b）。
  int videoHealthCalls = 0;
  @override
  Future<Map<String, dynamic>> videoHealth(String robotId) async {
    videoHealthCalls++;
    return siteFixture('site_video_health');
  }
  @override
  String get baseUrl => 'https://127.0.0.1:1';
  @override
  HttpClient pinnedClient() => HttpClient();

  @override
  Stream<Map<String, dynamic>> events() {
    eventsOpened++;
    return sse.stream;
  }
  @override
  void close() {}
}

/// 狗正在跑任务时的视图：真站点取的（`site_robot_busy.json`）。
Map<String, dynamic> busyView() => siteFixture('site_robot_busy');

String busyTaskId() =>
    ((busyView()['status'] as Map)['task'] as Map)['task_id'] as String;

Future<void> openRobot(WidgetTester t, FakeApi api) async {
  await t.pumpWidget(MaterialApp(home: SiteRobotsPage(api: api)));
  await t.pumpAndSettle();
  await t.tap(find.byKey(const Key('robot-A')));
  await t.pumpAndSettle();
}

void main() {
  test('画面开流看的是机器人在不在线（新鲜），不是画面健康 —— 不然两头互相等，一次都起不来', () async {
    final api = FakeApi('owner'); // 画面健康夹具里两路都是 offline，狗的视图是新鲜的
    final p = SiteVideoHealthPoller(
        api: api, robotId: 'A', period: const Duration(milliseconds: 50));
    final h = await p.stream.first;
    p.close();
    expect(h.online, <String, bool>{'front': true, 'back': true});
    expect(api.videoHealthCalls, 0, reason: '开流的判据不许是画面健康');
    final stale = FakeApi('owner', robotView: <String, dynamic>{...siteFixture('site_robot'), 'fresh': false});
    final p2 = SiteVideoHealthPoller(
        api: stale, robotId: 'A', period: const Duration(milliseconds: 50));
    final h2 = await p2.stream.first;
    p2.close();
    expect(h2.anyLive, isFalse, reason: '机器人不新鲜就不去拉');
  });

  testWidgets('单机器人页有画面：前后切换、问站点的画面健康、取流走站点路径与钉证书的客户端', (t) async {
    final api = FakeApi('owner');
    await t.pumpWidget(MaterialApp(home: SiteRobotPage(api: api, robotId: 'A')));
    await t.pump();
    await t.pump(const Duration(milliseconds: 100));
    expect(find.byKey(SiteVideo.cameraKey('front')), findsOneWidget);
    expect(api.robotCalls, greaterThan(1), reason: '开流看机器人新不新鲜');
    var lv = t.widget<LiveVideo>(find.byType(LiveVideo));
    expect(lv.streamPath, '/api/robots/A/video/front');
    expect(lv.openClient, isNotNull);
    await t.tap(find.byKey(SiteVideo.cameraKey('back')));
    await t.pump();
    lv = t.widget<LiveVideo>(find.byType(LiveVideo));
    expect(lv.streamPath, '/api/robots/A/video/back');
    await t.pumpWidget(Container());
  });

  testWidgets('机器人的列表：来自真站点的夹具，显示在线与任务', (t) async {
    final api = FakeApi('guard');
    await t.pumpWidget(MaterialApp(home: SiteRobotsPage(api: api)));
    await t.pumpAndSettle();
    expect(find.text('A'), findsOneWidget);
    expect(find.textContaining('在线'), findsOneWidget);
  });

  testWidgets('POC 回原点：没任务直接回；有任务只给“中止并回原点”，确认了才发', (t) async {
    final idle = jsonDecode(jsonEncode(busyView())) as Map<String, dynamic>;
    (idle['status'] as Map)['task'] = null;
    final api = FakeApi('guard', robotView: idle);
    await openRobot(t, api);
    expect(find.byKey(const Key('btn-home-abort')), findsNothing);
    await t.ensureVisible(find.byKey(const Key('btn-home')));
    await t.ensureVisible(find.byKey(const Key('btn-home')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-home')));
    await t.pumpAndSettle();
    expect(api.calls, ['home A']);

    await t.pumpWidget(Container());
    final busy = FakeApi('guard', robotView: busyView());
    await openRobot(t, busy);
    expect(find.byKey(const Key('btn-home')), findsNothing);
    await t.ensureVisible(find.byKey(const Key('btn-home-abort')));
    await t.ensureVisible(find.byKey(const Key('btn-home-abort')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-home-abort')));
    await t.pumpAndSettle();
    expect(busy.calls, isEmpty, reason: '先确认');
    await t.tap(find.byKey(const Key('home-abort-confirm')));
    await t.pumpAndSettle();
    expect(busy.calls, ['home A abort wait 10']);
  });

  testWidgets('用户 11-27：中止并回原点当场选回到后怎么办 —— 缺省等 10 分钟、可加减；马上出发；保安有撤防', (t) async {
    final busy = FakeApi('guard', robotView: busyView());
    await openRobot(t, busy);
    Future<void> open() async {
      await t.ensureVisible(find.byKey(const Key('btn-home-abort')));
      await t.pump();
      await t.tap(find.byKey(const Key('btn-home-abort')));
      await t.pumpAndSettle();
    }
    Future<void> tap(Key k) async {
      await t.ensureVisible(find.byKey(k));
      await t.tap(find.byKey(k));
      await t.pumpAndSettle();
    }
    await open();
    expect(find.text('回到原点以后'), findsOneWidget);
    expect(find.byKey(homeAfterDisarmKey), findsOneWidget);
    await tap(homeMinPlusKey);
    await tap(const Key('home-abort-confirm'));
    expect(busy.calls.last, 'home A abort wait 15');
    await open();
    await tap(homeAfterGoKey);
    await tap(const Key('home-abort-confirm'));
    expect(busy.calls.last, 'home A abort go');
    await open();
    await tap(homeAfterDisarmKey);
    await tap(const Key('home-abort-confirm'));
    expect(busy.calls.last, 'home A abort disarm');
  });

  testWidgets('用户 11-27 轮 P2-1：有任务时点「回待命点」先就地确认，确认了带 abort（先中止这一趟）；没任务直接回', (t) async {
    final busy = FakeApi('guard', robotView: busyView());
    await openRobot(t, busy);
    await t.ensureVisible(find.byKey(const Key('btn-standby')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-standby')));
    await t.pumpAndSettle();
    expect(busy.calls.where((c) => c.startsWith('standby')), isEmpty, reason: '先确认');
    expect(find.text('中止当前任务，然后回待命点？'), findsOneWidget);
    await t.ensureVisible(find.byKey(const Key('standby-abort-confirm')));
    await t.tap(find.byKey(const Key('standby-abort-confirm')));
    await t.pumpAndSettle();
    expect(busy.calls, contains('standby A abort'));

    await t.pumpWidget(Container());
    final v = jsonDecode(jsonEncode(busyView())) as Map<String, dynamic>;
    (v['status'] as Map)['task'] = null;
    final idle = FakeApi('guard', robotView: v);
    await openRobot(t, idle);
    await t.ensureVisible(find.byKey(const Key('btn-standby')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-standby')));
    await t.pumpAndSettle();
    expect(idle.calls, contains('standby A'));
  });

  // 用户 11-27（新人易用性报告 C、D、E、A）
  testWidgets('中止并回原点：等站点回话时写「正在停车…」按不动；回完恢复；两个「回去」有说明', (t) async {
    final busy = FakeApi('guard', robotView: busyView())..homeGate = Completer<void>();
    await openRobot(t, busy);
    expect(find.textContaining('回原点：回到机器人上标的原点'), findsOneWidget);
    await t.ensureVisible(find.byKey(const Key('btn-home-abort')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-home-abort')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('home-abort-confirm')));
    await t.pump();
    expect(find.byKey(const Key('btn-home-stopping')), findsOneWidget);
    expect(find.byKey(const Key('btn-home-abort')), findsNothing);
    expect(t.widget<ButtonStyleButton>(find.descendant(
        of: find.byKey(const Key('btn-home-stopping')), matching: find.byWidgetPredicate((w) => w is ButtonStyleButton),
        matchRoot: true)).onPressed, isNull);
    busy.homeGate!.complete();
    await t.pumpAndSettle();
    expect(find.byKey(const Key('btn-home-stopping')), findsNothing);
    expect(busy.calls, ['home A abort wait 10']);
  });

  testWidgets('没回到原点（开着的 standby_failed）、原点离墙太近：机器人页一直写着', (t) async {
    final v = jsonDecode(jsonEncode(busyView())) as Map<String, dynamic>;
    (v['status'] as Map)['task'] = null;
    v['stranded'] = {'key': 'k', 'title': '回原点失败', 'detail': '看详情里的原因;机器人停在原地等;原文:x', 'at_ms': 1};
    v['home_set'] = true;
    v['home_bad'] = true;
    await openRobot(t, FakeApi('guard', robotView: v));
    expect(find.byKey(SiteRobotPage.strandedKey), findsOneWidget);
    expect(find.textContaining('回原点失败：机器人停在原地等'), findsOneWidget);
    expect(find.byKey(SiteRobotPage.homeBadKey), findsOneWidget);
    expect(find.textContaining('原点离墙、障碍或禁行区太近'), findsOneWidget);
  });

  // 易用性第 7 轮 A7-01（用户 11-11 定）：蹲着、趴着时站点不让开遥控，保安在 App 里没法让它站起来
  testWidgets('A7-01 没站起来时机器人页有「站起」：先确认再发；站着、急停按着、经理都没有', (t) async {
    Map<String, dynamic> view({required bool motion, bool estopClear = true}) {
      final out = jsonDecode(jsonEncode(siteFixture('site_robot'))) as Map<String, dynamic>;
      ((out['capabilities'] as Map)['tasks'] as Map)['posture'] = {'modes': ['stand', 'lie', 'crawl']};
      final st = out['status'] as Map;
      st['task'] = null;
      st['ready'] = {'control': true, 'estop_clear': estopClear, 'loc_ok': true, 'motion': motion};
      return out;
    }
    final api = FakeApi('guard', robotView: view(motion: false));
    await openRobot(t, api);
    expect(find.byKey(standUpKey), findsOneWidget);
    expect(find.textContaining('没站起来'), findsWidgets);
    await t.ensureVisible(find.byKey(standUpKey));
    await t.ensureVisible(find.byKey(standUpKey));
    await t.pump();
    await t.tap(find.byKey(standUpKey));
    await t.pumpAndSettle();
    expect(api.calls.where((c) => c.startsWith('posture')), isEmpty, reason: '先确认');
    await t.tap(find.byKey(standUpConfirmKey));
    await t.pumpAndSettle();
    expect(api.calls, contains('posture A stand'));
    for (final other in [FakeApi('guard', robotView: view(motion: true)),
                         FakeApi('guard', robotView: view(motion: false, estopClear: false)),
                         FakeApi('owner', robotView: view(motion: false))]) {
      await t.pumpWidget(Container());
      await openRobot(t, other);
      expect(find.byKey(standUpKey), findsNothing);
    }
  });

  testWidgets('易用性第 7 轮：机器人页开着时网页上让它蹲下 —— 几秒内自己刷出「站起」卡片（不用退出再进）', (t) async {
    Map<String, dynamic> view({required bool motion}) {
      final out = jsonDecode(jsonEncode(siteFixture('site_robot'))) as Map<String, dynamic>;
      ((out['capabilities'] as Map)['tasks'] as Map)['posture'] = {'modes': ['stand', 'lie', 'crawl']};
      final st = out['status'] as Map;
      st['task'] = null;
      st['ready'] = {'control': true, 'estop_clear': true, 'loc_ok': true, 'motion': motion};
      return out;
    }
    final api = FakeApi('guard', robotView: view(motion: true));
    await openRobot(t, api);
    expect(find.byKey(standUpKey), findsNothing);
    api.view = view(motion: false);                       // 网页上让它蹲下了
    await t.pump(kRobotPageRefresh + const Duration(milliseconds: 100));
    await t.pumpAndSettle();
    expect(find.byKey(standUpKey), findsOneWidget);
    await t.pumpWidget(Container());
  });

  testWidgets('A7-04：从遥控退回机器人页，站点一两秒后才收掉遥控 —— 机器人页一两秒内就跟上（不等 5 秒那一轮）', (t) async {
    Map<String, dynamic> view({Map<String, dynamic>? task}) {
      final out = jsonDecode(jsonEncode(siteFixture('site_robot'))) as Map<String, dynamic>;
      (out['status'] as Map)['task'] = task;
      (out['status'] as Map)['ready'] = {'control': true, 'estop_clear': true, 'loc_ok': true, 'motion': true};
      return out;
    }
    final teleop = <String, dynamic>{'kind': 'teleop', 'state': 'running', 'task_id': 'teleop-1'};
    final api = FakeApi('guard', robotView: view(task: teleop));
    await openRobot(t, api);
    await t.ensureVisible(find.byKey(const Key('btn-teleop')));
    await t.ensureVisible(find.byKey(const Key('btn-teleop')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-teleop')));
    await t.pump();
    await t.pump(const Duration(milliseconds: 500));
    Navigator.of(t.element(find.byType(SiteTeleopPage))).pop();
    await t.pump();
    await t.pump(const Duration(milliseconds: 300));
    String phase() => '${t.widget<Text>(find.byKey(const Key('robot-phase'))).data}';
    expect(phase(), startsWith('执行中'), reason: '站点还没收掉');
    api.view = view();                                    // 站点收掉了
    await t.pump(const Duration(milliseconds: 1600));
    await t.pump();
    expect(phase(), isNot(startsWith('执行中')));
    await t.pumpWidget(Container());
    await t.pump(const Duration(seconds: 6));
  });

  testWidgets('用户 11-08 / App V2：没有单独的「姿态…」菜单；「遥控与姿态」一排是遥控、站起、趴下；经理没有', (t) async {
    Map<String, dynamic> withPosture(Map<String, dynamic> v) {
      final out = jsonDecode(jsonEncode(v)) as Map<String, dynamic>;
      ((out['capabilities'] as Map)['tasks'] as Map)['posture'] = {'modes': ['stand', 'lie', 'crawl']};
      (out['status'] as Map)['task'] = null;
      return out;
    }
    final api = FakeApi('guard', robotView: withPosture(busyView()));
    await openRobot(t, api);
    expect(find.byKey(const Key('btn-posture')), findsNothing);
    expect(find.text('遥控与姿态'), findsOneWidget);
    expect(find.byKey(const Key('btn-posture-stand')), findsOneWidget);
    expect(find.byKey(SiteRobotPage.lieKey), findsOneWidget);
    // 趴下不弹窗：就地问一句，确认了才发
    await t.ensureVisible(find.byKey(SiteRobotPage.lieKey));
    await t.pump();
    await t.tap(find.byKey(SiteRobotPage.lieKey));
    await t.pump();
    expect(api.calls.where((c) => c.startsWith('posture')), isEmpty);
    await t.tap(find.byKey(SiteRobotPage.lieConfirmKey));
    await t.pumpAndSettle();
    expect(api.calls, contains('posture A lie'));
    await t.pumpWidget(Container());
    final owner = FakeApi('owner', robotView: withPosture(busyView()));
    await openRobot(t, owner);
    expect(find.byKey(const Key('btn-teleop')), findsNothing);
  });

  testWidgets('保安：能派巡检、回待命点、叫停', (t) async {
    final api = FakeApi('guard', robotView: busyView());
    await openRobot(t, api);
    expect(find.byKey(const Key('btn-patrol')), findsOneWidget);
    expect(find.byKey(const Key('btn-standby')), findsOneWidget);
    await t.ensureVisible(find.byKey(const Key('btn-abort')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-abort')));
    await t.pumpAndSettle();
    expect(api.calls, ['abort A ${busyTaskId()}']);
    // W53：派巡逻是底部弹框（估时、撞日程排队）
    await t.ensureVisible(find.byKey(const Key('btn-patrol')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-patrol')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(patrolRouteKey('loop')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(patrolSendKey));
    await t.pumpAndSettle();
    expect(api.calls, contains('patrol A loop'));
  });

  testWidgets('W76 派巡逻可选循环次数：一直巡逻说清楚会怎样，派出带 loops 0', (t) async {
    final api = FakeApi('guard', robotView: busyView());
    await openRobot(t, api);
    await t.ensureVisible(find.byKey(const Key('btn-patrol')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-patrol')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(patrolRouteKey('loop')));
    await t.pumpAndSettle();
    expect(find.byKey(patrolLoopsKey(3)), findsOneWidget);
    await t.ensureVisible(find.byKey(patrolLoopsKey(3)));   // App V2：派巡逻是整页，上面有画面
    await t.pumpAndSettle();
    await t.tap(find.byKey(patrolLoopsKey(3)));
    await t.pumpAndSettle();
    expect(api.calls, contains('patrolPlan A loop loops=3'));
    await t.ensureVisible(find.byKey(patrolLoopsKey(0)));
    await t.tap(find.byKey(patrolLoopsKey(0)));
    await t.pumpAndSettle();
    expect(find.byKey(patrolForeverKey), findsOneWidget);
    expect(find.textContaining('电量降到 30%（站点设的巡逻电量线）'), findsOneWidget, reason: '第 8 轮 W8-05：写出电量线是多少');
    expect(find.textContaining('22:00 日程「loop」'), findsOneWidget);
    await t.ensureVisible(find.byKey(patrolSendKey));
    await t.tap(find.byKey(patrolSendKey));
    await t.pumpAndSettle();
    expect(api.calls, contains('patrol A loop loops=0'));
  });

  testWidgets('W76 外审：老站点不认圈数，不给选', (t) async {
    final api = FakeApi('guard', robotView: busyView())..sitesLoops = false;
    await openRobot(t, api);
    await t.ensureVisible(find.byKey(const Key('btn-patrol')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-patrol')));
    await t.pumpAndSettle();
    expect(find.byKey(patrolLoopsKey(0)), findsNothing);
  });

  // 易用性第 6 轮 A6-03：派巡逻的列表里有 v11 的路线，A 用的是 v7 —— 选了才被拒
  testWidgets('A6-03 画在别的地图版本上的路线点不了，写明画在哪一版', (t) async {
    final api = FakeApi('guard', robotView: busyView())
      ..routesBody = <String, dynamic>{...FakeApi('guard').routesBody, 'routes': <dynamic>[
        <String, dynamic>{'id': 'loop', 'map_id': 'estate-1', 'map_version': '7'},
        <String, dynamic>{'id': 'demo-loop', 'map_id': 'estate-1', 'map_version': '11'}]};
    api.scheduleBody = <String, dynamic>{...siteFixture('site_schedule'), 'missions': <String>['loop', 'demo-loop']};
    await openRobot(t, api);
    await t.ensureVisible(find.byKey(const Key('btn-patrol')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-patrol')));
    await t.pumpAndSettle();
    expect(find.textContaining('v11'), findsOneWidget);
    await t.tap(find.byKey(patrolRouteKey('demo-loop')), warnIfMissed: false);
    await t.pumpAndSettle();
    await t.tap(find.byKey(patrolSendKey), warnIfMissed: false);
    await t.pumpAndSettle();
    expect(api.calls.where((c) => c.startsWith('patrol A ')), isEmpty, reason: '别的版本的路线选不上');
    await t.ensureVisible(find.byKey(patrolRouteKey('loop')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(patrolRouteKey('loop')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(patrolSendKey));
    await t.pumpAndSettle();
    expect(api.calls, contains('patrol A loop'));
  });

  // liang-d5 易用性第 7 轮：灰掉的路线还写着预计时间、灰得不够；管理员看到的跟保安一样，管理员能做的那句提示看不到
  for (final role in ['guard', 'admin']) {
    testWidgets('第 7 轮 画在别的版本上的路线（$role）：不写预计时间、整行变淡、写「派不了」和按角色的去处', (t) async {
      final api = FakeApi(role, robotView: busyView())
        ..routesBody = <String, dynamic>{...FakeApi(role).routesBody, 'routes': <dynamic>[
          <String, dynamic>{'id': 'loop', 'map_id': 'estate-1', 'map_version': '7'},
          <String, dynamic>{'id': 'demo-loop', 'map_id': 'estate-1', 'map_version': '11'}]};
      api.scheduleBody = <String, dynamic>{...siteFixture('site_schedule'), 'missions': <String>['loop', 'demo-loop']};
      await openRobot(t, api);
      await t.ensureVisible(find.byKey(const Key('btn-patrol')));
      await t.pump();
      await t.tap(find.byKey(const Key('btn-patrol')));
      await t.pumpAndSettle();
      final row = find.byKey(patrolRouteKey('demo-loop'));
      expect(find.descendant(of: row, matching: find.textContaining('分钟')), findsNothing, reason: '派不了就不写多久');
      expect(find.descendant(of: row, matching: find.textContaining('派不了')), findsOneWidget);
      final op = t.widget<Opacity>(find.ancestor(of: row, matching: find.byType(Opacity)).first);
      expect(op.opacity, lessThan(0.7));
      expect(find.descendant(of: row, matching: find.textContaining(role == 'admin' ? '「地图」页' : '请管理员')),
          findsOneWidget);
      expect(find.descendant(of: find.byKey(patrolRouteKey('loop')), matching: find.textContaining('分钟')),
          findsOneWidget, reason: '能派的照旧写');
    });
  }

  // liang-d5 A7-03：临时巡逻结束后去哪说法不一（弹层写待命点、临时路线页写出发点、只许手动派的其实不自动回）
  test('A7-03 临时巡逻结束后去哪：一句话，只许手动派的说不会自己回', () {
    expect(adhocEndText(), contains('回默认待命点'));
    expect(adhocEndText(), contains('只许手动派'));
    expect(adhocEndText(), isNot(contains('出发点')));
    expect(adhocEndText(robot: 'A', manualOnly: true), contains('A 只许手动派，结束后不会自己回'));
    expect(adhocEndText(robot: 'A', manualOnly: false), isNot(contains('只许手动派')));
  });

  testWidgets('A7-03 派巡逻弹层：只许手动派的那台写「不会自己回」', (t) async {
    final v = <String, dynamic>{...busyView(), 'manual_only': <String, dynamic>{'by': 'olga', 'at_ms': 1, 'note': ''}};
    final api = FakeApi('guard', robotView: v);
    await openRobot(t, api);
    await t.ensureVisible(find.byKey(const Key('btn-patrol')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-patrol')));
    await t.pumpAndSettle();
    expect(find.textContaining('结束后不会自己回待命点'), findsOneWidget);
    expect(find.textContaining('返回待命点'), findsNothing);
  });

  testWidgets('经理：叫停、派巡逻（W53），没有回待命点', (t) async {
    final api = FakeApi('owner', robotView: busyView());
    await openRobot(t, api);
    expect(find.byKey(const Key('btn-patrol')), findsOneWidget);
    expect(find.byKey(const Key('btn-standby')), findsNothing);
    expect(find.byKey(const Key('btn-abort')), findsOneWidget);
  });

  testWidgets('W33 机器人卡片：只许手动派、机器人确认看见几个人', (t) async {
    final v = Map<String, dynamic>.of(siteFixture('site_robot'))
      ..['manual_only'] = <String, dynamic>{'by': 'enroll', 'at_ms': 1, 'note': '新登记'};
    final caps = Map<String, dynamic>.of(v['capabilities'] as Map<String, dynamic>);
    caps['tasks'] = <String, dynamic>{...(caps['tasks'] as Map<String, dynamic>),
      'persons': <String, dynamic>{'state': 'ok', 'present': true, 'count': 2}};
    v['capabilities'] = caps;
    final api = FakeApi('guard', robotView: v)..robotsOverride = <Map<String, dynamic>>[v];
    await t.pumpWidget(MaterialApp(home: SiteRobotsPage(api: api)));
    await t.pumpAndSettle();
    expect(find.textContaining('仅限手动'), findsOneWidget);
    expect(find.textContaining('看见 2 人'), findsOneWidget);
  });

  testWidgets('真机 11-25：遥控松手后倒数回待命点 —— 写清它要自己走，保安能点「留在这里」', (t) async {
    final v = Map<String, dynamic>.of(siteFixture('site_robot'))
      ..['standby_countdown'] = <String, dynamic>{
        'after': 'teleop-3',
        'due_ms': DateTime.now().millisecondsSinceEpoch + 20500,
      };
    final guard = FakeApi('guard', robotView: v);
    await openRobot(t, guard);
    expect(find.byKey(const Key('robot-return-countdown')), findsOneWidget);
    expect(find.textContaining('秒后它会自己走回待命点'), findsOneWidget);
    await t.ensureVisible(find.byKey(const Key('btn-return-cancel')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-return-cancel')));
    await t.pumpAndSettle();
    expect(guard.calls, contains('standby-cancel A'));
    expect(find.textContaining('留在原地'), findsOneWidget);
    final due = (v['standby_countdown'] as Map)['due_ms'] as int;
    expect(returnCountdownS(v, now: DateTime.fromMillisecondsSinceEpoch(due - 9100)), 10);
  });

  testWidgets('1.1-15 第 2 条：等跟机器人对钟 —— 在等写正在对钟', (t) async {
    final now = DateTime.now().millisecondsSinceEpoch;
    final v = Map<String, dynamic>.of(siteFixture('site_robot'))
      ..['clock_wait'] = <String, dynamic>{'since_ms': now - 20000, 'stuck': false};
    await openRobot(t, FakeApi('guard', robotView: v));
    expect(find.byKey(const Key('robot-clock-wait')), findsOneWidget);
    expect(find.textContaining('正在跟机器人对钟'), findsOneWidget);
  });

  testWidgets('1.1-15 第 2 条：3 分钟没对上钟写对不上和几分钟', (t) async {
    final v = Map<String, dynamic>.of(siteFixture('site_robot'))
      ..['clock_wait'] = <String, dynamic>{'since_ms': DateTime.now().millisecondsSinceEpoch - 4 * 60000, 'stuck': true};
    await openRobot(t, FakeApi('guard', robotView: v));
    expect(find.textContaining('已经 4 分钟对不上'), findsOneWidget);
  });

  testWidgets('1.1-15 第 2 条：没在等对钟就没有这一块', (t) async {
    await openRobot(t, FakeApi('guard', robotView: Map<String, dynamic>.of(siteFixture('site_robot'))));
    expect(find.byKey(const Key('robot-clock-wait')), findsNothing);
  });

  testWidgets('1.1-1 人脸登记：本人勾同意才能拍；拍坏了说原因；能删掉', (t) async {
    final api = FakeApi('guard');
    var shots = 0;
    await t.pumpWidget(MaterialApp(home: FaceEnrolPage(api: api, take: () async {
      shots++;
      return Uint8List.fromList(<int>[1, 2, 3]);
    })));
    await t.pumpAndSettle();
    expect(find.textContaining('0 / 5'), findsOneWidget);
    await t.tap(find.byKey(FaceEnrolPage.takeKey));
    await t.pumpAndSettle();
    expect(shots, 0, reason: '没勾同意不能拍');
    await t.tap(find.byKey(FaceEnrolPage.consentKey));
    await t.pumpAndSettle();
    await t.tap(find.byKey(FaceEnrolPage.takeKey));
    await t.pumpAndSettle();
    expect(shots, 1);
    expect(api.calls, contains('face-photo 4'));
    expect(find.textContaining('1 / 5'), findsOneWidget);
    expect(find.textContaining('再拍 2 张'), findsOneWidget);
    api.faceError = const SiteError(400, '脸太小:手机拿近一点再拍');
    await t.tap(find.byKey(FaceEnrolPage.takeKey));
    await t.pumpAndSettle();
    expect(find.textContaining('没登记上'), findsOneWidget);
    await t.ensureVisible(find.byKey(FaceEnrolPage.removeKey));
    await t.tap(find.byKey(FaceEnrolPage.removeKey));
    await t.pumpAndSettle();
    await t.ensureVisible(find.byKey(FaceEnrolPage.removeYesKey));
    await t.tap(find.byKey(FaceEnrolPage.removeYesKey));
    await t.pumpAndSettle();
    expect(api.calls, contains('face-remove'));
    expect(find.textContaining('0 / 5'), findsOneWidget);
  });

  testWidgets('1.1-1 第 4 步：人脸登记页列最近 7 天机器人认出我的记录；删了人脸资料一起没了', (t) async {
    final api = FakeApi('guard')
      ..faces = <String, dynamic>{'photos': 2, 'max_photos': 5, 'engine': true}
      ..passList = <Map<String, dynamic>>[
        <String, dynamic>{'id': 1, 'account': 'gina', 'robot': 'A', 'zone': 'B区', 'how': 'face',
          'first_ms': DateTime(2026, 11, 28, 9, 5).millisecondsSinceEpoch, 'last_ms': 0, 'n': 3},
      ];
    await t.pumpWidget(MaterialApp(home: FaceEnrolPage(api: api, take: () async => null)));
    await t.pumpAndSettle();
    expect(api.calls, contains('passes ${7 * 86400000 + 60000}'));
    await t.ensureVisible(find.byKey(FaceEnrolPage.passesKey));
    expect(find.text('11-28 09:05  gina  B区 · A  ×3'), findsOneWidget);
    await t.ensureVisible(find.byKey(FaceEnrolPage.removeKey));
    await t.tap(find.byKey(FaceEnrolPage.removeKey));
    await t.pumpAndSettle();
    await t.ensureVisible(find.byKey(FaceEnrolPage.removeYesKey));
    await t.tap(find.byKey(FaceEnrolPage.removeYesKey));
    await t.pumpAndSettle();
    expect(find.textContaining('B区 · A'), findsNothing);
    expect(find.textContaining('认出记录已经从站点上删掉了'), findsOneWidget);
  });

  testWidgets('1.1-1 人脸登记：站点没装人脸模块 —— 说清楚，没有拍照按钮', (t) async {
    final api = FakeApi('guard')..faces = <String, dynamic>{'photos': 0, 'max_photos': 5, 'engine': false};
    await t.pumpWidget(MaterialApp(home: FaceEnrolPage(api: api, take: () async => null)));
    await t.pumpAndSettle();
    expect(find.textContaining('没装人脸识别模块'), findsOneWidget);
    expect(find.byKey(FaceEnrolPage.takeKey), findsNothing);
  });

  testWidgets('外审 1.1 第 5 轮 #5：人脸模块坏了、已有登记 —— 照样能删掉（撤销同意），只是不能再拍', (t) async {
    final api = FakeApi('guard')..faces = <String, dynamic>{'photos': 2, 'max_photos': 5, 'engine': false};
    await t.pumpWidget(MaterialApp(home: FaceEnrolPage(api: api, take: () async => null)));
    await t.pumpAndSettle();
    expect(find.textContaining('没装人脸识别模块'), findsOneWidget);
    expect(find.byKey(FaceEnrolPage.takeKey), findsNothing);
    expect(find.textContaining('2 / 5'), findsOneWidget);
    await t.ensureVisible(find.byKey(FaceEnrolPage.removeKey));
    await t.tap(find.byKey(FaceEnrolPage.removeKey));
    await t.pumpAndSettle();
    await t.ensureVisible(find.byKey(FaceEnrolPage.removeYesKey));
    await t.tap(find.byKey(FaceEnrolPage.removeYesKey));
    await t.pumpAndSettle();
    expect(api.calls, contains('face-remove'));
  });

  testWidgets('真机 11-25：有喇叭的机器人有「静音」，静音着变「取消静音」', (t) async {
    final v = Map<String, dynamic>.of(siteFixture('site_robot'));
    final caps = Map<String, dynamic>.of((v['capabilities'] as Map).cast<String, dynamic>());
    caps['tasks'] = <String, dynamic>{
      ...(caps['tasks'] as Map).cast<String, dynamic>(),
      'deter': <String, dynamic>{'outputs': <String>['strobe', 'speaker'], 'clips': <String>[]},
    };
    v['capabilities'] = caps;
    final guard = FakeApi('guard', robotView: v);
    await openRobot(t, guard);
    await t.ensureVisible(find.byKey(const Key('btn-mute')));
    await t.pump();
    expect(find.descendant(of: find.byKey(const Key('btn-mute')), matching: find.text('静音')), findsOneWidget);
    await t.tap(find.byKey(const Key('btn-mute')));
    await t.pumpAndSettle();
    expect(guard.calls, contains('mute A true'));
    await t.pumpWidget(const SizedBox());
    await t.pumpWidget(MaterialApp(
        home: SiteRobotPage(key: UniqueKey(), api: FakeApi('guard', robotView: {...v, 'muted': 'gina'}), robotId: 'A')));
    await t.pumpAndSettle();
    expect(find.descendant(of: find.byKey(const Key('btn-mute')), matching: find.text('取消静音')), findsOneWidget);
  });

  testWidgets('被叫停了：说清楚，保安有「恢复」，管理员没有', (t) async {
    final held = Map<String, dynamic>.of(siteFixture('site_robot'))
      ..['held'] = <String, dynamic>{'by': 'olga', 'at_ms': 1, 'reason': 'operator'};
    final guard = FakeApi('guard', robotView: held);
    await openRobot(t, guard);
    expect(find.byKey(const Key('robot-held')), findsOneWidget);
    expect(find.textContaining('已被 olga 叫停'), findsOneWidget);
    expect(find.textContaining('已叫停'), findsOneWidget);
    await t.ensureVisible(find.byKey(const Key('btn-resume')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-resume')));
    await t.pumpAndSettle();
    expect(guard.calls, contains('resume A'));
    await t.pumpWidget(const SizedBox()); // 把上面那一页连同它的导航栈整个卸掉
    await t.pumpWidget(MaterialApp(
        home: SiteRobotPage(key: UniqueKey(), api: FakeApi('owner', robotView: held), robotId: 'A')));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('robot-held')), findsOneWidget);
    expect(find.byKey(const Key('btn-resume')), findsNothing);
  });

  testWidgets('这一页看着它没在跑任务：叫停照样在、按得动；按了现问站点，真没在跑就说没在跑', (t) async {
    // App 重做外审 I1（2026-10-14）：原来是「没在跑任务就没有叫停按钮」—— 可「没在跑」是这一页进来时
    // 读的那一眼，之后狗被别处派走这一页不知道，人就没有叫停可按。
    final idle = Map<String, dynamic>.of(siteFixture('site_robot'));
    final st = Map<String, dynamic>.of(idle['status'] as Map<String, dynamic>)..['task'] = null;
    idle['status'] = st;
    final api = FakeApi('guard', robotView: idle);
    await openRobot(t, api);
    expect(find.byKey(const Key('btn-abort')), findsOneWidget);
    await t.ensureVisible(find.byKey(const Key('btn-abort')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-abort')));
    await t.pumpAndSettle();
    expect(find.textContaining('机器人当前无任务'), findsOneWidget);
    expect(api.calls.where((c) => c.startsWith('abort ')), isEmpty);
  });

  testWidgets('打开就是站点列表：没有直连入口（W00c5e）', (t) async {
    await t.pumpWidget(PatrolApp(siteStore: MemorySiteStore()));
    await t.pumpAndSettle();
    expect(find.text('还没有站点。'), findsOneWidget);
    expect(find.byKey(const Key('mode-direct')), findsNothing);
    expect(find.textContaining('直连'), findsNothing);
  });

  testWidgets('添加站点存进去：指纹规范化，口令不存', (t) async {
    final store = MemorySiteStore();
    await t.pumpWidget(MaterialApp(home: SiteListPage(store: store)));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('site-add')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('site-manual')));
    await t.pumpAndSettle();
    await t.enterText(find.byKey(const Key('site-name')), '庄园');
    await t.enterText(find.byKey(const Key('site-url')), 'https://site.local:8443');
    await t.enterText(find.byKey(const Key('site-fp')), 'AB:' * 31 + 'AB');
    await t.ensureVisible(find.text('保存并登录'));
    await t.pumpAndSettle();
    await t.tap(find.text('保存并登录'));
    await t.pumpAndSettle();
    expect(store.sites.single.fingerprint, 'ab' * 32);
    expect(store.sites.single.toJson().keys, isNot(contains('password')));
  });

  testWidgets('叫停用的是现取的任务号，不是页面上几秒前的', (t) async {
    final later = Map<String, dynamic>.of(busyView());
    final st = Map<String, dynamic>.of(later['status'] as Map<String, dynamic>);
    st['task'] = Map<String, dynamic>.of(st['task'] as Map<String, dynamic>)
      ..['task_id'] = 'task-new';
    later['status'] = st;
    final api = FakeApi('guard', robotView: busyView())..laterView = later;
    await openRobot(t, api);
    await t.ensureVisible(find.byKey(const Key('btn-abort')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-abort')));
    await t.pumpAndSettle();
    expect(api.calls, ['abort A task-new']);
  });

  testWidgets('站点回 403：错误原样显示，不假装成功', (t) async {
    final api = FakeApi('guard')..patrolError = const SiteError(403, 'guard 没有 dispatch 权限');
    await openRobot(t, api);
    await t.ensureVisible(find.byKey(const Key('btn-patrol')));
    await t.pump();
    await t.tap(find.byKey(const Key('btn-patrol')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(patrolRouteKey('loop')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(patrolSendKey));
    await t.pumpAndSettle();
    // W53：被拒弹框说站点的原话
    expect(find.byKey(refusalDialogKey), findsOneWidget);
    expect(find.textContaining('没有 dispatch 权限'), findsOneWidget);
  });

  testWidgets('事件来了就刷新；事件流断了显示提示并重连', (t) async {
    final api = FakeApi('guard');
    await t.pumpWidget(MaterialApp(home: SiteRobotsPage(api: api)));
    await t.pumpAndSettle();
    final before = api.robotsCalls;
    api.sse.add(siteFixture('site_event_frame'));
    await t.pump(const Duration(milliseconds: 600));
    expect(api.robotsCalls, greaterThan(before));
    expect(find.byKey(const Key('live-lost')), findsNothing);
    final old = api.sse;
    api.sse = StreamController.broadcast();
    await old.close();
    await t.pump();
    expect(find.byKey(const Key('live-lost')), findsOneWidget);
    await t.pump(const Duration(seconds: 6));
    expect(api.eventsOpened, 2, reason: '5 秒后自己重连');
    await t.pumpWidget(const SizedBox());
  });

  testWidgets('A6：进了站点报推送号，离开时先注销推送号再注销会话；桌面版不报', (t) async {
    final store = MemorySiteStore([
      SiteEntry(name: '庄园', url: 'https://h:1', fingerprint: 'ab' * 32, username: 'gina')
    ]);
    for (final push in <PushRegistrar>[_FakePush(), const NoPush()]) {
      final api = FakeApi('guard');
      await t.pumpWidget(MaterialApp(
          home: SiteListPage(store: store, apiFactory: (_) => api, push: push)));
      await t.pumpAndSettle();
      await t.tap(find.text('庄园'));
      await t.pumpAndSettle();
      await t.enterText(find.byKey(const Key('site-password')), 'pw');
      await t.tap(find.text('登录'));
      await t.pumpAndSettle();
      // App V2：登录进去是「现在 | 现场」外壳，机器人列表在现场目录里
      expect(find.byType(NwShell), findsOneWidget);
      expect(find.byType(NowPage), findsOneWidget, reason: '保安进来是「现在」;机器人在「现在」页的格子上');
      await openSite(t);
      // W55：推送状态在「设置」页（现场 → 本机 → 设置）
      await openDir(t, SiteDest.settings);
      final tip = find.byKey(AppSettingsPage.pushKey);
      if (push.supported) {
        expect(find.descendant(of: tip, matching: find.text('已就绪')), findsOneWidget, reason: '设置页上看得见推送就绪了');
      } else {
        expect(tip, findsNothing);
      }
      await t.pageBack();
      await t.pumpAndSettle();
      // 手机 App 测试 M01：离开站点走目录底部「退出站点」，要确认
      await t.scrollUntilVisible(find.byKey(SiteDirectory.leaveKey), 200,
          scrollable: find.descendant(of: find.byType(SiteDirectory), matching: find.byType(Scrollable)).first);
      await Scrollable.ensureVisible(t.element(find.byKey(SiteDirectory.leaveKey)), alignment: 0.5);
      await t.pumpAndSettle();
      await t.tap(find.byKey(SiteDirectory.leaveKey));
      await t.pumpAndSettle();
      // 就地确认（不弹窗）：按钮展开在下面，先滚过去
      await t.ensureVisible(find.byKey(leaveConfirmKey));
      await t.pumpAndSettle();
      await t.tap(find.byKey(leaveConfirmKey));
      await t.pumpAndSettle();
      expect(api.pushLog,
          push.supported ? ['+rid-1/android', '-rid-1', 'logout'] : ['logout'],
          reason: push.supported ? '先注销推送号、再注销会话' : '不支持推送的平台什么都不报');
      await t.pumpWidget(const SizedBox());
    }
  });

  testWidgets('加站点不填账号：第一次登录时输，登上了记下来，下次自动填好', (t) async {
    final store = MemorySiteStore([SiteEntry(name: '演示', url: 'https://h:1', fingerprint: 'ab' * 32, username: '')]);
    final api = FakeApi('guard');
    await t.pumpWidget(MaterialApp(home: SiteListPage(store: store, apiFactory: (_) => api, push: const NoPush())));
    await t.pumpAndSettle();
    await t.tap(find.text('演示'));
    await t.pumpAndSettle();
    expect(t.widget<TextField>(find.byKey(const Key('site-account'))).controller!.text, '');
    await t.enterText(find.byKey(const Key('site-password')), 'pw');
    await t.tap(find.text('登录'));
    await t.pumpAndSettle();
    expect(find.text('请输入账号'), findsOneWidget, reason: '没填账号不登');
    await t.enterText(find.byKey(const Key('site-account')), 'gina');
    await t.tap(find.text('登录'));
    await t.pumpAndSettle();
    expect(find.byType(NwShell), findsOneWidget);
    expect(store.sites.single.username, 'gina', reason: '登上了记下账号');
    await t.pumpWidget(const SizedBox());
    await t.pumpWidget(MaterialApp(home: SiteListPage(store: store, apiFactory: (_) => api, push: const NoPush())));
    await t.pumpAndSettle();
    await t.tap(find.text('演示'));
    await t.pumpAndSettle();
    expect(t.widget<TextField>(find.byKey(const Key('site-account'))).controller!.text, 'gina');
    await t.pumpWidget(const SizedBox());
  });

  testWidgets('令牌过期（401）退回站点列表并说明', (t) async {
    final store = MemorySiteStore([
      SiteEntry(name: '庄园', url: 'https://h:1', fingerprint: 'ab' * 32, username: 'gina')
    ]);
    final api = FakeApi('guard')..robotsError = const SiteError(401, '没登录或登录已过期');
    await t.pumpWidget(MaterialApp(home: SiteListPage(store: store, apiFactory: (_) => api)));
    await t.pumpAndSettle();
    await t.tap(find.text('庄园'));
    await t.pumpAndSettle();
    await t.enterText(find.byKey(const Key('site-password')), 'pw');
    await t.tap(find.text('登录'));
    await t.pumpAndSettle();
    expect(find.text('暂无站点，请点击下方「添加站点」。'), findsNothing);
    expect(find.textContaining('重新登录'), findsOneWidget);
  });

  testWidgets('登录失败（比如证书指纹对不上）：提示原因，不进去', (t) async {
    final store = MemorySiteStore([
      SiteEntry(name: '庄园', url: 'https://h:1', fingerprint: 'ab' * 32, username: 'gina')
    ]);
    await t.pumpWidget(MaterialApp(
        home: SiteListPage(store: store, apiFactory: (_) => _FailingApi())));
    await t.pumpAndSettle();
    await t.tap(find.text('庄园'));
    await t.pumpAndSettle();
    await t.enterText(find.byKey(const Key('site-password')), 'pw');
    await t.tap(find.text('登录'));
    await t.pumpAndSettle();
    expect(find.textContaining('指纹对不上'), findsOneWidget);
    expect(find.byType(SiteRobotsPage), findsNothing);
  });

  testWidgets('添加站点：坏指纹不保存', (t) async {
    final store = MemorySiteStore();
    await t.pumpWidget(MaterialApp(home: SiteListPage(store: store)));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('site-add')));
    await t.pumpAndSettle();
    await t.tap(find.byKey(const Key('site-manual')));
    await t.pumpAndSettle();
    await t.enterText(find.byKey(const Key('site-name')), '庄园');
    await t.enterText(find.byKey(const Key('site-url')), 'https://site.local:8443');
    await t.enterText(find.byKey(const Key('site-fp')), 'abc');
    await t.ensureVisible(find.text('保存并登录'));
    await t.pumpAndSettle();
    await t.tap(find.text('保存并登录'));
    await t.pumpAndSettle();
    expect(store.sites, isEmpty);
    expect(find.textContaining('未保存'), findsOneWidget);
  });

  testWidgets('站点文件坏了：说出来，不给添加（免得覆盖掉其余站点）；能删站点', (t) async {
    await t.pumpWidget(MaterialApp(home: SiteListPage(store: _BrokenStore())));
    await t.pumpAndSettle();
    expect(find.byKey(const Key('site-load-error')), findsOneWidget);
    expect(find.byKey(const Key('site-add')), findsNothing);
    final store = MemorySiteStore([
      SiteEntry(name: 'a', url: 'https://h:1', fingerprint: 'ab' * 32, username: 'u')
    ]);
    await t.pumpWidget(MaterialApp(home: SiteListPage(key: const Key('fresh'), store: store)));
    await t.pumpAndSettle();
    // 删除在登录页最下面单独一个按钮，就地确认（用户 11-19）
    await t.tap(find.byKey(const Key('site-enter-a')));
    await t.pumpAndSettle();
    await t.ensureVisible(find.byKey(SiteLoginPage.removeKey));
    await t.tap(find.byKey(SiteLoginPage.removeKey));
    await t.pumpAndSettle();
    await t.ensureVisible(find.byKey(SiteListPage.removeOkKey));
    await t.tap(find.byKey(SiteListPage.removeOkKey));
    await t.pumpAndSettle();
    expect(store.sites, isEmpty);
  });

  testWidgets('事件页与排程页读的是真站点的形状', (t) async {
    final api = FakeApi('guard');
    await t.pumpWidget(MaterialApp(home: SiteIncidentsPage(api: api)));
    await t.pumpAndSettle();
    expect(find.textContaining('yard'), findsWidgets);
    await t.pumpWidget(MaterialApp(home: SiteSchedulePage(api: api)));
    await t.pumpAndSettle();
    expect(find.textContaining('nightly'), findsOneWidget);
    expect(find.textContaining('站点路线库'), findsOneWidget);   // 2026-10-14:不再显示任务包名,显示路线库的修订号
  });
}

class _FailingApi extends FakeApi {
  _FailingApi() : super('guard');
  @override
  Future<SiteSession> login(String n, String p) async =>
      throw const SiteError(0, '站点证书指纹对不上：实际是 cd…');
}

class _BrokenStore implements SiteStore {
  @override
  Future<List<SiteEntry>> load() async => throw const FormatException('站点文件格式错误（顶层应为数组）');
  @override
  Future<void> save(List<SiteEntry> s) async => throw StateError('不许写');

}


class _FakePush implements PushRegistrar {
  @override
  bool get supported => true;
  @override
  String get platform => 'android';
  @override
  String get provider => 'jpush';
  @override
  Future<String?> registrationId() async => 'rid-1';
}
