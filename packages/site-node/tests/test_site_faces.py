"""1.1-1 认出保安 第 1 步:人脸登记(本人同意、只存加密的特征值、管理员只能看和删)。"""

from __future__ import annotations

import base64

import pytest
from test_site_api import PW, 站

from nexwar_site.db import SiteDB
from nexwar_site.faces import MAX_PHOTOS, FaceBook, FaceError
from nexwar_site.sealbox import PREFIX, SealBox, load_or_create_key


class 假引擎:
    """照片内容 ``face:<n>`` → 第 n 维是 1 的特征值;``none`` → 没找到脸。"""

    def features(self, jpeg: bytes) -> list[float]:
        t = jpeg.decode()
        if t == "none":
            raise FaceError("照片里没找到脸:正对镜头、光线亮一点再拍")
        n = int(t.split(":")[1])
        return [1.0 if i == n else 0.0 for i in range(128)]


def _照(t: str) -> str:
    return base64.b64encode(t.encode()).decode()


def _有号(db, *names: str) -> None:
    """直接写一行账号(外审 1.1 第 25 轮 #1 起登记要认账号在不在)。"""
    import os
    with db.tx() as c:
        for n in names:
            c.execute("INSERT INTO accounts(name, role, salt, pw_hash, created_at) "
                      "VALUES (?,?,?,?,?)", (n, "guard", os.urandom(16), b"x", 0))


def _留下(db, faces, name: str, t: str) -> None:
    """升级前删账号留下的人脸资料:账号在的时候登记,再绕过清理直接删掉账号那一行。"""
    _有号(db, name)
    faces.add_photo(name, consent=True, jpeg_b64=_照(t))
    with db.tx() as c:
        c.execute("DELETE FROM accounts WHERE name=?", (name,))


@pytest.fixture
def 本(tmp_path):
    db = SiteDB(tmp_path / "site.db")
    db.sealbox = SealBox(load_or_create_key(tmp_path / "keys" / "secrets.key"))
    _有号(db, "gina", "hugo")
    return FaceBook(db, now_ms=lambda: 1_000, engine=假引擎())


def test_本人同意了才登记_特征值加密存_不存照片(本):
    with pytest.raises(FaceError, match="同意"):
        本.add_photo("gina", consent=None, jpeg_b64=_照("face:3"))
    v = 本.add_photo("gina", consent=True, jpeg_b64=_照("face:3"))
    assert v["photos"] == 1 and v["consent_ms"] == 1_000
    raw = 本.db.query("SELECT feats FROM face_book")[0]["feats"]
    assert raw.startswith(PREFIX) and "1.0" not in raw, "特征值整串加密"
    assert {r["name"] for r in 本.db.query("SELECT name FROM sqlite_master")} >= {"face_book"}
    with pytest.raises(FaceError, match="没找到脸"):
        本.add_photo("gina", consent=True, jpeg_b64=_照("none"))
    assert 本.view("gina")["photos"] == 1, "拍坏的不算"


def test_最多五张_满了要先删(本):
    for i in range(MAX_PHOTOS):
        本.add_photo("gina", consent=True, jpeg_b64=_照(f"face:{i}"))
    with pytest.raises(FaceError, match="先删"):
        本.add_photo("gina", consent=True, jpeg_b64=_照("face:9"))


def test_认人_最像的过门槛才算_撤销以后认不出(本):
    本.add_photo("gina", consent=True, jpeg_b64=_照("face:3"))
    本.add_photo("hugo", consent=True, jpeg_b64=_照("face:7"))
    me = [0.0] * 128
    me[3], me[5] = 0.9, 0.2
    assert 本.match(me)[0] == "gina"
    other = [0.0] * 128
    other[40] = 1.0
    assert 本.match(other) is None, "谁都不像:陌生人"
    assert 本.remove("gina") is True
    assert 本.match(me) is None
    assert 本.remove("gina") is False


