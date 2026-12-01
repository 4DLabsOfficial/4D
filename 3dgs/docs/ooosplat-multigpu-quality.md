# OOOSplat presets and single-GPU matching

2026-10-08 update: cloud App 1.4.5 removed the old public preset-preregistration dependency below. Three presets are selectable,
and the selected value is sent only as algorithm.quality in the original upload-complete request, dispatched by the platform's internal network.
Production platform reception/forwarding still requires acceptance. Client tests do not prove real three-preset dispatch; old platforms retain default standard
15K compatibility, and local/external algorithm APIs retain all three presets. Preregistration below is historical compatibility behavior, temporarily
retained server-side for old clients/registered jobs but no longer called by the new cloud App. See hyperdata-cloud-integration.md for the current flow.

Development branch: `feat/ooosplat-multigpu-quality`, based on live `b327690`.
2026-10-04: candidate API/worker temporarily deployed; web and public installers not yet replaced.
2026-10-05: multi-GPU matching removed at the user's request; other changes retained.

## Three presets

Use pinned upstream `aad3b3242b372cb51841a45fc4064c6d03ce5250`
with `splatstudio generate --quality fast|balanced|high`; do not copy or reinvent
Rust frame selection, resolution, densification, Gaussian caps, or OOM fallback.

| App label | Official parameter | Brush steps |
| --- | --- | ---: |
| Fast | fast | 8,000 |
| Balanced (default) | balanced | 15,000 |
| Fine | high | 30,000 |

Upstream chooses High's actual training resolution and Gaussian cap from VRAM, source resolution, and initial point count.
Do not mistake the legacy `Quality::preset()` resolution table for the planner's effective final resolution.
Retain the successful native COLMAP 4.2, CUDA, seed42/thread limits, and Alpha decoding adaptations;
these existing adaptations are not claimed to be OOOSplat defaults.

Local API: optional `quality` added to `POST /api/v1/jobs`; omission means balanced.
Third-party API: optional `algorithm.quality`, with video download/upload/callback contracts unchanged.
fast/high write `Job.preset=ooosplat-fast|ooosplat-high`; existing balanced jobs remain reconstruction.
Retries retain the original job's preset; historical Stage5 high/preview parameters are not reinterpreted as new presets.

Cloud App historical flow: after upload, first call
`POST /api/v1/platform/datasets/{id}/quality` using the existing platform access token.
The service verifies access through configured platform `GET /datasets/{id}`, then persists a small quality record.
It neither stores the access token, dispatches a new job, nor triggers a callback.
The App then calls original platform upload-complete; the platform remains the only dispatcher.
The service reads the selected preset when enqueuing. Already-dispatched jobs cannot change it. Explicit conflicting presets return INVALID_INPUT,
never a silent downgrade to balanced. Old clients and external platform requests without a selection remain balanced.
The existing create_all creates a separate table without altering old Job-table columns.

Shared UI source serves Android/iOS local/cloud editions and web. Cloud image upload remains disabled;
do not assume the platform supplies an image-dataset upload contract.

## Single-GPU feature matching (2026-10-05)

Keep one COLMAP exhaustive_matcher process, one database, and one candidate-image-pair set.
Feature extraction, exhaustive matching, sequential matching, and supplemental matching use only the task's one leased GPU.
`CUDA_VISIBLE_DEVICES` exposes only that physical card; `--FeatureMatching.gpu_index 0`
addresses its remapped local index. Inherited old multi-GPU variables or duplicate GPU arguments cannot restore borrowing.

- Authorized GPUs remain 0-5; GPU6/7 are disabled.
- Remove matching-card borrowing; workers no longer inject a matching GPU pool or borrowing path.
- Up to six independent tasks can run on GPU0-5, each exclusively owning one GPU throughout its pipeline.
- Retain FIFO, persistent jobs/cgroups, cancellation, recovery, and separate processing/queue timing.
- Do not reduce images/candidate pairs or change seed42, matching32 threads, Mapper8 threads, or CPU BA.
- Official Brush presets and single-GPU training are unchanged; cloud contracts and the new quality-selection endpoint remain.
- An already-exec'd six-GPU matcher cannot switch live to one GPU; let that round finish to preserve completed work.
  All subsequent matching calls use the single-GPU implementation, without automatically cancelling/rebuilding old jobs.

Limitation: GPU leases still cover whole jobs, not individual stages.
When six whole jobs are active, a GPU still belongs to its job even with zero utilization during CPU BA;
it is not opportunistically preempted. Reusing cards during CPU stages needs a separate stage-level lease redesign with
timing, cancellation, and restart-recovery acceptance. A 0% nvidia-smi reading does not establish that a GPU has no owner.

## Effective A100 40GB utilization (future work, not implemented)

The user requests effective use of each 40GB card. Acceptance measures throughput and real processing time without quality regression,
not allocating all 40GB or manufacturing memory usage through extra iterations, Gaussians, or duplicated models.
A read-only instantaneous sample at 2026-10-04 22:29 showed GPU1 using only 1931 MiB but compute utilization of
84%; that sample cannot replace phase peaks, sustained utilization, or controlled single-/multi-GPU comparisons.

