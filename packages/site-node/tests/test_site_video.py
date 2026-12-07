"""W00c5b:视频经站点。真 ffmpeg、真 SRT:狗(代理 + 仿真 HAL)用 ffmpeg 测试图顶相机,按需推到站点;
站点收流转 MJPEG,经 HTTPS API 给观众。"""

from __future__ import annotations

import http.client
import shutil
import socket
import time

import pytest
from test_site_api import PW, _等, 站

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="没有 ffmpeg")


def _端口段() -> tuple[int, int]:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
    return p, p + 10


def _站(tmp_path, **kw):
    video = {"ports": _端口段(), "ttl_ms": 2000, "idle_s": 1.0,
             "first_frame_timeout_s": 20.0} | kw.pop("video", {})
    return 站(tmp_path, video=video, **kw)


@pytest.fixture
def 站点(tmp_path):
    s = _站(tmp_path)
    s.accounts.add("olga", PW, role="owner")
    yield s
    s.close()


def _登(s, name="alice"):
    code, d = s.req("POST", "/api/login", {"name": name, "password": PW})
    assert code == 200, d
    return d["token"]


class 观众:
    """一条 MJPEG 连接:读 multipart,数 JPEG。"""

    def __init__(self, s, tok, path="/api/robots/A/video/front") -> None:
        host, port = s.api.httpd.server_address[:2]
        self.conn = http.client.HTTPConnection(host, port, timeout=30)
        self.conn.request("GET", path, headers={"Authorization": f"Bearer {tok}"})
        self.resp = self.conn.getresponse()

    def jpegs(self, n: int) -> list[bytes]:
        # D90(7A.1):原来一个数据块里有几帧就收几帧,块里正好 3 帧时回 3 帧(偶发 3 == 2)。
        # 现在最多回 n 帧,多出来的留给下一次。
        got, buf = [], getattr(self, "_rest", b"")
        while True:
            while len(got) < n:
                a = buf.find(b"\xff\xd8")
                b = buf.find(b"\xff\xd9", a + 2) if a >= 0 else -1
                if a < 0 or b < 0:
                    break
                got.append(buf[a:b + 2])
                buf = buf[b + 2:]
            if len(got) >= n:
                break
            chunk = self.resp.read1(65536)
            if not chunk:
                break
            buf += chunk
        self._rest = buf
        return got

    def close(self) -> None:
        # 回包对象自己握着套接字:只关连接对象的话,观众其实没走。
        self.resp.close()
        self.conn.close()


def _新鲜(s, tok):
    _等(lambda: s.req("GET", "/api/robots/A", token=tok)[1].get("fresh"))


def test_画面经站点来了_健康里看得到(站点):
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    v = 观众(s, tok)
    try:
        assert v.resp.status == 200, v.resp.read()
        assert v.resp.getheader("Content-Type").startswith("multipart/x-mixed-replace")
        assert len(v.jpegs(3)) == 3
        code, h = s.req("GET", "/api/robots/A/video/health", token=tok)
        assert code == 200 and h["cameras"]["front"]["online"] is True
        assert h["cameras"]["front"]["viewers"] == 1 and h["cameras"]["back"]["online"] is False
    finally:
        v.close()


def test_两个观众只起一路_都走了之后站点收掉_狗也在有效期内停(站点):
    s = 站点
    tok, olga = _登(s), _登(s, "olga")
    _新鲜(s, tok)
    a, b = 观众(s, tok), 观众(s, olga)                   # 管理员也能看(view)
    try:
        assert len(a.jpegs(2)) == 2 and len(b.jpegs(2)) == 2
        assert s.hub.feed("A", "front").starts == 1
        assert s.pusher.starts == 1, "机器人那头只推一份"
    finally:
        a.close()
        b.close()
    _等(lambda: s.req("GET", "/api/robots/A/video/health", token=tok)[1]["cameras"]["front"]
        ["viewers"] == 0)
    _等(lambda: not s.hub.feed("A", "front")._running, timeout=10)
    _等(lambda: s.pusher.running() == set(), timeout=10)


