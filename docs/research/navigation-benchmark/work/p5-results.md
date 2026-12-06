# Phase 5 per-task working draft (2026-12-06)

Scope:
- Base: `research/navigation-benchmark@9b6e95d0`.
- Production modules are imported **read-only** from `packages/` in this worktree, the same blobs as dev `dc82efe8`.
  - `globalloc.py` `8d06b71d`, `prior_verify.py` `62ad0fc7`; `obstacles.py` / `slioloc.py` / `obsbridge.py` are identical on all three branches.
  - **Field build39 has no `prior_verify.py`**: `GlobalLocVerifier` is dev code that has not been deployed.
- Phase-1 rows and thresholds are frozen (τ 0.7, amb ≤ 0.9). They are used here only for historical regression and counterexamples; no threshold was tuned.
- Code is under `research/navbench/p5/`; outputs are under `runs/navigation-benchmark/p5/` (not in git); the ledger is `04-experiment-ledger.jsonl`.

## R51 False accepts, map coverage, and the reference itself

### R51.1 The maps the POC queries actually used (D56 receipt)

| Map version (research dir) | Manifest `map.json` sha256 prefix | 10 files vs. manifest | 10 files vs. site DB `maps.files` (same version) | `superlio_map.pcd` sha256 prefix |
|---|---|---|---|---|
| `20261203-1-dn1` | `adc712cbf494c1cd` | all match | **10/10 match** | `fdc2190fbf819bc7` |
| `20261202-1-dn1-dn1-dn1-dn1` | `2cd2ba80af69b096` | all match | **10/10 match** | `ee7ba71ee7bad0a4` |

- Source: `/home/liang/nexwar-bags/2026-12-03/field-diag/maps/`. The site DB is `site-export/site-copy.db`, opened read-only with `immutable=1`. The `cameras` table was not read.
- The research POC maps are byte-identical to the versions recorded in the site DB. What the site DB records is the version the server issued; the on-robot copy was not checked (that needs a robot connection, which was not made).
- **Map in use and time window** (`loc_episodes`, `pose_track`; seconds from bag start):
  - 0–≈1421 s: `20261203-1-dn1`.
  - ≈1425 s to the end: `20261202-1-dn1-dn1-dn1-dn1`.
  - Lost episodes: 122–264, 577–605, 618–1421, 1742–1821.
- Rigid transform between the two maps, T(03←02):
  - From the 11 windows valid in both references: (−7.85, −6.65, 90.3°).
  - Window spread: ±0.3 m, 89.8–91.9°.

### R51.2 Audit of the reference windows (`r51_refaudit.py`)

Structural weaknesses (phase-1 `ref_build.py`):

1. **Stationary windows**:
   - While the robot stands still, adjacent windows hold almost the same point cloud.
   - The "adjacent windows agree" condition is then satisfied automatically, so it is not independent evidence.
2. **KISS odometry jumps**:
   - A window that spans a jump stitches its local map from corrupted frames.
   - Its neighbours share the same corrupted frames, so the consistency check cannot catch it.

| Site | Windows | Valid | Ambiguous | Low inlier | Inconsistent | KISS jumps | Valid and spanning a jump | Valid and stationary |
|---|---|---|---|---|---|---|---|---|
| ROUTE2 | 27 | 27 | 0 | 0 | 0 | 0 | 0 | 4 |
| PATROL1 | 54 | 28 | 12 | 0 | 14 | 0 | 0 | 20 |
| PLAZAV4-plaza2 | 33 | 25 | 1 | 1 | 6 | 1 | 1 | 16 |
| PATROL3-1120 | 47 | 25 | 2 | 0 | 20 | 0 | 0 | 1 |
| NARROW-1120 | 71 | 31 | 18 | 2 | 20 | 3 | **2** | 5 |
| SD1203-POC | 279 | 117 | 93 | 42 | 27 | 52 | 0 | 84 |
| SD1203-POC-vs1202 | 279 | 28 | 144 | 71 | 36 | 19 | 0 | 15 |

**External check on the POC site**:
- Method: the production `pose_track` comes from build39 Super-LIO + MapFit, a different algorithm. Only rows outside lost episodes, within ±10 s, with no KISS jump in between and less than 0.3 m of movement are used. The other map is brought over with T(03←02). Production is **not truth either**; this measures agreement between two independent localisers.
- Results:

| Reference | Same map: valid windows ≤ 0.5 m | Cross-map: valid windows ≤ 1 m | Cross-map: valid windows > 2 m |
|---|---|---|---|
| SD1203 | 24/24 | 37/37 | 0 |
| SD1202 | 11/11 | 2/7 | **5/7 (31.5 m)** |

- The 5 SD1202 windows that are wrong by 31.5 m are windows 5, 6, 9, 10 and 11, at 45–90 s.
  - The robot was **completely still** during that time (KISS displacement ≈ 0).
  - This is the "stationary false valid" failure mode above.
  - Invalid windows (ambiguous / low inlier) disagree with production by 4–48 m in large numbers. That confirms the gate correctly flags them as unusable.

### R51.3 The four counterexamples, classified

