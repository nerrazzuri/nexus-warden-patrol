#!/usr/bin/env python3
"""R85 (Phase 7A.1) trigger self-check ONLY - no injection (owner approval pending).  Checks the R75 event trigger
(research/navbench/p7a/r75_trigger.py: K consecutive ticks of bench-executed velocity per motion class) on hand-built
tick sequences with known answers, incl. the cases that made R64 T8/T25 not count as in-motion (motion not started
yet; robot already paused).  Exit 0 = all as expected."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p7a"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "p6"))
import r75_trigger as T  # noqa: E402


def tk(vx, wz, src="ctl", n=1):
    """bench tick: executed ex, sent command, Nav2 raw sample; agent-own motion = sent differs from the Nav2 raw
    sample (r64_judge.src_of -> 'agent_or_capped')."""
    raw = [vx, wz, "nav2"] if src == "ctl" else [0.4, 0.0, "nav2"]
    return [{"ex": [vx, wz], "sent": [vx, wz], "raw": raw} for _ in range(n)]


def seq(*parts):
    out = []
    for p in parts:
        out += p
    return out


CASES = [
    ("still_whole_run", seq(tk(0, 0, n=50)), {}),
    ("forward_after_start", seq(tk(0, 0, n=10), tk(0.4, 0, n=20)), {"forward": 12}),
    ("forward_blip_2_ticks_no_fire", seq(tk(0, 0, n=5), tk(0.4, 0, n=2), tk(0, 0, n=5)), {}),
    ("paused_at_T25_no_fire_after", seq(tk(0.4, 0, n=5), tk(0, 0, n=40)), {"forward": 2}),
    ("reverse", seq(tk(0, 0, n=3), tk(-0.2, 0, n=5)), {"reverse": 5}),
    ("turn_in_place", seq(tk(0, 0.5, n=4)), {"turn": 2}),
    ("arc_is_forward_not_turn", seq(tk(0.3, 0.5, n=6)), {"forward": 2}),
    ("agent_retreat_is_recovery", seq(tk(0, 0, n=3), tk(-0.2, 0, src="agent", n=5)), {"reverse": 5, "recovery": 5}),
    ("nav2_reverse_not_recovery", seq(tk(-0.2, 0, n=5)), {"reverse": 2}),
    ("agent_rotate_is_recovery", seq(tk(0, 0.6, src="agent", n=4)), {"turn": 2, "recovery": 2}),
]


def main():
    ok_all = True
    for name, ticks, want in CASES:
        got = T.fire(ticks, 3)
        ok = got == want
        ok_all &= ok
        print(f"{'PASS' if ok else 'FAIL'} {name:32} want {want} got {got}")
    print("ALL PASS" if ok_all else "SELFTEST FAILED")
    print("note: on C arms the source comes from the agent log; the bench-only attribution cannot split guard capping")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