def test_没登录401_相机名不认404(站点):
    s = 站点
    tok = _登(s)
    assert s.req("GET", "/api/robots/A/video/front")[0] == 401
    assert s.req("GET", "/api/robots/A/video/top", token=tok)[0] == 404
    assert s.req("GET", "/api/robots/A/video/health")[0] == 401


def test_没登记的狗_回404(站点):
    s = 站点
    tok = _登(s)
    code, d = s.req("GET", "/api/robots/ghost/video/front", token=tok)
    assert code == 404 and "没有登记" in d["error"], d


def test_狗不推视频_回502带狗的理由(tmp_path):
    s = _站(tmp_path, agent_video=False)
    try:
        tok = _登(s)
        _新鲜(s, tok)
        code, d = s.req("GET", "/api/robots/A/video/front", token=tok)
        assert code == 502 and "unsupported" in d["error"], d
    finally:
        s.close()


def test_第一帧等不到_回504(tmp_path):
    s = _站(tmp_path, video={"first_frame_timeout_s": 0.3})
    try:
        tok = _登(s)
        _新鲜(s, tok)
        code, d = s.req("GET", "/api/robots/A/video/front", token=tok)
        assert code == 504 and "第一帧" in d["error"], d
    finally:
        s.close()


def test_狗报推流失败_观众立刻拿到原因(tmp_path):
    s = _站(tmp_path)
    try:
        s.pusher._ffmpeg = "/bin/false"               # 狗上推流进程一起来就退
        tok = _登(s)
        _新鲜(s, tok)
        t0 = time.monotonic()
        code, d = s.req("GET", "/api/robots/A/video/front", token=tok)
        assert code == 502 and "机器人推流失败" in d["error"], d
        assert time.monotonic() - t0 < 15, "不用干等第一帧超时"
    finally:
        s.close()


def test_看着的时候注销_画面跟着断(站点):
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    s.api.sse_recheck_s = 0.5
    v = 观众(s, tok)
    try:
        assert len(v.jpegs(2)) == 2
        assert s.req("POST", "/api/logout", {}, token=tok)[0] == 200
        t0 = time.monotonic()
        while v.resp.read1(65536):
            assert time.monotonic() - t0 < 10, "注销之后画面还在流"
    finally:
        v.close()


def test_登记过但不在线的狗_站点当场说不在线_不去干等回执(站点):
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    s.loop.call(s.agent.close)
    _等(lambda: not s.req("GET", "/api/robots/A", token=tok)[1].get("fresh")
        or s.disp.clients["A"].status.online is False)
    t0 = time.monotonic()
    code, d = s.req("GET", "/api/robots/A/video/front", token=tok)
    assert code == 502 and "不在线" in d["error"], d
    assert time.monotonic() - t0 < 4, "不许等到回执超时才说"


def test_画面冻住了_站点不等SRT自己超时_先断给观众(tmp_path):
    """推流卡住但连接没断(狗那头进程挂起):冻着的画面比没画面更危险 —— 人以为前面没障碍。"""
    import os
    import signal
    s = _站(tmp_path, video={"stale_s": 0.5})
    try:
        tok = _登(s)
        _新鲜(s, tok)
        v = 观众(s, tok)
        try:
            assert len(v.jpegs(2)) == 2
            proc = s.pusher._push["front"].proc
            os.kill(proc.pid, signal.SIGSTOP)
            try:
                t0 = time.monotonic()
                while v.resp.read1(65536):
                    pass
                assert time.monotonic() - t0 < 3.5, "冻住了还在一直等"
            finally:
                os.kill(proc.pid, signal.SIGCONT)
        finally:
            v.close()
    finally:
        s.close()


# ------------------------------------------------------------ 内部评审补的(W00c5b)

def test_续期按有效期的三分之一_不按帧率(站点):
    """评审阻断:续期线程跟收流线程共用条件变量,每来一帧就发一条命令。"""
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    n = {"req": 0}
    real = s.pusher.request

    def 数(req):
        n["req"] += 1
        return real(req)
    s.pusher.request = 数
    v = 观众(s, tok)
    try:
        assert len(v.jpegs(3)) == 3
        t0, n0 = time.monotonic(), n["req"]
        while time.monotonic() - t0 < 4.0:
            v.jpegs(1)
        # ttl 2 s → 每 0.67 s 续一次;4 s 里 6 条上下,不是 5 fps × 4 s = 20 条
        assert 4 <= n["req"] - n0 <= 8, n["req"] - n0
    finally:
        v.close()


