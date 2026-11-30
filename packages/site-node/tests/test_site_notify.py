"""1.1-2 告警外发:WhatsApp / Telegram / 邮件 / webhook。跟告警同一个事务排队;按级别、渠道;只发文字;
确认了、解决了的不发;发不出去退避,连续 10 分钟报 P2,发出去自动解决;每小时上限;令牌加密、只进不出;
接口只给管理员。"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timezone

import pytest
from test_site_api import PW, 站

from nexwar_site import notify
from nexwar_site.alert_store import AlertDesk
from nexwar_site.db import SiteDB
from nexwar_site.notify import NotifyDesk, NotifyError, SendError
from nexwar_site.sealbox import PREFIX, SealBox, load_or_create_key

NOW = 1_800_000_000_000


class 假发:
    def __init__(self):
        self.sent, self.fail = [], None

    def send(self, ch, msg, alert):
        if self.fail:
            raise SendError(self.fail)
        self.sent.append((ch["name"], ch["secret"], msg, alert))


@pytest.fixture
def 台(tmp_path):
    clock = [NOW]
    db = SiteDB(tmp_path / "s.db")
    db.sealbox = SealBox(load_or_create_key(tmp_path / "keys" / "secrets.key"))
    desk = AlertDesk(db, now_ms=lambda: clock[0])
    f = 假发()
    n = NotifyDesk(db, now_ms=lambda: clock[0], sender=f, site_name="Palm Estate",
                   tz=lambda: timezone.utc)
    n.alerts = desk
    yield desk, n, f, clock, db
    db.close()


def _tg(n, **kw):
    d = {"kind": "telegram", "name": "主管群", "targets": ["-1001234567"], "secret": "123:abc"}
    d.update(kw)
    return n.save(d)


def _队(db):
    return [dict(r) for r in db.query("SELECT * FROM notify_outbox ORDER BY id")]


def test_P1排队_P2只进勾了P2的渠道_升档再排_外发失败那条不外发(台):
    desk, n, f, clock, db = 台
    a = _tg(n)
    b = _tg(n, name="经理", levels=["P1", "P2"])
    desk.raise_alert(kind="stuck", robot="A", title="机器人卡住了")
    desk.raise_alert(kind="evidence_plain", robot="A", title="机器人上未加密")      # P2
    q = _队(db)
    assert [(r["channel_id"], r["tier"]) for r in q] == [(a["id"], 0), (b["id"], 0), (b["id"], 0)]
    desk.raise_alert(kind="stuck", robot="A", title="机器人卡住了")
    assert len(_队(db)) == 3, "同一条同一档不重排"
    clock[0] += 3 * 60_000
    desk.escalate()
    assert {r["tier"] for r in _队(db)} == {0, 1}, "无人确认、升档:再发一次"
    before = len(_队(db))
    desk.raise_alert(kind="notify_failed", robot="site", title="告警外发发不出去")
    assert len(_队(db)) == before


def test_只发文字_英文按种类翻译_中文用站点原文_升档写仍未确认(台):
    desk, n, f, clock, db = 台
    _tg(n)
    _tg(n, name="中文群", lang="zh")
    desk.raise_alert(kind="intrusion_person", robot="R1", title="确认有人入侵:东门",
                     context={"pose": {"x": 3.0, "y": 4.0}})
    n.tick()
    by = {name: (sec, msg, al) for name, sec, msg, al in f.sent}   # 两个渠道同时发:不看先后
    (sec, en, al), (_, zh, _) = by["主管群"], by["中文群"]
    assert sec == "123:abc", "发的时候才解开"
    assert en["head"] == "Palm Estate · P1: Intruder confirmed"
    assert "Robot: R1" in en["body"] and "2027-01-15" in en["body"]
    assert zh["head"] == "Palm Estate · P1:确认有人入侵:东门"
    assert "3.0" not in en["body"] + zh["body"], "不带位置"
    assert al["level"] == "P1" and al["kind"] == "intrusion_person"
    n.tick()
    assert len(f.sent) == 2, "发过的不再发"
    m = notify.message(site="S", level="P1", kind="stuck", title="x", robot="R", ms=NOW,
                       tz=timezone.utc, tier=1, lang="en")
    assert "still not acknowledged" in m["head"]


def test_确认了不发_发不出去退避_十分钟报P2_发出去自动解决(台):
    desk, n, f, clock, db = 台
    _tg(n)
    k = desk.raise_alert(kind="stuck", robot="A", title="卡住").key
    desk.ack(k, who="gina")
    n.tick()
    assert f.sent == [] and _队(db)[0]["dropped"] == "已有人确认或解决了"
    desk.raise_alert(kind="fallen", robot="A", title="摔倒")
    f.fail = "连不上:no route"
    n.tick()
    r = _队(db)[1]
    assert r["attempts"] == 1 and r["next_ms"] == NOW + 10_000
    assert n.channels()[0]["last_error"].startswith("连不上")
    clock[0] += 11 * 60_000
    n.tick()
    assert [a for a in desk.book.open() if a.kind == "notify_failed"]
    f.fail = None
    clock[0] += 10 * 60_000
    n.tick()
    assert len(f.sent) == 1
    assert not [a for a in desk.book.open() if a.kind == "notify_failed"]


def test_每小时上限(台, monkeypatch):
    desk, n, f, clock, db = 台
    monkeypatch.setattr(notify, "HOURLY_CAP", 2)
    _tg(n)
    for i in range(3):
        desk.raise_alert(kind="stuck", robot=f"R{i}", title="卡住")
    n.tick()
    assert len(f.sent) == 2 and "一小时已发 2 条" in _队(db)[2]["dropped"]


def test_渠道校验_令牌加密_改的时候不给令牌就不变(台):
    desk, n, f, clock, db = 台
    with pytest.raises(NotifyError, match="令牌"):
        n.save({"kind": "telegram", "name": "x", "targets": ["-100"]})
    with pytest.raises(NotifyError, match="国家码"):
        n.save({"kind": "whatsapp", "name": "x", "targets": ["0123"], "secret": "t",
                "config": {"phone_number_id": "123456", "template": "nw_alert"}})
    with pytest.raises(NotifyError, match="模板"):
        n.save({"kind": "whatsapp", "name": "x", "targets": ["+60123456789"], "secret": "t",
                "config": {"phone_number_id": "123456"}})
    with pytest.raises(NotifyError, match="SMTP"):
        n.save({"kind": "email", "name": "x", "targets": ["a@b.com"]})
    with pytest.raises(NotifyError, match="http"):
        n.save({"kind": "webhook", "name": "x", "targets": ["ftp://x"]})
    ch = _tg(n)
    raw = db.query("SELECT secret FROM notify_channels")[0]["secret"]
    assert raw.startswith(PREFIX) and "abc" not in raw
    assert "secret" not in ch and ch["has_secret"] is True
    n.save({"name": "改名了", "enabled": False}, cid=ch["id"])
    assert n._channel(ch["id"])["secret"] == "123:abc"
    assert n.channels()[0]["name"] == "改名了" and n.channels()[0]["enabled"] is False
    desk.raise_alert(kind="stuck", robot="A", title="卡住")
    assert _队(db) == [], "停用的渠道不排"


def test_站点没配密钥_不收要令牌的渠道(tmp_path):
    n = NotifyDesk(SiteDB(tmp_path / "s.db"), now_ms=lambda: 1, sender=假发())
    with pytest.raises(NotifyError, match="密钥"):
        n.save({"kind": "telegram", "name": "x", "targets": ["-100"], "secret": "t"})
    n.save({"kind": "webhook", "name": "x", "targets": ["https://hook.example/a"]})


def test_真发的报文(monkeypatch):
    got = []
    monkeypatch.setattr(notify, "_post_json",
                        lambda url, body, headers=None, timeout=None, deadline=None:
                        got.append((url, body, headers or {})))
    s = notify.Sender()
    msg = notify.message(site="S", level="P1", kind="fallen", title="摔倒", robot="R1", ms=NOW,
                         tz=timezone.utc, tier=0, lang="en")
    al = {"site": "S", "key": "R1/fallen#1", "level": "P1", "kind": "fallen", "robot": "R1",
          "ms": NOW, "tier": 0}
    s.send({"kind": "telegram", "secret": "9:x", "targets": ["-1", "-2"], "config": {}}, msg, al)
    assert [g[0] for g in got] == ["https://api.telegram.org/bot9:x/sendMessage"] * 2
    assert got[0][1]["chat_id"] == "-1" and got[0][1]["text"].startswith("S · P1: Robot fell over")
    got.clear()
    s.send({"kind": "whatsapp", "secret": "tok", "targets": ["+60123456789"],
            "config": {"phone_number_id": "555", "template": "nw_alert", "template_lang": "en"}},
           msg, al)
    url, body, h = got[0]
    assert url.endswith("/555/messages") and h["Authorization"] == "Bearer tok"
    assert body["to"] == "60123456789" and body["template"]["name"] == "nw_alert"
    assert [p["text"] for p in body["template"]["components"][0]["parameters"]] == [
        "S · P1: Robot fell over", "R1", msg["when"]]
    got.clear()
    s.send({"kind": "webhook", "secret": "k", "targets": ["https://h/x"], "config": {}}, msg, al)
    url, body, h = got[0]
    raw = json.dumps(body, ensure_ascii=False).encode()
    assert h["X-Nexwar-Signature"] == hmac.new(b"k", raw, hashlib.sha256).hexdigest()
    assert body["alert_key"] == "R1/fallen#1" and body["level"] == "P1"


@pytest.fixture
def 站点(tmp_path):
    s = 站(tmp_path)
    s.db.sealbox = SealBox(load_or_create_key(tmp_path / "keys" / "secrets.key"))
    s.api.notify = NotifyDesk(s.db, now_ms=lambda: NOW, sender=假发(), site_name="S")
    s.accounts.add("gina", PW, role="guard")
    yield s
    s.close()


def _登(s, name: str) -> str:
    code, d = s.req("POST", "/api/login", {"name": name, "password": PW})
    assert code == 200, d
    return d["token"]


def test_接口_管理员加改测删_保安不行_令牌不出来_审计不记令牌(站点):
    s = 站点
    alice, gina = _登(s, "alice"), _登(s, "gina")
    body = {"kind": "telegram", "name": "主管群", "targets": ["-1001"], "secret": "77:sekret"}
    assert s.req("POST", "/api/notify", body, token=gina)[0] == 403
    assert s.req("GET", "/api/notify", token=gina)[0] == 403
    code, ch = s.req("POST", "/api/notify", body, token=alice)
    assert code == 200 and ch["has_secret"] and "sekret" not in json.dumps(ch)
    code, d = s.req("GET", "/api/notify", token=alice)
    assert code == 200 and d["channels"][0]["name"] == "主管群" and d["sealed"] is True
    assert "sekret" not in json.dumps(d)
    code, r = s.req("POST", f"/api/notify/{ch['id']}/test", token=alice)
    assert code == 200 and r["ok"] is True
    code, d = s.req("POST", f"/api/notify/{ch['id']}", {"levels": ["P1", "P2"]}, token=alice)
    assert code == 200 and d["levels"] == ["P1", "P2"]
    code, d = s.req("POST", "/api/notify", {"kind": "telegram", "name": "x"}, token=alice)
    assert code == 400
    code, d = s.req("POST", f"/api/notify/{ch['id']}/remove", token=alice)
    assert code == 200 and d["channels"] == []
    assert s.req("POST", "/api/notify/999/test", token=alice)[0] == 404
    rows = [r for r in s.api.audit.list() if "/api/notify" in r["action"]]
    assert rows and "sekret" not in json.dumps([dict(r) for r in rows], ensure_ascii=False)


def test_外审1_1_第6条_部分收件人失败_只重发没发到的_上限按发出去过算(台, monkeypatch):
    desk, n, f, clock, db = 台
    got, bad = [], {"-2"}

    def post(url, body, headers=None, timeout=None, deadline=None):
        if body["chat_id"] in bad:
            raise SendError("HTTP 502:bad gateway")
        got.append(body["chat_id"])
    monkeypatch.setattr(notify, "_post_json", post)
    n.sender = notify.Sender()
    _tg(n, targets=["-1", "-2", "-3"])
    desk.raise_alert(kind="stuck", robot="R1", title="卡住")
    n.tick()
    assert got == ["-1", "-3"], "坏的那个不挡后面的(外审 1.1 第 2 轮 #7)"
    row = _队(db)[0]
    assert row["done"] == "-1\n-3" and row["first_sent_ms"] == NOW and row["sent_ms"] is None
    bad.clear()
    clock[0] += 3600_000
    n.tick()
    assert got == ["-1", "-3", "-2"], "发到了的不再收第二遍"
    assert _队(db)[0]["sent_ms"] is not None


def test_外审1_1_第6条_发到一半的也算进每小时上限(台, monkeypatch):
    desk, n, f, clock, db = 台
    monkeypatch.setattr(notify, "HOURLY_CAP", 1)

    def post(url, body, headers=None, timeout=None, deadline=None):
        if body["chat_id"] == "-2":
            raise SendError("HTTP 502")
    monkeypatch.setattr(notify, "_post_json", post)
    n.sender = notify.Sender()
    _tg(n, targets=["-1", "-2"])
    desk.raise_alert(kind="stuck", robot="R1", title="卡住")
    n.tick()
    desk.raise_alert(kind="stuck", robot="R2", title="卡住")
    n.tick()
    assert "一小时已发 1 条" in _队(db)[1]["dropped"]


def test_外审1_1_第7条_对方回的错误里的令牌抹掉(台, monkeypatch):
    desk, n, f, clock, db = 台
    tok = "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdef"

    def post(url, body, headers=None, timeout=None, deadline=None):
        raise SendError(f"HTTP 404:no route {url} access_token=xyz Bearer {tok}")
    monkeypatch.setattr(notify, "_post_json", post)
    n.sender = notify.Sender()
    ch = _tg(n, secret=tok)
    desk.raise_alert(kind="stuck", robot="R1", title="卡住")
    n.tick()
    r = n.send_test(ch["id"])
    rows = _队(db)
    for text in (rows[0]["error"], r["error"], n.channels()[0]["last_error"]):
        assert tok not in text and "xyz" not in text and "***" in text, text
    assert notify.scrub("https://api.telegram.org/bot9:" + "a" * 30 + "/send") \
        == "https://api.telegram.org/***/send"


def test_外审1_1_第2轮_6_邮件拒了一部分_只重发拒了的(台, monkeypatch):
    desk, n, f, clock, db = 台
    sent = []
    refuse = {"b@x.my": (450, b"mailbox busy")}

    class 假SMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self, **k): pass
        def login(self, *a): pass
        def send_message(self, m):
            sent.append(m["To"])
            if m["To"] in refuse:                  # 一封只一个收件人:拒了就是这一个
                raise notify.smtplib.SMTPRecipientsRefused({m["To"]: refuse[m["To"]]})
            return {}
        def quit(self): pass
        def close(self): pass
    monkeypatch.setattr(notify, "_SMTP", 假SMTP)
    n.sender = notify.Sender()
    n.save({"kind": "email", "name": "邮件", "targets": ["a@x.my", "b@x.my"], "secret": "pw",
            "config": {"host": "smtp.x.my", "user": "u@x.my"}})
    desk.raise_alert(kind="stuck", robot="R1", title="卡住")
    n.tick()
    row = _队(db)[0]
    assert row["sent_ms"] is None and row["done"] == "a@x.my" and "被拒" in row["error"]
    refuse.clear()
    clock[0] += 3600_000
    n.tick()
    assert sent == ["a@x.my", "b@x.my", "b@x.my"]
    assert _队(db)[0]["sent_ms"] is not None


def test_外审1_1_第2轮_8_积压过期作废_不算渠道恢复(台):
    desk, n, f, clock, db = 台
    _tg(n)
    desk.raise_alert(kind="fallen", robot="A", title="摔倒")
    f.fail = "连不上:no route"
    n.tick()
    clock[0] += 11 * 60_000
    n.tick()
    assert [a for a in desk.book.open() if a.kind == "notify_failed"]
    clock[0] += 3600_000                        # 一小时没发出去:作废了,渠道还是坏的
    n.tick()
    assert _队(db)[0]["dropped"]
    assert [a for a in desk.book.open() if a.kind == "notify_failed"], "过期作废不等于恢复"
    f.fail = None
    n.send_test(n.channels()[0]["id"])           # 真发成了一次
    n.tick()
    assert not [a for a in desk.book.open() if a.kind == "notify_failed"]


def test_外审1_1_第2轮_9_别的异常不带令牌_密钥不收控制字符(台, monkeypatch):
    desk, n, f, clock, db = 台
    tok = "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ_abcdef"

    def post(url, body, headers=None, timeout=None, deadline=None):
        raise ValueError(f"URL can't contain control characters. {url!r}")
    monkeypatch.setattr(notify, "_post_json", post)
    n.sender = notify.Sender()
    ch = _tg(n, secret=tok)
    r = n.send_test(ch["id"])
    assert not r["ok"] and tok not in r["error"] and "ValueError" in r["error"]
    with pytest.raises(NotifyError, match="控制字符"):
        _tg(n, name="坏", secret=tok + "\n备注")
    with pytest.raises(SendError) as e:
        notify.Sender().send({"kind": "nope", "targets": [], "config": {}, "secret": tok},
                             {}, {})
    assert e.value.__cause__ is None and e.value.__suppress_context__


def test_外审1_1_第4轮_3_坏渠道不拖好渠道(台, monkeypatch):
    import threading
    import time as _t
    desk, n, f, clock, db = 台
    monkeypatch.setattr(notify, "CHANNEL_BUDGET_S", 0.3)
    stuck = threading.Event()
    got: list = []

    class 发:
        def send(self, ch, msg, alert):
            if ch["name"] == "坏":
                stuck.wait(0.5)                      # 坏渠道一条要等半秒(超时)
                raise SendError("连不上:timeout")
            got.append((ch["name"], _t.monotonic()))
    n.sender = 发()
    _tg(n, name="坏", targets=["-9"])
    _tg(n, name="好", targets=["-1"])
    for i in range(5):
        desk.raise_alert(kind="stuck", robot=f"R{i}", title="卡住")
    t0 = _t.monotonic()
    n.tick()
    assert len([g for g in got if g[0] == "好"]) == 5, "好渠道这一拍都发出去了"
    assert all(t - t0 < 0.4 for _, t in got), "没排在坏渠道后面"
    bad = [r for r in _队(db) if r["sent_ms"] is None]
    assert bad and len([r for r in bad if r["attempts"] > 0]) <= 1, "坏渠道这一拍只试到预算为止"


def test_外审1_1_第5轮_1_坏渠道积压再多_好渠道照样取得到(台, monkeypatch):
    desk, n, f, clock, db = 台
    monkeypatch.setattr(notify, "CHANNEL_BUDGET_S", 0.2)
    got: list = []

    class 发:
        def send(self, ch, msg, alert):
            if ch["name"] == "坏":
                raise SendError("连不上:timeout")
            got.append(ch["name"])
    n.sender = 发()
    bad = _tg(n, name="坏", targets=["-9"], levels=["P1", "P2"])
    _tg(n, name="好", targets=["-1"])
    desk.raise_alert(kind="evidence_plain", robot="A", title="机器人上未加密")   # 只进「坏」
    key = db.query("SELECT alert_key FROM notify_outbox")[0]["alert_key"]
    with db.tx() as c:                                   # 坏渠道积压 600 条(比以前的全局 500 多)
        for i in range(600):
            c.execute("INSERT INTO notify_outbox (alert_key, tier, channel_id, created_ms, "
                      "next_ms) VALUES (?,?,?,?,?)", (key, 100 + i, bad["id"], NOW, NOW))
    desk.raise_alert(kind="stuck", robot="R1", title="卡住")                  # 好渠道的新消息排最后
    n.tick()
    assert got == ["好"], "好渠道的消息不被坏渠道的积压挤出这一拍"


def test_外审1_1_第5轮_1_预算传到每个收件人_时间到了发到的记下_不退避(台, monkeypatch):
    import time as _t
    desk, n, f, clock, db = 台
    monkeypatch.setattr(notify, "CHANNEL_BUDGET_S", 0.25)
    calls: list = []

    def 慢(url, body, headers=None, timeout=None, deadline=None):
        calls.append((url, timeout))
        _t.sleep(0.1)
    monkeypatch.setattr(notify, "_post_json", 慢)
    n.sender = notify.Sender()
    n.save({"kind": "webhook", "name": "钩", "targets": [f"https://h/{i}" for i in range(10)]})
    desk.raise_alert(kind="stuck", robot="R1", title="卡住")
    t0 = _t.monotonic()
    n.tick()
    assert _t.monotonic() - t0 < 0.6, "十个慢收件人不能拖过这一拍的预算"
    assert 1 <= len(calls) < 10 and all(t is not None and t <= notify.TIMEOUT_S for _, t in calls)
    r = _队(db)[0]
    assert r["sent_ms"] is None and r["attempts"] == 0 and r["error"] == "", "时间到不算失败"
    assert len(r["done"].split("\n")) == len(calls), "发到的记下了"
    n.tick()
    n.tick()
    n.tick()
    assert _队(db)[0]["sent_ms"] is not None, "下几拍接着把剩下的发完"
    assert len(calls) == 10, "发到过的不重发"


def test_外审1_1_第6轮_2_前面的收件人一直超时_后面的下一次先发(台, monkeypatch):
    import time as _t
    desk, n, f, clock, db = 台
    monkeypatch.setattr(notify, "CHANNEL_BUDGET_S", 0.25)
    calls: list = []

    def post(url, body, headers=None, timeout=None, deadline=None):
        calls.append(url)
        if "/bad" in url:
            _t.sleep(0.15)                            # 超时
            raise SendError("连不上:timeout")
    monkeypatch.setattr(notify, "_post_json", post)
    n.sender = notify.Sender()
    n.save({"kind": "webhook", "name": "钩",
            "targets": ["https://h/bad1", "https://h/bad2", "https://h/good"]})
    desk.raise_alert(kind="stuck", robot="R1", title="卡住")
    n.tick()
    assert calls == ["https://h/bad1", "https://h/bad2"], "第一次:预算用在前两个上"
    r = _队(db)[0]
    assert r["attempts"] == 1 and r["tried"] == "https://h/bad1\nhttps://h/bad2"
    clock[0] += 60_000
    calls.clear()
    n.tick()
    assert calls[0] == "https://h/good", "下一次:没试过的先发"
    assert _队(db)[0]["done"] == "https://h/good"


def test_外审1_1_第6轮_3_邮件服务器每步都慢_拖不过这一拍的预算(台, monkeypatch):
    import socket
    import threading
    import time as _t
    desk, n, f, clock, db = 台
    monkeypatch.setattr(notify, "CHANNEL_BUDGET_S", 0.6)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def 慢服务器():
        conn, _ = srv.accept()
        conn.settimeout(5)
        with conn:
            conn.sendall(b"220 slow ESMTP\r\n")
            buf = b""
            while not stop.is_set():
                try:
                    got = conn.recv(4096)
                except OSError:
                    return
                if not got:
                    return
                buf += got
                while b"\r\n" in buf:
                    line, buf = buf.split(b"\r\n", 1)
                    _t.sleep(0.2)                     # 每一步都慢,但每步都没超过套接字超时
                    try:
                        conn.sendall(b"354 go\r\n" if line.upper() == b"DATA" else b"250 ok\r\n")
                    except OSError:
                        return
    th = threading.Thread(target=慢服务器, daemon=True)
    th.start()
    n.sender = notify.Sender()
    n.save({"kind": "email", "name": "邮件", "targets": [f"u{i}@x.my" for i in range(10)],
            "secret": "pw", "config": {"host": "127.0.0.1", "port": port, "security": "none",
                                         "from": "a@x.my"}})
    desk.raise_alert(kind="stuck", robot="R1", title="卡住")
    t0 = _t.monotonic()
    n.tick()
    took = _t.monotonic() - t0
    stop.set()
    srv.close()
    assert took < 1.5, f"十几步、每步 0.2 秒,不能拖过 0.6 秒的预算太多:{took:.2f}"
    r = _队(db)[0]
    assert r["sent_ms"] is None and r["attempts"] == 1


def _慢服务器(reply):
    """收一个连接:``reply(conn)`` 慢慢回;回完或断了就退。"""
    import socket
    import threading
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def run():
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        with conn:
            try:
                reply(conn)
            except OSError:
                pass
    threading.Thread(target=run, daemon=True).start()
    return srv, srv.getsockname()[1]


def test_外审1_1_第7轮_1_邮件一次回复一行一行慢慢回_也拖不过预算(台, monkeypatch):
    import time as _t
    desk, n, f, clock, db = 台
    monkeypatch.setattr(notify, "CHANNEL_BUDGET_S", 0.5)

    def reply(conn):
        conn.sendall(b"220 slow ESMTP\r\n")
        conn.recv(1024)                                   # EHLO
        for _ in range(200):                              # 多行回复,一行 0.1 秒,永远不完
            _t.sleep(0.1)
            conn.sendall(b"250-still here\r\n")
    srv, port = _慢服务器(reply)
    n.sender = notify.Sender()
    n.save({"kind": "email", "name": "邮件", "targets": ["u@x.my"], "secret": "pw",
            "config": {"host": "127.0.0.1", "port": port, "security": "none", "from": "a@x.my"}})
    desk.raise_alert(kind="stuck", robot="R1", title="卡住")
    t0 = _t.monotonic()
    n.tick()
    took = _t.monotonic() - t0
    srv.close()
    assert took < 1.5, f"一次回复里慢慢回,也要到点就断:{took:.2f}"
    r = _队(db)[0]
    assert r["sent_ms"] is None and r["attempts"] == 1


def test_外审1_1_第7轮_1_HTTP回头零零碎碎地传_到点就断():
    import time as _t

    def reply(conn):
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 200 OK\r\n")
        for _ in range(200):                              # 头一个字节一个字节地慢慢给
            _t.sleep(0.05)
            conn.sendall(b"X")
    srv, port = _慢服务器(reply)
    t0 = _t.monotonic()
    with pytest.raises(SendError, match="时间用完"):
        notify._post_json(f"http://127.0.0.1:{port}/hook", {"a": 1}, timeout=5,
                          deadline=_t.monotonic() + 0.4)
    srv.close()
    assert _t.monotonic() - t0 < 1.2


@pytest.mark.parametrize("status", [200, 503])
def test_外审1_1_第8轮_1_HTTP回头很快_正文慢慢传_到点就断(status):
    import time as _t

    def reply(conn):
        conn.recv(4096)
        conn.sendall(f"HTTP/1.1 {status} X\r\nContent-Length: 1000\r\n\r\n".encode())
        for _ in range(200):                              # 正文一个字节一个字节地慢慢给
            _t.sleep(0.05)
            conn.sendall(b"x")
    srv, port = _慢服务器(reply)
    t0 = _t.monotonic()
    with pytest.raises(SendError):
        notify._post_json(f"http://127.0.0.1:{port}/hook", {"a": 1}, timeout=5,
                          deadline=_t.monotonic() + 0.3)
    srv.close()
    assert _t.monotonic() - t0 < 1.0, "读正文时到点也要掐断"


def test_外审1_1_第12轮全量_HTTP错误码_读正文时连接断了_照样回SendError():
    """全量测试里抓到的:回 503 以后读错误正文时连接被掐断 / 重置,原始 OSError 漏出了 _post_json。"""
    import socket as _s
    import time as _t

    def reply(conn):
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 503 X\r\nContent-Length: 1000\r\n\r\nxx")
        _t.sleep(0.3)                                     # 等对面读完头、开始读错误正文
        conn.setsockopt(_s.SOL_SOCKET, _s.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
        conn.close()                                      # RST:读正文时 Connection reset
    srv, port = _慢服务器(reply)
    with pytest.raises(SendError, match="HTTP 503"):
        notify._post_json(f"http://127.0.0.1:{port}/hook", {"a": 1}, timeout=5)
    srv.close()


def test_外审1_1_第13轮_2_查域名卡着_HTTP和邮件都到点就断_不拖住这一拍(monkeypatch):
    import socket as _s
    import time as _t
    real = _s.getaddrinfo
    gate = __import__("threading").Event()

    def 慢查(host, *a, **kw):
        if host == "slow.invalid":
            gate.wait(5)
        return real("127.0.0.1", *a, **kw)
    monkeypatch.setattr(_s, "getaddrinfo", 慢查)
    try:
        t0 = _t.monotonic()
        with pytest.raises(SendError, match="查域名"):
            notify._post_json("http://slow.invalid:9/hook", {"a": 1}, timeout=5,
                              deadline=_t.monotonic() + 0.3)
        assert _t.monotonic() - t0 < 1.0, "HTTP:查域名也按截止时间"
        t0 = _t.monotonic()
        with pytest.raises(OSError, match="查域名"):
            notify._SMTP("slow.invalid", 9, timeout=5, deadline=_t.monotonic() + 0.3)
        assert _t.monotonic() - t0 < 1.0, "邮件:查域名也按截止时间"
        got = notify._resolve("127.0.0.1", 9, _t.monotonic() + 1)
        assert got[0][4][0] == "127.0.0.1", "IP 不查"
    finally:
        gate.set()


def test_外审1_1_第14轮_1_查到几个地址_第一个连不上接着试下一个(monkeypatch):
    import socket as _s
    import time as _t

    def reply(conn):
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
    srv, port = _慢服务器(reply)                            # 只听 127.0.0.1
    real = _s.getaddrinfo

    def 两个地址(host, p, *a, **kw):
        if host == "multi.invalid":                        # 第一个地址 127.0.0.2 上没人听:被拒
            return [(_s.AF_INET, _s.SOCK_STREAM, 6, "", ("127.0.0.2", p)),
                    (_s.AF_INET, _s.SOCK_STREAM, 6, "", ("127.0.0.1", p))]
        return real(host, p, *a, **kw)
    monkeypatch.setattr(_s, "getaddrinfo", 两个地址)
    assert notify._post_json(f"http://multi.invalid:{port}/hook", {"a": 1}, timeout=5,
                             deadline=_t.monotonic() + 3) == b"ok"
    srv.close()


def test_外审1_1_第14轮_3_查完域名_建连只用剩下的时间(monkeypatch):
    import socket as _s
    import time as _t
    used = []
    real_sock = _s.socket

    class 连不上(real_sock):
        def connect(self, sa):
            used.append(self.gettimeout())
            _t.sleep(self.gettimeout())
            raise TimeoutError("timed out")

    def 慢查(host, p, *a, **kw):
        _t.sleep(0.25)
        return [(_s.AF_INET, _s.SOCK_STREAM, 6, "", ("192.0.2.1", p))]
    monkeypatch.setattr(_s, "getaddrinfo", 慢查)
    monkeypatch.setattr(_s, "socket", 连不上)
    t0 = _t.monotonic()
    with pytest.raises(SendError):
        notify._post_json("http://slow2.invalid:9/hook", {"a": 1}, timeout=5,
                          deadline=_t.monotonic() + 0.4)
    assert _t.monotonic() - t0 < 0.8 and used and used[0] <= 0.2, used
    used.clear()
    t0 = _t.monotonic()
    with pytest.raises(OSError):
        notify._SMTP("slow2.invalid", 9, timeout=5, deadline=_t.monotonic() + 0.4)
    assert _t.monotonic() - t0 < 0.8 and used and used[0] <= 0.2, used


def test_外审1_1_第14轮_2_邮件不查本机名(monkeypatch):
    import socket as _s

    def reply(conn):
        conn.sendall(b"220 hi\r\n")
        conn.recv(4096)
    srv, port = _慢服务器(reply)

    def 不许查(*a, **kw):
        raise AssertionError("getfqdn 会查 DNS,掐不断")
    monkeypatch.setattr(_s, "getfqdn", 不许查)
    s = notify._SMTP("127.0.0.1", port, timeout=5, deadline=__import__("time").monotonic() + 3)
    assert s.local_hostname and s.local_hostname == notify._local_name()
    s.close()
    srv.close()


def _握手不回(conn, 先说=None):
    """收了 ClientHello 就不回(TLS 握手卡着)。"""
    import time as _t
    if 先说:
        先说(conn)
    conn.recv(4096)
    _t.sleep(3)


def _建连慢(monkeypatch):
    """建连花掉大半预算(0.45 秒)。"""
    import socket as _s
    import time as _t
    real_sock = _s.socket

    class 建连慢(real_sock):
        def connect(self, sa):
            _t.sleep(0.45)
            return super().connect(sa)
    monkeypatch.setattr(_s, "socket", 建连慢)


def test_外审1_1_第15轮_1_HTTPS建连花了大半_握手只用剩下的时间(monkeypatch):
    import time as _t
    _建连慢(monkeypatch)
    srv, port = _慢服务器(_握手不回)
    t0 = _t.monotonic()
    with pytest.raises(SendError, match="时间用完"):
        notify._post_json(f"https://127.0.0.1:{port}/hook", {"a": 1}, timeout=5,
                          deadline=_t.monotonic() + 0.6)
    assert _t.monotonic() - t0 < 0.85
    srv.close()


def test_外审1_1_第15轮_1_SMTP_SSL建连花了大半_握手只用剩下的时间(monkeypatch):
    import ssl
    import time as _t
    _建连慢(monkeypatch)
    srv, port = _慢服务器(_握手不回)
    t0 = _t.monotonic()
    with pytest.raises(OSError):
        notify._SMTP_SSL("127.0.0.1", port, timeout=5, context=ssl.create_default_context(),
                         deadline=_t.monotonic() + 0.6)
    assert _t.monotonic() - t0 < 0.85
    srv.close()


def test_外审1_1_第15轮_1_STARTTLS回复慢_握手只用剩下的时间():
    import ssl
    import time as _t

    def 先谈(conn):
        conn.sendall(b"220 hi\r\n")
        conn.recv(4096)
        conn.sendall(b"250-hi\r\n250 STARTTLS\r\n")
        conn.recv(4096)
        _t.sleep(0.35)                                     # STARTTLS 的回复慢,花掉大半预算
        conn.sendall(b"220 go\r\n")
    srv, port = _慢服务器(lambda c: _握手不回(c, 先谈))
    t0 = _t.monotonic()
    s = notify._SMTP("127.0.0.1", port, timeout=5, deadline=_t.monotonic() + 0.6)
    with pytest.raises((OSError, notify.smtplib.SMTPException)):
        s.starttls(context=ssl.create_default_context())
    assert _t.monotonic() - t0 < 0.85
    s.close()
    srv.close()


def test_外审1_1_第20轮_1_邮件一个收件人卡着_别的收件人照样收到(台, monkeypatch):
    """真 smtplib 一个一个收件人地走:RCPT 卡着的那个不挡别的,下一拍先发没试过的。"""
    import socket
    import threading
    import time as _t
    desk, n, f, clock, db = 台
    monkeypatch.setattr(notify, "CHANNEL_BUDGET_S", 0.5)
    stop = threading.Event()
    got: list[str] = []
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    port = srv.getsockname()[1]

    def 一个连接(conn):
        conn.settimeout(5)
        with conn:
            conn.sendall(b"220 ok ESMTP\r\n")
            buf, rcpt, body = b"", "", False
            while not stop.is_set():
                try:
                    chunk = conn.recv(4096)
                except OSError:
                    return
                if not chunk:
                    return
                buf += chunk
                while b"\r\n" in buf:
                    line, buf = buf.split(b"\r\n", 1)
                    up = line.upper()
                    if body:
                        if line == b".":
                            body = False
                            got.append(rcpt)
                            conn.sendall(b"250 queued\r\n")
                        continue
                    if up.startswith(b"RCPT"):
                        rcpt = line.decode().split("<", 1)[1].rstrip(">")
                        if rcpt.startswith("bad"):
                            stop.wait(3)                  # 这个地址一直不回
                            return
                        conn.sendall(b"250 ok\r\n")
                    elif up == b"DATA":
                        body = True
                        conn.sendall(b"354 go\r\n")
                    elif up == b"QUIT":
                        conn.sendall(b"221 bye\r\n")
                        return
                    else:
                        conn.sendall(b"250 ok\r\n")

    def 收():
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=一个连接, args=(conn,), daemon=True).start()
    threading.Thread(target=收, daemon=True).start()
    n.sender = notify.Sender()
    n.save({"kind": "email", "name": "邮件", "targets": ["bad@x.my", "good@x.my"],
            "secret": "pw", "config": {"host": "127.0.0.1", "port": port, "security": "none",
                                         "from": "a@x.my"}})
    desk.raise_alert(kind="stuck", robot="R1", title="卡住")
    try:
        for _ in range(3):
            t0 = _t.monotonic()
            n.tick()
            assert _t.monotonic() - t0 < 1.5, "卡着的那个也拖不过这一拍的预算"
            if "good@x.my" in got:
                break
            clock[0] += notify.BACKOFF_MAX_S * 1000
    finally:
        stop.set()
        srv.close()
    assert got == ["good@x.my"], "正常的地址收到了,卡着的那个没算发到"
    row = _队(db)[0]
    assert row["sent_ms"] is None and row["done"] == "good@x.my"


def test_外审1_1_第25轮_2_渠道密钥一时打不开_不作废_渠道记错_十分钟报P2_好了补发(台):
    from nexwar_site.sealbox import SealError
    desk, n, f, clock, db = 台
    _tg(n)
    desk.raise_alert(kind="intrusion_person", robot="A", title="有人闯入")
    real = db.sealbox

    class 坏盒子:
        def open(self, value):
            raise SealError("openssl temporarily unavailable")
    db.sealbox = 坏盒子()
    n.tick()
    r = _队(db)[0]
    assert r["dropped"] == "" and r["attempts"] == 1 and r["next_ms"] == NOW + 10_000, r
    assert n.channels()[0]["last_error"].startswith("渠道的密钥打不开")
    clock[0] += 11 * 60_000
    n.tick()
    assert [a for a in desk.book.open() if a.kind == "notify_failed"], "一直打不开:要报出来"
    db.sealbox = real
    clock[0] += 10 * 60_000
    n.tick()
    assert len(f.sent) == 1 and _队(db)[0]["sent_ms"] is not None, "好了要补发"
    assert not [a for a in desk.book.open() if a.kind == "notify_failed"]
