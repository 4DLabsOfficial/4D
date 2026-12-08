# OOOSplat input-aware matching experiment

Branch `feat/ooosplat-adaptive-matching`, created from single-GPU matching candidate `6f2b32a`.
This branch explicitly adapts COLMAP matching policy; it does not claim original OOOSplat enables these settings by default.

| Input | Automatic policy |
| --- | --- |
| Video, or images with explicitly declared capture order | Sequential Matching + vocabulary-tree loop closure |
| Ordinary image set, actual prepared count ≤500 | Exhaustive Matching |
| Ordinary image set, actual prepared count >500 | Vocab Tree Matching |

500 is a configurable engineering threshold, not a COLMAP hard limit. Count comes from the post-feature-extraction job database,
not raw ZIP entries or video frames. Numeric filenames alone do not establish capture order.
Do not enable Spatial Matching without GPS input.

## Parameters and invariants

- Pin the successful native COLMAP 4.2/CUDA build `be5e291`.
- Sequential matching retains upstream overlap=10 and official quadratic_overlap default; adds loop_detection=1.
  Loop closure queries every 10 images and retrieves 50 by default, without restricting loops to neighboring frames.
- Large sets retrieve 100 candidates per image, retaining this version's official default; this does not guarantee 100 actually overlapping images.
  The vocabulary tree only proposes candidates; original CUDA SIFT matching and geometric verification still follow.
- Sequential/vocabulary retrieval threads capped at 32; original matching32 threads, seed42, and Mapper8 threads unchanged.
- New jobs explicitly enable Ceres GPU BA (CUDA/cuDSS), not a different SfM algorithm.
  Retain official switching thresholds: adjustments below 50 images use CPU; 50-200 prefer dense CUDA,
  and 201-4,000 prefer CUDA_SPARSE. Local BA need not use GPU; official runtime-failure fallback remains unchanged.
  Do not reduce iterations, tolerances, global BA frequency, or quality parameters.
- Use the data-disk Flickr100K/256K **FAISS** vocabulary tree and verify its known SHA256;
  old FLANN 32K files are incompatible with this native version. Fail explicitly if the model is unavailable,
  rather than silently reverting to expensive exhaustive matching.
- Expose only the job's single leased GPU0-5 throughout the pipeline; disable 6/7. Stop old jobs only at the user's cancellation request.
- Official Brush fast8K/balanced15K/high30K, upstream frame selection/resolution, Alpha, previews,
  local/cloud uploads, callbacks, FIFO, timing, and cancellation contracts remain unchanged.

## Experimental parameters

New parent pipelines set `OOOSPLAT_MATCHING_PROFILE=adaptive-candidates-v1`.
Older parents without the selector retain original matching commands to avoid changing algorithms under running jobs.
GPU BA separately uses `OOOSPLAT_BA_PROFILE=ceres-cuda-v1`, enabled by default only for new parent pipelines;
older processes without that selector are unchanged. Mapper uses official `ba_use_gpu=1` and `ba_gpu_index=0`;
standalone bundle_adjuster uses `BundleAdjustmentCeres.use_gpu=1` and `gpu_index=0`.
0 is the job-visible local CUDA index, not permission to expose every physical GPU.

- `OOOSPLAT_EXHAUSTIVE_MAX_IMAGES=500`: image-set routing threshold.
- `OOOSPLAT_MATCHING_MODE=auto|exhaustive|sequential|vocab_tree`: optional A/B override.
- `OOOSPLAT_IMAGE_ORDER=filename`: declare only after confirming that filename order matches capture order;
  default unknown. Ordinary App image sets do not make this declaration automatically.
- `OOOSPLAT_VOCAB_TREE`, `OOOSPLAT_VOCAB_TREE_SHA256`: optional explicitly supplied compatible tree.

Jobs retain static policy in `ooosplat-command.json`; database-adjacent `splatcapture-matching.json` records
actual input count, routing reason, tree hash, GPU, and effective command, merged into `summary.json` at completion.
Reducing candidate pairs may miss overlaps. Compare time, registration rate, connected components, and final models;
do not claim unchanged quality or a speedup merely because startup succeeds.
`ba_profile` in `ooosplat-command.json` and final `summary.json` records GPU requests and
official thresholds. A request flag does not prove every BA invocation actually used GPU.

