# Indoor SfM experiment: OOOSplat0.8 with Nerfstudio references

## Current learned-feature strong-seed comparison: separate geometry, convergence, and GPU selection

SIFT continuation alone increased registration847→1088 but misaligned the added desktop area, so it did not enter Gaussian training.
Next, `learned_seed_mapper.py` inherits only367 reference-camera poses/K, **not SIFT feature rows or3D points**:
build new tracks through official known-pose triangulation on the complete SP+LG cache for the same1,200 original RGB images, then official incremental mapper.
The new seed has367 cameras/59,621 new points, fixed-camera error about6.7e-16, identical K, and all new point2D axes matching DB.
The learned matching graph also changes, so differences from full SIFT are not single-variable. Weights are research-only; production unchanged.

To avoid conflating speed/quality, use this **identical completed seed and DB** for comparisons:

| Comparison | Mapper global BA relative-cost tolerance | Caspar scale threshold | Actual backend |
|---|---|---|---|
| Original | 0 | 2M keypoints and2M verified matches | Ceres CPU |
| Nerfstudio convergence | 1e-6 | Same | Ceres CPU |
| Independent GPU crossover | 1e-6 | Only keypoint threshold2M→1M; matches remain2M | Caspar after official execution probe passes; otherwise stop experiment |

1M means **feature-keypoint scale, not Gaussian count**. Actual DB has1,683,587 keypoints and3,006,148 verified matches;
CPU selection under original thresholds is normal, not a driver fault. GPU experiment uses native supported `OOOSPLAT_PIPELINE_CONFIG`
to override only that performance-selection value, without fake counts or geometry/image/training-budget changes.
Retain official selector, real GPU small-model probe, local Ceres/global Caspar, and Ceres retry on failure;
the adapter additionally preserves across staged Python children the rule that a prior Caspar failure keeps subsequent job stages on Ceres.
Defaults remain original; experiment switches do not leak through parent environments to other jobs/training.

`--seed-checkpoint` accepts only a **completed known-pose stage** with explicit producer unit/inv, preserving native success receipt,
all model-bin SHAs, and input identity. The producer may continue mapper work, but its changing mapper outputs are never read.
Both controls verified identical five seed-bin SHAs and prepared SQLite whole-table fingerprints, without recomputing/replaying completed jobs.
Report reused seed/matching time separately; later validation time is not cold original-video processing time.

