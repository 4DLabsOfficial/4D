# Stage4 implementation status (2026-09-27)

## Latest acceptance progress

- **Final delivery (09-27)**: all54 API attempts terminal:53 successes and one retained original failure with successful identical-byte-input retry.
  All49 input records have successful results; all four image-fix regressions finished.53 artifact sets/local previews and full PLY numerical audits completed,
  with manual spot checks of all53 previews. Explicit quality risks including Kokko remain; not all quality is accepted.
  After queue drain, coordinator reloaded206910→1251171;540 historical stages unchanged; source path/heartbeat checked.
  e124 startup diagnostics loaded, no active reconstruction, collector exited normally with0.
  Resource/order audit of535 actually launched stages passed, noGPU6/7. See [final acceptance](stage4-final-acceptance.md).
- Pending/running statements below are historical snapshots and do not supersede this final state.

- **09-27 04:09 snapshot**: of54 API attempts,51 completed, one original failure retained, two image regressions running/waiting.
  All49 original input records have successful attempts. Byte audit found48 distinct preprocessed inputs (sequences2/48 equivalent),
  not49 independent real scenes.51 four-artifact remote checks, local MP4/summary checks, and manual preview spot checks completed.
  All51 complete PLYs,148,574,865 Gaussians, passed numerical checks; local quality/coverage risks remain.
  Retry50 for original failure24 completed with56/84 registered; first28 images lack poses, not full coverage.
  Activity/Classroom image-fix regressions genuinely used aligned-worldmirror, finishing635/759 and664/817;
  an effective fix is not universal quality improvement. Kokko/Olohuone still await full acceptance; objective incomplete at this snapshot.
- **39302eb complete code regression**: with STAGE4_SYSTEMD_TEST=1, all189 backend tests passed, no skips.
  API/DB/systemd recovery/cancellation genuinely ran; expensive algorithm fixtures are not GPU quality tests.
  Android1.3.1-stage4/code16 includes image upload and processing/wait UI; build, six unit tests, lint,
  signing, emulator in-place install/native picker passed. Old package retained; see timing document.
  All51 training reports show4 GPUs xbatch2 x10K. Coordinator206910 had not yet safely restarted to load e124 diagnostics,
  requiring a safe queue boundary and final runtime acceptance.
- All following entries are timestamped history; old counts/pending statements do not override the latest snapshot.

- **09-27 02:46 full-batch snapshot**:49 original inputs,54 API attempts,43 complete, one original failure,
  ten running/waiting.54 includes tail retry of failure24 and four image-alignment regressions;
  repeat inputs are not new scenes. Successful remote artifacts fully validated, MP4/summary downloaded,
  manual previews checked through entry44 (24 originally failed). Not a full-pass/all-quality report.
  Room registered311/311 with coherent spot-checked structure; Stump116/125 but obvious stretching/blur,
  despite clear same-named originals. Risk recorded. All metrics use training-view subsets, not independent held-out data.
  Latest449 launched stages showed noGPU6/7, overlapping leases, dependency violations, or ready-priority violations.
  Runtime/artifact evidence remains in the benchmark directory below; later timestamps supersede this snapshot.
- **09-27 image-alignment FPS compatibility defect (11618c6 deployed, full regression pending)**: four photo recovery paths
  exited early at `float(None)`, not failed geometric alignment. Fix uses image identity only.13 CPU-geometry
  regressions,12 entry/shell regressions, and four real isolated A100 alignments/full-Gaussian exports passed; final training required retest.
  See [image alignment fix](stage4-image-alignment-fps-fix.md). Fixed-SHA entry unchanged.
  Source safely synchronized at01:28 without restarting training. Subsequent Sauna image job executed identity alignment
  without float(None), but coverage still selected native WM. Four identical inputs queued through API as51-54;
  quality conclusions require complete artifacts, not isolated replay or unrelated scenes.
- **09-27 startup diagnostic fix synchronized, runtime load pending**: when command construction, prepare, or prelaunch identity persistence
  clearly fails, preserve actual error, finish that unstarted claim by token, and stop dispatching that round;
  do not wait until next round to misreport scheduler stopped before persisting launch identity.
  Once launch begins, timeout/lost response retains leases until supervision confirms exit. DB write failure
  or superseded old tokens cannot release newer-attempt leases. Three cases that fail old code and two safety-boundary cases
  passed. Online coordinator not yet restarted, so not claimed live or a substitute for immutable deployment.
