#!/usr/bin/env python3
"""E-B01-EXT-01 summary: paired extrinsic-perturbation sweep (same frames, same inserted objects; only the extrinsic
the methods see is perturbed, truth geometry is not). Reports, per method and perturbation, the change against the
unperturbed base in:
  - clean detection rate (frames where the cell was not already occupied before insertion) for box / low15 / person /
    hole at 1, 2, 3 m;
  - occupied cells within 3 m on UNMODIFIED frames (flagged-cell count; not a false-positive rate: no truth labels);
  - new occupied cells on synthetic ramps 5/10 deg (ramp-as-obstacle proxy; lower is better).
Usage: summarize_ext.py RUNS_DIR OUT_MD
"""
import json, sys
from pathlib import Path

OBJ = ("box", "low15", "person", "hole")
DIST = ("1.0", "2.0", "3.0")


def load(d):
    p = d / "seg.json"
    return json.loads(p.read_text()) if p.is_file() and "INCOMPLETE" not in d.name else None


def key(name):
    for ax in ("roll", "pitch", "yaw", "dx", "dy", "dz"):
        if name.startswith(ax):
            return (("roll", "pitch", "yaw", "dx", "dy", "dz").index(ax), abs(float(name[len(ax):])), float(name[len(ax):]))
    return (-1, 0, 0)


def main():
    root, out = Path(sys.argv[1]), Path(sys.argv[2])
    runs = {d.name: load(d) for d in root.iterdir() if d.is_dir()}
    runs = {k: v for k, v in runs.items() if v}
    base = runs.pop("base")
    seeds = sorted(n for n in runs if n.startswith("seed"))
    names = sorted((n for n in runs if not n.startswith("seed")), key=key)

    def floor(m, o, d):
        """noise floor: largest |change vs base| over the RANSAC-seed controls (None if no controls yet)"""
        if not seeds:
            return None
        return max(abs(runs[k]["detection"][m][o][d]["clean_rate"] - base["detection"][m][o][d]["clean_rate"]) for k in seeds)
    L = [f"# E-B01-EXT-01 外参扰动配对扫描汇总（自动生成：`research/navbench/b01/summarize_ext.py`）\n",
         f"- 录包 `{base['bag']}`，{base['frames_used']} 帧（步长 {base['stride']}），每组扰动用同一批帧、同一批插入物体。",
         "- 只扰动「方法看到的外参」，场景真值几何不变。角度单位为度，平移单位为米。",
         "- 「干净检出率」只统计插入前该格本来是空的帧。「未改动帧被标格数」不是误报率（没有真值标注）。",
         f"- 完成 {len(names)} 组扰动 + base；噪声底对照（外参不扰动、只换方法的 RANSAC 种子）{len(seeds)} 组：{', '.join(seeds) or '无'}。",
         "- 敏感度摘要里「超出噪声底」= 该格相对 base 的变化，比任何一个换种子对照的变化都大。\n"]
    for m in base["methods"]:
        L.append(f"## 方法 `{m}`\n")
        hdr = "| 扰动 | " + " | ".join(f"{o}@{d[0]}m" for o in OBJ for d in DIST) + " | 未改动帧被标格（均值） | ramp5 新增格 | ramp10 新增格 |"
        L.append(hdr)
        L.append("|" + "---|" * (2 + len(OBJ) * len(DIST) + 2))
        def row(nm, r, ref=None):
            cells = []
            for o in OBJ:
                for d in DIST:
                    v = r["detection"][m][o][d]["clean_rate"]
                    if ref is None:
                        cells.append(f"{v:.2f}")
                    else:
                        dv = v - ref["detection"][m][o][d]["clean_rate"]
                        cells.append(f"{v:.2f}" + (f" (**{dv:+.2f}**)" if abs(dv) >= 0.10 else (f" ({dv:+.2f})" if abs(dv) >= 0.03 else "")))
            oc = r["occupied_cells_within_3m_unmodified"][m]["mean"]
            r5 = r["terrain"][m]["ramp5"]["new_occ_cells_mean"]
            r10 = r["terrain"][m]["ramp10"]["new_occ_cells_mean"]
            if ref is None:
                extra = [f"{oc:.1f}", f"{r5:.1f}", f"{r10:.1f}"]
            else:
                b_oc = ref["occupied_cells_within_3m_unmodified"][m]["mean"]
                extra = [f"{oc:.1f} ({oc - b_oc:+.1f})",
                         f"{r5:.1f} ({r5 - ref['terrain'][m]['ramp5']['new_occ_cells_mean']:+.1f})",
                         f"{r10:.1f} ({r10 - ref['terrain'][m]['ramp10']['new_occ_cells_mean']:+.1f})"]
            L.append(f"| {nm} | " + " | ".join(cells + extra) + " |")
        row("base", base)
        for nm in seeds + names:
            row(nm, runs[nm], base)
        L.append("")
        # compact sensitivity: worst absolute change over all detection cells, and flagged-cell ratio
        L.append(f"### `{m}` 敏感度摘要（每组扰动：所有检出格里变化最大的一项；未改动帧被标格相对 base 的倍数）\n")
        L.append("| 扰动 | 检出率最大变化 | 出现在 | 该格噪声底 | 超出噪声底的格（变化） | 未改动帧被标格 / base |")
        L.append("|---|---|---|---|---|---|")
        for nm in seeds + names:
            r = runs[nm]
            worst, where, wf = 0.0, "", None
            over = []
            for o in OBJ:
                for d in DIST:
                    dv = r["detection"][m][o][d]["clean_rate"] - base["detection"][m][o][d]["clean_rate"]
                    f = floor(m, o, d)
                    if abs(dv) > abs(worst):
                        worst, where, wf = dv, f"{o}@{d[0]}m", f
                    if not nm.startswith("seed") and f is not None and abs(dv) > f + 1e-9 and abs(dv) >= 0.02:
                        over.append(f"{o}@{d[0]}m ({dv:+.2f})")
            ratio = r["occupied_cells_within_3m_unmodified"][m]["mean"] / max(1e-9, base["occupied_cells_within_3m_unmodified"][m]["mean"])
            fl = "—" if wf is None else f"{wf:.2f}"
            ov = "（对照组）" if nm.startswith("seed") else ("无" if seeds and not over else ("、".join(over) if over else "待对照"))
            L.append(f"| {nm} | {worst:+.2f} | {where or '—'} | {fl} | {ov} | {ratio:.2f}× |")
        L.append("")
    out.write_text("\n".join(L) + "\n")
    print(f"wrote {out} ({len(names)} perturbations)")


if __name__ == "__main__":
    main()