def test_正常收流不报推流失败_事件里也没有口令(tmp_path):
    """有效期(10 s)比 SRT 对端空闲超时(约 5 s)长:站点收流时不先让狗停的话,狗那头推流进程会先因为
    对端没了自己退、报一条假的推流失败。"""
    s = _站(tmp_path, video={"ttl_ms": 10_000})
    try:
        tok = _登(s)
        _新鲜(s, tok)
        v = 观众(s, tok)
        try:
            assert len(v.jpegs(2)) == 2
        finally:
            v.close()
        _等(lambda: s.pusher.running() == set(), timeout=15)
        time.sleep(1)
        evs = s.req("GET", "/api/robots/A", token=tok)[1]["events"]
        assert not [e for e in evs if e["kind"] == "video_failed"], evs
    finally:
        s.close()


def test_第一帧超时_这一路收掉_下一个观众重新起(tmp_path):
    s = _站(tmp_path, video={"first_frame_timeout_s": 0.3})
    try:
        tok = _登(s)
        _新鲜(s, tok)
        assert s.req("GET", "/api/robots/A/video/front", token=tok)[0] == 504
        f = s.hub.feed("A", "front")
        assert not f._running, "起不来的那一路不许留着,机器人上的推流也不许一直被续"
        assert s.req("GET", "/api/robots/A/video/front", token=tok)[0] == 504
        assert f.starts == 2
    finally:
        s.close()


def test_没登记的狗_404_不建路不起进程(站点):
    s = 站点
    tok = _登(s)
    assert s.req("GET", "/api/robots/nobody/video/front", token=tok)[0] == 404
    assert s.req("GET", "/api/robots/nobody/video/health", token=tok)[0] == 404
    assert ("nobody", "front") not in s.hub._feeds


def test_续期偶尔失败一次不断画面(站点):
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    v = 观众(s, tok)
    try:
        assert len(v.jpegs(2)) == 2
        real, once, calls = s.hub._send, {"left": 1}, []

        def 抖一下(rid, req, **kw):
            calls.append(time.monotonic())
            if once["left"]:
                once["left"] -= 1
                return "等机器人的回执超时"
            return real(rid, req, **kw)
        s.hub._send = 抖一下
        t0 = time.monotonic()
        while time.monotonic() - t0 < 3.0:
            assert v.jpegs(1), "续期失败一次就把正在出画面的流收掉了"
        assert once["left"] == 0
        assert calls[1] - calls[0] < 0.3, \
            "续期没成要马上再续,不等满一轮(那样会跟机器人那头有效期抢)"
    finally:
        v.close()


def test_迟到的旧一代失败事件_不杀新一代(站点):
    from nexwar_contract.messages import Event
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    v = 观众(s, tok)
    try:
        assert len(v.jpegs(2)) == 2
        s.hub.on_event("A", Event(event_id="x", seq=999, boot_id="b", stamp=1, kind="video_failed",
                                  data={"camera": "front", "url": "srt://127.0.0.1:1",
                                        "reason": "旧的"}))
        assert len(v.jpegs(3)) == 3, "别的端口(旧一代)的失败事件不许收掉当前这一路"
    finally:
        v.close()


def test_续期被时间权威闸拒了_不每零点一秒猛续(站点):
    """W09h 内审小 5:钟差变成不知道,续期被闸拒 —— 马上再续也是拒;原来每 0.1 s 重试一次、
    刷一行日志。"""
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    v = 观众(s, tok)
    try:
        assert len(v.jpegs(2)) == 2
        calls = []

        def 钟差不知道(rid, req, **kw):
            calls.append(time.monotonic())
            return "A 的钟差还不知道:先不派会让它动、依赖命令有效期的命令"
        s.hub._send = 钟差不知道
        t0 = time.monotonic()
        while time.monotonic() - t0 < 2.0:
            v.jpegs(1)
        assert 1 <= len(calls) <= 4, calls
    finally:
        v.close()


