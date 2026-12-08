# OOOSplat 0.6 experiment branch

Original branch: `experiment/ooosplat-060`, based on main `75a0b77`. On 2026-10-07 the user authorized merging the validated version into `main` and updating all four Apps. Statements below such as "main unchanged" or "UI unchanged" describe earlier experiment rounds; current configuration follows the final complete upstream presets and main README. Historical results are retained.

## Changes

- Pin OOOSplat `0.6.0` (`c49963e`), COLMAP `4.2.1` (`bd1fcf6`), and OOOBrush `ooo-v1.0.0` (`866a7d6`). Lock source and binary versions and verify package/engine SHA256 before use.
- Initial comparison used new official balanced **15k / 1920 / 1-million budget / 0.002 / 0.12 / 13k**. The user then requested only quality/stability improvements, not reduced budgets. For **new jobs**, balanced stayed 15k / 1920, removed the newly added million-point cap, and retained main's densification ratio 0.2 / stop 12k; the new engine's gradient units and corresponding 0.002 threshold remained. Initial jobs' parameters were not changed while running.
- New OOOBrush 3D Mip filtering, oversized screen-space Gaussian splitting, and training implementation come directly from upstream. Do not apply its gradient threshold to old Brush 0.3. The 3D filter is baked into PLY scale/opacity and remains compatible with current PLY/SOG viewers; no extra 2D Mip mode requiring a specialized renderer is forced on.
- BA reuses official `colmap_ba::select_for_mapper`: only when keypoints and verified matches **both reach 2 million** and a real Caspar probe passes does it use local Ceres / global Caspar; otherwise Ceres CPU. Retry Ceres once only after Caspar process failure, not repeatedly for ordinary warnings. This does not force all BA onto GPU.
- RGBA uses official native 8/16-bit masks (thresholds 128/32768) and original-color handling. Keep full Alpha for training; do not premultiply SfM colors or synthesize background segmentation. The old Pillow mask compatibility patch remains only on the old-engine path.
- New configuration is centralized in pinned source `config/pipeline-optimization.json`, supporting official `OOOSPLAT_PIPELINE_CONFIG` overrides. Actual training state is recorded in each job's `summary.json`; use it and logs as evidence.

## Retained engineering design

One phone shares intrinsics by default. Keep nearby clarity selection and paired video undistortion; retain all dataset images. At most 500 images use the corresponding upstream matching/mapping path; larger sets use a 500-image main map, remaining-frame registration, triangulation, and global BA. Two-level SfM calls the same official BA selector, with strict dynamic-library isolation between old PyCOLMAP model readers and the new standalone COLMAP.

Local/cloud API, uploads, callbacks, cancellation/deletion, queues, and Android/iOS UI contracts remain unchanged for this experiment. Use GPUs 0-5 only, one leased GPU per task, never 6/7. Do not enable the desktop unauthenticated MCP service or replace existing server scheduling.

## Directories and build

- Local code: `/home/developer/gsplat-ooosplat-060`
- A100 code: `/data1/3dgs/projects/gsplat-ooosplat-060`
- New engine: `/data1/3dgs/toolchains/ooosplat-060`
- Isolated Rust 1.95: `/data1/3dgs/toolchains/ooosplat-060-rust/prefix`
- Build artifacts: `/data1/3dgs/toolchains/ooosplat-060-target`
- Test data/results: `/data1/3dgs/3dgs_experiments/ooosplat-060-20261007`

Initial public-engine installation (must use a new empty directory; existing dependencies are not overwritten):

```bash
python3 scripts/ooosplat_060_runtime.py --install /data1/3dgs/toolchains/ooosplat-060
python3 scripts/bootstrap_ooosplat_geometry_a100.py
```

Build and tests:

```bash
export PATH=/data1/3dgs/toolchains/ooosplat-060-rust/prefix/bin:$PATH
export CARGO_HOME=/data1/3dgs/toolchains/ooosplat-full/cargo
export CARGO_TARGET_DIR=/data1/3dgs/toolchains/ooosplat-060-target
export CARGO_BUILD_JOBS=8
cargo test --locked --manifest-path tools/ooosplat-headless/Cargo.toml --lib
cargo build --locked --release --manifest-path tools/ooosplat-headless/Cargo.toml --bins
```

Install the two new outputs as `splatstudio` and `ooosplat-ba-select` in the new engine directory; do not replace the production CLI. Normal API integration remains `scripts/run_ooosplat.sh`.

## Validation record