def test_站点没配密钥_不收人脸(tmp_path):
    book = FaceBook(SiteDB(tmp_path / "site.db"), now_ms=lambda: 1, engine=假引擎())
    with pytest.raises(FaceError, match="密钥"):
        book.add_photo("gina", consent=True, jpeg_b64=_照("face:1"))


def test_没装人脸模块_说清楚(tmp_path):
    db = SiteDB(tmp_path / "site.db")
    db.sealbox = SealBox(load_or_create_key(tmp_path / "keys" / "secrets.key"))
    with pytest.raises(FaceError, match="没装人脸模块"):
        FaceBook(db, now_ms=lambda: 1).add_photo("gina", consent=True, jpeg_b64=_照("face:1"))


@pytest.fixture
def 站点(tmp_path):
    s = 站(tmp_path)
    s.db.sealbox = SealBox(load_or_create_key(tmp_path / "keys" / "secrets.key"))
    s.api.faces = FaceBook(s.db, now_ms=lambda: 5, engine=假引擎())
    s.accounts.add("gina", PW, role="guard")
    s.accounts.add("hugo", PW, role="guard")
    yield s
    s.close()


def _登(s, name: str) -> str:
    code, d = s.req("POST", "/api/login", {"name": name, "password": PW})
    assert code == 200, d
    return d["token"]


def test_接口_保安登记自己_不能替别人登记_不能看名单(站点):
    s = 站点
    gina = _登(s, "gina")
    code, d = s.req("POST", "/api/faces/me/photo", {"consent": True, "jpeg_b64": _照("face:2")},
                    token=gina)
    assert code == 200 and d["photos"] == 1 and d["engine"] is True, d
    code, d = s.req("GET", "/api/faces/me", token=gina)
    assert code == 200 and d["photos"] == 1
    code, _ = s.req("POST", "/api/faces/hugo/photo", {"consent": True, "jpeg_b64": _照("face:4")},
                    token=gina)
    assert code == 403, "只能本人登记自己的脸"
    code, _ = s.req("GET", "/api/faces", token=gina)
    assert code == 403
    code, d = s.req("POST", "/api/faces/me/photo", {"jpeg_b64": _照("face:4")}, token=gina)
    assert code == 400 and "同意" in d["error"]


def test_接口_管理员看名单_删别人的_本人撤销_都进审计(站点):
    s = 站点
    gina, hugo, alice = _登(s, "gina"), _登(s, "hugo"), _登(s, "alice")
    for tok, t in ((gina, "face:1"), (hugo, "face:2")):
        assert s.req("POST", "/api/faces/me/photo", {"consent": True, "jpeg_b64": _照(t)},
                     token=tok)[0] == 200
    code, d = s.req("GET", "/api/faces", token=alice)
    assert code == 200 and [f["account"] for f in d["faces"]] == ["gina", "hugo"]
    assert all("feats" not in f for f in d["faces"]), "名单里不给特征值"
    code, _ = s.req("POST", "/api/faces/hugo/remove", token=gina)
    assert code == 403, "保安不能删别人的"
    code, d = s.req("POST", "/api/faces/hugo/remove", token=alice)
    assert code == 200 and [f["account"] for f in d["faces"]] == ["gina"]
    code, d = s.req("POST", "/api/faces/me/remove", token=gina)
    assert code == 200 and d["photos"] == 0
    rows = [(r["actor"], r["target"]) for r in s.api.audit.list() if "/api/faces" in r["action"]]
    assert ("alice", "faces/hugo") in rows and ("gina", "faces/gina") in rows