| Case | Phase-1 label | Production pose | Classification | Basis |
|---|---|---|---|---|
| SD1203-POC-vs1202 q0 L (t = 37.8 s) | Far false accept, 8.9 m / 89° | On the SD1203 map at (−1.97, −5.82); in SD1202 coordinates ≈ (0.8, −5.9, −178°) | **Reference wrong + candidate wrong** (still a far false accept, actually **23.7 m**) | The reference window is a stationary false valid (31.5 m off). U3's best is 23.7 m from production. The correct pose (0.81, −5.62, −176°, inlier 0.615) **was recalled but ranked 4th**; U3 inlier 0.709 > τ 0.7, amb 0.896 < 0.9. The 12-02 map vs. the 12-03 start area (a scene change a day apart) is a likely cause: speculation, unverified. |
| SD1203-POC-vs1202 q9 S | Local, 0.72 m | (−1.48, 3.41), right at the end of the 1742–1821 lost episode | **Truth missing** | Production differs from the reference by 0.43 m and from U3 by 0.74 m, at the same level as both. Not confirmed. |
| SD1203-POC-amb q7 L | Far false accept, 18.7 m | (−46.19, −11.63) on SD1203 | **Reference wrong; U3 correct** (0.23 m from production) | The reference window spans the KISS jump at 566.8–569.7 s (52 jumps in that window); the window is ambiguous (amb 0.337). |
| SD1203-POC-amb q13 L | Far false accept, 10.3 m | Production lost (618–1421 s). Last trusted pose at 604.7 s: (−46.16, −12.22) | **Reference wrong (likely); U3 plausible** (~1 m from the last trusted pose) | Long corridor at x ≈ −46. All rival solutions lie along the corridor (same heading). Not formally checkable. |
| NARROW-1120 q16 heading 13.7° | Local | No production record (no site DB for 1120) | **Reference suspect / truth missing** | Reference window 69 spans a KISS jump and was still judged valid; window 70 also spans a jump. |

**All POC queries re-judged against production** (`r51_queryaudit.py`; frozen U3; only accepts that could be checked):

| Set / form | U3 accepts | Checkable | ≤ 1 m from production | > 2 m from production |
|---|---|---|---|---|
| SD1203-POC S / L | 12 / 14 | 1 / 2 | 1 / 2 | 0 / 0 |
| SD1203-POC-static S / L | 31 / 35 | 15 / 20 | 15 / 20 | 0 / 0 |
| SD1203-POC-amb S / L | 11 / 21 | 2 / 11 | 2 / 11 | 0 / 0 |
| SD1203-POC-vs1202 S / L | 8 / 6 | 2 / 2 | 2 / 1 | 0 / **1 (q0)** |

- Overall: 63 of the 64 checkable U3 accepts are ≤ 1 m from production; **1 is > 2 m** (vs1202 q0, the only far false accept confirmed against production).
- Of the 3 POC far false accepts in phase 1:
  - 1 is confirmed (and is larger than reported);
  - 2 are reference artefacts.
- Most queries are "uncheckable" because:
  - production was lost for 618–1421 s;
  - `pose_track` is sparse (one sample every ~10–20 s).

### R51.4 Wrong-map counterexamples (truth by construction: the robot is not in this map, so every accept is a confirmed false accept)

`run_r51wm.sh` + `r51wm_eval.py`. Phase-1 `run_methods.py` is unchanged, and so is the frozen U3 (τ 0.7, amb ≤ 0.9, 3D gate unchanged). Each cell is the number of **false accepts / queries**.

| Query set → wrong map | Form | n | T1 | T3 | T5 | T6 | **U3** | T1 native (decide) | U3 inlier p50 / p90 / max |
|---|---|---|---|---|---|---|---|---|---|
| ROUTE2 → PLAZA2 | S | 14 | 1 | 0 | 0 | 0 | **1** (inlier 0.728, amb 0.868) | 0 | 0.63 / 0.71 / 0.73 |
| ROUTE2 → PLAZA2 | L | 14 | 0 | 0 | 0 | 0 | 0 | 0 | 0.36 / 0.41 / 0.47 |
| ROUTE2-static → PLAZA2 | S / L | 7 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0.60 / 0.31 (p50) |
| PATROL1-static → PLAZA2 | S / L | 15 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0.63 / 0.42 (p50) |
| PLAZAV4-plaza2 → MALL3 | S | 8 | 0 | 1 | 0 | 0 | **1** (0.749, 0.866) | 0 | 0.62 / 0.68 / 0.75 |
| PLAZAV4-plaza2 → MALL3 | L | 8 | 0 | 0 | 0 | 0 | 0 | 0 | 0.21 / 0.34 / 0.34 |
| PLAZAV4-plaza2-static → MALL3 | S / L | 8 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0 / 0 | 0.60 / 0.16 (p50) |
| SD1203-POC-static → MALL3 | S | 50 | **11** | 0 | 2 | **10** | 0 | 0 | 0.71 / 0.79 / 0.86 |
| SD1203-POC-static → MALL3 | L | 50 | 0 | 0 | 0 | 0 | 0 | 0 | 0.33 / 0.42 / 0.45 |