- **09-27 00:08 artifact acceptance**:24 complete, one real algorithm failure,25 running/waiting;
 49 input types,50 calls including known-failure retest. New manual checks cover22Kitchen,23activity
  long iPhone capture, and25classroom long iPhone capture. All four-artifact hash/format/public Range and local
  MP4 full decode/duration checks passed. The latter two actually used sfm_only, not WM-initialization quality evidence.
  Local softening remains; earlier13/15/19/20 risks are not erased by later successes.
- **Release incident recorded separately**: two log-text edits in cdd89bb entry triggered queued-script SHA protection;
 09ee445 restored the script. After pausing coordinator dispatch, audit restored50 confirmed-unstarted claims
  across26 jobs.35 completed stages unchanged, independent training not restarted. Actual algorithm failure24 retained.
 94179d6 adds persistent timing receipts for zero-execution attempts; all50 public stage4 timing records available.
  Do not count this deployment error as algorithm failure. Never modify fixed-SHA entry files in place while jobs exist.
- **23:30 first pipeline failure located**: MuSHRoom activity short job `6a7f99483e0c449f8ca7e84e5c00add8`
  had84 inputs,64 WM candidates, ultimately57 valid seeds plus7 extra images. Old code exited1 because7<8,
  missing existing exit42 independent-SfM recovery. Fix changes only classification and caps impossible extra-image requirements
  at `min(configured requirement, actual extra count)`; this84-image example still requires8, not relaxed to7.
  Eight actual guard/JSON/exit-code regressions added; eight existing shell paths still pass; full backend180 passed,2 skipped.
  WM resolution/frame count, gsplat budget, and alignment gates unchanged. Original failure retained and real API retest required;
  later results must note the fix boundary, not describe the batch as one immutable-code controlled experiment.
- **23:05 snapshot:19/49 complete,0 stage failures**. bicycle, bonsai, counter, and drjohnson completed
  four-artifact checks, local MP4 decode/timeline, and manual screenshot inspection; first three coherent but soft in detail.
  drjohnson showed local ghosting with three corresponding training images clear but render aliased; recorded quality risk.
  Source confirms HY trains on all registered images and evaluates every eighth, so scores are not independent held-out metrics.
  See [evaluation scope](stage4-evaluation-scope.md). No temporary algorithm changes or frame deletion during the full batch.
- `f54acee` fixes real JPEG task thumbnails: still images no longer video-seek and prefer input photos over ZIP.
  Online real JPEG returned200/91,818 bytes. API restarted but worker/current training PID unchanged.
  PNG/JPG/WebP and adjacent-ZIP regressions passed; full backend172 passed,2 environment skips.
-22:20 and earlier entries below are historical snapshots; timestamped dynamic reports determine current progress.
- **22:20 snapshot:15/49 complete,0 stage failures**;18 originals (including different captures of same scenes)
  and31 photo sets/10,067 photos. After original46 sets, added two historical phone videos and ARKitScenes bedroom47332885,
  each independently audited through API and already enqueued; do not resubmit.
- First15 videos'60 PLY/SOG/MP4/summary artifacts passed full SHA, format, and public Range checks;
 15 MP4+summaries downloaded, previews fully decoded/timeline checked, not all PLYs downloaded.
  Video13 indoor3d2184 and15 lobby a6bf showed clear blur/ghosting versus sharper originals; risks retained.
  completed does not mean quality accepted. Median actual processing17m03s; queue waits separate.
- bicycle retains all194 images (64WM+130extra),189/194 registered and four-GPU training underway.
  bonsai retains292 (64WM+228extra),292/292 registered, mean reprojection0.781px;
  training/visual acceptance unfinished, so registration success cannot substitute for final quality.
- `74ee23f` fixes App/API processing time: union of execution intervals, excluding initial/interstage waits and double-counted overlap;
  artifacts/checksums unchanged. Only API/web hot-updated; workers/training children not restarted.
  See [timing semantics](stage4-processing-time.md). Backend170 passed,2 environment skips,
  with13 new timing regressions and successful web build; real algorithm acceptance still follows batch results.