- The new engine reported `COLMAP 4.2.1 (bd1fcf6, with CUDA)` and `brush-cli 1.0.0`; isolated build passed.
- Rust tests for official modules and integration: 228 passed, 2 existing external integration tests ignored; includes RGBA8/16 boundaries, original colors, real transparency detection, BA thresholds, Caspar failure recovery, and all training presets.
- Final backend/API/video-preprocessing regression: 565 passed, 3 existing optional native tests skipped, including new library-isolation and failed-output protection cases.
- Official three-view Caspar **execution probes passed** on A100 GPU2/GPU3; this proves backend availability, not speed or quality superiority.
- Complete real phone video `sample-video.mp4` (32.94 seconds), default 15k: passed, 264/264 images registered, 361,078 final Gaussians. Pipeline including metrics/trajectory rendering took 696.43 seconds (about 11.61 minutes, plus SOG export); PLY 85,216,024 bytes, SOG 7,333,621 bytes, MP4 5,026,541 bytes. Full MP4 decoding and SOG ZIP CRC passed. Training-view PSNR 31.38, SSIM 0.9605; not evidence of unseen-view quality.
- Isolated default-15k validation of 90 raspberry RGBA images completed: 90/90 registered, 618,926 Gaussians, fitting PSNR 25.9028, SSIM 0.9131, pipeline 1,172.94 seconds; MP4 decoding and SOG CRC passed. That standalone run explicitly borrowed another worktree's geometry Python, so it does not prove the App default environment was configured.
- Regression covers thresholds, duplicate-BA ownership, and failure protection for the >500-image two-level path; native full-pipeline validation at that scale was not completed in this round.
- The user subsequently authorized a temporary App switch to the experimental version. Among 7 real App API tests, the raspberry job failed before paired Alpha undistortion because this worktree lacked `.venv/geometry/bin/python`. All 90 cameras had registered, so it was neither SfM nor VRAM failure. Other tests are documented separately; standalone validation does not replace App acceptance.

### App geometry helper environment fix

- Run the bootstrap above to create an independent `.venv/geometry` for **this worktree**, inheriting native PyCOLMAP and pinning Pillow 12.1.1 without changing older environments.
- Validate Python, Pillow, NumPy, and PyCOLMAP before reconstruction, recording actual executable/versions in `ooosplat-command.json.geometry_runtime`. Isolate Alpha-warp libraries from the new COLMAP 4.2.1 engine.
- Remove cross-worktree hardcoding from standalone validation and use the App default path. Explicit `OOOSPLAT_VIDEO_GEOMETRY_PYTHON` now propagates from the queue into systemd child jobs instead of existing only in the coordinator.
- Do not skip Alpha or change cameras/matching/BA/training budgets, and do not overwrite failed partial outputs. Normal retry API creates a new workspace. Full fix acceptance requires new App retry artifacts/logs, not environment probes alone.
- Backend regression after the fix: 548 passed, 3 existing optional native tests skipped; 91 affected cases passed, plus Ruff E4/E7/E9/F/I and `git diff --check`. Unit tests isolate native runtime; real A100 dependency probes passed separately. This does not yet establish completion of a new App retry.

### Current configuration: restore complete upstream 0.6.0 presets (2026-10-07)

Earlier user-requested tests removed the million-point cap and retained main's densification budget; those settings/artifacts remain for comparison. The user now requests upstream configuration. Current `upstream-060-training-v1` reads every preset from pinned official `pipeline-optimization.json` without overriding training parameters.

| Preset | Training steps | Configured Gaussian cap | Densification selection ratio | Stop densification step |
| --- | ---: | ---: | ---: | ---: |
| Fast | 8,000 | 500,000 | 0.11 | 7,000 |
| Balanced / standard | 15,000 | 1,000,000 | 0.12 | 13,000 |
| Fine Low | 30,000 | 1,200,000 | 0.13 | 21,000 |
| Fine Standard | 30,000 | 1,500,000 | 0.14 | 23,000 |
| Fine Large | 30,000 | 4,000,000 | 0.15 | 24,000 |
| Fine Emergency | 30,000 | 1,000,000 | 0.10 | 16,000 |

Fine preset selection uses detected total VRAM: below 8 GiB or unknown selects Low, 8-12 GiB selects Standard, and at least 12 GiB selects Large, so an A100 40GB normally selects the 4-million budget. Low-memory handling retains upstream's bounded fallback chain without changing thresholds, resolution, gradient thresholds, RGBA, BA, 3D Mip, or oversized-Gaussian splitting.

These are **configured budgets**. Upstream actually takes `max(configured cap, initial SfM point count)`, without forcibly deleting existing initialization points; final Gaussian count need not reach the cap.

Generate an independent official `OOOSPLAT_PIPELINE_CONFIG` snapshot per new job, recorded in `ooosplat-training-config.json` and command/summary `training_budget`. Restoration applies only to subsequently started jobs; running jobs retain prior settings and historical outputs are neither overwritten nor deleted. Stable main, App UI, and local/cloud APIs remained unchanged at this experimental step.

This does not promise the new version is faster or clearer. Local/cloud API regression does not mean another real Huawei Cloud upload was performed.

Standalone validation entry (uses existing GPU locks without changing production services):

```bash
python3 scripts/validate_ooosplat_060.py \
  --gpu 2 --source /path/to/video.mp4 \
  --output /data1/3dgs/3dgs_experiments/new-empty-validation-directory
```

Artifact checks include complete MP4 decoding and SOG ZIP CRC. Metrics measure registered training-view fitting, not held-out performance.

Sources: [OOOSplat 0.6.0](https://github.com/ooolabdev/ooosplat/releases/tag/0.6.0), [official configuration](https://github.com/ooolabdev/ooosplat/blob/0.6.0/config/pipeline-optimization.json), [OOOBrush 1.0](https://github.com/ooolabdev/OOOBrush/releases/tag/ooo-v1.0.0).
