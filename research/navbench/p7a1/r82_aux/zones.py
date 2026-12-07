import sys, json, base64, numpy as np
n, res = 80, 0.1
c = (np.arange(n) - n/2 + 0.5) * res
X, Y = np.meshgrid(c, c, indexing="ij")
HL, HW = 0.465, 0.24          # BODY_LEN/2, BODY_WID/2
hl, hw = HL + 0.05, HW + 0.05 # with margin (classify body filter)
Z = {
 "under_body(|x|<=.515,|y|<=.29)": (abs(X) <= hl) & (abs(Y) <= hw),
 "left_side_0-0.5m(|x|<=.515)": (abs(X) <= hl) & (Y > hw) & (Y <= hw + 0.5),
 "left_side_0.5-1.5m": (abs(X) <= hl) & (Y > hw + 0.5) & (Y <= hw + 1.5),
 "right_side_0-0.5m": (abs(X) <= hl) & (-Y > hw) & (-Y <= hw + 0.5),
 "right_side_0.5-1.5m": (abs(X) <= hl) & (-Y > hw + 0.5) & (-Y <= hw + 1.5),
 "front_0-0.5m_corridor(|y|<=.29)": (X > hl) & (X <= hl + 0.5) & (abs(Y) <= hw),
 "front_0-0.5m_flank(.29<|y|<=1)": (X > hl) & (X <= hl + 0.5) & (abs(Y) > hw) & (abs(Y) <= 1.0),
 "front_0.5-2m_corridor": (X > hl + 0.5) & (X <= hl + 2.0) & (abs(Y) <= hw),
 "front_0.5-2m_flank(.29<|y|<=1.5)": (X > hl + 0.5) & (X <= hl + 2.0) & (abs(Y) > hw) & (abs(Y) <= 1.5),
 "rear_0-0.5m_corridor": (-X > hl) & (-X <= hl + 0.5) & (abs(Y) <= hw),
 "rear_0-0.5m_flank": (-X > hl) & (-X <= hl + 0.5) & (abs(Y) > hw) & (abs(Y) <= 1.0),
 "rear_0.5-2m_corridor": (-X > hl + 0.5) & (-X <= hl + 2.0) & (abs(Y) <= hw),
 "rear_0.5-2m_flank": (-X > hl + 0.5) & (-X <= hl + 2.0) & (abs(Y) > hw) & (abs(Y) <= 1.5),
}
def unpack(a): return np.unpackbits(a, axis=-1)[..., :n*n].reshape(-1, n, n).astype(bool)
def report(name, known, occ=None):
    f = known.mean(axis=0)
    print(f"== {name}: frames={len(known)}")
    for k, m in Z.items():
        line = f"  {k:36s} cells={m.sum():4d} meanKnown={f[m].mean():.3f} cells>=0.9={int((f[m]>=0.9).sum()):4d} cells==0={int((f[m]==0).sum()):4d}"
        if occ is not None:
            line += f" meanOcc={occ.mean(axis=0)[m].mean():.3f}"
        print(line)
    return f
for p in sys.argv[1:]:
    if p.endswith(".json"):
        d = json.load(open(p)); raw = np.frombuffer(base64.b64decode(d["bits"]), np.uint8)
        m = np.unpackbits(raw)[:n*n].reshape(1, n, n).astype(bool)
        f = report(p + " (learned FOV mask, 1=visible>=90%)", m)
    else:
        z = np.load(p); k = unpack(z["known"]); o = unpack(z["occ"])
        f = report(p, k, o)
    # visible half-width per forward row (front), cells with freq>=0.9
    for xr in (0.55, 0.65, 0.75, 0.95, 1.05, 1.25, 1.55, 2.05, 2.45):
        for sgn, lab in ((1, "front"), (-1, "rear")):
            r = int(np.argmin(abs(c - sgn * xr)))
            row = f[r] >= 0.9
            ys = c[row]
            print(f"   {lab} x={sgn*xr:+.2f}: visible y range " + (f"{ys.min():+.2f}..{ys.max():+.2f} ({row.sum()} cells)" if row.any() else "none"))
    # side band: any cell with |x|<=0.515 and |y|>0.29 visible >=0.9 ?
    sb = (abs(X) <= hl) & (abs(Y) > hw) & (abs(Y) <= 2.0)
    print("   side band (|x|<=.515, .29<|y|<=2) cells>=0.9:", int((f[sb] >= 0.9).sum()), "of", int(sb.sum()), "; max freq", float(f[sb].max()))
