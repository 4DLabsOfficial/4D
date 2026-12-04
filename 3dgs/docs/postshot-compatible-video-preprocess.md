# OOOSplat video preprocessing and acceptance

Development and four-way comparison branch: `experiment/postshot-preprocess`, based on `main` at `b390820`.
Merged into `main` after user acceptance on 2026-10-07. Backup `stage` and existing API, training, and scheduling protocols remained unchanged.

## Only two concepts are adopted

1. **Choose a nearby sharper frame**: OOOSplat first generates its official initial-frame and recovery-candidate plans. Within at most ±2 original video frames of each candidate, rank clarity using Stage's Laplacian score. Adjacent windows do not overlap, and first/last candidate anchors are preserved. Initial count, candidate count, ordering, and official recovery budget remain unchanged. There is no blur threshold and low-score frames are not discarded. Final extraction still uses official FFmpeg; only temporary scoring images are reduced. Timestamps use actual source PTS and support variable frame rate and rotation metadata.
2. **Paired undistortion**: video calibration retains the existing shared-camera approach. After SfM, native COLMAP `image_undistorter` supplies Brush with matching undistorted images and the actual PINHOLE or equivalent zero-distortion camera. The exact COLMAP output model is used; for zero distortion, COLMAP may retain the original model type. Original images and calibration are preserved, with no additional downsampling. If the source has Alpha, resample the original Alpha using the same source/target camera mapping because COLMAP's RGB output drops transparency. No background segmentation or synthetic Alpha is added.

Postshot is closed-source. This work neither reproduces Splat3 nor claims equivalent results.

## Retained design

- Pin OOOSplat source to `aad3b3242b372cb51841a45fc4064c6d03ce5250`, leave vendor code unchanged, and integrate optional preprocessing through an explicit build overlay.
- Native COLMAP 4.2 CUDA feature extraction/matching, GPU BA requests, and official thresholds/fallbacks.
- At most 500 images: current OOOSplat pipeline. More than 500: existing two-level SfM. Do not reimplement main-map motion/clarity keyframe selection or SIFT reuse.
- Brush 0.3 training with three official presets: fast 8k, balanced 15k, fine 30k. No densification, training-resolution, or Gaussian-budget changes.
- Image datasets retain main's current multicamera undistortion and do not use the new frame-selection logic.
- Retain API, uploads, FIFO scheduling, progress, full-original-duration trajectory video, and SOG publication. Use GPUs 0-5 only, never 6/7.

**Not imported**: WorldMirror, Sim(3), fixed WM Gaussians, 32-frame/952-resolution limits, WM cropping, gsplat training, PPISP, extra quality gates, BA convergence changes, or multi-GPU densification.

## Switches and retesting

Set `OOOSPLAT_VIDEO_PREPROCESS`:

| Value | Nearby sharper-frame selection | Paired undistortion |
|---|---|---|
| `off` | Disabled, baseline | Disabled, baseline |
| `clarity` | Enabled | Disabled |
| `undistort` | Disabled | Enabled |
| `both` (main default) | Enabled | Enabled |

Compare all four settings with the same complete video, quality preset, and single-GPU budget. Training-view PSNR/SSIM/LPIPS are diagnostic fitting metrics, not independent test-set results. They alone cannot establish better quality; inspect PLY and full trajectory MP4 too.

Evidence: algorithm name, `video_quality_receipts`, and `undistortion_receipts` in `summary.json`. Working-directory `video-quality.json` records every frame replacement, actual PTS, clarity score, and analysis time. All new preprocessing runs inside the existing job process tree and uses existing cancellation and GPU locks.

## A100 deployment

Experiment directory: `/data1/3dgs/projects/gsplat-postshot-preprocess`.
Live main directory: `/data/3dgs/projects/gsplat-ooosplat-large-datasets`.
Versioned CLI: `/data1/3dgs/toolchains/ooosplat-full/releases/postshot-video-preprocess-v1/splatstudio`.
The main entry point uses this CLI after four-way acceptance; the older `arc-multicamera-v1` CLI remains available for rollback.
Do not overwrite the old CLI. Live workers' `--repo` still points to the original main directory.

Alpha geometry helper environment (create separately at the root of each deployed repository):

