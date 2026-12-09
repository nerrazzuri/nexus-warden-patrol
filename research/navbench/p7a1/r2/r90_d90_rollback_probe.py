#!/usr/bin/env python3
"""R90 round 2: D90 safety-floor rollback probe (dev 11c42a75), SYN, temp dirs only.
Case: r1 (seq 1, contract 5) installed and confirmed, then r2 (seq 2, contract 5) installed and confirmed
(floor min_seq = 2).  The current slot's files AND manifest are then replaced by r1's validly-signed manifest and
files (bypassing the deployer: what a slot restore from an old image / backup would do).  D90's own rule says
'序号不倒退'; required: boot_check refuses autonomy.  Also records which runtime switches are covered by the manifest.
Usage: PYTHONPATH=<dev>/packages/contract/src python -B r90_d90_rollback_probe.py OUT.json"""
import json, shutil, sys, tempfile
from pathlib import Path

from nexwar_contract import ed25519
from nexwar_contract.safety_floor import Deployer, FloorStore, ReleaseManifest, boot_check, file_digest, site_admits

NOW = 1_800_000_000.0


def rel(tmp, seed, rid, seq, contract, ver):
    src = tmp / f"src-{rid}"; src.mkdir()
    comps = {}
    for name in ("agent", "localizer"):
        f = src / f"{name}.bin"; f.write_text(f"{name} {ver}")
        comps[name] = {"version": ver, "file": f.name, "sha256": file_digest(f)}
    return ReleaseManifest(rid, seq, contract, comps, {}, NOW + 86400).signed(seed), src


def main(out):
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d); seed = ed25519.new_seed()
        dep = Deployer(tmp / "dep", ed25519.public_key(seed), FloorStore(tmp / "floor"), now=lambda: NOW)
        m1, s1 = rel(tmp, seed, "r1", 1, 5, "1.0"); m2, s2 = rel(tmp, seed, "r2", 2, 5, "2.0")
        assert dep.install(m1, s1, still=True) == ""; v1 = boot_check(dep, site_ledger=dep.floor.read()["ledger"])
        assert dep.install(m2, s2, still=True) == ""; v2 = boot_check(dep, site_ledger=dep.floor.read()["ledger"])
        cur = dep._slot(v2.slot)
        for c in m1.components.values():
            shutil.copy2(s1 / c["file"], cur / c["file"])
        m1.dump(cur / "manifest.json")
        f = dep.floor.read()
        v3 = boot_check(dep, site_ledger=f["ledger"])
        res = {"after_r2": {"autonomy": v2.autonomy, "release": v2.release},
               "floor": {k: f[k] for k in ("min_contract", "min_seq", "ledger")},
               "after_slot_restore_to_r1": {"autonomy": v3.autonomy, "release": v3.release,
                                            "reasons": list(v3.reasons)},
               "site_admits_r1": site_admits({"boot_check": v3.attestation()}, fleet_floor=5) or "admitted",
               "required": "autonomy False (seq 1 < min_seq 2)",
               "dev_meets": not v3.autonomy,
               "manifest_fields": sorted(m1.body().keys()),
               "runtime_switches_in_manifest": False}
    json.dump(res, open(out, "w"), ensure_ascii=False, indent=1); print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1])
