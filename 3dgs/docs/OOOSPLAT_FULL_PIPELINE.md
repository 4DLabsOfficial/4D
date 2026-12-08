# OOOSplat Full-Pipeline Integration

This experiment directly builds/calls the original `ooolabdev/ooosplat` CLI,
pinned at `aad3b3242b372cb51841a45fc4064c6d03ce5250` in the
`third_party/ooosplat` submodule. Algorithm files are unmodified.

## Algorithm

- Video: official balanced planner, initial 8 FPS and official backfill rules;
  never truncate to a short clip.
- Images: all originals in natural order, preserving real alpha. For 16-bit
  RGBA PNG, restore the earliest successful experiment's Pillow alpha decoding
  as requested. Keep CLI-derived masks for audit; other masks, including 8-bit,
  and original bytes remain unchanged. See [recipe](ooosplat-successful-recipe.md).
- SfM: requested Stage5-compatible COLMAP4.2 CUDA SIFT extraction/matching with
  shared SIMPLE_RADIAL, sequential video or exhaustive photo matching, official
  incremental mapper and video bridge backfill.
- Training: official Brush0.3.0 balanced 15,000 steps, long edge1920,
  refine_every=200, growth_grad_threshold=3e-5, growth_select_fraction=0.2,
  growth_stop_iter=12000. Parsed project state.json is authoritative.
- No WorldMirror, gsplat trainer, PPISP, or custom pose-quality gate.

`tools/ooosplat-headless` directly references upstream Rust modules/CLI files,
removing only desktop GUI build dependencies. Apache-2.0 and third-party licenses
remain in the submodule.

## Service and Presentation Adaptation

Retain local/cloud upload, login, query/cancel/delete, and callbacks. API-created
real jobs enter an independent durable FIFO, without invented checkpoints or
completion. Queued processing_seconds=0; timing starts after GPU acquisition
and includes publication.

Brush uses one leased GPU UUID exposed through Docker Vulkan. Never use GPUs6/7.
GPUs0-5 allow six independent jobs, with each job's COLMAP, Brush, preview, and
SOG always on its same card. FIFO prioritizes submission order; this is job
concurrency, not six-GPU Brush training. Independent systemd cgroups, durable
leases, and physical-card locks preserve execution identities across coordinator
restarts without duplicate training or heartbeat-only failure decisions.

Upstream Linux detection labels COLMAP CPU; the adapter explicitly forces
use_gpu=1 and maps the leased physical card to local CUDA0. Actual parameters
and CUDA logs are recorded in colmap.log; the upstream label is not evidence.
No fake Windows CUDA DLL or modified upstream geometry/training source is used.
16-bit alpha decoding is documented compatibility with the successful recipe,
not an upstream-default claim. There is no disguised multi-GPU training.

Deliver complete Brush PLY, App SOG, and model.mp4. SOG uses splat-transform3.4.2
inside a leased-GPU-only container, without slow CPU compression or accidental
GPU6/7 selection. MP4 renders PLY along all real registered cameras: full original
video timeline, or ordered 0.5 seconds/image for photos. gsplat performs only
additional preview rasterization/metrics, not training. PSNR/SSIM at long edge952
are fitting-view checks, not held-out results or exactly Brush's Vulkan renderer.

## Startup

```bash
PYTHONPATH=services/backend/src python -m gsplat_service.ooosplat_experiment api --repo /data/3dgs/projects/gsplat-stage5-ooosplat-hq --online
PYTHONPATH=services/backend/src python -m gsplat_service.ooosplat_pool pool --repo /data/3dgs/projects/gsplat-stage5-ooosplat-hq --gpus 0,1,2,3,4,5
```

`--online` listens on internal8765 with existing static resources/platform
configuration. Without it the API binds only127.0.0.1:8772 for pre-switch testing.
Data is fixed at `/data1/3dgs/3dgs_app`; old Stage5 and artifacts remain available
for rollback. systemd selects current source via `/usr/bin/env PYTHONPATH=...`
in ExecStart: old private EnvironmentFile values override Environment=, so
WorkingDirectory or Environment= alone cannot ensure the right imports.

## Cloud Compatibility and Export Repair

ExternalJobIO retains submit/query/cancel, tokens, video download, upload-ticket
requests, three artifact uploads, and callbacks. Internal GPU queues do not
change client formats. SOG mounts results/ read-only for PLY and output/ writable;
they need not be one directory. A restricted export-repair tool can repair
SOG/publication after successful training but failed legacy directory checks,
preserving failure events and PLY/MP4. Add new execution intervals; do not count
pre-repair waiting as computation.
