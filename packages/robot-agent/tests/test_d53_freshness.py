"""D53(开发第 5 阶段):定位证据新鲜度 —— T11 / T12 / T21 的反例,源端采样身份契约。

| 反例 | 期望 | 测试 |
|---|---|---|
| T21 同一雷达帧重复 / 缓存重发(时间戳是新的) | 丢掉,不进任何状态 | ``T21_同一雷达帧_*`` |
| T21 乱序(雷达帧序号往回) | 丢掉 | ``T21_乱序_*`` |
| T21 旧内容重新盖新时间戳(重放旧的源端身份) | 丢掉 | ``T21_旧内容盖新时间戳_*`` |
| T21 源重启 / 会话更换后旧会话迟到 | 丢掉 | ``T21_源会话换了_*`` |
| T21 钟回拨(时间戳往回跳,源端身份往前) | 照收(按钟被拨过从头算) | ``T21_钟回拨_*`` |
| T12 位姿在来、雷达帧不往前走(源冻结) | 帧全丢 → 过了新鲜期 + 推算上限就不可信 | ``T12_*`` |
| 静止时数值完全相同 | **不**当冻结(源端身份在往前走) | ``T12_静止_*`` |
| 老定位器 / 对不上雷达帧(没身份) | 照收,「新鲜度没证明」→ 生产许可不签 | ``源端身份_*``、``许可_*`` |
| T11 抱起来 / 翻倒(里程不变、定位器不跳) | 会话作废,旧锚连盘上的一起删,要重新核 | ``T11_*`` |

**限制(写进汇报)**:身份是定位器按时间把位姿对到它自己收到的雷达帧上**推出来**的(12-03 录包:
Super-LIO 位姿时间戳跟雷达帧差中位约 1 ms,不是同一个值;Super-LIO 不给序号和会话),这里的假
定位器直接给身份 —— **不证明真实 Super-LIO 链路能给出身份**,那要回放实测(``slioloc.match_scan``
另有单测)。
"""
from __future__ import annotations

from pathlib import Path

import pytest
from test_loc_fatal import M, 台
from test_motion_permit import _台 as _许可台

from nexwar_agent import motion_permit
from nexwar_agent.bridge_localizer import DR_MAX_S, FRESH_S
from nexwar_contract.locbridge import Pose

_seq = [10_000]


class 源台(台):
    """带源端身份的假定位器:每帧一个新的雷达帧序号(可以手动指定)。"""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.epoch, self.n = "procA-1", 0

    def 帧(self, x, y, yaw=0.0, *, dt=0.1, jump=False, reloc_id=None, sigma=0.1, stamp=None,
          src=None, epoch=None, ident=True):
        self.c.t += dt
        if self.odometry:
            self.loc.update(self.odom, True)
        _seq[0] += 1
        if stamp is None:
            stamp = round(self.c.t * 1e9)
        if src is None:
            self.n += 1
            src = self.n
        kw = {"src_epoch": epoch or self.epoch, "src_seq": src} if ident else {}
        self.loc.on_pose(Pose(seq=_seq[0], stamp_ns=stamp, map_id=M[0], map_version=M[1],
                              x=x, y=y, yaw=yaw, sigma_xy=sigma, sigma_yaw=0.02,
                              source="scan_match", jump=jump, reloc_id=reloc_id, **kw))


async def _起(tmp_path, **kw):
    t = 源台(tmp_path, **kw)
    await t.起步()
    assert t.ok() and t.loc.freshness_why() == ""
    return t


# ------------------------------------------------------------ T21


async def test_T21_同一雷达帧_时间戳是新的_缓存重发_丢掉(tmp_path):
    t = await _起(tmp_path)
    last = t.n
    st0, d0 = t.loc._stamp, t.loc.src_dup_dropped
    for _ in range(5):
        t.帧(0.0, 0.0, src=last)                     # 新时间戳,同一雷达帧
    assert t.loc.src_dup_dropped == d0 + 5 and t.loc._stamp == st0, "不进任何状态"