def test_外审1_1_第5轮_2_删账号连人脸和经过记录一起删_同名新账号不继承(站点):
    from nexwar_site.guardpass import GuardPasses
    s = 站点
    s.api.guard_passes = GuardPasses(s.db, now_ms=lambda: 5, faces=s.api.faces)
    gina, alice = _登(s, "gina"), _登(s, "alice")
    assert s.req("POST", "/api/faces/me/photo", {"consent": True, "jpeg_b64": _照("face:1")},
                 token=gina)[0] == 200
    assert s.api.guard_passes.seen("R1", "gina", how="face", score=0.9) > 0
    me = [0.0] * 128
    me[1] = 1.0
    assert s.api.faces.match(me)[0] == "gina"
    code, d = s.req("POST", "/api/accounts/gina/remove", token=alice)
    assert code == 200, d
    assert s.api.faces.match(me) is None, "缓存也失效:旧人脸不再认到这个账号名"
    assert not s.db.query("SELECT 1 FROM face_book WHERE account='gina'")
    assert not s.db.query("SELECT 1 FROM guard_passes WHERE account='gina'")
    code, _ = s.req("POST", "/api/accounts", {"name": "gina", "password": PW, "role": "viewer"},
                    token=alice)
    assert code == 200
    gina2 = _登(s, "gina")
    code, d = s.req("GET", "/api/faces/me", token=gina2)
    assert code == 200 and d["photos"] == 0, "同名新账号没有前人的登记"


def test_外审1_1_第5轮_2_建同名账号时清掉以前删账号留下的(站点):
    from nexwar_site.guardpass import GuardPasses
    s = 站点
    s.api.guard_passes = GuardPasses(s.db, now_ms=lambda: 5, faces=s.api.faces)
    alice = _登(s, "alice")
    _留下(s.db, s.api.faces, "zed", "face:6")      # 升级前删账号留下的
    s.api.guard_passes.seen("R1", "zed", how="face", score=0.9)
    code, _ = s.req("POST", "/api/accounts", {"name": "zed", "password": PW, "role": "guard"},
                    token=alice)
    assert code == 200
    assert not s.db.query("SELECT 1 FROM face_book WHERE account='zed'")
    assert not s.db.query("SELECT 1 FROM guard_passes WHERE account='zed'")


def test_外审1_1_第6轮_4_批准App申请建的同名账号_也不继承旧资料(站点):
    from nexwar_site.guardpass import GuardPasses
    s = 站点
    s.api.guard_passes = GuardPasses(s.db, now_ms=lambda: 5, faces=s.api.faces)
    alice = _登(s, "alice")
    _留下(s.db, s.api.faces, "wangxm", "face:6")    # 升级前删账号留下的
    s.api.guard_passes.seen("R1", "wangxm", how="face", score=0.9)
    code, d = s.req("POST", "/api/account-requests", {"name": "wangxm", "display": "王小明",
                                                      "password": "pass-word-123"})
    assert code == 200, d
    [r] = s.req("GET", "/api/account-requests", token=alice)[1]["requests"]
    code, d = s.req("POST", f"/api/account-requests/{r['id']}/approve",
                    {"confirm_password": PW}, token=alice)
    assert code == 200, d
    assert not s.db.query("SELECT 1 FROM face_book WHERE account='wangxm'")
    assert not s.db.query("SELECT 1 FROM guard_passes WHERE account='wangxm'")
    me = [0.0] * 128
    me[6] = 1.0
    assert s.api.faces.match(me) is None


def test_外审1_1_第6轮_4_启动时删掉账号已不在的人脸资料和经过记录(站点):
    from nexwar_site.guardpass import GuardPasses
    s = 站点
    gp = GuardPasses(s.db, now_ms=lambda: 5, faces=s.api.faces)
    s.api.faces.add_photo("gina", consent=True, jpeg_b64=_照("face:1"))
    _留下(s.db, s.api.faces, "ghost", "face:2")
    gp.seen("R1", "gina", how="face", score=0.9)
    gp.seen("R1", "ghost", how="face", score=0.9)
    assert s.api.faces.forget_orphans() == ["ghost"]
    assert gp.forget_orphans() == 1
    assert [r["account"] for r in s.db.query("SELECT account FROM face_book")] == ["gina"]
    assert [r["account"] for r in s.db.query("SELECT account FROM guard_passes")] == ["gina"]