- First move leases from whole-job to stage-level: terminate GPU subprocesses before CPU Mapper/BA,
  confirm safe lease release, and reacquire before training or the next GPU matching stage. Never seize a card because utilization reaches zero.
  This changes current whole-job constraints and supervision protocols; it is not an already-completed idle-card borrowing feature.
- Prioritize executable GPU stages of older jobs. Only while an older job waits for CPU or has no ready GPU stage may
  later jobs use the card. Time lease waits separately; cancellation/restarts must not leave processes or duplicate ownership.
- Exhaustive matching uses COLMAP's official single-GPU matching worker; do not
  blindly add same-card workers because VRAM is not full. GPU memories are separate, not one 240GB device.
- Brush retains official presets and single-GPU training. Fine mode uses upstream VRAM/source-resolution selection without independently
  raising steps or Gaussian caps. Future same-card concurrency experiments require measured peaks and safety headroom,
  plus comparison against exclusive GPUs for throughput, job latency, and quality. Such sharing is not currently implemented or validated.
- Benchmarks record each phase's actual GPU, peak VRAM, sampled utilization, active execution time, and wait time,
  and compare total queue makespan. Instantaneous nvidia-smi readings or single-job speedup alone are not release evidence.

See matching-memory guidance and per-card worker recommendations in the
[official COLMAP FAQ](https://colmap.github.io/faq.html#multi-gpu-support-in-feature-extraction-matching).
Authorization remains GPU0-5 only; the 40GB requirement does not authorize GPU6/7.

## Candidate acceptance and subsequent App release gates

1. 58 of 59 input tests completed; the final one was cancelled as previously requested and retested as a new job, retaining source data and all 58 results.
2. Save queue results/live commit; drain admission under control, protect arriving requests, and avoid check/restart races.
3. The earlier multi-GPU matching experiment reduced time by only about 5.86% for the same first 344 blocks, not a full controlled benchmark. The user cancelled further
   1/2/4-GPU comparisons. Acceptance now targets single-GPU matching, three presets, and existing API/artifact compatibility.
4. Run real end-to-end API jobs for each preset; cloud checks include selection, single dispatch, PLY/SOG/MP4 upload, and callback.
5. Only after acceptance, atomically switch API, worker, and web bundle, distribute both new APKs, and retain rollback pointers.
6. Do not revert to an old balanced-only worker while new-preset jobs are unfinished.

Current local backend/client builds and simulated native bridges do not establish A100 multi-GPU quality acceptance or iPhone validation.
iOS source, version, and entry points are synchronized; the Mac build pipeline covers the candidate branch. Unsigned IPAs are not directly installable.
Apple signing/device validation still requires the corresponding environment; browser bridge mocks are not substitutes.

## Editing and cropping (not implemented)

Upstream desktop already supports rectangle selection, sphere/box cropping, deletion/undo, and saving, but relies on Tauri local files
and edit-mask transfer. Copying its desktop entry point to mobile does not make it usable.
Future migration should preserve geometry semantics and save a new copy by default, never overwrite original PLY/SOG/MP4.
Cloud results may already have been removed from A100 after delivery, so edited-copy uploads also require a cloud contract.
This candidate does not add a crop button that cannot export.

## Local validation (2026-10-04)

- Full backend suite: 374 passed, 3 skipped. Skips require extra systemd setup and are not passes.
- Original GPU borrowing was tested with real OS file locks and exec, and subsequent A100 six-card execution was recorded;
  borrowing has now been removed. The 374-test result predates removal and is not the current regression count.
- Local/cloud TypeScript/Vite frontend builds passed.
- Web/Android/iOS bridge mocks passed 320/390/680px layouts and preset switching;
  cloud covered preregistration before dispatch, interrupted-upload retry, and no duplicate jobs.
- iOS native-bridge static/contract tests passed; not Xcode or real iPhone testing.
- Both Android APKs built offline with existing JDK21 and passed signature validation:
  `apps/mobile-local/android/app/build/outputs/apk/debug/app-debug.apk`
  (package com.guanzhen.splatcapture.local, versionCode 20);
  `apps/mobile/android/app/build/outputs/apk/debug/app-debug.apk`
  (package com.guanzhen.splatcapture.cloud, versionCode 24).
- Both version names are `1.4.0-quality`; candidate packages had not replaced existing releases.
- New APKs depend on this candidate preset API: **do not install/distribute first while online testing is ongoing**.

Regression after removing multi-GPU matching on 2026-10-05: 380 passed, 3 skipped.
Includes one visible GPU under old multi-GPU environments, duplicate-index normalization, single-GPU entry points for three matcher types,
and FIFO/quality/local/cloud API contracts for six independent jobs.
This automated regression does not establish completion of every real reconstruction or physical-device acceptance.