async def test_T21_乱序_雷达帧序号往回_丢掉(tmp_path):
    t = await _起(tmp_path)
    d0 = t.loc.src_dup_dropped
    t.帧(0.0, 0.0, src=t.n - 3)
    assert t.loc.src_dup_dropped == d0 + 1


async def test_T21_旧内容盖新时间戳_重放旧的源端身份_丢掉(tmp_path):
    t = await _起(tmp_path)
    d0 = t.loc.src_dup_dropped
    for old in (1, 2, 3):                             # 早先的雷达帧、错的位置、新的时间戳
        t.帧(5.0, 5.0, src=old)
    assert t.loc.src_dup_dropped == d0 + 3 and t.ok(), "错的位置没进来"


async def test_T21_源会话换了_旧会话迟到的帧丢掉_新会话照收(tmp_path):
    t = await _起(tmp_path)
    old = t.epoch
    t.epoch, t.n = "procA-2", 0                        # 引擎重启
    t.帧(0.0, 0.0)
    s0 = t.loc.stale_dropped
    t.帧(9.0, 9.0, epoch=old, src=10_000)            # 旧会话迟到(序号再大也不收)
    assert t.loc.stale_dropped == s0 + 1
    t.帧(0.0, 0.0)
    assert t.loc.freshness_why() == ""


async def test_T21_定位器换进程_新会话序号从1起_照收(tmp_path):
    t = await _起(tmp_path)
    t.epoch, t.n = "procB-1", 0
    st0 = t.loc._stamp
    t.帧(0.0, 0.0)
    assert t.loc._stamp > st0, "新会话第一帧序号 1 也收(不跟旧会话比)"


async def test_T21_钟回拨_源端身份往前_照收(tmp_path):
    t = await _起(tmp_path)
    back = round((t.c.t - 30.0) * 1e9)                 # 时间戳往回跳 30 s
    t.帧(0.0, 0.0, stamp=back)
    assert t.loc._stamp == pytest.approx(back / 1e9), "按钟被拨过从头算,不当重复"


# ------------------------------------------------------------ T12


async def test_T12_位姿一直在来_雷达帧不往前走_过期不可信(tmp_path):
    t = await _起(tmp_path)
    frozen = t.n
    n = round((FRESH_S + DR_MAX_S) / 0.1) + 5
    for _ in range(n):
        t.帧(0.0, 0.0, src=frozen)
    assert not t.ok(), "源冻结:帧全丢,过了新鲜期和推算上限就不可信"
    assert t.loc.src_dup_dropped >= n


async def test_T12_静止_数值完全相同_源端身份往前走_不当冻结(tmp_path):
    t = await _起(tmp_path)
    for _ in range(round((FRESH_S + DR_MAX_S) / 0.1) + 5):
        t.帧(0.0, 0.0)
    assert t.ok(), t.why()


# ------------------------------------------------------------ 没有源端身份


async def test_源端身份_老定位器不带_照收_但新鲜度没证明(tmp_path):
    t = 源台(tmp_path)
    await t.就绪()
    req = await t.人给位置((0.0, 0.0, 0.0))
    t.帧(0.0, 0.0, jump=True, reloc_id=req, ident=False)
    t.稳(0.0, 0.0, ident=False)
    assert t.ok(), "行为照旧(兼容)"
    assert "没带源端身份" in t.loc.freshness_why()
    t.帧(0.0, 0.0)
    assert t.loc.freshness_why() == ""
    t.帧(0.0, 0.0, ident=False)
    assert t.loc.freshness_why(), "看的是最近一帧"


async def test_源端身份_还没收到过帧_没证明(tmp_path):
    t = 源台(tmp_path)
    await t.就绪()
    assert "还没收到" in t.loc.freshness_why()