def test_外审1_1_第22轮_1_照片还在传的时候撤销了_旧请求不能把登记写回来(站点):
    import json
    import socket
    import time as _t
    from urllib.parse import urlsplit
    s = 站点
    gina = _登(s, "gina")
    body = json.dumps({"consent": True, "jpeg_b64": _照("face:2")}).encode()
    u = urlsplit(s.api.url)
    c = socket.create_connection((u.hostname, u.port), timeout=10)
    c.sendall((f"POST /api/faces/me/photo HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {gina}\r\n"
               f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n").encode()
              + body[:10])                                 # 照片传了个头
    _t.sleep(0.3)
    code, d = s.req("POST", "/api/faces/me/remove", token=gina)    # 这时候撤销
    assert code in (200, 404), d
    c.sendall(body[10:])
    got = b""
    while b"\r\n\r\n" not in got or not got.rstrip().endswith(b"}"):
        chunk = c.recv(4096)
        if not chunk:
            break
        got += chunk
    c.close()
    assert got.startswith(b"HTTP/1.1 400"), got[:120]
    assert "撤销" in got.decode("utf-8", "replace")
    assert s.api.faces.view("gina")["photos"] == 0, "撤销以后不能被旧请求登记回来"
    me = [0.0] * 128
    me[2] = 1.0
    assert s.api.faces.match(me) is None


def test_外审1_1_第23轮_3_撤销时删经过记录出错_一起回滚_重试照样删干净(站点, monkeypatch):
    import sqlite3

    from nexwar_site.guardpass import GuardPasses
    s = 站点
    s.api.guard_passes = gp = GuardPasses(s.db, now_ms=lambda: 5, faces=s.api.faces)
    gina = _登(s, "gina")
    assert s.req("POST", "/api/faces/me/photo", {"consent": True, "jpeg_b64": _照("face:1")},
                 token=gina)[0] == 200
    assert gp.seen("R1", "gina", how="face", score=0.9) > 0
    real = gp.forget

    def 坏(account, c=None):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(gp, "forget", 坏)
    code, _ = s.req("POST", "/api/faces/me/remove", token=gina)
    assert code >= 500
    assert s.db.query("SELECT 1 FROM face_book WHERE account='gina'"), "一起回滚:不删一半"
    monkeypatch.setattr(gp, "forget", real)
    code, d = s.req("POST", "/api/faces/me/remove", token=gina)
    assert code == 200, d
    assert not s.db.query("SELECT 1 FROM face_book WHERE account='gina'")
    assert not s.db.query("SELECT 1 FROM guard_passes WHERE account='gina'")


def test_外审1_1_第23轮_3_人脸已经删了_经过记录还在的_再撤销一次照样删(站点):
    from nexwar_site.guardpass import GuardPasses
    s = 站点
    s.api.guard_passes = gp = GuardPasses(s.db, now_ms=lambda: 5, faces=s.api.faces)
    gina = _登(s, "gina")
    assert s.req("POST", "/api/faces/me/photo", {"consent": True, "jpeg_b64": _照("face:1")},
                 token=gina)[0] == 200
    assert gp.seen("R1", "gina", how="face", score=0.9) > 0
    with s.db.tx() as c:                                   # 以前版本删了一半留下的
        c.execute("DELETE FROM face_book WHERE account='gina'")
    code, d = s.req("POST", "/api/faces/me/remove", token=gina)
    assert code == 200, d
    assert not s.db.query("SELECT 1 FROM guard_passes WHERE account='gina'")


def _删经过记录会坏(s, on: bool) -> None:
    with s.db.tx() as c:
        if on:
            c.execute("CREATE TRIGGER t24 BEFORE DELETE ON guard_passes "
                      "BEGIN SELECT RAISE(ABORT, 'database is locked'); END")
        else:
            c.execute("DROP TRIGGER t24")


def test_外审1_1_第24轮_3_建同名账号时清旧资料出错_账号也不建_重试照样建(站点):
    from nexwar_site.guardpass import GuardPasses
    s = 站点
    s.api.guard_passes = GuardPasses(s.db, now_ms=lambda: 5, faces=s.api.faces)
    alice = _登(s, "alice")
    _留下(s.db, s.api.faces, "zed", "face:6")      # 前人留下的
    s.api.guard_passes.seen("R1", "zed", how="face", score=0.9)
    _删经过记录会坏(s, True)
    code, _ = s.req("POST", "/api/accounts", {"name": "zed", "password": PW, "role": "guard"},
                    token=alice)
    assert code >= 500
    assert s.req("POST", "/api/login", {"name": "zed", "password": PW})[0] != 200, \
        "清旧资料没成:新账号也没建,不能登录继承前人的记录"
    _删经过记录会坏(s, False)
    code, d = s.req("POST", "/api/accounts", {"name": "zed", "password": PW, "role": "guard"},
                    token=alice)
    assert code == 200, d
    assert not s.db.query("SELECT 1 FROM face_book WHERE account='zed'")
    assert not s.db.query("SELECT 1 FROM guard_passes WHERE account='zed'")
    me = [0.0] * 128
    me[6] = 1.0
    assert s.api.faces.match(me) is None


def test_外审1_1_第24轮_3_删账号时删资料出错_账号也不删_重试照样删干净(站点):
    from nexwar_site.guardpass import GuardPasses
    s = 站点
    s.api.guard_passes = GuardPasses(s.db, now_ms=lambda: 5, faces=s.api.faces)
    gina, alice = _登(s, "gina"), _登(s, "alice")
    assert s.req("POST", "/api/faces/me/photo", {"consent": True, "jpeg_b64": _照("face:1")},
                 token=gina)[0] == 200
    assert s.api.guard_passes.seen("R1", "gina", how="face", score=0.9) > 0
    _删经过记录会坏(s, True)
    code, _ = s.req("POST", "/api/accounts/gina/remove", token=alice)
    assert code >= 500
    assert s.db.query("SELECT 1 FROM accounts WHERE name='gina'"), "一起回滚:账号还在"
    assert s.db.query("SELECT 1 FROM face_book WHERE account='gina'")
    _删经过记录会坏(s, False)
    code, d = s.req("POST", "/api/accounts/gina/remove", token=alice)
    assert code == 200, d
    assert not s.db.query("SELECT 1 FROM face_book WHERE account='gina'")
    assert not s.db.query("SELECT 1 FROM guard_passes WHERE account='gina'")


@pytest.mark.parametrize("又建", [False, True])
def test_外审1_1_第25轮_1_登记途中账号被删_或删了又建同名的_照片不存(tmp_path, 又建):
    """删号事务先提交、撤销代次后加:中间这一下旧请求的照片会写给已经没有的人(或同名的新人)。"""
    from nexwar_site.accounts import Accounts
    db = SiteDB(tmp_path / "site.db")
    db.sealbox = SealBox(load_or_create_key(tmp_path / "keys" / "secrets.key"))
    acc = Accounts(db, now_ms=lambda: 1_000)
    acc.add("gina", "Abcd1234!xyz", role="guard")

    class 途中删号(假引擎):
        def features(self, data):
            acc.remove("gina")                    # 照片算特征值的时候账号没了(代次还没加)
            if 又建:
                acc.add("gina", "Abcd1234!xyz", role="guard")
            return super().features(data)
    book = FaceBook(db, now_ms=lambda: 1_000, engine=途中删号())
    with pytest.raises(FaceError, match="账号被删"):
        book.add_photo("gina", consent=True, jpeg_b64=_照("face:2"))
    assert not db.query("SELECT 1 FROM face_book WHERE account='gina'")
    me = [0.0] * 128
    me[2] = 1.0
    assert book.match(me) is None
    db.close()