# -------------------------------------------- W40:上装 V1.2 的热像


def test_W40_装了热像的狗_第三路能看_健康里有它(tmp_path):
    s = _站(tmp_path, cameras=("front", "back", "thermal"))
    try:
        tok = _登(s)
        _新鲜(s, tok)
        _等(lambda: (s.req("GET", "/api/robots/A", token=tok)[1].get("capabilities") or {})
            .get("tasks", {}).get("video", {}).get("cameras") == ["front", "back", "thermal"])
        v = 观众(s, tok, "/api/robots/A/video/thermal")
        try:
            assert v.resp.status == 200, v.resp.read()
            assert len(v.jpegs(2)) == 2
            h = s.req("GET", "/api/robots/A/video/health", token=tok)[1]["cameras"]
            assert set(h) == {"front", "back", "thermal"} and h["thermal"]["online"] is True
        finally:
            v.close()
    finally:
        s.close()


def test_W40_没装热像的狗_热像404_健康里没有_不发命令(站点):
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    _等(lambda: (s.req("GET", "/api/robots/A", token=tok)[1].get("capabilities") or {})
        .get("tasks", {}).get("video") is not None)
    code, d = s.req("GET", "/api/robots/A/video/thermal", token=tok)
    assert code == 404 and "thermal" in d["error"], d
    h = s.req("GET", "/api/robots/A/video/health", token=tok)[1]["cameras"]
    assert set(h) == {"front", "back"}
    assert s.pusher.starts == 0


def test_W40_老狗不报相机清单_当它有前后两路(站点):
    s = 站点
    s.disp.clients["A"].capabilities.tasks.pop("video", None)
    assert s.disp.cameras("A") == ("front", "back")


def test_W41_帧率可配_没写是5_写错了报错():
    import pytest as _pt

    from nexwar_site.video import FPS_DEFAULT, video_fps
    assert video_fps({}) == FPS_DEFAULT == 5.0
    assert video_fps({"fps": 15}) == 15.0 and video_fps({"fps": 12.5}) == 12.5
    for bad in (0, 31, -1, "15", True, None, float("nan")):
        with _pt.raises(ValueError, match="video.fps"):
            video_fps({"fps": bad})


def test_第四档45_省流量画面可配_没写是缺省_写错了报错():
    """12-03 演讲会:舞台电脑走 4G 看,缺省的 640 宽、每秒 2 帧上大屏太卡,site.json 能调。"""
    import pytest as _pt

    from nexwar_site import video as V
    assert V.video_lite({}) == (V.LITE_WIDTH, V.LITE_FPS, V.LITE_Q) == (640, 2.0, 12)
    assert V.video_lite({"lite": {"width": 960, "fps": 8, "q": 8}}) == (960, 8.0, 8)
    assert V.video_lite({"lite": {"fps": 5}}) == (640, 5.0, 12)          # 哪项不写用缺省
    for bad in ({"width": 100}, {"width": 960.5}, {"fps": 0}, {"fps": True}, {"q": 1},
                {"q": "8"}, {"size": 3}, [960]):
        with _pt.raises(ValueError, match="video.lite"):
            V.video_lite({"lite": bad})
    hub = V.VideoHub(send=lambda *a, **k: "", srt_host="h", lite=(960, 8.0, 8))
    argv = V._Feed(hub, "A", "front")._argv(9000, "pw", lite_fd=7)
    graph = argv[argv.index("-filter_complex") + 1]
    assert "fps=8," in graph and "min(960,iw)" in graph, graph
    assert argv[argv.index("pipe:7") - 1] == "8" and argv[argv.index("pipe:7") - 2] == "-q:v"


def test_实测_取一张_回一张JPEG就结束_不占着连接(站点):
    """四台机器人 8 路画面时浏览器连接数不够(HTTP/1.1 一个站点 6 条):
    超出的画面位改成隔一会儿取一张。"""
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    host, port = s.api.httpd.server_address[:2]
    for _ in range(2):
        conn = http.client.HTTPConnection(host, port, timeout=30)
        conn.request("GET", "/api/robots/A/video/front?still=1",
                     headers={"Authorization": f"Bearer {tok}"})
        r = conn.getresponse()
        body = r.read()                                # 读得完:回包有长度、不是长连
        conn.close()
        assert r.status == 200 and r.getheader("Content-Type") == "image/jpeg"
        assert body.startswith(b"\xff\xd8") and body.endswith(b"\xff\xd9")


