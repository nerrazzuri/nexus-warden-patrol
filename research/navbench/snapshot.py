#!/usr/bin/env python3
"""Record a reproducibility snapshot: source SHA, environment, map and dataset hashes.

Read-only on data. Maps: sha256 of every file in the map directory (they are small).
Bags: full hashing of 10-90 GB is not done; we hash metadata.yaml and record each file's
size and mtime, which is enough to detect a changed or replaced bag.
"""
import argparse, hashlib, json, os, platform, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
MANIFEST = os.path.join(REPO, "docs/research/navigation-benchmark/01-dataset-manifest.json")

USED_MAPS = {  # maps used by E-B02-AMB / DIST / E-B04-PLAN
    "SD1203": "/home/liang/nexwar-bags/2026-12-03/field-diag/maps/20261203-1-dn1",
    "MALL3": "/home/liang/Projects/D1_Max/d1max-patrol/runs/w70-dn/mall3",
    "OFFICE3": "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/site/maps/office-c40221/3",
    "HALL-OUT": "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/outdoor-lc",
    "HALL-IN": "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/1127/maps/indoor-lc",
    "PLAZA2": "/home/liang/Projects/D1_Max/d1max-patrol/runs/field-c40221/maps-build/plaza-c40221-v2",
}


def sha256(path, limit=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def git(*a):
    return subprocess.run(["git", "-C", REPO, *a], capture_output=True, text=True).stdout.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-map-file-mb", type=float, default=512)
    a = ap.parse_args()
    snap = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": {"head": git("rev-parse", "HEAD"), "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
                   "base_note": "61adc848 = origin/nav-localization-impl at 2026-12-05"},
        "env": {"python": sys.version.split()[0], "platform": platform.platform(),
                "ros_distro": os.environ.get("ROS_DISTRO", "(not sourced)"),
                "nav2_planner_pkg": subprocess.run(["bash", "-c", "dpkg-query -W -f='${Version}' ros-humble-nav2-planner 2>/dev/null"],
                                                   capture_output=True, text=True).stdout,
                "cpu": platform.processor() or platform.machine()},
        "maps": {}, "datasets": [],
    }
    for name, d in USED_MAPS.items():
        files = {}
        if os.path.isdir(d):
            for root, _, fs in os.walk(d):
                for fn in sorted(fs):
                    p = os.path.join(root, fn)
                    st = os.stat(p)
                    rel = os.path.relpath(p, d)
                    if st.st_size <= a.max_map_file_mb * (1 << 20):
                        files[rel] = {"size": st.st_size, "sha256": sha256(p)}
                    else:
                        files[rel] = {"size": st.st_size, "mtime": int(st.st_mtime), "sha256": "SKIPPED_LARGE"}
        snap["maps"][name] = {"path": d, "exists": os.path.isdir(d), "files": files}
    man = json.load(open(MANIFEST))
    for ds in man.get("datasets", []):
        p = ds.get("path")
        rec = {"path": p, "exists": bool(p) and os.path.exists(p)}
        if rec["exists"] and os.path.isdir(p):
            meta = os.path.join(p, "metadata.yaml")
            if os.path.exists(meta):
                rec["metadata_sha256"] = sha256(meta)
            rec["files"] = {fn: {"size": os.stat(os.path.join(p, fn)).st_size,
                                 "mtime": int(os.stat(os.path.join(p, fn)).st_mtime)}
                            for fn in sorted(os.listdir(p)) if os.path.isfile(os.path.join(p, fn))}
        snap["datasets"].append(rec)
    with open(a.out, "w") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    print(a.out, "maps", sum(len(m["files"]) for m in snap["maps"].values()), "datasets", len(snap["datasets"]))


if __name__ == "__main__":
    main()
