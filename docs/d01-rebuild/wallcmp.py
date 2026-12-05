"""两张栅格图的墙点距离:A 的每个占用格到 B 最近占用格的距离(世界坐标,按各自 yaml 的原点)。"""
import sys, yaml, numpy as np
from pathlib import Path
from scipy import ndimage
def load(d):
    y = yaml.safe_load((Path(d) / "floor.yaml").read_text())
    from PIL import Image
    im = np.array(Image.open(Path(d) / y["image"]))
    occ = im < 50
    return occ, y["resolution"], y["origin"]
def pts(occ, res, org):
    r, c = np.nonzero(occ); h = occ.shape[0]
    return np.c_[org[0] + (c + .5) * res, org[1] + (h - r - .5) * res]
def d2(a, b):
    occ, res, org = b
    dt = ndimage.distance_transform_edt(~occ) * res
    p = pts(*a); h = occ.shape[0]
    c = ((p[:, 0] - org[0]) / res).astype(int); r = (h - 1 - (p[:, 1] - org[1]) / res).astype(int)
    ok = (r >= 0) & (r < h) & (c >= 0) & (c < occ.shape[1])
    d = np.full(len(p), np.inf); d[ok] = dt[r[ok], c[ok]]
    return d
A, B = load(sys.argv[1]), load(sys.argv[2])
print("占用格 旧/新", A[0].sum(), B[0].sum())
for n, x, y in (("旧→新", A, B), ("新→旧", B, A)):
    d = d2(x, y); f = d[np.isfinite(d)]
    print(n, f"≤0.2m {100*(f<=.2).mean():.1f}%  ≤0.5m {100*(f<=.5).mean():.1f}%  p50 {np.percentile(f,50):.2f}  p95 {np.percentile(f,95):.2f}  max {f.max():.2f}  出界 {(~np.isfinite(d)).sum()}")
