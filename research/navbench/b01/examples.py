#!/usr/bin/env python3
"""E-B01-BAND-01: print scene context for given bag-relative times (research only).
ASCII of the latest perception grid (body frame; up = ahead): '#' blocked, '.' seen free,
'?' unknown, 's' suspect, 'B' body rectangle (+margin); plus the tick row's verdicts."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import numpy as np

HL, HW = 0.93 / 2 + 0.05, 0.48 / 2 + 0.05


def render(occ, known, sus, n, res, half_m=2.5) -> str:
    c = (np.arange(n) - n / 2 + 0.5) * res
    rows = [r for r in range(n) if abs(c[r]) <= half_m]
    cols = [k for k in range(n) if abs(c[k]) <= half_m]
    out = []
    for r in reversed(rows):                  # +x (ahead) on top
        line = ""
        for k in reversed(cols):              # +y (left) on the left
            if abs(c[r]) <= HL and abs(c[k]) <= HW:
                ch = "B"
            elif occ[r, k]:
                ch = "#"
            elif sus[r, k]:
                ch = "s"
            elif known[r, k]:
                ch = "."
            else:
                ch = "?"
            line += ch
        out.append(f"{c[r]:+.2f} {line}")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("times", nargs="+", type=float)
    ap.add_argument("--cols", default="cmd,odo,F06,TL05,R02")
    a = ap.parse_args()
    z = np.load(a.run / "grids.npz")
    n, res = int(z["size"]), float(z["res"])
    rows = list(csv.DictReader((a.run / "ticks.csv").open()))
    tr = np.array([float(r["t_rel"]) for r in rows])
    for t in a.times:
        i = int(np.searchsorted(z["t"], t, side="right")) - 1
        occ = np.unpackbits(z["occ"][i])[:n * n].reshape(n, n)
        known = np.unpackbits(z["known"][i])[:n * n].reshape(n, n)
        sus = np.unpackbits(z["sus"][i])[:n * n].reshape(n, n)
        r = rows[int(np.argmin(np.abs(tr - t)))]
        print(f"=== t_rel={t}  grid t={z['t'][i]:.2f} rear={bool(z['rear'][i])} check={z['check'][i]}")
        print(f"odom v={r['v_meas']} w={r['w_meas']} man={r['man_odo']} cmd=({r.get('cmd_vx')},{r.get('cmd_wz')})"
              f" known_frac={r['known_frac']} nfr={r['nfr_legacy']}/{r['nfr_strict']}/{r['nfr_sealed']}")
        for c in a.cols.split(","):
            if f"{c}.legacy" not in r:
                continue
            print(f"  {c:5s} " + "  ".join(
                f"{p}={r[f'{c}.{p}']}(unk {r[f'{c}.{p}.unk']}, band {r[f'{c}.{p}.band']}, where {r[f'{c}.{p}.where'] or '-'})"
                for p in ("legacy", "strict", "sealed")))
        print(render(occ, known, sus, n, res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