Nerfstudio reference: [COLMAP adapter](https://github.com/nerfstudio-project/nerfstudio/blob/main/nerfstudio/process_data/colmap_utils.py).
These remain experiments. Compare complete geometry, independent observations, actual models, and multiple videos before adoption; GPU-probe success or higher registration is insufficient.

## Current comparison: preserve main map and expand through full incremental mapper

Previous complete HLOC and official global SfM increased registrations but introduced severe local misalignment; neither was adopted or Gaussian-trained.
This does not mean learned features/global SfM are bad universally, only that they failed this video's comparison.

`seeded_mapper_benchmark.py` returns to the completed original-algorithm control, initializes from the **actual largest main map**,
reuses the identical full SIFT DB, and replaces downstream `image_registrator` with official `mapper --input_path`.
Existing cameras are not permanently fixed; all remaining candidates participate in localization, point growth, and BA. This neither trains only on the main map
nor concatenates disconnected submodels. Control targeted500 images, but its largest component actually contained367;
report component/target counts separately, never add disconnected-image totals and call them one map.

This follows the fuller incremental extension explicitly supported by [official COLMAP existing-model extension](https://colmap.github.io/faq.html#register-localize-new-images-into-an-existing-reconstruction).
Nerfstudio's full incremental mapper inspired the comparison,
but **continuing from a retained main map is not Nerfstudio's default flow**. Initially retain control global-BA cost tolerance0,
explicit mapper seed42, and do not change both tolerance/registration then attribute results to one.

- Before running, verify all1,200 original RGB/full-video SHAs and seed image IDs/names/camera groups/all SIFT point2D rows.
  Pass original SIFT row indices only to original SIFT graphs, never HLOC/SuperPoint rows.
- Create a fresh logical SQLite snapshot of the full DB and continue only in a new directory; preserve original seed/final models/results/source DB.
- After continuation retain control clear-points triangulation/final BA, official0.6 BA scale selection, real GPU probe, and safe Ceres retry.
  Never force small local BA onto idle GPUs or call CPU fallback GPU acceleration.
- Check shared views against the complete original control and separately report adjacent views newly registered. Independent SP+LG cache is audit-only, not used in this SIFT mapping.
  Unmatched, textureless, or absent-old-camera cases are unknown, not zero error; diagnostics never automatically delete frames.
- Decide adoption only after geometry/actual-model checks; this is not production default and does not switch service/App.

## Global view-graph comparison (experimental only)

Complete HLOC incremental300 finished:1193/1200,155260 points, about28m40 geometry. Same-SIFT-observation P95
fell.928→.552, yet severe new misalignment remained.45 original-RGB cross-feature checks confirmed at607s SIFT/SP/KLT
approximately527/467/508px versus below1px in old maps; at631s all three supported the new correction.
Learned features also build the new map, so **they are not independent validation**; SIFT/KLT are not3D truth either. Map neither adopted nor trained.

`global_viewgraph_benchmark.py` therefore tests another complete official COLMAP4.2.1 geometry route:
reuse verified2D features/matches in an independent logical SQLite snapshot, run `view_graph_calibrator`,
then `global_mapper` for rotation averaging, global positioning, track construction, and BA. Import no final optimized source intrinsics/poses/points;
never manually smooth cameras, delete temporal loops, or relax parameters toward target registration. Originals/source DB/old results unchanged.
Official global mapper needs reasonable focal length; source recommends view-graph calibration when unknown. Current HLOC DB still stores default
f=2304 while incremental output estimates about1672, so handle calibration explicitly rather than confuse initialization/final intrinsics.
The snapshot still contains original uncalibrated default camera rows (2304/has_prior=false), not no intrinsics;
official calibration solves from that start. Frozen early-v1 `source_camera_parameters_imported=false`
means no import of final optimized source calibration; read before/after values. Later source clarified this field name.
Retain official mapping/geometry defaults, with only explicit8 threads/seed42/leased local GPU index0.

This is an additional controlled comparison of [official COLMAP bd1fcf6 global pipeline](https://github.com/colmap/colmap/blob/bd1fcf6/src/colmap/controllers/global_pipeline.cc),
not Nerfstudio/OOOSplat default or an accepted fix.
Comparison tools distinguish independent SIFT observations from learned-feature databases, allowing comparison of complete HLOC
and new global maps on identical RGB; different feature-row indices are not the same3D point.

## Complete HLOC incremental mapping comparison (experimental only)

The auxiliary map corrected independent-SIFT conflicts at300's303/631s but not602s,
and introduced degradation at634s. Do not adopt it as production postprocessing or treat more localization inliers as sufficient.

`hloc_incremental.py` further uses official `hloc.reconstruction.main` on the same1,200 RGB images,
re-extracting SuperPoint, LightGlue matching, two-view verification, and **complete incremental mapper**, with new DB/intrinsics/poses/points.
Reuse only candidate image **name pairs** including loops, supplementing original-order quadratic neighbors; import no old
features, match rows, geometry, calibration, or Gaussians. No fixed500-image hierarchy, manual two-pose selection, or automatic frame additions.
Retain shared-phone SIMPLE_RADIAL; official HLOC verification uses maximum20,000 RANSAC iterations/minimum inlier ratio0.1,
with COLMAP mapper geometry defaults, explicit8 threads/seed42, and NS-style global cost tolerance1e-6.

This references Nerfstudio's optional HLOC route, not its default NetVLAD/SuperGlue configuration:
reuse candidate lists to control retrieval differences and use supported SP+LightGlue.
First compare full geometry, independent observations, coverage, and time; only afterward consider same-budget Brush/cross-video regression.

`hloc_training_benchmark.py` supports subsequent isolated validation requiring completed geometry and its read-only
SHA-bound audit report. **No automatic enablement or residual-based production gate.** Same15K/1M/1920 Brush;
new calibration must undergo official paired COLMAP undistortion before training, never old undistorted RGB with new K.
Separately verify paired conversion preserves all registered cameras/poses/shared3D coordinates; produce full real-timeline MP4/SOG.
Original video/1,200 frames are identical, but calibration differences may change training pixels; do not claim byte-identical training RGB.
Time SfM/training separately; reused-geometry model validation is not cold-video processing time.

## Fixed reference map and independent query localization (experimental only)

Third-set official HLOC SuperPoint+LightGlue checks confirmed some large KLT residuals are tracking errors,
but around300's602/631s, traditional SIFT and learned matches both strongly conflict with estimated cameras.
Do not promote optical-flow binary selection directly to production or add automatic residual-based deletion gates.

`auxiliary_feature_map.py` tests another official-component combination: build a new SuperPoint map from existing cameras/K
in an isolated directory, then perform official HLOC/PyCOLMAP absolute localization.
Exclude every audit query frame from **auxiliary triangulation input**, without deleting original-project/final candidates;
never mix old SIFT rows/point IDs into the new map. Preserve all verified original candidates including distant loops,
add quadratic neighbors across the complete original sequence, enable official two-view verification, and verify fixed cameras/intrinsics individually.

This independently references [Nerfstudio optional HLOC](https://github.com/nerfstudio-project/nerfstudio/blob/main/nerfstudio/process_data/hloc_utils.py)
and [HLOC known-pose triangulation](https://github.com/cvg/Hierarchical-Localization/blob/c13273bd0ecc2917a35910fd843712a1c6243193/hloc/triangulation.py),
**not either default one-click flow**. Output only localization hypotheses and checks against
original SIFT matches unused by learned localization. Do not update originals, train Gaussians, or claim quality from increased inliers.
Reuse existing research-restricted weights; no commercial deployment before licensing is resolved.

## Observation coordinates and independent evidence

Optical flow uses OpenCV integer pixel centers; COLMAP uses image-corner origin with first center(.5,.5).
New diagnostics add.5 after thumbnail tracking, use explicit integer dsize, then scale intrinsics by actual dimensions.
Original COLMAP SIFT points are already corner-origin: **never add.5 twice**. Preserve old reports/frozen models; no hot modification of completed experiments.
Tests include zero error on synthetic known geometry and1909x1073 noninteger-resize ray round trips.

`observation_audit.py` compares original verified SIFT and independent KLT in the same pixel/camera coordinates,
exporting all anomalies and fixed full-video comparison views for another feature set's read-only audit.
Neither KLT, SIFT, nor learned matches alone are truth; textureless/zero-baseline cases stay unknown.
No original DB/map changes, added matches, training, or production interference.

## Added but unaccepted: two-pose selection from independent video observations

Same-budget307/309 regressions show that higher PnP inliers on the same map do not ensure consistent real adjacent images.
For307 at393s, pair errors before/after relocation/after BA were2.65/22.50/15.67px; for309 at68s,
3.59/14.34/12.07px. Degradation first occurs during PnP candidate selection, not solely GPU BA.
Therefore same-pool support postprocessing cannot be default; local300 gains cannot replace cross-video validation.

`temporal_pose_selection.py` is **our explicit experiment, not Nerfstudio/OOOSplat default**:

- Choose only between original cameras and real PnP candidates; no camera interpolation/smoothing, image deletion, or loop-match removal.
- Independent bidirectional KLT on originals splits tracks deterministically by original feature-index parity; selection/audit use disjoint points.
- Dynamic programming minimizes robust epipolar residuals on the fitting half within continuous registered spans of the full selected-video sequence.
  Never bridge unregistered gaps. Textureless/<10 tracks per half/zero-baseline cases are unknown, not successes; ties retain originals.
- Odd-index half is reporting-only, never selection. This is held-out video observation, not independent3D localization truth.
- Initially output read-only selection reports. Cold-pipeline adoption requires a separate derived map, cleared/retriangulated tracks, BA, same-budget model, and visual
  regression all passing. Production, original models, and completed experiments remain untouched.

Branch `experiment/ooosplat-080-indoor` was created from actual online
`dea5945e18200594e56143a1d08e99d5d2460a34`. Production API, App, recapture, caches, native engines, and
existing jobs are neither switched nor overwritten. Add isolated tools without replacing original0.6 submodule or reusing old SfM poses.

## Pinned sources

- OOOSplat **0.8.0 prerelease**: `ef1a386ff19058e6a8f19754d85722d7c90cd114`, independent submodule
  `third_party/ooosplat-080`. Compile official incremental reconstruction, intrinsic checks, bounded initialization recovery, and BA selection directly.
- Nerfstudio `process_data/colmap_utils.py`: full-set incremental mapper, explicit
  `--Mapper.ba_global_function_tolerance=1e-6`, a relative-cost convergence criterion, not geometric-error threshold.
  Do not call optional HLOC deep features default or blindly allow principal-point refinement.
- Official0.8 pins the same COLMAP4.2.1/OOOBrush1.0 binaries; verify each SHA and reuse read-only engines.

## Comparison design

1. Same complete original video300, identical Best-N1,200 images/order. Completed frame-selection caches may be copied,
   but no old DB/matches/cameras/cloud/PLY imported. Record reuse time separately, not from-scratch end-to-end time.
2. Input is **ordered video frames**, explicitly sequential+official loops/shared intrinsics, not exhaustive unordered images.
3. All1,200 images enter official incremental mapper together, without fixed500 main-map/image_registrator hierarchy.
4. Choose `upstream080` or `nerfstudio080`; the sole difference is the latter's mapper global BA `1e-6`.
   Keep GPU extraction/matching, original geometry gates, and official local-Ceres/global-Caspar safe selection.
5. No images outside the source video or automatic frame additions. Retain official bounded recovery for low registration with abnormal intrinsics;
   it does not relax geometry thresholds or force bad cameras into maps.
6. **This is controlled SfM research, not a full default-budget0.8 release**. Actual Brush training fixes production
   15K/1920/1M to avoid confounding new0.8 pixel/track budgets. Save official and effective parameters.
   Backend/App production behavior unchanged; release is a later decision after experiments pass.

## Validation

- Compile official core; integration removes only desktop/telemetry/transport. GPU probes query leased cards only.
- Parameter/path constraint unit tests; real GPU extraction/matching/mapping checks.
- Same-video registration, contiguous gaps, intrinsics, sparse points/reprojection, actual phase time.
- New PLY/SOG and real model-trajectory MP4 covering **the complete original duration**. Fitting metrics are not held-out quality.
- Separate directories/XDG/GPU/scene locks; no platform publication callback or completed-job replay.

## Runtime stability retest

Official default `SequentialMatching.num_threads=-1` is independent of matching thread count. On this A100 host,
initial loop indexing hit allocator/SIGABRT and native exception handling did not exit promptly; evidence retained.
The same64-image feature copy succeeded with8/32 retrieval threads, while default all-thread mode caused BLAS memory/signal failure.
This supports a real threading issue, not proof of a single cause for all SfM problems.

New attempts explicitly cap retrieval at8, matching at32, OpenMP at32, without removing loops/images,
changing candidate count, or geometry thresholds. Engine bridge recognizes explicit native allocator/abort errors, retains logs,
and boundedly terminates its owned group, never treating silence/low utilization as failure. Second cold300/1,200-image retest passed.

## Indoor localization ambiguity and single-variable experiment

Second300 run registered922/1200. Connected2D SfM graph/low reprojection alone do not prove every camera correct.
Against two production-algorithm cold controls on identical1,200 RGBs, differences concentrated in later repeated floor/wall textures;
a few shared-frame rotations differed nearly90/180 degrees. Old results also disagree; none is localization truth.

Add explicit `nerfstudio080-guided`, differing from `nerfstudio080` **only by** official COLMAP
`--FeatureMatching.guided_matching=1`; retain1,200 images, extraction, candidate pairs, every geometry threshold,
mapper, and15K/1M/1920 budget. No automatic deletion, registration gate, or mutation of originals.
Official guidance recommends it for more geometrically consistent matches, but repeated-texture ambiguity still requires real comparison.
It is not Nerfstudio default or claimed enabled by default in official0.8.

## Fault tolerance in0.8 shared-input submodel selection

First guided COLMAP run ended normally with six submodels, including0 with3 images/0 points and1 with1,066 images/247,766 points.
New official `inputs_runner::best_model` used `validate(...)?` on0 and returned immediately,
never selecting1; older same-repo `runner::best_sparse_model` already skips invalid candidates.
This is not total SfM failure. Do not bypass by deleting0 or weakening validation.

In an isolated build overlay only, change the new selector to validate each with **original official validator**,
record invalid candidates, then choose the valid model with most registrations; fail if all invalid. Submodels, matches, poses,
points, and thresholds unchanged, as is the original submodule pin. Pure selector has separate Rust tests; add read-only
`--inspect-sparse` on the real failed directory. Full reconstruction uses a new attempt, not replaying the failed job.

## Independent image observations and localization diagnostics

`scripts/experiments/ooosplat080/motion_audit.py` uses bidirectional flow from originals to check adjacent frames against estimated epipolar geometry.
Only genuinely adjacent selected frames with both cameras are checked, never spanning unregistered gaps. Textureless/zero-baseline
cases are unknown. No camera deletion, training gate, or claim that flow is3D pose truth.

`pnp_audit.py` is a three-step **read-only** local-map localization probe:

1. Validate exact point identities between DB feature indices and original/paired-undistorted models, then read neighboring verified matches/3D points.
2. Hold out one fifth deterministically by3D point ID to prevent cross-reference leakage; independently bidirectionally track real RGB with KLT.
3. Use official `pycolmap.estimate_and_refine_absolute_pose` also used by HLOC, fixed intrinsics, original12px threshold proportionally
   mapped to undistorted dimensions. Estimate from each neighbor and combined references; report held-out errors and cross-side consistency.

This is not Nerfstudio default. It never changes SfM/PLY, interpolates cameras, deletes frames, or replaces poses automatically.
Source DB/original/undistorted model SHAs stay identical before/after; old diagnostic outputs cannot be overwritten. KLT/reference points may still
suffer repeated textures/wrong maps; held-out errors are not geometric truth or final novel-view quality.

In the retained first guided1,066-image model, a frame near548.69s conflicted with3D associations from four local references;
four independent PnP estimates suggested about105-degree correction, lowering held-out KLT error from1281-2116px to0.8-1.8px.
This is relocalization evidence only; **the model was not modified/retrained**. Near635s, two local map sides disagree,
so the same single-frame repair cannot forcibly join them. Registration totals/overall mean reprojection alone miss such failures.

Reference: [official HLOC localization](https://github.com/cvg/Hierarchical-Localization/blob/master/hloc/localize_sfm.py).

## Postmapping relocalization/retriangulation (disabled by default)

Read-only probes show some real adjacent matches exist but initial incremental localization selected another incorrect3D point set.
Add standalone `relocalize_map.py` / `refine_relocalized.py`, not more Gaussians or reselection:

1. For **every registered view**, read all original verified candidates; HLOC shared-point covisibility groups generate
   official PyCOLMAP LO-RANSAC hypotheses, retaining full-set candidates too. Every query reads the same frozen original map.
2. Compare geometric support on the identical complete candidate pool; update only with native COLMAP30 inliers/0.25 ratio and strictly greater support.
   Ties/localization failure keep original estimates. No deleted/added images or temporal-window cap.
   **This same-pool support comparison is our explicit experiment, not HLOC/Nerfstudio default.**
3. Old3D tracks in derived models are invalid, so training is forbidden until official `triangulate_points(clear_points=True)`
   rebuilds tracks from original features/matches with fixed poses/intrinsics. Use separate SHA-verified DB copies without source write access.
4. Run official joint camera/point Ceres BA with fixed calibration, original TRIVIAL loss,100-iteration cap, and1e-6 convergence;
   leased visible local GPU0/native CUDA sparse solver. Without a usable solution, do not train; retain originals.
5. Validate with control Brush **15K/1M/1920**, no larger budget. `training_dataset.py` directly copies
   every registered control RGB with per-image SHA matching. Only official camera unprojection/projection transforms new sparse-observation pixels;
   require numerical-precision ray round trips, preserving poses/XYZ/tracks and **never re-encoding training images**.

First complete300/1,120-image round: relocalization about94s,81 poses updated, only five rotations over5 degrees, registration/input unchanged;
retriangulation about56s,265950 points; real GPU Ceres53.54s/27 iterations converged, CUDA_SPARSE verified in solver summary.
Across934 shared adjacent pairs, independent KLT median-epipolar-residual P95 fell1.511→1.048px; pairs above10px fell20→12.
Two sides at548s improved307/271px→0.43/0.34px. This is geometry evidence, **not accepted final3DGS quality**;
high-residual pairs remain. Thresholds are not bad-camera counts and never trigger automatic deletion.

Runs only in private derived experiments, not production APIs/algorithms or old completed-job replay.

First full15K/1M result passed file checks. Same1,120 RGB/K fitting PSNR23.974→24.084 and SSIM.88155→.88414.
Large pose errors improved, but overall gain was limited with clear floor/chair-leg smearing; not a production release.
Multivideo benchmark now explicitly records original submodel via `--source-model`, never assumes directory0/1 or guesses by registration count.
New `source_model.py` checks all camera identities, point IDs, and geometry under one Sim3 equivalence, proving the source is
actual native-control training geometry, not coincidentally equal counts. Old300 receipts can be read compatibly only with a unique full-hash model,
without rewriting receipts; ambiguity requires explicitly registered identity.

`refinement_benchmark.py` takes completed source project/native model/corresponding terminal unit/new derived directory,
leased GPU/runtime repo, chaining relocation, triangulation, GPU BA, independent-flow audit, same-RGB/budget Brush, full MP4/SOG.
CPU stages hold no GPU locks; lease actual available GPUs under original locks. Modify derived paths only, not existing models/production, reject replay,
and separate wait/active time. **This reuses SfM experimentally; it is not cold-video end-to-end processing or deployed official default.**

Reference: [official COLMAP FAQ](https://colmap.github.io/faq.html#increase-number-of-matches-sparse-3d-points).

Sources: [OOOSplat0.8](https://github.com/ooolabdev/ooosplat/releases/tag/0.8.0),
[official mapper](https://github.com/ooolabdev/ooosplat/blob/ef1a386ff19058e6a8f19754d85722d7c90cd114/src-tauri/src/engines/colmap.rs),
[Nerfstudio COLMAP](https://github.com/nerfstudio-project/nerfstudio/blob/main/nerfstudio/process_data/colmap_utils.py)。