def test_源端身份_契约_两个字段要么都给要么都不给():
    from nexwar_contract.locbridge import ContractError, encode, parse
    base = dict(seq=1, stamp_ns=1, map_id="a", map_version="1", x=0.0, y=0.0, yaw=0.0,
                sigma_xy=0.1, sigma_yaw=0.1, source="scan_match")
    with pytest.raises(ContractError):
        Pose(**base, src_epoch="e")
    with pytest.raises(ContractError):
        Pose(**base, src_seq=3)
    with pytest.raises(ContractError):
        Pose(**base, src_epoch="e", src_seq=0)
    with pytest.raises(ContractError):
        Pose(**base, src_epoch="", src_seq=1)
    p = Pose(**base, src_epoch="e-1", src_seq=7)
    assert parse(encode(p)) == p
    old = encode(Pose(**base))
    assert b"src_" not in old, "没有身份时不写出(老代理解析不了多出的字段)"


# ------------------------------------------------------------ 许可


def test_守卫_源码里生产要源端证明():
    import ast
    src = Path(motion_permit.__file__).read_text(encoding="utf-8")
    vals = [n.value.value for n in ast.walk(ast.parse(src))
            if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "REQUIRE_SRC_PROOF"
                                                 for t in n.targets)]
    assert vals == [True]


def test_许可_已标定但新鲜度没有源端证明_不签(monkeypatch):
    monkeypatch.setattr(motion_permit, "REQUIRE_SRC_PROOF", True)
    c, a, arb, iss = _许可台()
    a.freshness_why = lambda: "定位器这一帧没带源端身份"
    got = iss.tick(True)
    assert "源端证明" in got and arb.permit is None
    a.freshness_why = lambda: ""
    assert "源端证明" not in iss.tick(True)


def test_许可_旧会话旧数据不能续期(monkeypatch):
    """已签的许可:最近一帧换成没证明的(旧端 / 重复被丢后只剩旧帧)→ 下一拍撤销,不续期。"""
    monkeypatch.setattr(motion_permit, "REQUIRE_SRC_PROOF", True)
    c, a, arb, iss = _许可台()
    a.freshness_why = lambda: ""
    assert iss.tick(True) == "" and arb.permit is not None, "有证明:签了"
    a.freshness_why = lambda: "还没收到带源端身份的定位帧"
    assert "源端证明" in iss.tick(True) and arb.permit is None, "下一拍撤销,不续期"


# ------------------------------------------------------------ T11


async def test_T11_抱起来_里程不变_定位器不跳_会话作废_旧锚删掉(tmp_path):
    t = 源台(tmp_path, keep=True)
    await t.起步()
    assert t.loc.session is not None and (tmp_path / "loc_anchor.json").exists()
    t.loc.moved_unobserved("被抱起来")
    assert t.loc.session is None and not t.ok()
    assert not (tmp_path / "loc_anchor.json").exists(), "盘上的旧锚也不能再当证据"
    t.稳(0.0, 0.0)                                   # 定位器、里程照旧(没跳)
    assert not t.ok() and "能核绝对位置的锚" in t.why(), "要重新核对(人给位置 / 自动找位置)"
    t.loc = t._new("b2")                              # 重启也拿不回来
    await t.就绪()
    t.稳(0.0, 0.0)
    assert not t.ok()


def test_T11_运行时_受力判出抱起来_翻倒_调定位作废():
    from types import SimpleNamespace

    from nexwar_agent.force import Finding
    from nexwar_agent.runtime import AgentRuntime
    calls = []

    class 锚:
        def moved_unobserved(self, why):
            calls.append(why)
    rt = SimpleNamespace(parts=SimpleNamespace(nav=SimpleNamespace(anchor=锚())))
    for kind, want in (("lifted", "被抱起来"), ("flipped", "翻倒"), ("bump", None),
                       ("landed", None)):
        calls.clear()
        AgentRuntime._force_moved(rt, [Finding(kind, {})])
        assert calls == ([want] if want else [])