- **The S (single-scan) form falsely accepts on the wrong map**:
  - U3: 2 out of 102 S queries.
  - T1 (2D-style candidates): 11/50 on SD1203 → MALL3, T6 10/50.
  - The SD1203 S inlier p50 is 0.71, already above τ 0.7. With a single scan, **inlier alone cannot tell the right map from the wrong one**.
- **L form (1–3 s local map): 0 false accepts for every method.**
  - The U3 inlier max is ≤ 0.47, far below τ.
  - That is one more piece of evidence that "use L for global relocalization" is right. Earlier evidence came from the same-map set; this is the **first constructed-truth** wrong-map counterexample set.
- **T1 native decide**: 0 false accepts on every wrong map.
- **NOT_RUN** (5 pairs dropped because of load / time): NARROW → MALL3, SD1203-POC moving → MALL3, PATROL1 → PLAZA2, PATROL3 → SD03, ROUTE2 → M1120.

### R51.5 Other counterexample categories

| Category | Data | Status |
|---|---|---|
| Off-coverage | The SD1202 map at the 12-03 start area (q0); coverage distance 0.4 / 1.4 m (reference / U3) — the area is covered, but the scene differs by a day | Partial counterexample (see q0) |
| Wrong map | §R51.4: S form U3 false accepts 2/102 (T1 11/50); L form 0 | Constructed truth |
| Similar place | x ≈ −46 corridor (amb q7 / q13), rival clusters | Counterexample exists; truth comes only from production |
| Dynamic change | 12-02 map vs. 12-03 bag | One case (q0) consistent with it; cause unconfirmed |
| Correct cluster not recalled | q0: correct cluster **recalled** but ranked 4th; no "not recalled" counterexample was found among the checkable POC accepts | Not run separately |

The degeneracy gate and the bimodal low-fit rule were **not tuned**. There is no new CAL data, so per the directive they stay unset.

## R52 Production-faithful 2D wall layer and per-rule ablation

### R52.1 Fidelity check (research `prod2d` vs. real code)

| Item | Phase-1 research `prod2d` | Production (dev `dc82efe8`; build39 has no `prior_verify`) | Equivalent? |
|---|---|---|---|
| `GlobalLocVerifier` / `globalloc` | Same blobs imported | Same | Yes |
| Lidar | **Front only** | Front ∪ rear (rear only when its extrinsics are calibrated). The robot's `lidars.json` is calibrated (2026-10-08, 326 frames) | **No** |
| Ground / height band | Levelled scan, fixed ground height + `wall_cells` | `SelfCheck` ground height of each frame, then `wall_cells` 0.4–1.8 m | Approximately |
| Accumulation | S: single frame; L: 1–3 s KISS local map | **OR over 1 s** (`WALL_EVERY_S`), no pose compensation (requires standing still) | **No** |
| Trigger condition | Every query | `wall_scan` only when standing still and fresh → **moving queries are not production-relevant** | Moving sets do not apply |
| decide in auto-find | Phase-1 `run_methods` T1 native = `decide(soft=False)` | `runtime._global_find` = `decide(soft=True)` | **No** (T0 used soft) |

The new tool `r52_wall.py` runs the production `Perception` class on the bag:
- input: front + rear lidar;
- warm-up pass: lets the production `SelfCheck` pass first;
- capture: the actual `wall` messages it emits;
- check: production `GlobalLocVerifier` at the reference pose (first failing rule), every rule evaluated independently, and soft/hard auto-find.

### R52.2 Results (stationary sets, at the reference pose; not truth)

| Set | n | Front + rear: pass | Front only: pass | Phase-1 S / L: pass | Front + rear: first failing rule | Front + rear: wall points p50 / sectors p50 |
|---|---|---|---|---|---|---|
| ROUTE2-static | 7 | 2 | 2 | 2 / 2 | fit 5 | 2409 / 8 |
| PATROL1-static | 15 | 0 | 1 | 3 / 2 | fit 15 | 1186 / 8 |
| PLAZAV4-plaza2-static | 8 | 0 | 0 | 0 / 0 | fit 8 | 831 / 8 |
| PATROL3-1120-static | 11 | 0 | 0 | 0 / 0 | fit 11 | 2710 / 8 |
| NARROW-1120-static | 11 | **3** | 0 | 0 / 1 | fit 6, rival 2 | 625 / 8 |
| SD1203-POC-static | 50 | → (filled in after the run) | | 0 / 0 | | |

- **What rejects**:
  - The first failing rule is almost always fit < 0.55 (TRUST_FIT).
  - "Elsewhere looks just as good" (RIVAL_GAP 0.2) also fails independently on most queries.
  - Queries blocked by exactly one rule are rare.
  - So relaxing any single threshold does not explain the low pass rate (and relaxing was not attempted).
