# 500-image exhaustive main-map experiment

Independent branch `experiment/mainmap500-exhaustive`, not replacing production. Retain current phone-video
extraction, clarity/geometry processing, shared intrinsics, COLMAP 4.2.1 GPU, official 0.6 automatic BA selection,
bridge frame recovery, and OOOBrush standard 15K / 1-million cap. Do not increase training budgets.

Enable explicitly through `OOOSPLAT_MAIN_MAP_MATCHING_PROFILE=exhaustive-then-sequential-v1`;
change initial mapping only for real videos with more than 500 prepared frames:

1. Prepare all video frames and extract GPU features as before, once per image.
2. The existing selector picks at most 500 images. Copy this job's identical IDs/features/calibration into a private subdatabase,
   clear matches, then run GPU exhaustive matching and the original incremental mapper.
3. Merge main-map exhaustive matches; run original sequential matching and loop retrieval on the **complete ordered video database**.
   Do not isolate remaining images in another database, which would lose connections to the main map.
4. Report matching completion to the native CLI only after both stages actually succeed. At mapper stage, verify input identity,
   source paths, keyframe list, and stable image IDs, then reuse the main map directly without repeated matching/mapping.
5. Original `image_registrator` → all-view triangulation → global BA → original bridge recovery/undistortion → Brush.

Do not change jobs with at most 500 images, image datasets, bridge-match imports, or continuation of existing models.
All subprocesses retain the job process group/cgroup; job cancellation also cancels native computation.
Use only the task's leased single GPU0-5; GPU6/7 are forbidden.

Audit: `work/colmap/splatcapture-main-first/receipt.json` records actual phase times,
selected main images, complete matching parameters, and success/failure state. `splatcapture-two-level/` retains all-view
registration reports. Include preceding main-map matching/mapping time once, not omitted or counted again at mapper stage.
The input identity hash covers cameras, image IDs, and SIFT features, excluding matches added by stage two.

Acceptance uses original complete videos 222 and 224, each through an independent local App API job; old jobs retain
their terminal states. Compare registration coverage, phase time, actual GPU peaks, points, model sizes, full trajectory
videos, and fitted-view PSNR/SSIM. Fitting metrics do not measure unseen-view generalization; inspect visual quality manually.
Do not claim superiority over production before both real tests complete, or automatically publish to the 4D repository/production.

## Indoor geometry improvements, 2026-10-13

Continue on this independent branch without switching production API/workers or replacing App, COLMAP, or Brush engines.
Standard training remains 15K, longest side 1920, and upstream's 1-million Gaussian budget. Shared intrinsics, video selection,
full sequential/loop matching, registration/triangulation/BA, bridge, undistortion, and artifact interfaces remain unchanged.

### Weak-match reinforcement

Add explicit `OOOSPLAT_LIGHTGLUE_PROFILE=same-sift-verified-rescue-v1`, applying only to
video main maps with more than 500 prepared frames. After original exhaustive SIFT matching and before mapper startup,
run official **SIFT LightGlue** on a bounded set of weak-match candidates:

- Do not switch to ALIKED or re-extract features: reuse this job's SIFT keypoints, original indices, and calibration.
  Full sequential matching, SIFT vocabulary trees, and upstream bridges remain compatible; never mix another keypoint index space.
- Default maximum: 512 pairs, prioritizing weak adjacent main images and interleaving existing SIFT cross-component/nonlocal candidates.
  30 inliers is only a rescue-candidate ranking threshold, not a gate for discarding frames, rejecting cameras, or failing jobs.
  Do not restrict original exhaustive/loop matching or confine full-video loop closure to four frames.
- Pin official LightGlue source `eb42fee2d71449efb0aa5c10549752b5d75384d8` and official
  SIFT weights; verify source/model SHA256. Jobs never download them at runtime.
- Follow COLMAP 4.2 LightGlue input conversion: subtract 0.5 from pixel centers, apply only L2 normalization to existing quantized RootSIFT,
  and recover scale/radian orientation from affine keypoints. Never apply square root twice.
- Import the union of original and LightGlue matches into another private database and rerun RANSAC using original native COLMAP
  `matches_importer --match_type raw`. Write back only valid geometry with strictly increased verified inlier counts;
  preserve originals on no improvement/verification failure. Feature and intrinsic identities must remain unchanged.
- The pinned COLMAP was built with `ONNX_ENABLED=OFF`, so run official PyTorch inference separately.
  LightGlue parameters appearing in help do not mean the engine can execute them; do not change production binaries.
- Use only the job's leased GPU0-5; all children inherit cancellation scope. Dependency/runtime errors fail explicitly,
  never silently pretending reinforcement was enabled. Small jobs, image sets, and Bridge continuation retain matching policy.

Runtime audit: `work/colmap/lightglue-rescue/receipt.json`, `matches.stats.json`, and
main-map `upstream-main-map.json`; report `main_lightglue_rescue_seconds` separately within total time.
The budget is an engineering experiment parameter, not an official OOOSplat/LightGlue end-to-end recommendation.

### Read-only geometry diagnostics

Emit `sfm-diagnostics.json` and `sfm-diagnostics.csv`, merged into `summary.json`.
Read the model **finally used by Brush**, not the initial 500-image main map:

