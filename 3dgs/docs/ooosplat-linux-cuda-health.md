# OOOSplat Linux GPU Memory Detection Fix

## Cause and Scope

Pinned upstream aad3b3242 checks Windows cudart64_,curand64_,
onnxruntime_providers_cuda.dll,and desktop bundle manifests. The service uses
verified native Linux COLMAP4.2 and Brush in isolated A100 containers, without
these Windows files. Actual GPU engines were misreported as CPU/unknown VRAM,
selecting HighLow:3200/200K Gaussians. Louvre12730K hit200K around step2001 and
could not expand capacity thereafter.

## Fix

- tools/ooosplat-headless/build.rs generates health adaptation only in build
  output. Vendor stays clean/pinned. Source snippets must uniquely match or fail.
- Linux verifies native COLMAP help says COLMAP ... with CUDA), while all three
  engine commands must launch. A --use_gpu option alone is not compiled-CUDA proof.
- Without Windows bundle manifests, retain upstream driver/compute requirements
  and actually run nvidia-smi.
- Query only leased GPU, matching single CUDA_VISIBLE_DEVICES within0-5.
  Never use whole-host/two-card VRAM or borrow6/7.
- Official quality/planner/COLMAP/Brush modules stay unchanged.40GB restores
  HighLarge:30K,source long edge,4M ceiling (raised upstream if initial SfM points
  exceed it),threshold2e-5,growth fraction0.3,cutoff25K,interval200. Existing OOM
  emergency retry remains; no guarantee arbitrary8K scenes avoid OOM.
- New CLI directory /data1/axzt/toolchains/ooosplat-full/releases/linux-cuda-health-v1/;
  keep old CLI. New ooosplat-command.json records engine_health_profile.

## Build and Rollback

Use independent A100 Rust toolchain with existing Cargo cache/target:

```bash
PATH=/data1/axzt/toolchains/ooosplat-full/prefix/bin:$PATH CARGO_HOME=/data1/axzt/toolchains/ooosplat-full/cargo CARGO_TARGET_DIR=/data1/axzt/toolchains/ooosplat-full/target cargo build --locked --offline --release --manifest-path tools/ooosplat-headless/Cargo.toml --bin splatstudio-linux-cuda-health
```

After health/unit tests install as splatstudio in the new release directory,
never overwrite old splatstudio. No App rebuild: all clients use the same
service/API/queue. Roll back to previous main/CLI only with no running jobs;
leave the retained stage branch alone.

## Evidence and Limits

161 Rust tests pass, including40GB ->HighLarge/4M. Real task-engine health reports
GPU1,40960MiB,CUDA/ready,single device. Full-scene timing/quality still needs new
App API runs; health success is not30K quality acceptance. Single-camera
assumptions remain: Louvre photos span24-71mm but share SIMPLE_RADIAL. Keeping
that calibration isolates budget effects; this fix cannot promise all blur is solved.
