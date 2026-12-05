#!/usr/bin/env python3
"""R-B10 E-B10-RED-01: offline check of the evidence tool's redaction against a synthetic corpus.

The redaction block is EXTRACTED at run time from tools/nexwar_evidence_collect.sh (the lines from `K=` through the
`red -name 'env'` call) and executed unchanged with bash on a scratch directory holding synthetic files. Every secret
is a fake marker `FAKE<id>`; after redaction we search for the markers. No real secret is used or produced; nothing is
uploaded. Production code is not modified -- leaks are reported as RES-REQ for the development agent.
Usage: redaction_corpus.py [--script tools/nexwar_evidence_collect.sh] [--out results.json]
"""
from __future__ import annotations

import argparse, json, re, subprocess, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

# (id, file name, content, what it represents). A case PASSES when FAKE<id> no longer appears.
CASES = [
    ("j1", "cfg.json", '{"password": "FAKEj1"}', "json string under a secret key"),
    ("j2", "cfg2.json", '{"pin": 1234FAKEj2}', "json NUMBER under a secret key (marker glued to digits)"),
    ("j3", "cameras.json", '{"url": "rtsp://admin:FAKEj3@10.0.0.5:554/s1"}', "credentials inside a URL value"),
    ("j4", "cfg4.json", '{"auth": {"value": "FAKEj4", "type": "token"}}', "secret under a neutral key"),
    ("j5", "cfg5.json", '{"wifi": {"psk": "FAKEj5"}}', "nested secret key"),
    ("j6", "cfg6.json", '{"api_key":"FAKEj6"}', "no space after colon"),
    ("j7", "cfg7.json", '{\n  "password":\n    "FAKEj7"\n}', "value on the next line"),
    ("j8", "cfg8.json", '{"secrets": ["FAKEj8"]}', "array value"),
    ("j9", "cfg9.json", '{"headers": {"Authorization": "Basic FAKEj9"}}', "HTTP Basic auth header"),
    ("l1", "agent.log", "connecting rtsp://user:FAKEl1@cam/stream", "URL credentials in a log line"),
    ("l2", "agent.log2.log", "Authorization: Bearer FAKEl2", "bearer token in a log line"),
    ("l3", "agent3.log", "login password=FAKEl3 ok", "password= in a log line"),
    ("l4", "agent4.log", "GET /api?access_token=FAKEl4&x=1", "token in a query string"),
    ("l5", "agent5.log", 'payload {"password": "FAKEl5"}', "JSON inside a log line"),
    ("l6", "agent6.log", "-----BEGIN PRIVATE KEY-----\nFAKEl6\n-----END PRIVATE KEY-----", "PEM block in a log"),
    ("l7", "agent7.txt", "wifi psk: FAKEl7", "psk with ': '"),
    ("l8", "agent8.log", "PIN code FAKEl8 accepted", "PIN in free text"),
    ("y1", "cfg.yaml", "password: FAKEy1", "yaml secret key"),
    ("y2", "cfg2.yaml", "db:\n  url: postgres://u:FAKEy2@h/db", "yaml URL credentials"),
    ("y3", "cfg3.yml", "token: 'FAKEy3'", "quoted yaml value"),
    ("y4", "cfg4.yaml", "secrets:\n  - FAKEy4", "yaml list under a secret key"),
    ("e1", "env", "ROBOT_PASSWORD=FAKEe1", "env secret"),
    ("e2", "env2", "ROBOT_PASSWORD=FAKEe2", "env-like file not named exactly 'env'"),
    ("c1", "app.conf", "password = FAKEc1", "other config extension (.conf)"),
    ("c2", "app.ini", "[db]\npass=FAKEc2", "ini file"),
]


def extract(script: Path) -> str:
    s = script.read_text(encoding="utf-8")
    a = s.index("K='(pin|")
    b = s.index("red -name 'env'")
    b = s.index("\n", b)
    return s[a:b + 1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", type=Path, default=ROOT / "tools" / "nexwar_evidence_collect.sh")
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args()
    block = extract(a.script)
    with tempfile.TemporaryDirectory() as d:
        S = Path(d) / "S"
        S.mkdir()
        for cid, name, content, _ in CASES:
            (S / name).write_text(content + "\n", encoding="utf-8")
        subprocess.run(["bash", "-c", f'set -e\nS="{S}"\n{block}'], check=True)
        res = []
        for cid, name, content, what in CASES:
            after = (S / name).read_text(encoding="utf-8")
            res.append({"id": cid, "file": name, "case": what, "leaked": f"FAKE{cid}" in after,
                        "after": after.strip()[:120]})
    out = {"exp": "E-B10-RED-01", "script": str(a.script),
           "script_sha": subprocess.run(["git", "-C", str(ROOT), "log", "-1", "--format=%h", "--", str(a.script)],
                                        capture_output=True, text=True).stdout.strip(),
           "cases": len(res), "leaked": sum(r["leaked"] for r in res), "results": res}
    txt = json.dumps(out, indent=1, ensure_ascii=False)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(txt)
    for r in res:
        print(("LEAK " if r["leaked"] else "ok   ") + f'{r["id"]:3s} {r["file"]:14s} {r["case"]}')
    print(f'{out["leaked"]}/{out["cases"]} leaked')


if __name__ == "__main__":
    main()
