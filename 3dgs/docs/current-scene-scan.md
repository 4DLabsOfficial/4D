# Current Single Reconstruction Algorithm (Historical Stage Specification)

Branch: stage. App name: Video Reconstruction. Internal task: reconstruction.
In this specification clients/backends no longer distinguish scene/object/quality;
new jobs and historical retries use one pipeline:

```text
Phone video
  +-- 1 FPS -> 16-frame chunks, overlap4 -> GPUs4/5/7 WorldMirror2.0 BF16
  +-- 8 FPS full-resolution lossless PNG -> PyCOLMAP4.2 four-GPU CUDA SIFT
        -> 30-frame temporal neighbors + vocabulary loops
        -> 300-400-image main map -> remaining real frames + triangulation
        -> CUDA Ceres/cuDSS global BA (no CPU fallback)
  -> chunk RANSAC + orientation-constrained Sim(3)
  -> failed intervals retry with8-frame chunks/overlap4; skip unreliable transitions
  -> merge confident initialization, at most6M Gaussians
  -> four-GPU gsplat DefaultStrategy, batch2/GPU, SH3, full-resolution, packed
  -> global batch8, actual10,000 steps, opacity prune0.005
  -> merge all four rank checkpoints/shards
  -> model.ply + checkpoint.pt + trajectory_color.mp4
  -> splat-transform -> model.sog
```

Algorithm ID:
`worldmirror2-chunks-colmap42-sequential-loop-sim3-gsplat-default-sh3-multigpu`.

## Fixed Configuration

| Item | Value |
| --- | --- |
| Real video frames | 8FPS full-resolution PNG |
| WorldMirror | 1FPS,16/chunk,overlap4,long edge952,BF16 |
| Merged initialization | At most6M Gaussians |
| Camera solve | CUDA PyCOLMAP4.2, single OPENCV camera,30-neighbor sequential matching/vocabulary loops |
| Two-level SfM | 300-400 main images, then all remaining real images |
| Global BA | CUDA Ceres/cuDSS; fail on CPU fallback |
| SfM component | Most registered images |
| Main alignment gate | At least12/16 center inliers, median center error <=2% scene radius, rotation <=3 degrees |
| Recovery | 8-frame chunks/overlap4; skip persistent failures |
| Trainer | gsplat DefaultStrategy, SH3,packed,full-resolution,10K steps |
| Global batch | 8 real views/step, approximately80,000 samples |
| Opacity pruning | 0.005 |
| GPUs | gsplat0-3;SfM0-3;WorldMirror4/5/7 |
| Worker | Only gsplat-worker@0, concurrency1 |
| PPISP | Disabled |

## Multi-GPU Semantics

Four ranks hold distinct Gaussian shards and independently sample two views
from one training set.10K is global steps, not divided by GPU count;80K samples
are not80K distinct images. Distributed rasterization/synchronization occurs each
step; merge all ranks afterward.

There is no NVLink. NCCL2.27 P2P/cuMem hangs on the first collective on this PCIe
topology, so gsplat uses shared-memory transport and asynchronous error handling.
Four cards xbatch2 retain globalbatch8 with fewer all-to-all peers. One serial
worker prevents simultaneous jobs sharing this GPU group.

## Alignment Recovery

Keep16-frame primary chunks rather than reducing a long video to sparse views.
Only failed intervals get8-frame subdivision. Recovery still requires center
and rotation residual gates, not merely inlier counts. Unreliable white-wall,
fast-turn, or blurred intervals remain missing instead of contaminating geometry.
Subway video4c2f887e92364b5ebb9731e092b769ab previously failed at56% despite196/196
COLMAP registrations:16-frame chunks had10 and4 inliers. Local subdivision
yielded reliable8/8 blocks and allowed completion.

## Global-Batch8 Baseline

Same580-frame video, COLMAP poses, and6M initialization; four cards xbatch2,10K:

- Final Gaussians:1,415,102;PSNR32.889622;SSIM0.960417.
- Refinement/merge/evaluation/preview wall time:563seconds.
- PLY333,965,550bytes;peak8,642MiB/GPU.

Comparable eight-card xbatch1,10K produced1,420,081 Gaussians and32.7262dB.
Trainer time fell from9m08s to8m08s. Pruning remains default0.005.

## Artifacts and Entrypoints

- results/model.ply: merged full SH3 model.
- results/checkpoint.pt: merged four-rank checkpoint.
- results/trajectory_color.mp4: registered-camera preview.
- summary.json: WorldMirror/COLMAP/alignment/evaluation.
- output/model.sog: mobile PlayCanvas model.
- output/manifest.json: algorithm/parameters/GPU/checksums.

Entrypoints: scripts/run_worldmirror_3dgs.sh, prepare_worldmirror_chunks.py,
prepare_worldmirror_fallback_chunks.py, align_worldmirror_chunks.py,
merge_gaussian_chunks.py, merge_distributed_gsplat.py, and
services/backend/src/gsplat_service/pipeline.py.
