"""定位实施 Phase 4:候选位姿的**独立核对**(设计 V0.2.1 §2.1 第 2 种、§5 第 4 条、§7.4)。

人在图上点的位置只是**先验**(在哪儿、多大范围里找),不是证据。定位器在先验范围里收敛出候选之后,
要有独立的绝对位置证据才提交。这里的生产实现用代理自己的点云套图(:mod:`nexwar_agent.globalloc`,
感知「墙」那一层 + 地图占据栅格):

1. **Q 类**:候选处的贴合度 ≥ :data:`~nexwar_agent.globalloc.TRUST_FIT`;
2. **O 类(此处独一无二)**:全图搜索(不只先验范围 —— §7.4 第 7 条「人为缩小范围不消除原有歧义」),
   离候选 :data:`~nexwar_agent.globalloc.RIVAL_FAR_M` 以外没有贴合度差不到
   :data:`~nexwar_agent.globalloc.RIVAL_GAP` 的另一处;图上最像的那处不能比候选明显更像;
3. **搜索充分**(§7.4 第 5 条,在线能判的那几条):搜索没出错、没截断;前 K 名都比候选差够多
   (第 K 名还没拉开就说明 K 不够,不能排除别处)。

任一不满足 → 不提交,原因给人看(说不准 / 两处都像 / 没有点云),运行时过一会儿换一份点云再核。
**没有能核的手段**(感知没点云、地图没占据栅格)→ 核不了 = 不提交,请现场人员 —— 不会因为核不了就放行。

已知局限(写进关闭记录):2D 套图跟 3D 匹配用的是同一台雷达(§2.2「不独立」),共因(地图旧、外参错)
会让两者一起错;地图辨识度图层(O 类的离线那一半)还没有,这里只靠这一次的全图搜索;门槛都是
**暂定**、未标定(H1 的数据定)。

测试替身:``tests/conftest.py`` 把 :data:`PRODUCTION` 换成「一律核过」的那一份(测导航、任务这些
许可之上的行为);测核对本身的用例换回这一份。生产代码里没有能换它的配置。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

#: 没核过之后隔多久再核(秒;换一份点云)。
VERIFY_RETRY_S = 3.0


@dataclass(frozen=True)
class Verification:
    """核对结论。``ok`` 核过;``ambiguous`` 图上另有一处同样像(继续消歧,不是「错了」);``why`` 给人看;
    ``detail`` 记诊断(贴合度、竞争的候选、搜索覆盖)。"""
    ok: bool
    why: str
    ambiguous: bool = False
    detail: dict[str, Any] = field(default_factory=dict)


class GlobalLocVerifier:
    """生产实现:代理的点云套图(见模块说明)。"""

    def __init__(self, rt: Any) -> None:
        self.rt = rt

    async def verify(self, pose: tuple[float, float, float]) -> Verification:
        from nexwar_agent import globalloc as G
        from nexwar_agent.globalloc import GlobalLocError

        gl = getattr(self.rt, "globalloc", None)
        if gl is None or not gl.ready:
            return Verification(False, "没有独立核对的手段(地图没有占据栅格、或没装点云套图):"
                                       "人给的位置只当先验,不提交;请现场人员确认")
        try:
            ref = gl.scan_ref()
            pts = gl.scan()
            fit = (await gl.fits(pts, [pose]))[0]
            cands = await gl.locate(pts)
        except GlobalLocError as exc:
            return Verification(False, f"核不了:{exc}")
        if not gl.still_valid(ref):
            return Verification(False, "核的时候机器人动过:换一份点云再核")
        detail: dict[str, Any] = {"fit": round(fit, 3), "k": len(cands),
                                  "top": [c.to_wire() for c in cands[:G.TOP_K]]}
        if fit < G.TRUST_FIT:
            return Verification(False, f"点云套图:候选处贴合度 {fit:.2f}(要 {G.TRUST_FIT:g} 以上)",
                                detail=detail)

        def far(c: Any) -> bool:
            """另一个假设:位置差 NMS_M 以上,或者朝向差 NMS_DEG 以上(对称的房间转 180° 也像)。"""
            return (math.hypot(c.x - pose[0], c.y - pose[1]) >= G.NMS_M
                    or abs(math.remainder(c.yaw - pose[2], 2 * math.pi))
                    >= math.radians(G.NMS_DEG))

        better = [c for c in cands if far(c) and c.fit - fit >= G.WRONG_GAP]
        if better:
            b = better[0]
            return Verification(False, f"点云套图:图上 ({b.x:.1f}, {b.y:.1f}) 比候选更像"
                                       f"({b.fit:.2f} 对 {fit:.2f}):候选多半错了",
                                detail=detail)
        rivals = [c for c in cands if far(c) and fit - c.fit < G.RIVAL_GAP]
        if rivals:
            r = rivals[0]
            detail["rivals"] = [c.to_wire() for c in rivals]
            return Verification(False, f"图上 ({r.x:.1f}, {r.y:.1f}) 也一样像({r.fit:.2f} 对 "
                                       f"{fit:.2f}):两处说不准,继续消歧(或请现场人员确认)",
                                ambiguous=True, detail=detail)
        if len(cands) >= G.TOP_K and fit - cands[-1].fit < G.RIVAL_GAP:
            return Verification(False, f"搜索不充分:前 {G.TOP_K} 名都没跟候选拉开,排除不了别处",
                                ambiguous=True, detail=detail)
        return Verification(True, f"点云套图:候选处贴合度 {fit:.2f},全图没有别处同样像",
                            detail=detail)


#: 生产用的那一份(测试替身见模块说明)。
PRODUCTION: Any = GlobalLocVerifier
