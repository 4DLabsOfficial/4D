# Stage5 / OOOSplat HQ Independent Experiment

Baseline: Stage5 c846e3e. Production Stage5 code, service, and defaults remain
unchanged. Experiment branch: `experiment/stage5-ooosplat-hq`.

## Implemented Differences

- WorldMirror retains official selection, at most 32 images, 952 resolution,
  BF16, and full Gaussian initialization.
- Actual training/SfM images independently preserve aspect ratio with a 1920
  long-edge ceiling, never upscaling small inputs; original frames are retained.
- Record WorldMirror-pixel to real-frame transforms per image and transform
  fx/fy/cx/cy, without changing poses/Gaussian coordinates. Short-edge rounding
  to multiples of 14 creates anisotropic scaling; one focal multiplier is wrong.
- CUDA SIFT uses 1600 long edge and 8192 features. Transparent PNG alpha is
  preserved with official COLMAP feature-mask naming. Ordinary RGB videos gain
  neither segmentation nor alpha loss; photo transparency loss is not a new default.
- The independent SfM fallback tests shared SIMPLE_RADIAL for fixed lenses,
  keeping caches, two-level maps, real cameras, and Sim3 checks. This is not a
  calibration claim for zoom, multiple cameras, or mixed datasets.
- Photo sets of at most 400 images use CUDA all-pairs; videos/large sets retain
  sequential matching plus vocabulary loops.
- Four GPUs x batch2, 10K steps, SH3, and existing three training branches and
  predicates remain. Sparse SfM uses `simple_trainer.py` default densification
  and zero regularization; dense WorldMirror keeps its own refinement settings.
- `scene_dense_refinement=extended` is a separate ablation extending only the
  dense-initialization densification cutoff from 1000 to 5000. Regularization
  and budget stay fixed. Do not mix this with sparse policy or assume improvement.

## App Testing Without Switching Production

A loopback-only experimental API reads the same task database and saves an
immutable plan for the specified branch before admission. The production
coordinator honors that plan and runs experimental scripts through the same
FIFO, GPU leases, and publication path. The production API remains on its old
branch; ordinary uploads create no experiment plan. Do not start another GPU
coordinator. Only GPUs 0-5 are allowed: WorldMirror single-card 4/5, SfM4/5,
gsplat0-3; never6/7.

Enable `GSPLAT_PIN_PIPELINE_ON_ADMISSION=true` and
`GSPLAT_SCENE_QUALITY_PROFILE=ooosplat-hq` on the experimental API. Defaults
retain original Stage5 behavior. Admitted code is immutable; revisions require
a new fixed commit/runtime directory.

## Acceptance

First test pixel projection, original/alpha preservation, real PyCOLMAP4.2
camera mapping, shell stages, and API transactions. Then submit the complete
Wukong, indoor-flowers, and aerial videos through the App API, without cutting
them to ten seconds. Keep separate App tasks and compare PLY/SOG/full trajectory
MP4, registration, point counts, actual timing, PSNR/SSIM/LPIPS. HY validation
overlaps training images: label metrics as fitting-view, not held-out quality.
More Gaussians, higher PSNR, or completion do not establish geometry/detail
acceptance; inspect rendered outputs.
