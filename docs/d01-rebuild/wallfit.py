import sys, numpy as np
sys.argv_ = sys.argv
exec(open(sys.argv[0].replace("wallfit", "wallcmp")).read().split("A, B = load")[0])
A, B = load(sys.argv[1]), load(sys.argv[2])
occ, res, org = A
dt = ndimage.distance_transform_edt(~occ) * res; h = occ.shape[0]
P = pts(*B); P = P[::3]
def score(dx, dy, th):
    c, s = np.cos(th), np.sin(th); q = P @ np.array([[c, s], [-s, c]]) + [dx, dy]
    cc = ((q[:, 0] - org[0]) / res).astype(int); rr = (h - 1 - (q[:, 1] - org[1]) / res).astype(int)
    ok = (rr >= 0) & (rr < h) & (cc >= 0) & (cc < occ.shape[1])
    d = np.full(len(q), 9.0); d[ok] = dt[rr[ok], cc[ok]]
    return (d <= .2).mean(), d
best = (score(0, 0, 0)[0], 0, 0, 0)
for th in np.radians(np.arange(-3, 3.01, .5)):
    for dx in np.arange(-2, 2.01, .1):
        for dy in np.arange(-2, 2.01, .1):
            s = score(dx, dy, th)[0]
            if s > best[0]: best = (s, dx, dy, th)
s0, bx, by, bt = best
for th in bt + np.radians(np.arange(-.5, .51, .1)):
    for dx in bx + np.arange(-.1, .11, .02):
        for dy in by + np.arange(-.1, .11, .02):
            s = score(dx, dy, th)[0]
            if s > best[0]: best = (s, dx, dy, th)
s, dx, dy, th = best; _, d = score(dx, dy, th)
print(f"不动 ≤0.2m {100*score(0,0,0)[0]:.1f}% → 最佳刚体 dx {dx:.2f} dy {dy:.2f} 转 {np.degrees(th):.2f}°: ≤0.2m {100*s:.1f}% ≤0.5m {100*(d<=.5).mean():.1f}% p50 {np.median(d):.2f} p95 {np.percentile(d,95):.2f}")