```bash
/data/3dgs/toolchains/colmap4-ceres-cudss/venv/bin/python -m venv --system-site-packages .venv/geometry
.venv/geometry/bin/pip install Pillow==12.1.1
```

Clarity analysis reuses the existing CPU OpenCV environment by default. A path containing gsplat-ppisp **does not mean PPISP is enabled**. Override with `OOOSPLAT_VIDEO_ANALYSIS_PYTHON`; use `OOOSPLAT_VIDEO_GEOMETRY_PYTHON` for the Alpha helper.

Basic local tests:

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest scripts/tests/test_ooosplat_video_preprocess.py
```

A100 native geometry tests require an isolated environment with pytest, NumPy, OpenCV, and Pillow:

```bash
OOOSPLAT_TEST_NATIVE_UNDISTORTION=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
  .venv/tests/bin/python -m pytest scripts/tests/test_ooosplat_native_undistortion.py
```

## Acceptance status

First-round acceptance completed on 2026-10-07: 567 Python tests passed (3 existing skips), and 166 Rust tests passed. Native COLMAP tests covered RGB, RGBA, distorted cameras, and zero-distortion cameras. The pinned vendor source was unchanged. Implementation commit `dc9c2d6` was synchronized locally, to GitHub, and to A100.

The real input was the existing complete phone video `sample-video.mp4`: 32.941 seconds, 988 source frames, 720 x 1280. All four runs used the official balanced 15,000-step preset and one GPU per job (physical GPUs 0-3), registered 264/264 images, and produced PLY and full trajectory MP4 outputs.

| Group | Gaussians | PLY size (MiB) | Elapsed time (seconds) | Fitting PSNR | Fitting SSIM |
|---|---:|---:|---:|---:|---:|
| Original `off` | 464,228 | 104.48 | 673.64 | 22.0996 | 0.92507 |
| Clarity only `clarity` | 476,088 | 107.15 | 679.63 | 21.9061 | 0.92600 |
| Undistortion only `undistort` | 439,199 | 98.85 | 663.14 | 22.3633 | 0.92922 |
| Both enabled `both` | 444,394 | 100.02 | 662.93 | 22.1029 | 0.92926 |

Clarity selection replaced 153/264 initial frames in approximately 4.8 seconds; the official candidate pool remained 395 frames. Video undistortion took approximately 5.0-5.3 seconds. Shared-camera count was unchanged and output used the actual PINHOLE model: for example, only-undistort mapped 720 x 1280 source images to native 719 x 1284 output. No additional scaling/cropping policy was introduced; geometry used COLMAP's published dimensions and intrinsics exactly. All previews were 16 FPS and 32.9375 seconds (rounded to output frames), without truncation or speedup.

**Interpretation limits**: these are registered-training-view fitting metrics at longest side 952, not held-out quality or centimeter-level geometry accuracy. Undistorted groups use different target images/canvases, so scores are not a strict same-pixel test-set ranking. SfM/Brush retain their original stochastic behavior. The initial four tasks launched concurrently; the latter two groups were rerun after environment fixes, so elapsed times are not a controlled speed ranking.

Observation: nearby clarity selection offered no significant improvement on this video. Paired undistortion corrected the geometry mismatch between pinhole training and distorted inputs, slightly improved fitting SSIM, and showed only small visual differences in the 15-second comparison render. More videos with different lenses/blur levels are needed; this does not establish general superiority over old main. Nothing was deployed during initial four-way acceptance; the user subsequently approved merging both changes into main.

The first end-to-end run exposed a system Python without Pillow. Detection was changed to stdlib PNG IHDR/tRNS inspection, with a `python -S` regression. Diagnostics from both failed attempts were retained; fixed runs succeeded in new directories without overwriting old jobs.

A100 artifact root: `/data1/3dgs/3dgs_experiments/postshot_preprocess_20261007`. Current four directories are `off`, `clarity`, `undistort_fixed`, and `both_fixed`. `ablation.json` retains successful attempts and initial failures. Inspect each directory's `results/model.ply`, `results/trajectory_color.mp4`, and `summary.json` directly.

The four MP4 files and summaries were downloaded to local worktree `artifacts/postshot-preprocess_20261007/{off,clarity,undistort,both}/` (Git-ignored; only code/documents are uploaded, not source videos or models).
