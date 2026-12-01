# Scheduling, Timing, and Export Fixes

## Resource Budget

- Physical GPUs 0-7; FIFO up to eight jobs, each with an exclusive project lease.
- Exclude any card with external compute processes, even small allocations.
  Otherwise require at least 32768 MiB free. Process names/low utilization are
  not exemptions. Failed probes or missing devices prevent dispatch.
- Recheck after acquiring the card lock and before executing. If external work
  enters between checks, keep the same FIFO job queued: no algorithm start,
  processing time, or reconstruction failure. Archive old attempt receipts;
  state recovers after restart.
- Never terminate/evict other services. Admission cannot prevent external
  software from subsequently occupying the card. Cross-project exclusion needs
  a common lock/scheduler used by all projects.
- SfM retains six slots, not eight, to preserve the CPU budget.
- New jobs explicitly cap each SfM process at 12 CPU threads: six slots budget
  72 threads, leaving room for decoding, rendering, the OS, and other services.
- Downloads remain at two concurrent transfers. Concurrency does not change
  image budgets, candidate pairs, or BA quality settings.
- Keep 1,200 frames, 500 main images, 15K training, 1M Gaussians, and existing routes.

Explicit server settings are `GSPLAT_RUNTIME_SFM_SLOTS=6` and
`GSPLAT_RUNTIME_SFM_THREADS=12`. Immutable jobs inherit them; old in-flight jobs
without a thread budget retain their frozen configuration.

All internal processes apply `ooosplat_cpu_budget`, not merely the outer engine.
This covers main-map matching/mapper, ordinary extension, recapture mapping,
LightGlue verification, and compatibility-cache matching. Receipts record actual
values: former 32/16 ceilings become 12, smaller limits do not increase. Verified
safe vocabulary indexing stays single-threaded. OpenMP/BLAS stay within budget,
preserving smaller 8/1 settings. Help/version probes get no extra arguments.
Ceres CLI and PyCOLMAP verification lack generic thread switches; do not invent
flags or claim complete internal-thread control. Keep SfM admission and supported
library environment limits. Pairs/images, GPU BA backend, error thresholds,
random seeds, and training budgets are unchanged. Thread quotas alone do not
guarantee lower per-job latency.

## Correct Timing

`timing.schema_version=2` validates resource owners. Processing is the union of
execution intervals minus evidenced waits; stage details partition that same
union. Queues/overlaps are never double-counted.

Wait records include PID, boot identity, and process-start identity to avoid
continued waiting after exit/PID reuse. Normal cancellation closes waits and
releases slots. If an uncatchable kill leaves missing records, return
`basis=unavailable, processing_seconds=null` rather than subtracting through
completion and fabricating short processing time. Read-only queries do not
rewrite historical wait ends; missing old records are not guessed.

Cloud Apps trust only new native timing or new callback `metrics.timing` saved
for the same processing job. Platform-recomputed top-level processing seconds
from created/completed timestamps cannot substitute. Unverified old timing is
not precise processing; elapsed time may be explicitly labeled "Includes queue waits".

The platform should forward the complete GET timing or preserve same-job callback
metrics, including schema_version, processing_seconds, waiting_seconds,
total_seconds, basis, and stages. No new upload parameter is required.

## Final Model Export

Based on OOOBrush `866a7d65b4d6a591ba0d52a88f8b20ea3465c1e5`,
`patches/ooobrush-bounded-export.patch` changes only export VRAM lifetime/chunking,
not losses, densification, filtering, optimizer parameters, or Gaussian counts.

- Export after the training loop, release optimizer/dataloader/temporary tensors,
  then clear unused VRAM pools.
- Process at most 65536 Gaussians per chunk with identical unit conversion,
  3D-filter folding, SH ordering, and PLY serialization.
- Keep original binaries; choose the new build via separate manifest and
  binary/patch SHA verification.
- On final-export OOM, release the training process and allow at most one
  same-resolution/steps/budget retraining/export attempt. Reuse SfM; do not
  reselect/remap or silently reduce quality. Other OOMs, disk errors, and
  cancellation do not trigger this retry.
- Require `OOOSPLAT_BRUSH_EXPORT_PROFILE=bounded-export-65536-v1` together with
  server-selected manifest/SHA. Request bodies cannot select arbitrary binaries.
  Summary records the real engine identity, not an unmodified upstream claim.

Use Rust1.95 or compatible, patch pinned upstream, then run:

```sh
cargo build --locked --release -p brush-cli --jobs 12
cargo test --locked --release -p brush-serde --lib bounded_export_preserves_units_filter_and_sh
```

Real GPU tests require task leases and single-visible-GPU containers, never
default selection that can seize another card.
