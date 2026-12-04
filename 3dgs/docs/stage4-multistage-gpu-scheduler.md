# Stage4: pipelined queues for dual-GPU WorldMirror, dual-GPU SfM pool, and four-GPU gsplat

Status: design baseline. Stage4 was subsequently deployed with user authorization; full-scale validation remains in progress.
See [implementation status](stage4-implementation-status.md) for completed scope and known quality risks.

**Latest resource constraint, overriding the original eight-GPU examples below: the user explicitly forbids using or interfering with GPU6/7.**
The original2+2+4 example is therefore not a currently executable concurrent configuration. Use GPUs0-5 only:
gsplat uses0-3; dual-GPU WorldMirror and elastic1-2-GPU SfM share4/5 with mutually exclusive admission-order scheduling.
Forbidden cards are blocked in scheduling, resource probes, and process startup. Eight-GPU tables below remain historical design context,
not current allocation authorization or deployment parameters.

Baseline: `stage3@ab4d9894fe35d8b46da8f4794b7b8db1592ff0cc`.
Independent local worktree: `/home/developer/gsplat-stage4`, branch `stage4`.
The corrected user requirement is based on stage3, not stage2, inheriting stage3 algorithms, App/API, and image-input fixes.

## 1. Goals and boundaries

- Prioritize completing earlier admitted jobs; improve throughput within that constraint: while A trains, B performs SfM and C WorldMirror.
- WorldMirror jointly processes at most64 real images on two GPUs, not two independent models stitched together.
- Preserve all prepared real images for later registration/training; never delete images, lower resolution, or reduce steps merely for utilization.
- gsplat remains4 GPUs x per-GPU batch2, global batch8,10K,80K image observations; retain stage3's
  progressive SH3 schedule (interval1000), DefaultStrategy, and existing pruning.
  Do not switch to the recent pure-WM comparison's single-GPU batch8/official interval10000.
- Stage3 fixed seeds, two-level SfM, three paths (global alignment/pure SfM/native WM), and thresholds do not change with scheduling.
- Do not promise all eight GPUs remain busy: empty queues, cold starts, CPU-heavy mapping, I/O waits, and draining naturally leave idle time.
  Never manufacture utilization through redundant compute, memory allocation, or contention with other services.
- Initially only branch/design existed; a separate Stage4 service was later deployed with user approval. Actual deployment/acceptance
  is in [implementation status](stage4-implementation-status.md); early design restrictions do not mean it remains undeployed.

## 2. Pre-change stage3 serial bottlenecks (historical baseline)

1. `services/backend/src/gsplat_service/worker.py`: one `gpu` queue, solo pool, concurrency=1.
2. `tasks.py`: one `run_training` owns the entire job from download through publication.
3. `scripts/run_scene_hybrid_experiment.sh`: whole job holds exclusive `scene-accuracy.lock`.
4. WorldMirror forces one GPU; SfM binds every step to `GPU_IDS[0]`; multi-GPU gsplat starts afterward.
5. Registration combines extraction, matching, triangulation, incremental mapping, and BA in one process, preventing prompt GPU release.
6. GPU metadata has only one `gpu_index`; one PID/Celery task ID cannot represent staged concurrency.

Simply increasing worker concurrency is insufficient: the old global lock serializes everything, while deleting it creates resource collisions.

## 3. Resource pools and the precise meaning of dual-GPU SfM

These are suggested IDs only when eight GPUs are exclusively available, not executed allocations:

| Pool | Example physical GPUs | Default behavior |
| --- | --- | --- |
| gsplat | 0,1,2,3 | One jointly trained job, atomic four-card acquisition, release at completion |
| WorldMirror | 4,5 | One joint two-GPU SP/FSDP inference, BF16, streaming CPU aggregation |
| SfM | 6,7 | Two-card pool; extraction/matching may use both, mapping/BA initially one per job |

Last read-only inspection found unrelated vLLM on GPU6 and another resident service on GPU7; never stop them.
Past permission to temporarily share7 experimentally does not authorize production exclusivity. Confirm allocatable GPUs, VRAM, CPU/RAM before deployment;
if fewer than eight are available, explicitly wait for resources rather than silently reducing gsplat world size or displacing others.