Runtime validation script `scripts/ooosplat_gpu_ba_smoke.py` acquires the scheduler's GPU locks,
runs isolated dense/sparse solver smoke tests on an existing real model, checks complete Ceres reports for
CUDA/CUDA_SPARSE library identifiers and fallback warnings, and verifies that the reference model was not overwritten.
Only the sparse smoke test changes the dense threshold to 50 to exercise cuDSS; production retains the official 200 default.
Neither smoke round establishes final reconstruction quality or a general speedup.

## Early matching validation, 2026-10-05

- Independent worktree synchronized to GitHub/A100 without switching live API/workers or interrupting existing matching.
- Full backend suite: 416 passed, 3 skipped. Coverage includes three matching entry points' single-GPU behavior, real progress labels,
  GPU6/7 isolation, configuration/read-only counts, and original cloud API contracts.
- Pinned native 4.2 successfully loaded the FAISS tree. Six real-feature copies in an isolated directory completed
  exhaustive, sequential+loop, and vocabulary-tree matching with exit code 0 and one connected six-image geometric-match component each.
  Original DB hash was unchanged; no GPU occupancy, App job submission, or data deletion.
- Smoke tests used CPU brute-force SIFT and 8 matching threads to avoid taking GPUs; they prove command/tree compatibility only.
  The pinned build's default CPU nearest-neighbor path raised a FAISS inverted_list_context exception, so the test script explicitly
  selected CPU brute-force matching. **Online CUDA matching and 32-thread settings were entirely unchanged.**
- Smoke tests are not full-scene reconstruction, GPU timing benchmarks, or final-quality acceptance; small-sample times are not speedup evidence.
  Before release, compare real processing time, registration rate, SfM connectivity, and final PLY/MP4 on the same video and large image set.

## GPU BA and online tests, 2026-10-05

- The user explicitly requested cancelling the original Mill19 job and retesting with GPU BA. Original job `5c7e0b719a894237937eaa6586f88e55`
  stopped safely through App cancellation: cgroup inactive/dead, original mapper exited, GPU lease settled.
  All 1,920 originals and old logs remain intact. No other cancelled test jobs were deleted or resubmitted.
- After GPU BA changes: 428 passed, 3 skipped; Ruff and diff checks passed.
- Two isolated smoke rounds on a model with 90 real registered cameras produced complete Ceres reports containing, respectively,
  `Dense linear algebra library CUDA`、`Sparse linear algebra library CUDA_SPARSE + AMD`；
  both exited 0 without CPU fallback; all reference-model binary hashes were unchanged.
  Reference sparse/0 had only 4 images, and the first smoke run correctly detected CPU execution and failed acceptance; final validation used sparse/1 with 90 images.
- Only the owned API/OOOSplat worker switched to this branch, retaining old systemd overrides and audit backups;
  TUS, Nginx, NeuxScan, and GPU6/7 were unchanged. Web/APK assets retained the original release bundle.
- App API retry created full rerun job `2a4bd025a35d4d008cbb67333b552691`, using the same upload,
  balanced15K, exclusive GPU0, all 1,920 images, and a new database without old exhaustive matches.
  Real GPU feature extraction began at 10:44; this is not completed quality acceptance. Full timing, registration, and artifact metrics awaited completion.
- Runtime evidence is stored on the data disk under `api-tests/20261005_adaptive_matching/`:
  `app-gpu-ba-rerun.json`、`gpu-ba-smoke-90-v2/report.json`、`pre-deploy-backup/`。

References: [COLMAP matching tutorial](https://colmap.github.io/tutorial.html#feature-matching-and-geometric-verification),
[pinned 4.2 source parameters](https://github.com/colmap/colmap/blob/be5e29168d4aff238409d60424812df66aac919f/src/colmap/controllers/pairing.h),
[pinned GPU BA implementation](https://github.com/colmap/colmap/blob/be5e29168d4aff238409d60424812df66aac919f/src/colmap/estimators/bundle_adjustment_ceres.cc),
[official vocabulary trees](https://demuc.de/colmap/#vocabulary-trees).
