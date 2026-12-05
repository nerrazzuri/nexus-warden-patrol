#!/usr/bin/env python3
"""E-P0-GLOC deliverable 4 (real data): distinctiveness classes of the REAL queries along each route, drawn on the
production floor map. Input: evaluate.py rows_eval.jsonl. Run with the system matplotlib:
  PYTHONNOUSERSITE=1 /usr/bin/python3 plot_probes.py EVAL_DIR SITE=MAPDIR [SITE=MAPDIR ...]
"""
import json, sys
from collections import Counter
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

COL = {"A": "#1b9e77", "B": "#d95f02", "C": "#9a9a9a", "D": "#7570b3", "?": "#000000"}
LAB = {"A": "A 2D ambiguous, 3D distinct", "B": "B ambiguous in 2D and 3D", "C": "C distinct in both",
       "D": "D 3D ambiguous only", "?": "? no probe"}


def load_pgm(p):
    with open(p, "rb") as f:
        assert f.readline().strip() == b"P5"
        line = f.readline()
        while line.startswith(b"#"):
            line = f.readline()
        w, h = map(int, line.split())
        mx = int(f.readline())
        return np.frombuffer(f.read(), dtype=np.uint8 if mx < 256 else ">u2").reshape(h, w)


def main():
    ev = Path(sys.argv[1])
    rows = [json.loads(x) for x in open(ev / "rows_eval.jsonl")]
    for arg in sys.argv[2:]:
        site, mdir = arg.split("=", 1)
        mdir = Path(mdir)
        R = [r for r in rows if r["site"] == site and r["form"] == "L"]
        if not R:
            continue
        img = load_pgm(mdir / "floor.pgm")
        y = {k.strip(): v.strip() for k, v in (l.split(":", 1) for l in open(mdir / "floor.yaml") if ":" in l)}
        res = float(y["resolution"])
        org = [float(v) for v in y["origin"].strip("[] ").split(",")[:2]]
        h, w = img.shape
        fig, ax = plt.subplots(figsize=(10, max(4, 10 * h / w)))
        ax.imshow(img[::-1], origin="lower", cmap="gray", extent=[org[0], org[0] + w * res, org[1], org[1] + h * res])
        cnt = Counter(r["cat"] for r in R)
        for k in "CDBA?":
            P = np.array([r["ref2d"][:2] for r in R if r["cat"] == k])
            if len(P):
                ax.scatter(P[:, 0], P[:, 1], s=30, c=COL[k], edgecolors="k", linewidths=0.3,
                           label=f"{LAB[k]} ({cnt[k]})")
        xs = np.array([r["ref2d"][0] for r in R]); ys = np.array([r["ref2d"][1] for r in R])
        pad = 15
        ax.set_xlim(xs.min() - pad, xs.max() + pad); ax.set_ylim(ys.min() - pad, ys.max() + pad)
        ax.set_aspect("equal")
        ax.legend(loc="best", fontsize=8)
        ax.set_title(f"{site}: query distinctiveness (L = 3 s local map; r2 = production 2D rival/true, "
                     f"r3 = 3D inlier rival/true, threshold 0.9)", fontsize=9)
        fig.savefig(ev / f"probes_{site}.png", dpi=110, bbox_inches="tight")
        plt.close(fig)
        print(site, dict(cnt))


if __name__ == "__main__":
    main()