COLMAP officially supports multi-GPU extraction/matching, but this does not mean Ceres incremental BA automatically gains dual-GPU acceleration.
Retain validated Ceres/cuDSS; scheduling work must not opportunistically upgrade/replace BA algorithms.
[Official COLMAP documentation](https://colmap.github.io/faq.html#multi-gpu-support-in-feature-extraction-matching)

SfM pool rules:

- If both cards are idle and only one extraction/matching job is ready, allocate both with local `gpu_index=0,1`.
- Once one job enters single-GPU mapping/BA, the other card may run the next job's single-GPU extraction/matching or another mapping stage.
- With one available card, extraction/matching may use one, preserving algorithm/candidate pairs and recording actual allocation.
- Never run two writers against one COLMAP DB; isolate databases across jobs.
- Separate `feature_gpu_indices`, `matching_gpu_indices`, and `ba_gpu_index`; do not pass `0,1` indiscriminately to every step.
- Never run two heavy stages on one GPU simultaneously; spare VRAM does not imply spare compute/communication bandwidth.

## 4. Stage dependency graph

```text
Platform download/local source → prepare all real frames and fixed manifest
                         ├─ WorldMirror(2 GPU) ───────┐
                         └─ SIFT feature extraction (1-2 GPUs) ───┤
                                                   ↓
                         Correct name/camera/rig/image-ID integration
                                                   ↓
                          SfM matching (1-2 GPUs) → mapping/BA (1 GPU)
                                                   ↓
                         Required two-level SfM/Sim(3) and path selection
                                                   ↓
                            gsplat(4 GPU) → checkpoint
                                                   ↓
                   CPU merge + GPU evaluation/preview (1 GPU) + SOG export
                                                   ↓
                             Publication/cloud upload/callback
```

A job's WorldMirror and SIFT extraction may overlap after its input manifest is fixed.
Initial matching waits for camera integration because geometric verification depends on intrinsics; do not prematurely produce verification differing from stage3.
Independent-SfM fallback retains its original trigger dependency, without speculatively running the whole fallback.

This table is the original fully provisioned eight-GPU design, not concurrent execution available with the current six cards:

| Job | Concurrent stage |
| --- | --- |
| A | Four-GPU gsplat |
| B | One-GPU SfM mapping/BA |
| C | One-GPU SfM extraction/matching |
| D | Two-GPU WorldMirror |

Per-job dependency order stays unchanged; only stages across jobs overlap.

## 5. Scheduling, backpressure, and idle cards

Initially implement stable logical2+2+4 pools with configured physical IDs, not hardcoded numbers.
Later add idle borrowing under the same resource manager, not independent workers probing free memory.

- One scheduler dispatches stages using DB-ready state, job admission order, and resource budgets.
  Earlier registration means API acceptance/job creation, not SfM camera registration or video-upload start.
  Persist a monotonically increasing `queue_sequence` at acceptance. Internal stage retries retain it;
  explicitly recreated jobs join the tail. Migrate old records in stable `created_at,id` order.
- Acquire full GPU groups atomically: two for WorldMirror, four for gsplat. Never hold partial groups while waiting, avoiding deadlock.
- **Prioritize older jobs across all stages**: compare `queue_sequence`, then intra-job dependencies/delivery phases.
  Newer jobs cannot take resources needed by an older ready stage merely because they are downstream, shorter, or improve utilization.
  Older evaluation/preview delivery takes priority over new training, avoiding completed training stalled behind exports.
- New jobs backfill only resources the older job does not currently need. If its next stage is ready but lacks the complete group,
  reserve/drain the required pool and block conflicting new stages rather than repeatedly letting newcomers seize released cards.
  Reservation intent is not a partial GPU lock; execution still atomically acquires the whole group.
- Borrowing cannot cross an older job's near-term resource window; without reliable runtime estimates, do not lend conflicting pools.
  Prefer brief idleness over avoidable older-job waits for maximum utilization.
- Execution is nonpreemptive: do not kill legitimate running stages or revoke training; schedule older jobs first at boundaries.
  If an older job waits on network, resource recovery, or external actions, later jobs may use nonconflicting resources.
  This is completion priority, not guaranteed completion order: blocked old jobs need not stop all later work,
  and finished newer artifacts are not withheld. Record blockers instead of silently lowering priority.
- When training-ready queue reaches initial cap2 or intermediate disk watermarks are high, pause new heavy upstream stages.
  Bound upload/download/preparation concurrency/bandwidth too; unlimited video decoding must not consume CPU/RAM.
- Release four cards after training; CPU model merge cannot retain them. Lease one GPU separately for evaluation, MP4, and SOG.
  Queue if none is free; ready delivery stages need bounded-wait protection against endless new training.
- Borrow only at stage boundaries: idle pools may serve ready compatible stages; never seize running cards or change world size mid-task.
- gsplat always stays four-GPU. A second four-GPU training using idle upstream cards is an explicit future policy,
  requiring CPU/RAM/I/O validation and acceptance of delayed upstream recovery; not a default first release.
- WorldMirror borrowing also requires a full pair and must preserve four cards for the next ready training, avoiding fragmentation.
- Budget CPU cores, RAM, and disk I/O. Especially cap SfM/Ceres threads: one job may currently use112 threads,
  so two uncapped jobs can slow the whole queue. Measure one/two-SfM throughput before choosing budgets; do not claim linear gains.

## 6. Persistent state and recovery

Retain existing public `Job` identity and add internal records, not separate user jobs per stage:

- `StageRun`: job_id, stage, attempt, state, input/parameter/code hashes, assigned GPU UUIDs, start/end times,
  process group/cgroup, PID start time/boot_id, output manifest, heartbeat, error, fencing generation.
- `GpuLease`: GPU UUID, owner, generation, term, state; combine with local per-GPU file locks for execution exclusion.
- `DispatchOutbox`: stage state and pending message committed in one transaction; retry delivery to avoid DB-committed/lost-Celery-message gaps.
- Unique constraints ensure one effective executor per job/stage/attempt; duplicates return idempotently after validating a completed manifest.
- With SQLite, use short transactions/WAL, one scheduler writer, and uniqueness constraints, not unsupported row-lock semantics.
- Celery retains late ack/prefetch1, but is not exactly-once; GPU leases/output commits must be idempotent.
  Official guidance also requires redeliverable tasks to be idempotent: [Celery Tasks](https://docs.celeryq.dev/en/stable/userguide/tasks.html).
  [Celery Optimizing](https://docs.celeryq.dev/en/stable/userguide/optimizing.html)

Each stage writes a separate attempt temporary directory, validates integrity, then atomically publishes its manifest.
Downstream reads only successfully published artifacts with matching parameters/hashes, not directory existence or partial checkpoints.
All branches inspect cancellation: stop every active stage/child, prohibit successors and normal success callbacks.
Confirm the owned process tree has exited before lease release. Expired heartbeat marks suspect, not immediate reassignment.
Validate PID with start time/boot_id to avoid killing unrelated reused PIDs. New generations fence late writes on retry.

After Worker crash/server reboot, reconcile StageRun against real processes, reclaim confirmed-dead leases, and recover completed stages.
Nonresumable COLMAP stages rerun in new attempts. Resume training only from verified complete compatible checkpoints;
otherwise retry that stage honestly accounting time/cost, not the entire video pipeline.

Do not simply delete the old whole-job lock. Drain old workers first; compatibility can bridge shared/exclusive global locks
(stage4 shared plus per-GPU exclusive, old stage3 exclusive global), preventing old processes unaware of leases from colliding.

## 7. Dual-GPU integration issues to solve first

Reuse streaming aggregation adapter/tests from `experiment/worldmirror-dual-stream@12ea695`, not the entire branch over stage3.
It preserves model computation and aggregates large outputs in CPU chunks instead of all high-dimensional GS features on each GPU.

Train64 fixed-seed integration previously reported:
`camera remapping failed for wm_frame_00000300.png: 32 != 64`。
This shows camera/image-ID assumptions fail with expanded seeds, not a64-frame capacity failure.

Before expanding inputs, build complete image/camera/rig/frame maps explicitly through stable image names;
never assume WorldMirror sequence numbers equal COLMAP IDs or change only image_id while leaving wrong camera_id.
Construct/update consistent models through PyCOLMAP APIs, not hand-spliced DB binary fields.
Acceptance must cover shuffled/noncontiguous IDs,32→64 added seeds, and real Train301 full-registration regression.

Planned WorldMirror cap64 uses available real frames when fewer exist, never duplicated padding.952/BF16/full5M cap unchanged.
64-frame capacity was verified for some aspect ratios, not every scene/ratio on two40GB cards.
Initially no automatic reduction to32 or precision changes: explicitly wait/fail on insufficient resources. Visible fallback configuration requires separate validation.

## 8. Implementation and validation steps

1. **Integration fix**: repair64-seed ID mapping and resume unfinished Train registration-time comparison.
2. **Recoverable stage entries**: split shell into individually callable manifest-bearing stages; first regress serially in original order.
3. **Dual-GPU computation**: WM streaming pair, SfM extraction/matching pair, separate BA GPU options, unchanged training.
4. **Resources/queue**: stage states, leases, outbox, idempotence, supervision, cancellation; initially fixed2+2+4.
5. **Overlap/delivery**: interleave jobs and same-job WM/SIFT; one-GPU previews/uploads do not retain training's four cards.
6. **Backpressure/borrowing**: CPU/RAM/I/O budgets, queue watermarks, stage-boundary lending, anti-starvation.
7. **Isolated API batches**: short/long phone videos, Train, approximately100-square-meter data, at least six mixed jobs; discuss deployment only after no errors.

Comparisons need at least two layers; do not count32→64 input changes as scheduling gains:

- Identical64 frames/algorithm: serial versus pipelined stage4, measuring batch makespan, jobs/hour,
  P50/P95 queue/completion times, effective GPU work, CPU/RAM peaks, and retry costs.
- stage3 baseline versus stage4 quality: identical real held-out images/reference poses, coverage/gaps/reprojection error,
  alignment residuals, PSNR/SSIM/LPIPS, complete free-view PLY/SOG/MP4. Training-set PSNR is not generalization improvement.
- One job: no deadlocks, with normal cold-start/drain idleness. Three-six jobs: real cross-stage overlap/throughput gains.
- Old-job priority regression: A first, B/C later; do not dispatch conflicting B/C stages when A training/export is ready.
  Verify group reservation/draining when A needs four cards, stable order on A automatic retry, reservation release on A cancellation,
  nonconflicting backfill during A network waits, and resources returning first to A after an already-running B stage completes.
  Throughput gains must not increase avoidable waiting for older jobs.
- Inject duplicate delivery, cancellation, OOM, killed workers, Redis outage, orphan processes, reboot, and disk exhaustion;
  require no double allocation, orphan training, duplicate publication, or cancellation killing unrelated services.
- Image input remains already-extracted data, never rewrapped/rescreened as video. Previews retain video timelines or explicit image intervals.

## 9. Release rules and outstanding items

Before deployment, stage4 uses isolated queues, workspaces, databases, and ports without consuming/writing production state.
It was later deployed after draining old queues with user approval. OnlyGPU0-5 are authorized;6/7 prohibited, no eight-card load tests.
Never proactively stop App jobs or unrelated services for later testing.
Pin algorithm version at job creation: old jobs retain runners; new jobs use new versions.
Retain stage3 rollback. Expand DB schema compatibly; never delete accepted job records just to roll back.

Only branch/design existed when this document was created. Subsequent fixes, code, and test scope are recorded in implementation status.
Initial release gates passed through real isolated video/image acceptance, but deployment is not full-scale acceptance;
record ongoing/unverified work honestly, never substituting single examples or mocks.
