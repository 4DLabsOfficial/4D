# OOOSplat large image sets: Stage5 two-level SfM / 500-image main map

This adaptation builds on `feat/ooosplat-adaptive-matching@d0a0027`, reusing the earlier
Stage5 keyframe selection and COLMAP two-level SfM implementation. The OOOSplat Rust core, Brush
presets, camera model, Alpha, and App/platform API contracts remain unchanged. This is not an upstream default feature.

The maintained production branch is `main`; original Stage5 commit `c846e3e` remains as `stage`.
Development branch names below are historical references, not current maintenance entry points.

## Pipeline

| Actual prepared image count | Mapping |
| --- | --- |
| ≤500 | Official OOOSplat matching and complete incremental mapper, retaining GPU acceleration |
| >500 | Build a main map from at most 500 images using the same official pipeline → register remaining real images → triangulate all views → global GPU BA |

500 is a main-map budget/engineering routing threshold, not a total-input limit, training-image count, or upstream hard cap.
Keep every source image; successfully registered images enter Brush. Do not claim unregistered images were trained.
Full-set matching for large inputs still uses sequential + loop closure or vocabulary tree.
From 2026-10-06, new jobs use an independent database with at most 500 main-map images, retaining the same job's SIFT, camera IDs, and image IDs.
Rerun official exhaustive image matching or video sequential overlap10 and the native mapper, adding only GPU BA.
Do not inherit seed42, explicit thread limits, or the five-model cap, or append the old recovery mapping triggered below 50% registration.
Merge newly verified main-map matches into this job's full database snapshot, then perform the existing extended registration, triangulation, and BA.
Original database and all source images remain unchanged. See [current routing boundaries](ooosplat-small-upstream-routing.md).

The following is the historical path for older parent jobs without the new processing selector, no longer used for new main maps:
If main-map matching is insufficient, only a main-map registration rate below Stage5's original 50% triggers supplemental
exhaustive matching and rebuilding within the 500-image map, with at most five initial models and selection of the most registered map. It does not rerun
exhaustive matching over all 1,920 images or introduce a new gate that discards source images/cancels jobs for weak sparse geometry.

## Differences from old Stage5

- Raise main-map and bounded-recovery budgets from 400 to 500. Selection still uses motion, clarity, and coverage gaps;
  when over budget, use existing feasible-path reselection rather than deleting originals.
- Do not restore WorldMirror or change current SIMPLE_RADIAL to old OPENCV.
- Create a SQLite **read-only consistent snapshot** of the same job's completed OOOSplat database, including
  all features, original matches, and same-camera geometric verification. Do not repeat all SIFT extraction or vocabulary-tree retrieval.
  Rematch the new main map separately; geometric verification within its 500 images follows official defaults.
  Never mix calibration geometry/3D points from old Stage5, other cameras, or other uploads.
- Old Stage5 used tolerance `1e-6`; following the latest user decision, the new adaptation explicitly retains current
  `ba_global_function_tolerance=0`, also passes 0 to final standalone BA, and does not further reduce BA frequency.
- Retain the original high-quality dual-view-track option. Originals, Alpha, training resolution, and 8K/15K/30K remain unchanged.
- SfM emits only original-coordinate binary `sparse/0`; OOOSplat then normalizes data for Brush itself,
  without repeated undistortion/downscaling, white-background compositing, or PLY format changes.

Remaining-image registration fixes existing main-map cameras; subsequent global BA can jointly adjust the final model. If the main map misses
an area, other images may fail to register. A 500-image map guarantees neither 100% coverage nor identical quality to a full mapper.
Validate using final PLY/full trajectory MP4, registration rate, reprojection error, and elapsed time on identical input.

## Queue, progress, and safety

New parent pipelines set `OOOSPLAT_LARGE_DATASET_PROFILE=stage5-two-level-500-v1`;
older/running jobs without the selector retain the original mapper. Never switch an ongoing online test mid-run.
Set `OOOSPLAT_MAPPING_MODE=incremental` explicitly for a same-input comparison.

Each task still leases one GPU from 0-5; 6/7 are disabled and matching borrows no cards. All subprocesses remain in the original job's
process group/cgroup. Cancellation and lease reclamation contracts are unchanged, with no new orphan background processes.
GPU BA uses the validated native CUDA/cuDSS build and retains official thresholds and failure fallback.