def test_工单3_site_json_写错_serve_只打一行说明_退出码2(tmp_path, monkeypatch, capsys):
    """2026-10-28 3z.10:``"fps": "15"`` → 站点起不来,最后一行说清楚了,前面却是一整段 Traceback。"""
    import json
    import os

    from nexwar_site import main as site_main
    monkeypatch.setattr(os, "geteuid", lambda: tmp_path.stat().st_uid)
    home = tmp_path / "site"
    assert site_main.main(["--home", str(home), "init", "--site-id", "e",
                           "--hostname", "localhost"]) == 0
    cfg = json.loads((home / "site.json").read_text())
    cfg["video"] = {"fps": "15"}
    (home / "site.json").write_text(json.dumps(cfg))
    capsys.readouterr()
    rc = site_main.main(["--home", str(home), "serve", "--api-port", "0"])
    err = capsys.readouterr().err
    assert rc == 2
    assert "Traceback" not in err and "video.fps" in err
    # 日志设计 第 3 条起启动过程的日志也进标准错误:配置不对的说明只一行、不带堆栈
    assert len([ln for ln in err.splitlines() if "起不来" in ln]) == 1, err


def _宽高(jpeg: bytes) -> tuple[int, int]:
    """JPEG 的 SOF 段里读宽高。"""
    i = 2
    while i < len(jpeg) - 9:
        assert jpeg[i] == 0xFF, "不是 JPEG 段"
        mark, n = jpeg[i + 1], int.from_bytes(jpeg[i + 2:i + 4], "big")
        if mark in (0xC0, 0xC1, 0xC2):
            w, h = jpeg[i + 7:i + 9], jpeg[i + 5:i + 7]
            return int.from_bytes(w, "big"), int.from_bytes(h, "big")
        i += 2 + n
    raise AssertionError("没找到 SOF")


def test_第四档45_省流量_同一路多出小画面_帧少字节少_原画照旧(站点):
    """用户 11-21:手机用流量、远程看要省。``?lite=1`` 拿同一个 ffmpeg 顺手出的小画面(最宽 640、
    每秒约 2 帧、画质压低);跟原画的观众共用一路收流,不多起一次推流。"""
    from nexwar_site import video as V
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    full = 观众(s, tok)
    lite = 观众(s, tok, "/api/robots/A/video/front?lite=1")
    try:
        assert full.resp.status == 200 and lite.resp.status == 200
        t0 = time.monotonic()
        small = lite.jpegs(4)[:4]
        dt = time.monotonic() - t0
        big = full.jpegs(4)[:4]
        assert len(small) == 4 and len(big) == 4
        assert all(_宽高(j)[0] <= V.LITE_WIDTH for j in small)
        assert _宽高(small[0]) == _宽高(big[0]) or _宽高(small[0])[0] < _宽高(big[0])[0]
        ns, nb = sum(map(len, small)), sum(map(len, big))
        assert ns < nb * 0.8, (ns, nb)
        assert dt >= 3 / V.LITE_FPS * 0.7, f"4 帧小画面只用了 {dt:.2f} s:帧数没降"
        assert s.api.video.feed("A", "front").starts == 1                 # 一路收流,两种观众共用
    finally:
        full.close()
        lite.close()


def test_第四档45_省流量_多路连接里地址带lite也认(站点):
    """网页的多路画面(W51)订阅的就是 HTTP 地址:带 ``?lite=1`` 一样拿小画面。"""
    s = 站点
    tok = _登(s)
    _新鲜(s, tok)
    handler = type("H", (), {"site": s.api})()
    from nexwar_site.api import _Handler
    frames = _Handler._mux_open(handler, "/api/robots/A/video/front?lite=1")
    try:
        assert _宽高(next(frames))[0] <= 640
    finally:
        frames.close()
