# Stage two-level SfM experiment (2026-09-22)

Input: the same 80.77-second phone video used by the 646-frame stage baseline.
Training is four-GPU gsplat DefaultStrategy, SH degree 3, 10,000 updates in all
three runs. Production `main` was not changed.

| Pipeline | Total | Registered views | Sparse points | Gaussians | PSNR | SSIM |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Previous stage sequential+loop baseline | 2166 s | 646/646 | 94,505 | 4,354,042 | 30.8043 | 0.942312 |
| Scheme A: parallel WorldMirror + two-level SfM | **1507 s** | **646/646** | **110,137** | 3,817,593 | 30.6765 | 0.940725 |
| Scheme A: verified CUDA+cuDSS BA | diagnostic run\* | **646/646** | **110,409** | 3,821,928 | 30.7046 | 0.941216 |
| Scheme B: WorldMirror seed + incremental registration | 2201 s | 587/587 | 56,741 | 3,970,335 | 29.4686 | 0.917039 |

## Scheme A

- Decode and retain all 646 observations at 8 FPS.
- Select 400 motion/clarity keyframes for the main incremental map.
- Register the remaining 246 images with COLMAP `image_registrator`.
- Re-triangulate all observations and run one GPU Ceres global BA.
- Run primary and candidate WorldMirror chunks on spare GPUs while SfM runs.
- Select only recovery chunks overlapping failed primary intervals, then align
  accepted chunks to the final COLMAP map and initialize gsplat.

SfM took 947.205 seconds: feature extraction 19.229, matching 403.070, main
mapping 416.040, remaining registration 14.494, all-view triangulation 59.502,
global BA 27.880, and undistortion 5.286 seconds. Although this run requested
GPU BA, its installed Ceres lacked cuDSS and silently fell back to a CPU sparse
solver. All WorldMirror work
finished before SfM, so its wait was hidden. Against the previous stage run,
total wall time fell by 659 seconds (30.4%) while PSNR changed by -0.128 dB and
SSIM by -0.00159.

Result:
`/data/3dgs/3dgs_experiments/scheme_a_twolevel_parallel_fe3c_20260922`

### Verified CUDA+cuDSS rerun (2026-09-23)

Stage now builds an isolated COLMAP 4.2 + CUDA Ceres + cuDSS toolchain and
rejects the task if Ceres reports a CPU fallback. On the same 646-frame input,
SfM took 843.271 seconds: feature extraction 19.244, matching 399.852, main
mapping 325.288, remaining registration 15.967, all-view triangulation 54.850,
verified CUDA+cuDSS global BA 20.979, and undistortion 5.478 seconds. This is
103.934 seconds faster than the original Scheme A SfM.

The same 12 accepted WorldMirror chunks produced 3,821,928 final Gaussians.
Four-GPU 10K training took 365.69 seconds and full-model validation reached
PSNR 30.7046 and SSIM 0.941216. NCCL 2.27's P2P/cuMem transport deadlocked at
the first collective on this PCIe-only host, so stage pins the stable shared
memory transport for gsplat.

\*The end-to-end timer includes diagnosis and deliberately aborted NCCL runs,
so it is not compared with the uninterrupted 1507-second baseline. Phase
timings above are measured from the successful stages.

Result:
`/data/3dgs/3dgs_experiments/scheme_a_twolevel_cudss_fe3c_v3_20260923`

## Scheme B

- Run one global WorldMirror inference, keep its 48 cameras fixed, and register
  539 additional real observations into that coordinate system.
- The official selector initially returned 54 frames. Four 40 GB A100s require
  a uniform 12 frames per sequence-parallel rank; the selection is therefore
  reduced uniformly to 48 frames without changing resolution or model weights.
- All 587 prepared views registered, but repeated incremental BA consumed
  1545.165 of the 1603.581 registration seconds.

The WorldMirror seed route is slower and scores lower. Its validation set is
not pixel-identical to Scheme A because it uses 587 WorldMirror-cropped
observations at 532x952 rather than the 646-frame full stage dataset, so its
metrics are directional rather than a strict paired comparison. The strictly
paired result is Scheme A versus the previous stage baseline.

Result:
`/data/3dgs/3dgs_experiments/scheme_b_worldmirror_seed_all8fps_fe3c_20260922`

## Decision

Use Scheme A as the stage candidate. It preserves every 8 FPS training image,
improves sparse geometry, cuts end-to-end time by about 30%, and avoids fixing
all later cameras to the less accurate global WorldMirror seed. Keep Scheme B
only as an experimental reference.