`splatcapture-mapping.json` records actual routed counts, budget, phases, parameters, registrations, and timing;
final `summary.json` includes `large_dataset_profile` and `mapping_policies`.
Progress follows real phase boundaries, never treating the 500-image main-map denominator as total input or estimating completion from elapsed time.
Existing public service ledgers still compute processing/queue time; cloud upload, callback, and cancellation paths are fully shared.

## Validation and release boundaries

Unit tests cover 500/501 routing, retention of all images, same-job snapshots, read-only source DBs, preserving outputs,
original quality-preset dual-view options, GPU isolation, unchanged old-job/recapture routing, phase progress, and cloud API contracts.
Native small-model checks establish command/ABI compatibility, not full 1,920-image timing or quality acceptance.

Validation record, 2026-10-05:

- Full backend suite: 453 passed, 3 skipped, including regression preventing a zero-point model from being counted as a successful smoke test.
- A real 90-frame phone video used isolated forced two-level mapping capped at 60 images (smoke test only), selecting 37 main-map images.
  After all 37 registered, remaining images brought registration to 90/90. All-view triangulation and final BA produced 35,816 points;
  every phase exited 0 and source DB hashes/inventory were unchanged. Reusing completed features/matches, isolated SfM
  including selection took 40.19 seconds, of which SfM took 34.92 seconds. **This is not a 500/1,920-image full pipeline or Brush-inclusive time.**
- A separate transparent-background 90-photo experiment forced to 60 images exited 0 but yielded only 2 cameras
  and 0 points, **not an accepted reconstruction**. Main-map coverage/geometry still requires real large-data validation.
  The original 90-image small job still defaults to the complete mapper, not this forced smoke-test setting.
- Smoke acceptance checks input inventory, actual registration growth, and nonempty geometry without adding a production quality gate;
  references are read-only, output is isolated, scene locks and exclusive GPU1 leases are honored and released, with no background child processes left.
- These were early isolated checks. The old complete baseline was subsequently stopped, and this pipeline was run from scratch through the production App API
  on the same input. Baseline logs/source data were retained; unfinished outputs were not presented as a quality comparison.

## Production API validation (2026-10-05)

- Large-image job `fe7641582d814f1eb46399fe8d370afb`: Mill19 Building, 1,920 inputs,
  500 actual main-map images, 1,916 final registered images (99.79%), and 1,429,831 SfM points.
  Balanced15K produced 10,000,000 Gaussians. Actual processing took 7,363.412 seconds (2 hours 2 minutes 43 seconds),
  with 3.119 seconds queued separately. Two-level SfM itself took 2,645.070 seconds, excluding preceding extraction/matching and subsequent training.
- Phone regression job `df1d038595d5475b98ad580525494de3`: 60/60 images registered,
  balanced15K, 80,464 Gaussians, 685.958 seconds actual processing (11 minutes 26 seconds). Small jobs retain the complete mapper.
- Both runs passed PLY vertex inventory, SOG CRC, complete MP4 decoding, and HTTP Range206 download for all three artifact types.
  Large-job sizes: PLY 2,360,001,553 B, SOG 139,741,101 B, MP4 283,246,078 B.
  Image-set preview covers all 1,920 frames at 2 FPS for 960 seconds; phone preview retains the original 7.5-second timeline.
- Fitting metrics: large image set PSNR21.5461/SSIM0.73195; phone PSNR29.2085/SSIM0.98145.
  Both measure trained views; LPIPS was not calculated. They are not held-out results and cannot be compared directly with old Stage5's different-resolution/
  held-out metrics. Spot checks of final PLY renders at large-job 60/480/900 seconds and phone 4 seconds showed recognizable scenes/subjects;
  these are not all-free-view quality certification or proof that two-level SfM matches full-mapper quality.

Audit directory: `/data1/3dgs/3dgs_app/api-tests/20261005_ooosplat_large/`.
Smoke tool: `scripts/ooosplat_two_level_smoke.py`; reruns must use new isolated output directories.

Branch layout: current OOOSplat including this feature is `main`; old WorldMirror+SfM+gsplat
`stage5@c846e3e` is `stage`. Only these two branches are maintained locally, on GitHub, and on A100.
Before cleanup, back up all branch history and audit dirty worktrees, running jobs, and service/dependency paths. Other existing
worktrees are detached at their original commits, preserving files and historical dependencies. Branch cleanup does not delete directories or original data.

Source: `scripts/ooosplat_large.py`, `scripts/run_colmap42_two_level.py`.
References: [COLMAP registering additional cameras](https://colmap.github.io/faq.html#register-localize-new-images-into-an-existing-reconstruction),
[official COLMAP tools](https://colmap.github.io/cli.html).
