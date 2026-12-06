"""D56:给交接的每张图出完整文件清单(所有文件的 sha256 + 字节),和 D01 登记值、研究线清单对比。

用法:python3 manifest.py > manifest-20261206.json(只读,不改任何图)。"""
import hashlib
import json
import os
import re
import sys

RUNS = "/home/liang/Projects/D1_Max/d1max-patrol/runs"
FD = "/home/liang/nexwar-bags/2026-12-03/field-diag/maps"
MAPS = {
    "PLAZA-v1-old": f"{RUNS}/field-c40221/maps-build/plaza-c40221-v1",
    "PLAZA-v1-shm": f"{RUNS}/field-c40221/maps-build/plaza-c40221-v1-shm",
    "PLAZA-v2-old": f"{RUNS}/field-c40221/maps-build/plaza-c40221-v2",
    "PLAZA-v2-shm": f"{RUNS}/field-c40221/maps-build/plaza-c40221-v2-shm",
    "MALL3-old": f"{RUNS}/w70-dn/mall3",
    "MALL3-shm": f"{RUNS}/w70-dn/mall3-shm",
    "OFFICE1-old": f"{RUNS}/w70-dn/office1",
    "OFFICE1-shm": f"{RUNS}/w70-dn/office1-shm",
    "HALL-OUT-old(隔离)": f"{RUNS}/field-c40221/1127/maps/outdoor-lc",
    "HALL-OUT-shm(隔离)": f"{RUNS}/field-c40221/1127/maps/outdoor-lc-shm",
    "SD1202-1(POC 原图,冻结)": f"{FD}/20261202-1-dn1-dn1-dn1-dn1",
    "SD1203-1(POC 原图,冻结)": f"{FD}/20261203-1-dn1",
}


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for c in iter(lambda: fh.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def d01_registered(doc):
    out = {}
    for ln in open(doc, encoding="utf-8"):
        m = re.match(r"\| `([^`]+)` \| (\S+) \| `([0-9a-f]{64})` \|", ln)
        if m:
            out[(f"{RUNS}/{m.group(1)}", m.group(2))] = m.group(3)
    return out


def main():
    reg = d01_registered(sys.argv[1]) if len(sys.argv) > 1 else {}
    out = {}
    for name, d in MAPS.items():
        files = {}
        for root, _, fs in os.walk(d):
            for f in sorted(fs):
                p = os.path.join(root, f)
                files[os.path.relpath(p, d)] = {"sha256": sha(p), "bytes": os.path.getsize(p)}
        rows = sorted((k, v["sha256"], v["bytes"]) for k, v in files.items())
        digest = hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
        cmp = {f: ("SAME" if files.get(f, {}).get("sha256") == h else "DIFF")
               for (dd, f), h in reg.items() if dd == d}
        b = {}
        try:
            bj = json.load(open(os.path.join(d, "build.json")))
            b = {k: bj.get(k) for k in ("source", "builder", "frames_count", "prior_pack")}
            b["grid"] = {k: (bj.get("grid") or {}).get(k) for k in ("res", "size", "origin")}
            b["voxel_m"] = (bj.get("superlio_map") or {}).get("voxel_m")
        except (OSError, ValueError):
            b = {"error": "build.json 读不了"}
        out[name] = {"path": d, "manifest_digest": digest, "file_count": len(files),
                     "files": files, "d01_registered_check": cmp, "build": b}
    json.dump(out, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