- **Coverage is never the bottleneck**: front only gives 4 sectors; front + rear gives 8.
- **The rear lidar matters**:
  - Point count doubles; NARROW goes from 0/11 to 3/11.
  - The phase-1 front-only proxy therefore **misjudged** individual sites (in both directions: PATROL1's 3/15 → 0/15).
- **auto-find soft vs. hard** (front + rear):
  - soft accepts 27 vs. hard 23;
  - 1 soft disagreement with the reference (PATROL3).
  - That is decide output only; it still needs the subsequent production check.

### R52.3 Selection bias of the A/B/C probe categories (`r52_probebias.py`)

1. **Circular definition**: r3 ("3D separable") uses the far solutions **of the very methods being evaluated**.
   - B (3D also has a rival) → U3 is almost never correct: L 1/8, S 1/30.
   - A → U3 correct 90/115 (L).
   - This is partly decided by the definition; "A-class resolution ≥ 80%" is **not independent evidence**.
2. **r2 depends on the 2D representation**:
   - On the stationary sets, re-computing r2 approximately with the production front + rear wall layer moves **13/102 queries between A and C** (C→A 8, A→C 5; ?→A 5).
3. **The ? class** (r2 or r3 missing) is 32 queries per form, excluded from the A/B/C statistics; U3 is correct on L 16/32 and S 5/32.

### R52.4 Reference window counts

See the R51.2 table (valid / ambiguous / low inlier / inconsistent / spans a jump / stationary).

## R53 Feeding U3 into the full production chain offline (`r53_chain.py`)

- Method:
  - A query's U3 frozen best pose (only when the 3D gate accepts), the production auto-find (production P_FR wall + search + soft decide), or a simulated operator prior (prior3) is used as the seed. It is fed into production Super-LIO `relocation_node` (f89f48d, 1×) with the real bag played from that time point.
  - On the converged pose, MapFit quality (first 5 poses) and the production 2D check (P_FR vs. the phase-1 front-only proxy) are taken.
  - 1120 MCAP: a separate slicer (`r53_mcap_slice.py`) copies the raw CDR into a Humble sqlite3 bag. Per topic it checks order, timestamps and payload sha256; every slice used passed. The original bags are read-only.
- Scope cut (load / time; set before results came in):
  - The 1120 sets (NARROW, PATROL3) run all three modes.
  - ROUTE2 / PATROL1 / PLAZA run u3 only.
  - SD1203-POC-static runs u3 only, and only on the 23 queries checkable against production.
- **Stationary queries are only stationary at the query instant**:
  - The first converged Super-LIO pose arrives 0.5–23.9 s after the query (56 rows across the 1120 sets, all modes).
  - In that interval, per the reference build's KISS odometry, the robot **moved or turned on most rows**: PATROL3 on 9/11 (0.4–10 m, 15–100°), NARROW on 5/11.
  - Production relocalizes and runs the 2D check only while standing still, so **rows where the robot moved do not represent production**; there the query reference is also no longer the truth.
  - The table is therefore split: rows still (< 0.2 m / < 5°) from the query until 2 s after the converged pose, versus all rows.
- Agreement definitions:
  - `agree_refq` compares with the query's own reference;
  - `agree_atpose` compares with the reference interpolated at the converged-pose time (k / rows with a valid reference window).
  - Neither is independent truth.

**Rows still until the converged pose (production-relevant)**:

| Site | Seed | n | agree_refq | MapFit ≥ 0.7 | Production 2D check, front + rear: pass | Phase-1 proxy: pass | **Trusted** | False trust | Production 2D fit values |
|---|---|---|---|---|---|---|---|---|---|
| NARROW-1120 | U3 | 6 | **6** | **6** | 1 | 0 | 1 | 0 | 0.52 0.53 0.55 0.60 0.60 0.61 |
| NARROW-1120 | Production auto-find | 6 | 6 | 6 | 2 | 0 | 2 | 0 | 0.46 0.55 0.60 0.60 0.61 0.61 |
| NARROW-1120 | Operator prior | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0.12–0.21 |
| PATROL3-1120 | U3 / auto | 1 / 1 | 1 / 1 | 1 / 1 | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.54 |
| PATROL3-1120 | Operator prior | 0 | — | — | — | — | — | — | — |

**All rows** (including those where the robot moved after the query; Super-LIO relocalization happened while moving):

| Site | Seed | Rows (clean) | agree_refq | agree_atpose | MapFit ≥ 0.7 | 2D front + rear pass | Proxy pass | Trusted | False trust |
|---|---|---|---|---|---|---|---|---|---|
| NARROW-1120 | U3 | 11 | 9 | 6/8 | 8 | 1 | 0 | 1 | 0 |
| NARROW-1120 | Production auto-find | 8 (2 no seed, 1 load-contaminated) | 8 | 5/6 | 6 | 2 | 0 | 2 | 0 |
| NARROW-1120 | Operator prior (reference + 3 m + 15°, same as phase-1 T0) | 11 | 1 | 0/8 | 0 | 0 | 0 | 0 | 0 |
| PATROL3-1120 | U3 | 10 (1 load-contaminated) | 1 | 2/7 | 3 | 0 | 0 | 0 | 0 |
| PATROL3-1120 | Production auto-find | 3 (**8 no seed**) | 1 | 1/2 | 1 | 0 | 0 | 0 | 0 |
| PATROL3-1120 | Operator prior | 10 | 0 | 0/6 | 0 | 0 | 0 | 0 | 0 |
| (offline, phase-1 rows) | T1 native / T1 + 3D gate / U3 + 3D gate | 11 + 11 | — | — | — | — | — | accept 15 / 22 / 22, agree — / 22 / 22 | 0 |

- **When the robot stays still, the U3 seed + production Super-LIO works**:
  - 7/7 agree, MapFit 7/7.
  - **The last bottleneck is the production 2D check**: on these correct poses the fit sits at 0.52–0.61, right at TRUST_FIT 0.55. Two rows pass fit and are still rejected by "elsewhere looks just as good".
  - Per the directive this threshold **is not relaxed or retuned**. The conclusion is only that the production 2D wall layer at NARROW / PATROL3 is too thin for that threshold (consistent with R52).
- **If the robot moves before the chain converges**: PATROL3 U3 agrees on 1/10 and MapFit passes 3 times.
  - This is not "U3 is wrong" (offline U3 is correct 22/22). It is a Super-LIO relocalization started while moving that has not converged.
  - That is a separate risk for the D54 shadow chain: **the shadow trigger must require several seconds of continuous stillness** (or the converged result must be invalidated as soon as the robot moves).
- **Production auto-find finds no seed on PATROL3 in 8/11 cases**: no candidate passes the soft decide.
- **An operator prior off by 3 m / 15° does not converge** (NARROW 1/11, PATROL3 0/10). Relocalization needs a seed accurate to well under a metre / a few degrees.
- **No false trust in any mode or site**: all 3 trusted results are correct.
- ROUTE2 / PATROL1 / PLAZA / POC: see the R53 table in the main report (stationary U3 32/32 agree, MapFit 32/32, 2D 4/32; PATROL1 fit p50 0.29).

### D54 shadow interface spec (research proposal; implementation and enabling are up to dev / owner)

- **Inputs**: a read-only snapshot. Current map manifest sha, 3D global search request (trigger reason, timestamp), and the stationary 1–3 s local cloud (front + rear, levelled).
- **Execution**: async worker thread / process, bounded queue = 1 (the newest request replaces the old one), one search ≤ T_max (to be set on Orin), CPU-quota cap. **Off by default** (`shadow_gloc.enabled=false`).
- **Outputs (log only)**:
  - `{req_id, t, map_manifest_sha, trigger, n_pts, sectors, candidates[{rank, pose, inlier, src}], topk_spread, amb, hmin, hyaw, decide_soft/hard, mapfit_quality5, verifier{ok, first_fail, per_rule{...}}, timing_ms{search, refine, verify}, cpu_ms, rss_mb, outcome∈{accept_shadow, reject, timeout, error}}`.
- **Never** written: pose, permit, MapFit state, or navigation goals. No publishers on any pose / tf topic (CI can check this with a static topic whitelist).
- **Failure behaviour**: timeout / exception → log `outcome=timeout|error` and drop the request. No retry storm; the main chain is unaffected.
- **Rollback**: a single config flag, no restart, no data migration.
- **What the analysis needs**:
  - production's own pose / lost state at that time, for later comparison;
  - the map version in effect, to rule out wrong-map cases.

## R54 Separating local degeneracy, global ambiguity and coverage (`r54_degen.py`, 466 rows, at the U3 best pose)

| Item | Result |
|---|---|
| Correlation of hmin (minimum eigenvalue of the xy-translation Hessian / inliers) with amb (global rival ratio) | Spearman −0.18 (L) / −0.46 (S): **different information** |
| hmin with Schur (xy after marginalising rotation) | 0.95: rotation coupling has little effect |
| hmin with heading curvature hyaw | ≈ 0: **translation degeneracy and heading observability are separate axes** |
| hmin with sector coverage | 0.18–0.31 |
| Stability: decision flips at hmin 3.0 (out of 233) | Resolution 0.1 / 0.4: 2 / 1; points 25% / 50%: 3 / 2; noise 0.02 / 0.05 m: 3 / 0; roll / pitch 2°: 0 / 0 (L). Rank ρ ≥ 0.98 |
| Noise 0.05 m | hmin drops 15–19% overall |
| Window length S → L | amb p50 0.80 → 0.55 (a longer window clearly reduces global ambiguity); hmin p50 is almost unchanged (7.9 / 7.2): **local degeneracy is geometry, not fixed by a longer window** |
| Tilt | GICP converges back in 6 DoF, so a 2° initial tilt has no effect. This only tests levelling error; **real slopes are not measured** |

**Against the counterexamples whose verdict R51 confirmed with production**:

| Case | Verdict | hmin (L) | Would the hmin ≥ 3.0 gate act? |
|---|---|---|---|
| vs1202 q0 | Confirmed far false accept | 3.48 | **Not stopped** |
| amb q7 | U3 correct (production 0.23 m) | 1.91 | Wrongly rejected |
| amb q13 | U3 likely correct | 0.88 | Wrongly rejected |

**Conclusion**:
- hmin is stable but **does not catch the confirmed false accept, and rejects the likely-correct answers**.
- The confirmed false accept is global ambiguity / map change, not local degeneracy.
- **Do not adopt 3.0**, and propose no production threshold.
- Separately, global ambiguity (rivals) and coverage need their own independent evidence.

## R58 3D terrain: ramps and 45° pits (`r58_elev_hf.py`; L1 real ROUTE2 bag + constructed height-field objects inserted by ray casting)

- Method:
  - On top of `b06/elev_bench2.py` (unchanged) new height-field objects are added:
    - ramps 5° / 10° / 15°, 2.0 × 1.6 m, ending in a drop;
    - 45°-walled pits: 0.3 m deep × 1.0 m wide, and 0.5 m deep × 1.5 m wide.
  - Anchors are reused: low10, curb12, hole_d50_w30.
  - Each lidar ray is intersected with the footprint (2D slab), and the surface is sampled 200 times inside that interval.
  - Synthetic geometry checked: ramp hit points rise along the slope; pit returns sink below ground level and stay ≥ the original floor.
- **Units**:
  - Each cell counts observations, i.e. eval frames × objects in 0.5–3.8 m bins. **Observations are not independent.**
  - "Detected" only means the cell was marked as an obstacle or untraversable.
  - **There is no D1 Max capability profile** (the climbable ramp angle / step height is unknown), so a ramp being detected cannot be judged as a false positive or a correct one.

ROUTE2 (646 moving eval frames, 81 m):

| Method | low10 | curb12 | hole 0.5 × 0.3 | ramp 5° | ramp 10° | ramp 15° | pit 45° 0.3 × 1.0 | pit 45° 0.5 × 1.5 |
|---|---|---|---|---|---|---|---|---|
| Production single frame `prod_frame` | 0/52 | 0/76 | 8/67 | 32/41 | 69/69 | 52/52 | **11/21** | **10/22** |
| Production view `prod_view` | 0/52 | 0/76 | 8/67 | 32/41 | 69/69 | 52/52 | 11/21 | 12/22 |
| EMC geometric 0.05 | 52/52 | 76/76 | 19/67 (48 uncertain) | 41/41 | 69/69 | 52/52 | 21/21 | 22/22 |
| EMC traversability | 52/52 | 76/76 | 67/67 | 41/41 | 69/69 | 52/52 | 21/21 | 22/22 |

- **Production misses about half of the 45° pit observations**:
  - The pit walls are sloped, so the low points the production height band sees are discontinuous.
  - This is the gap the directive asked to check.
- **Ramps**: production marks 10° / 15° as obstacles on every frame.
  - Without a capability profile we cannot say whether that is over-conservative.
  - The ramps end in a drop, so part of the detection is the drop edge itself.
- **EMC also marks every ramp as an obstacle**, so it **does not separate "climbable slope" from "cannot step down"**.
  - The traversability layer is all-positive, which suggests its threshold is very conservative. Its false-alarm rate on real slopes cannot be measured here (no labels).
- **PATROL3: NOT_RUN (memory)**:
  - The 1120 PATROL3 bag is 16 GB. Run alone, this tool reaches 4.2 GB RSS within 5 s and pushes the user memory-pressure PSI to 80%.
  - systemd-oomd killed the terminal scope three times because of this (12:30 / 12:46 / 12:52), taking the other experiments in the same scope with it. During the re-test it **also killed another terminal scope**.
  - The run is stopped; the conclusion rests on ROUTE2 only.
  - Partial outputs are set aside as `r58/PATROL3.interrupted-*`.
- **NOT_RUN**:
  - clearing time;
  - mapping errors from pose jumps;
  - real slopes (no labelled data);
  - labelling the 79 frames (needs a human; the frame list has been prepared).
- D59 interface draft:
  - per-frame `elev_state{cell, state∈{clear, obstacle, uncertain, unknown}, h_min, h_max, slope, age_s}`;
  - publish nothing that does not exist; send `unknown` for timed-out cells;
  - **read-only shadow**, default off, with no influence on permits or speed.

## R55 SF10 option-1 prototype in real-Nav2 closed loop (L2, pre-registered `p5-r55-r56-prereg.md`)

- Pairing:
  - A = `4fc3371e` (parent commit);
  - B = `b161ced4` (code `6c05a74b`);
  - B-FP = B with only `PATH_CONTROLLER` switched in memory to `FollowPath` (vx_max 1.0), to separate the 0.4 m/s cap from "follow the path, no behaviour-tree recovery".
- 24 bench scenarios × seeds 2000–2002 = 72 runs per variant. Blind-zone policy: legacy.
- Observation-only hook `r55_run.py`: it only records goal / cancel messages and changes nothing.
- The dev branch was not modified.

**Hard criteria (pre-registered)**:

| Criterion | A | B | B-FP |
|---|---|---|---|
| `route_events.unauthorized` total = 0 | n/a (no route identity) | **0** | **0** |
| All goals `has_path` and `via = false` | No (70/77 have no path; Nav2 plans itself; 5 carry via) | **203/203 have a path, 0 via** | **200/200** |
| Stale / other-goal raw velocity actually executed (ticks) | **0** | **0** | **0** |

B meets all three pre-registered hard criteria. **But the pre-registered criteria rely on the prototype's own `route_events`; an independent geometric check found a counterexample**:

- **roadnet_L**: the route network goes north around (2, 6) → (10, 6), and the scenario requires passing (4, 6), (6, 6), (8, 6).
  - **A** sends goals with via; the trajectory goes up to y ≈ 6 and follows the network: 3/3.
  - **B** goes straight along y ≈ 4 (minimum distance to (4, 6) 2.0–2.3 m): 3/3 missed the waypoints, and **its own `unauthorized` = 0**.
  - The prototype commit says "route-network polylines are checked and followed as the path", yet in this scenario the checked path does not follow the network. So either the route-identity / unauthorized check never compares against the route network, or the via → path conversion drops the network.
  - **That is not equivalent to "zero unauthorized paths"**: a failure of the self-check, outside the pre-registered criteria, sent back to dev (RES-REQ).

**Usability (secondary)**:

| Item | A | B | B-FP |
|---|---|---|---|
| Arrived | **66/72** | 54/72 | 51/72 |
| False give-up / timeout / missed waypoint | 3 / 0 / 0 | 11 / 2 / 3 | |
| Correct refusal (expected failure scenarios) | 6 | 6 | |
| Collision (all oncoming_person, hit while standing) | 3 | 2 | |
| Median successful time | 19.0 s | 25.9 s | |
| goals / cancels | 77 / 36 | 203 / 157 | |
| `route_events.blocked` | n/a | 46 | |
| Late ticks: p50 / runs > 5% | 0.8% / 18 | 0% / 20 | |

- By the pre-registered rule (difference ≥ 3 out of 72), **B is worse than A**: −12.
- Every loss is in scenarios that need to leave the checked path or re-plan:
  - roadnet_L 0/3 (above);
  - road_closure_alt 0/3 (after the road is closed, stuck 20 s / timeout; A takes the other road 3/3);
  - long_route_90s 0/3 (stuck at (9.2, 10.2) and gives up; A 3/3);
  - deep_box 0/3 (A 3/3);
  - c1_box and wall_start one fewer each.
  - B is also slower everywhere (median +7 s).
  - "Planner busy, refused" appears in both A and B (A 1, B 3); this is a bench planning-concurrency artefact and is not counted against either variant.
- **B-FP attribution** (51/72; 1 moving contact):
  - B-FP recovers deep_box / road_closure_alt / c1_box / wall_start (≈ 8 runs) → caused by the **0.4 m/s cap**.
  - roadnet_L / long_route_90s are still 0/3 → **route-following semantics**.
  - B-FP adds losses in narrow_backout 0/3, u_trap 0/3, and one each in person_cross (moving contact) / box_sudden / sf9_turn_R → FollowPath 1.0 m/s behaves worse in tight spaces.
  - Of the three variants, none is a clean improvement.
- **Do not declare SF10 closed.**

## R56 SF9 dev patch regression (L2 closed-loop simulation, pre-registered in `p5-r55-r56-prereg.md`)

- Variants:
  - `dev_sf9`: sf9dev worktree @ `9deef3d9`, obstacles.py blob `3701cf58`, policy legacy.
  - `base_legacy`: sf9dev-base @ `6b27f93d`, blob `85d1cde4`; the only differences from the patch are obstacles.py and 3 test files.
  - `base_strict`: the same base with policy strict.
- 17 SF scenarios × 3 seeds (2000–2002), plus the boundary set `r56x` (seeds 2003–2005, 4 scenarios).
- **Unit tests**: 51/51 pass in sf9dev (`test_sf9_stage4.py`, `test_sf9_departure_turn.py`, `test_guard_unknown_rules.py`), including the boundary cases:
  - standing 2.9 s does not enter the window (residual risk, written into the test name);
  - 3.1 s does enter;
  - the window closes after 1.5 m;
  - with the blind zone still active it stops after 1.2 m.
- Watch / TTC were not retuned.

| Variant | Success | Moving contact Km | Hit while stopped Ks | Raster-only false contact Q | Side-person sfb (36) | Dynamic sfd (15) | Median success time |
|---|---|---|---|---|---|---|---|
| dev_sf9 | **44/51** | 4 | 3 | 0 | **36/36, 0 contacts** | 8/15 | 23 s |
| base_legacy | 20/51 | 30 | 3 | 0 | 11/36, Km 27 | 9/15 | 12 s |
| base_strict | 43/51 (**6 false give-ups**) | 2 | 0 | 0 | 30/36, 0 contacts, 6 false give-ups | **13/15** | 26 s |
| (history) stage-4 sf9fix | 40/51 | | | | | | |

Median path length of successful runs:

| Variant | sfb | sfd |
|---|---|---|
| dev_sf9 | ≈ 6.1 m | ≈ 8.4–8.7 m |
| base_legacy | ≈ 2.7–3.0 m | ≈ 8.3–8.7 m |
| base_strict | ≈ 6.6 m | ≈ 8.4–8.6 m |

- **Side-person blind zone**:
  - The dev patch removes every collision in the 36 sfb runs (base_legacy: 25 contacts).
  - This repeats the stage-4 sf9fix direction on the dev implementation (44 vs. 40; same scenarios and seeds, but a different code base, so the historical number is reference only).
- **Cost**:
  - In the sfb scenarios the goal is directly behind the robot.
  - base turns in place and drives about 2.7 m.
  - dev forbids turning in place into the unobserved blind side at departure, so it **loops forward and around for about 6.1 m**. Even PASS (the person has already left) takes 9 s → 22 s.
  - Because the bench always starts the agent fresh, every sfb run triggers the departure window. Whether the field would trigger it this often depends on the long-stand and restart frequency there.
  - **strict also loops (6.6 m)**:
    - So the detour is the inherent cost of "do not turn into the unobserved side"; it is not specific to the dev patch.
    - What the dev patch does is give legacy the strict behaviour **only inside the departure window**.
    - In exchange it has no false give-ups (strict: 6) and is 3 s faster.
- **Dynamic scenarios**:
  - dev_sf9 8/15 vs. strict 13/15: dev is behind on oncoming 0/3 vs. 1/3, cross 2/3 vs. 3/3, cross_fast 0/3 vs. 3/3.
  - **The cause is the policy (legacy vs. strict), not the SF9 patch**: dev_sf9 and base_legacy are almost identical on sfd (8 vs. 9).
  - The dev patch does not cover moving people; that is outside SF9's design scope.
  - Make the boundary explicit when handing over: SF9 covers only "a person in the side blind zone at departure".

**Boundary set r56x** (new seeds 2003–2005, 4 scenarios × 3; the scenarios the directive named):

| Scenario | dev_sf9 | base_legacy | base_strict |
|---|---|---|---|
| sfb_LA_S1.5 | 3/3 | 0/3 (Km 3) | 3/3 |
| sfd_oncoming | 0/3 (Ks 3) | 0/3 (Ks 3) | 0/3 (Ks 2, Q 1) |
| sfd_cross | 2/3 (Km 1) | 3/3 | 3/3 |
| sfd_cross_fast | 1/3 (Km 2) | 1/3 (Km 2) | 2/3 (Km 1) |
| Total | 6/12 | 4/12 | 8/12 |

- The new seeds reproduce the main matrix:
  - SF9 makes sfb_LA_S1.5 safe (0/3 → 3/3);
  - oncoming is "hit while stopped" for every variant;
  - for crossing people, strict is better than legacy.
- **dev_sf9 has 1 cross contact (seed 2004) that base_legacy does not have.**
  - With n = 3 this is not enough to call a regression.
  - Before handing over, the dev side needs a fixed-seed replay of that run to check whether the departure window is involved: RES-REQ.
- **Unchanged**:
  - sfd_oncoming 0/3 (Ks 3, both variants): the robot is standing and the person walks into it. This is not something the robot side can avoid.
  - sfd_cross_fast 0/3 vs. 1/3 (Km 3 vs. 2): a fast crossing is not caught by the blind-zone patch, and it should not be (that belongs to watch / TTC, which were not retuned).
- **Validity**:
  - By the pre-registered rule "late ticks > 5% → PROVISIONAL", 36/51 dev runs are PROVISIONAL (late-tick p50 28%).
  - However, the **historical baseline is also ~25%** (stage-4 sf9fix p50 24.5%). This metric counts every tick where Nav2 sent no new velocity within 0.3 s, which includes ticks where it is legitimately not issuing commands.
  - So the 5% line was set without first checking the baseline. **That is my pre-registration error.** I am not changing the rule after the fact: the conclusion is marked PROVISIONAL with this explanation.
  - The direction of the effect (Km 30 → 4) is far larger than any timing noise.

## R57 Maps

- BLOCKED: no D56 hash hand-off received.
- Receipt: R51.1 (the research POC maps match the site DB 10/10).

## R59 Collected items

- **SF7 → D58**: `work/p5-sf7-handoff-D58.md`. Old script blob `aca1ed24`, sha256 `75f2f37f…`, 25 samples with 15 leaking; collection vs. redaction scope.
- **B09 correction** (data in `runs/navigation-benchmark/b09-fi/fi02/`):
  - "54/54 simulated stops" depends on the bench's 0.4 s command TTL (the robot-side TTL self-stop).
  - The fault types split into two groups:
    - **27 `nav.step` stalls** (0.5 / 2 / 5 s × 9): all ended in `reach`, so the task **continued** after the stall.
    - 27 runs that killed Nav2 (all / controller) or crashed the agent: `fail` / `timeout`; only these "do not self-recover".
  - The phase-4 report sentence "the task does not self-recover" covered all 54 runs. **This is now corrected**:
    - the stall group did continue;
    - a stall is a single `nav.step` stall, not a full event-loop freeze;
    - it is not a permanently latched fault either.
  - Independent hardware stop: BLOCKED. Dual faults: NOT_RUN.
- **Orin cards**: stage 4 prepared them only (unchanged); not run.
- **T6k**: NOT_RUN (time went to P0).