# ------------------------------------------------------------ T06(RTK 部分 BLOCKED:没接)


def _无里程帧(t, x, y, yaw=0.0, dt=0.1):
    """里程这一拍不来(时间错位:代理最近的里程样本离这帧越来越远)。"""
    t.c.t += dt
    _seq[0] += 1
    t.loc.on_pose(Pose(seq=_seq[0], stamp_ns=round(t.c.t * 1e9), map_id=M[0], map_version=M[1],
                       x=x, y=y, yaw=yaw, sigma_xy=0.1, sigma_yaw=0.02, source="scan_match",
                       src_epoch=t.epoch, src_seq=t.n + 1))
    t.n += 1


async def test_T06_对照_里程新鲜_定位器自己挪了_判对不上(tmp_path):
    """对照组:这套测法测得出冲突(里程原地、定位器挪 0.6 m)。"""
    t = await _起(tmp_path)
    for i in range(1, 13):
        t.帧(0.05 * i, 0.0)
    assert "位移差" in t.why(), t.why()


async def test_T06_里程时间错位_配不上_不拿来判冲突(tmp_path):
    t = await _起(tmp_path)
    for i in range(1, 13):                               # 里程停在 0.1 s 之前,越来越远
        _无里程帧(t, 0.05 * i, 0.0)
    assert t.loc._fix.odom is None, "超过配对容差:这帧不配里程"
    assert "位移差" not in t.why() and not t.loc._off_why, "配不上的里程不当冲突依据"


async def test_T06_里程质量不足_断段后跳了_跨段不比(tmp_path):
    t = await _起(tmp_path)
    t.loc.update(t.odom, False)                          # 里程说自己不可靠(断了)
    t.odom = (2.0, 0.0, 0.0)                             # 恢复后整体跳了 2 m(重置)
    for _ in range(12):
        t.帧(0.0, 0.0)
    assert "位移差" not in t.why() and not t.loc._off_why, "断段前后的里程不拿来比"


# ------------------------------------------------------------ T08 / T19 / C4:主动观测禁止(拒绝路径)


@pytest.fixture
async def 运行台(tmp_path, monkeypatch):
    from test_runtime_localizer import 台子

    from nexwar_agent import prior_verify
    from nexwar_agent.prior_verify import Verification
    calls = []

    class 一律说不准:
        def __init__(self, rt):
            pass

        async def verify(self, pose):
            calls.append(pose)
            return Verification(False, "两处都像(测试替身)", ambiguous=True)
    from nexwar_agent import bridge_localizer
    monkeypatch.setattr(prior_verify, "PRODUCTION", 一律说不准)
    monkeypatch.setattr(bridge_localizer, "OFFLINE_VERIFY", None)   # 只走运行时核对那一路
    t = await 台子().起(tmp_path)
    t.verify_calls = calls
    yield t
    await t.收()


async def test_C4_核对说不准_不靠运动去验证_派任务也不动(运行台):
    """主动观测(为了核位置而动)默认关、没实现:核不过就停着等人,不发任何运动。不是普通守卫测试
    —— 这里核的是「验证失败那条路上没有运动」。"""
    from test_relocalize import _goto
    from test_runtime_maps import _cmd
    t = 运行台
    await t.连()
    x, y, yaw = t.loc.truth()
    await t.rt._on_cmd(_cmd("relocalize", {"x": x, "y": y, "yaw": yaw}, "r-c4", t.c))
    await t.拍(40)
    assert t.verify_calls, "核对确实被调过"
    assert t.rt.parts.nav.anchor.session is None, "说不准:不提交会话"
    x0, y0 = t.dog.x, t.dog.y
    await t.rt._on_cmd(_goto(3.0, 0.0, "g1", t.c))
    await t.拍(30)
    assert abs(t.dog.x - x0) < 0.02 and abs(t.dog.y - y0) < 0.02, "不许为了验证而动"
    assert t.rt.arbiter.permit is None