- Registration rate across all prepared frames, every missing contiguous interval, per-image observation counts, and reprojection-error quantiles.
  Read the denominator from this job's complete `work/colmap/database.db`, including real Bridge additions; never derive it from
  the already-filtered registered-image undistortion directory, which would incorrectly report 100% coverage.
- Camera intrinsics, real connected components formed by shared point tracks, and temporal camera translation/rotation increments.
- SfM translation has arbitrary scale and must not be labeled meters. Large steps, low observations, and gaps are investigative signals, not automatic
  error assertions or camera-deletion criteria. Do not invent camera chronology for image sets without known capture order.
- Reprojection statistics are internal fitted-geometry diagnostics, not held-out quality or absolute geometric accuracy.

Install assets using `prepare_indoor_lightglue.py`, requiring a new isolated runtime without overwriting old engines.
Standalone `run_indoor_experiment.sh` fixes experiment/standard presets and acquires the same GPU locks:

```bash
mkdir -p /data1/axzt/3dgs_app/api-tests/new_indoor_job
GPU=1 bash scripts/run_indoor_experiment.sh \
  /data1/axzt/3dgs_app/inputs/new_indoor.mp4 \
  /data1/axzt/3dgs_app/api-tests/new_indoor_job
```

This command is only for isolated tests after input confirmation; it neither registers an App queue job nor replaces live tasks.
Source/weights are pinned under `/data1/axzt/toolchains/indoor-lightglue-eb42fee2`.

### Validation scope for this round

- Full backend regression: 661 passed, 3 skipped; 48 targeted new experiment tests passed.
- A100 GPU1 private-database test executed real official SIFT LightGlue inference and native COLMAP verification:
  8 of 12 weak pairs gained inliers, taking 12.18 seconds. Original job DB SHA256 was unchanged,
  with identical features/intrinsics. This is not full new-video mapping or quality-improvement acceptance.
- Read-only diagnostics of original 222's final model: 3,319/3,399 registered images, 97.65% coverage; 3.61 million observations had
  mean reprojection error 1.023px and P95 2.560px; registered cameras formed one shared-point-track component.
  This is an earlier completed comparison model, not a model retrained with the new reinforcement.
- Raw diagnostics, GPU receipts, and test logs remain only in workspace `3dgs_api_tests/`; private
  data is not committed. New complete videos still require registration, training, phase-time, and manual-quality comparisons.

A real indoor-video test on 2026-10-13 exposed empty-match compatibility: after exhaustive SIFT succeeded, a rescue candidate
had valid `(rows=0, cols=2, data=NULL)`, but the old adapter incorrectly passed `NULL` into `frombuffer`.
Decode valid empty records (including empty features) by COLMAP matrix dimensions, preserving all original images, indices, and
rescue flow. Missing data for nonzero matrices or length/shape mismatches still fail explicitly rather than masquerading as empty matches.
Add regression for SQLite NULL, empty BLOBs, zero-row features, and corrupt records, then validate more than 12 pairs on real GPU
using a private copy of the same failed database. Preserve failure records and use a new directory for full reruns.
After the fix: 678 passed, 3 skipped. All 32 pairs from the same failed database executed successfully on real GPU,
including the original empty-match trigger; 29 gained verified inliers and original DB SHA256 was unchanged. This still does not
constitute full reconstruction-quality acceptance.

## Capture route for the next real phone video

For an approximately 100-square-meter interior, record one continuous 3-5 minute video, covering the full space before details.
This is advice for this test, not an algorithmic duration requirement or upload limit:

1. Use the main 1x camera at 30 FPS, optionally 4K in sufficient light. Keep lens/focal length fixed; avoid switching ultrawide or digital
   zoom. Lock exposure/focus when practical and avoid dark areas, but do not force focus lock when close objects become blurred.
2. Start at the doorway with the phone near chest height and walk slowly around the perimeter, looking diagonally inward. Every
   20-40 centimeters, retain a wall corner/furniture from the previous view. Do not only rotate the camera from one stationary point.
3. Follow overlapping routes for low furniture/floor, then raise the camera for upper walls/ceiling. Slow down at turns,
   include the corner and adjacent wall before entering a new area, and avoid filling the frame with plain white walls/untextured floors.
4. When crossing rooms, continuously include the doorframe, both spaces, and a shared furniture item, recording both directions. Do not
   immediately turn sharply after entering. Return to the starting point so the initial doorframe/furniture fully reappears.
5. Film mirrors/windows obliquely with real textured surfaces included, not prolonged head-on reflections. Keep doors/objects
   stationary and avoid passersby. Check turns/doorway frames for clarity afterward and provide the original MP4,
   not a messaging-app-compressed copy.

Capture reference: [official Postshot guide](https://www.jawset.com/docs/d/Postshot%2BUser%2BGuide/Capturing%2BGuidelines).
Implementation references: [official LightGlue source](https://github.com/cvg/LightGlue/tree/eb42fee2d71449efb0aa5c10549752b5d75384d8),
[COLMAP LightGlue input conversion](https://github.com/colmap/colmap/blob/4.2.0/src/colmap/feature/onnx_matchers.cc),
[COLMAP raw import/geometric verification](https://github.com/colmap/colmap/blob/4.2.0/src/colmap/controllers/feature_matching.cc).