- Local dynamic reports, previews, and manual quality notes: `/home/developer/stage4_online_benchmark_20260926/`,
  `artifact-validation.json`, `preview-index.html`, `visual-review.md`, and
  `first15-video-acceptance.md`. All49 unfinished at this snapshot; not full-batch success.
- Default count backpressure2 was stopping upstream GPUs despite sufficient RAM/disk.
  Added `GSPLAT_STAGE4_UPSTREAM_BACKLOG=0` resource-limited mode, removing only the waiting-training-job count cap;
  VRAM/external-process checks, RAM/disk thresholds, CPU/I/O limits, and older-job priority remain.
  Default2 stays compatible. No WM/SfM/gsplat model or training-budget changes.
- GPU reservations distinguish job owners: a job waiting for dual-GPU WM may extract features early on one free card,
  rather than block on its own reservation. Younger jobs cannot override/jump it; WM still atomically requires both cards.
  Added same-job concurrency/cross-job fairness regressions. Features depend only on prepared images; matching waits for WM and features.
-8K HEVC exposed CPU-heavy preview timestamps: default single-thread ffprobe frame decoding exceeded300 seconds online.
  Explicit8 threads decoded all1,209 frames in255.780 seconds; timestamps matched all292 registered cameras individually,
  source duration40.181433s and8FPS output322 frames/40.25s unchanged. Shared-server timing, no fixed-speedup claim.
  Preserve real decoded-frame PTS; only bound threading, never substitute packet DTS/average-FPS estimates.
  Real B-frame/VFR single/eight-thread timestamp regression passed. Explicit photo-display intervals unchanged.
  This reduces a CPU bottleneck; preview is not GPU-active throughout.
  [Official FFprobe thread parameters](https://ffmpeg.org/ffprobe.html#Stream-specifiers).
- **19:38 deployed**: stage4 `b2cf955`, API and independent persistent stage4 worker switched.
  Original stage3/rollback backups retained. Old Celery worker stopped/disabled; no dual schedulers.
  Backup: `/data/3dgs/3dgs_app/config/backups/before-stage4-20260926_113817Z`.
  developer linger enabled; child-stage units survive SSH sessions.
- All46 sets enqueued through real public API:15 videos,31 photo sets/10,067 photos.
  SHA-deduplicated inputs; photos treated as already-extracted frames. Batch unfinished, no full-load-pass claim.
  Audit/dynamic state under `/data/3dgs/3dgs_experiments/benchmark_expansion_20260926/`
  in `stage4-online-api-batch.json` and `stage4-online-api-batch-status.json`.
- Independent real HTTP/TUS video job `5b240111c442415a97c4afe00d3623aa` and
  Train photo-ZIP job `88baeffe7f6f49008b9b856c92365368` both completed.
  Video:52 WM/516 real frames,516/516 registered,1,572,118 Gaussians,
  full-model reference-view PSNR33.08885/SSIM0.95810 (not independent ground-truth evaluation).
  Three rendered views spot-checked with normal desk/chair structure. Train:301/301 registered,3,528,706 Gaussians,
  PSNR23.19193/SSIM0.81110, below old stage3 single-example24.17192/0.84028;
  more inputs do not guarantee quality; reference poses affect metrics and full comparison remains needed.
- Real stage overlap occurred: video training on0-3 while Train used4/5.
  Independent worker restart left original systemd stage children running without duplicate launches.
- Android1.3.0-stage4/15 built/signature checked. Emulator native two-photo selection → ZIP →
  native OkHttp/TUS → backend ready/two images succeeded, without reconstruction jobs for protocol fixtures.
  Local APK `/home/developer/SplatCapture-stage4.apk`, SHA256
  `ae8928c57c247f46d67054326f423aee79715ac731bcb68b628a22e39d310da5`。
- Inventory included11 server videos, four local historical videos, and31 public photo sets including MuSHRoom
  long/short captures, Mip-NeRF360, Tanks/DeepBlending; all46 submitted via online API.
- **Correction to earlier SOG configuration claim**: although service.env said cpu, production Worker ExecStart actually overrode it with
  `--gpu -1` (WebGPU auto-selection). Validation accidentally used CPU;1.57M conversion remained unfinished after minutes.
  Added a separate compress GPU lease; network publication no longer holds cards or recompresses.
  splat-transform version/compression parameters unchanged. Vulkan uses leased PCI address through DRI_PRIME and
  vulkaninfo validates a unique deviceUUID; CUDA_VISIBLE_DEVICES is not treated as Vulkan isolation.
  Physical A100 GPU5 enumerated only its target UUID; other devices invisible. Real video SOG then completed under scheduler
  GPU4 lease in23.992 seconds/18.2MiB/305MiB VRAM, with API job completed.
  Validation paused only its coordinator and stopped that job's CPU export, retaining completed training and parallel Train training;
  migration recorded under isolated stage4/sog-migration, production jobs unchanged.
  [Official Mesa selection rules](https://docs.mesa3d.org/envvars.html#envvar-DRI_PRIME).
- `deploy_stage4_release.py` switches only after both acceptance types and old queue drain, backs up configuration,
  pauses API then rechecks queue, and configures a persistent worker. Actually executed with public ready200 verified.
- After Vulkan-isolation/cloud-success-cleanup tests, all152 backend tests passed including real systemd orchestration.

Earlier claims below that CPU SOG matched production are superseded by process-environment/log evidence above.

The objective remains complete stage4 staged2+2+4 queues, older-job priority, App photo uploads,
and stress testing all available real3DGS source videos/photo sets. Partial passes below are not completion.

Latest hard constraint: **never touchGPU6/7; use0-5 only**. Claims, resource probes, and
execution reject6/7 and their UUIDs. gsplat fixes0-3 with per-card batch2; WM/SfM share4/5,
atomically leased with older-job priority. Rendering may borrow0-5, never reduce training cards or secretly use6/7.
The user subsequently authorized deploying accepted stage4 after stage3 testing, then full online-API testing.
Before switching, confirm no active jobs and retain rollback. Mocks do not replace real GPU acceptance.

## Early implementation record (pending statuses defer to latest progress)

- WorldMirror seeds reconstruct complete COLMAP camera/image/rig/frame ID maps by image name.
  Real A100 PyCOLMAP4.2 checks passed for32/64 random noncontiguous IDs and no partial DB update on missing images.
- Real Train64 regression:301/301 registered,58/64 valid seeds, mean reprojection0.7835px,562.13 seconds.
  Old32 control took519.29 seconds, so64-seed speedup not established. A100 results:
  `/data/3dgs/3dgs_experiments/stage4_validation_20260926/train64_registration/registration.json`。
- Dual-GPU WM streaming adapter/CPU communication regressions migrated from validated12ea695 into stage4.
- SfM entries now support `features / matching / mapping / all`. Features do not depend on WM;
  matching integrates WM cameras, mapping leases separately. Verify predecessor manifests/hashes and separate BA/extraction GPU options.
  Real two-GPU extraction/two-GPU matching/one-GPU mapping ran in isolated A100 user unit
  `stage4-split-sfm-20260926`:10.63/45.32/613.67 seconds,total669.62;
 301/301 registered,57/64 valid seeds,101070 sparse points, mean reprojection0.77018px.
  Ceres CUDA_SPARSE GPU BA converged with8 threads. Slower than prior562 seconds, not single-job speedup.
- Persistent `SchedulerStore`: queue order/dependency readiness, atomic group leases, reservations while old jobs wait,
  elastic single/dual SfM, exclusive claims, active leases retained on cancel, suspect not immediately reclaimed, retry-generation fencing.
  Eight scheduler tests passed; new StageCoordinator bridged systemd supervision but full service not yet deployed at this snapshot.
- Hybrid shell adds explicit prepare/WM/features/matching/mapping/training/merge/render entries;
  default all retains serial mode. Entries require matching scheduler token/lease; WM dual stream/FSDP,
  CPU merge no GPU, render one GPU. Preserve all two-level SfM/global alignment/pure SfM/native WM choices.
  Eight real Bash/mock-algorithm tests cover serial/staged x four paths, training parameters, and no repeated stages;
  orchestration regression, not eight real quality tests. New full A100 end-to-end entry still awaited testing then.
- SystemdStages: per-attempt private command file, atomic receipt, UUID-token unit, GPU flock,
  no blind retry on launch timeout, whole-cgroup cancellation, leases released only after actual exit. Real local systemd tests verify
  completion recovery, duplicate-launch suppression, child/grandchild cancellation; fixed cancellation idempotence after unit collection.
- StageCoordinator: single leader lock (not whole-job serial lock), restart reconciliation, late-output validation,
  cancellation confirmation, lease retention on uncertain launch; nine runtime/resource tests passed.
  Resource probes check external processes/free VRAM, not0% utilization, and never terminate unrelated services.
- New transactional `stage4_admissions` outbox records shared local/platform admission order; optional
  `GSPLAT_STAGE4_ENABLED` defaults false. Enabled API writes outbox atomically without old Celery dispatch.
  PostgreSQL transaction locks protect sequence commit order; pre-dispatch cancel/crash-redelivery idempotence passed on SQLite at this stage.
  Stage4Service integrates source/platform downloads, immutable plans, stage-output validation, cancel/progress/terminal sync,
  CPU SOG/original platform uploads/callbacks, independent health heartbeat, CPU/RAM/disk/upstream backpressure.
  Real local API+DB+systemd end-to-end tests passed with mocked expensive artifacts, not real-quality acceptance.
  Compatibility locks: stage4 GPU phases shared, online stage3 exclusive, preventing cross-version collisions.
- Local App adds JPG/PNG/WebP multiselect/ZIP; lossless ZIP preserves original bytes with per-file streaming CRC,
  avoiding entire-dataset JS-heap reads. Existing native video-upload path unchanged.
- ZIP reuses TUS reservation/resume/validation; extraction checks paths, links, duplicates, directory ambiguity, count/size,
  atomically commits and supports repeated validation after concurrency/restarts. Photo snapshots enter existing image-job paths directly.
- All139 backend tests passed; affected Ruff/diff checks and local web production build passed.
  Node→Python ZipFile cross-checks passed for CRC, Unicode filenames, exact bytes, progress, and invalid inputs.

## Work that remained at this historical checkpoint

1. Wait for all49 real API jobs to reach terminal states, diagnose failures, and do not duplicate requests with uncertain status.
2. Check artifact access, video Range playback, actual quality, phase time, and waiting;
   compare same-input stage3 results without treating reference-view PSNR as ground truth or job success as good quality.
3. Summarize GPU/RAM/disk contention and failure/cancel recovery. Real worker-restart recovery already tested;
   never kill other users' processes or nontest production jobs. GPU6/7 always prohibited.
4. Android native multiselect/upload passed emulator tests; physical-user feedback remains, with large-ZIP pressure observed further.
   Cloud platform remains MP4-only; do not add unagreed ZIP inputs.
5. Check for omitted original test assets; SHA-deduplicate, exclude renders/fake videos/unrelated private material.
   Retain inputs/results/reviewable reports; complete enqueuing is not completed full testing.

## Environment constraints and resolved issues

- GPU6/7 explicitly excluded; prior temporary sharing of7 revoked. At most six GPUs with staggered use.
  GPUs0/5 each have existing approximately0.6GB uvicorn residents; never stop them. Configured sharing requires fixed PID start time
  and command fingerprints plus remaining VRAM checks; PID reuse/new CUDA processes block claims again.
- A100 direct egress192.0.2.20 requires disabling proxy and reusing ControlMaster.
- Importing new hashlib before pycolmap triggers OpenSSL conflict between base Python and COLMAP environments;
  import it after pycolmap instead. Initial staged test failed during import before creating a database;
  after repair, restarted the same terminated unit and real feature extraction passed.
- Local test Python: `/home/developer/gsplat-ppisp-pipeline/.venv/backend/bin/python`,
  using stage4 source through `PYTHONPATH=/home/developer/gsplat-stage4/services/backend/src`.
- Local node_modules symlink reusing stage3 dependencies is ignored; shared dependencies unchanged.
- Online API/owned worker switched to stage4 as authorized; other services/stage3 source unchanged.
  At this historical checkpoint full-asset stress testing was ongoing, not yet fully accepted; latest final status above supersedes it.
