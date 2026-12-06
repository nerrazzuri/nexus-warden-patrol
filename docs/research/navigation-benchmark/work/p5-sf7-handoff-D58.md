# SF7 Hand-off to D58: Original Synthetic Leak Samples and Old Tool Version (R59, Phase 5, 2026-12-06)

Status: research evidence hand-off only. This research run does **not** evaluate the new script; per the directive, "do not judge the new script by old results". All samples are fake markers (`FAKE<id>`). There are no real secrets, and nothing is uploaded.

## 1. Exact old tool version

| Item | Value |
|---|---|
| Script | `tools/nexwar_evidence_collect.sh` |
| Last commit touching it before the test | `f9559607` (2026-12-03 19:08 +0800) |
| Git blob | `aca1ed24046e02edcf065ed7032da49e775cabb3` (the same at research commits `f1ae94ed` and `9b6e95d0`) |
| sha256 | `75f2f37fbf61274abe5e9ddfe45f66e7bb6f8e7732d45f02256e6e9c6d4cf645` |
| Block under test | The redaction block, from `K='(pin\|pass\|...)'` (line 102) through the line holding `red -name 'env'` (line 108). It is extracted at run time and run unchanged with bash. |
| Note | `sf-list.md` §SF7 originally named `tools/nexwar_evidence.py` (RTSP password and PIN not redacted; a service reported as "complete" with zero logs). The 25 samples only test the redaction block of `nexwar_evidence_collect.sh`. The "complete with zero logs" false report is **not** in these 25 cases; it needs a separate test. |

## 2. Generator and results

- Generator: `research/navbench/b10/redaction_corpus.py` (research commit `f1ae94ed`).
- Run: `python research/navbench/b10/redaction_corpus.py --script <script under test> --out results.json`
  - It builds a temporary directory, runs the redaction block, then searches for the markers.
  - A sample PASSES only when its `FAKE<id>` marker is gone.
- Old result: `runs/navigation-benchmark/b10-red/results.json` (E-B10-RED-01), 25 samples, **15 leaked**.

## 3. The 25 samples (leak location = where the marker survived after redaction)

| ID | File | Form | Old result |
|---|---|---|---|
| j1 | cfg.json | JSON string under a secret key | redacted |
| j2 | cfg2.json | JSON **number** under a secret key | **leaked** |
| j3 | cameras.json | Credentials inside a URL value (`rtsp://user:pass@`) | **leaked** |
| j4 | cfg4.json | Secret under a neutral key (`auth.value`) | **leaked** |
| j5 | cfg5.json | Nested secret key (`wifi.psk`) | redacted |
| j6 | cfg6.json | No space after the colon | redacted |
| j7 | cfg7.json | Value on the next line | **leaked** |
| j8 | cfg8.json | **Array** value | **leaked** |
| j9 | cfg9.json | HTTP Basic auth header | **leaked** |
| l1 | agent.log | URL credentials in a log line | **leaked** |
| l2 | agent.log2.log | Bearer token in a log line | redacted |
| l3 | agent3.log | `password=` in a log line | redacted |
| l4 | agent4.log | `access_token=` in a query string | redacted |
| l5 | agent5.log | JSON inside a log line | **leaked** |
| l6 | agent6.log | **PEM** private-key block | **leaked** |
| l7 | agent7.txt | `psk: ` | redacted |
| l8 | agent8.log | PIN in **free text** | **leaked** |
| y1 | cfg.yaml | YAML secret key | redacted |
| y2 | cfg2.yaml | YAML URL credentials | **leaked** |
| y3 | cfg3.yml | Quoted YAML value | redacted |
| y4 | cfg4.yaml | YAML list under a secret key | **leaked** |
| e1 | env | env secret | redacted |
| e2 | env2 | env-like file **not named exactly `env`** | **leaked** |
| c1 | app.conf | `.conf` extension | **leaked** (not in the redaction scope) |
| c2 | app.ini | `.ini` | **leaked** (not in the redaction scope) |

## 4. Collection scope versus redaction scope (old script)

The redaction block only covers files matching these names:
- `*.log` and `*.txt`;
- `*.json`;
- `*.yaml` and `*.yml`;
- files named exactly `env`.

Files of any other type that land in the collection directory `$S` (for example `.conf`, `.ini`, `env2`, `metadata.yaml` is not affected) are not redacted at all.

D58 must re-check the scope against the **actual collection list** of the current script. The research run did not verify which file types the old script actually collects. These samples only show that the redaction would leak if such files were collected.

## 5. Not covered (residuals to state)

- Encoded forms (base64, URL-encoding).
- Binaries and archives.
- Database files (for example `site.db`; the `cameras.password` column).
- The "complete with zero logs" false report.
- Whether the error reports themselves leak secrets.

Universal redaction is not claimed.
