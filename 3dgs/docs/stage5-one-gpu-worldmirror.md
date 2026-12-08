# Stage5: Stage4 pipeline with one WorldMirror GPU

Stage5 is an isolated branch from `stage4`. It retains all Stage4 preprocessing,
SfM/WorldMirror alignment and fallback decisions, four-GPU gsplat training
(GPU0–3, batch 2 per GPU, 10,000 steps), rendering, SOG compression and API
artifacts. Only the WorldMirror phase changes from the two-GPU stream-gather
path on GPU4+5 to the upstream single-GPU pipeline on either GPU4 or GPU5.
The scheduler leases one available upstream card; the other may run SfM.
Matching still waits for both prerequisites. The separate queue/plan root is
`stage5`.

The first 49-job trial retained Stage4's 952 target and 64-frame cap. Its first
52-frame WorldMirror inference reached 38.95 GiB on a 40 GiB A100 and failed
with CUDA OOM; the other 48 jobs were cancelled before comparison. Following
the owner's explicit choice, the revised Stage5 keeps one WorldMirror GPU and
the 952 target but caps WorldMirror input at 32 selected frames. The remaining
real images still enter the existing SfM/gsplat path. Stage4 stays at two
WorldMirror GPUs and a 64-frame cap, so the comparison now tests both the
resource and WorldMirror-input differences rather than GPU count alone.

## Scheduling and SfM progress fix (2026-10-03)

- Single-card WorldMirror may borrow GPU5 while an older mapping stage owns
  GPU4. It still takes at most 32 frames at target 952; training stays on GPU0–3,
  four ranks, batch 2 and 10K. GPU6/7 remain excluded.
- The candidate pool is not an inference GPU list. Each WorldMirror command
  binds `WORLDMIRROR_GPUS` to its exact one-card lease, including immutable
  plans admitted before this fix. Plans and ongoing processes are not edited.
- Oldest-ready scheduling, atomic GPU leases, cgroup recovery, explicit
  resident-process allowlists and memory/disk backpressure remain unchanged.
- COLMAP progress now recognizes both legacy `(123)` and 4.2
  `(num_reg_frames=123)` records. Its denominator comes from the prepared frame
  manifest, or actual image files in `frames/dense` / legacy input directories.
  Registration updates progress; global BA reports real activity without
  inventing a time-based percent. Waiting still does not count as processing.
- Reloading only the coordinator adopts existing independent stage services
  and leases; it does not restart COLMAP, WorldMirror or gsplat children.

## Client coverage

The scheduler is a shared A100 service, not an APK or IPA component. This fix
therefore applies to Android and iOS local/cloud clients, the browser UI, and
direct platform integrations without replacing their installed packages.

- Local uploads submit through `/api/v1/jobs`.
- Cloud submissions reach `/v1/3dgs/jobs`, either from the platform or through
  the existing platform-processing adapter. Cloud storage and callback contracts
  are unchanged.
- Both routes record ordered admissions in the same API database. The deployed
  Stage5 coordinator delivers them to the same `stage5/queue.db`, so the source
  of a job does not affect GPU borrowing or oldest-ready priority.
- Progress comes from the common worker events. Local actual-processing time is
  read from the stage ledger; cloud notifications and final metrics use that
  same ledger. Platforms must consume those fields to show them; no client-side
  timer should add queue waiting to processing time.

Mixed local/platform admission regression tests cover both submission orders,
borrowing GPU5 while the older job maps on GPU4, and giving the older ready job
the four training GPUs. Only GPU0–5 are managed. No training settings change.

## Chronology and per-job 2D reuse (2026-10-03)

- New images and video frames use `frame_<8-digit-source-index>` filenames for
  both WorldMirror seeds and additional views. COLMAP 4.2 sorts sequential
  candidates by filename, so putting seeds under `wm_` and other views under
  `zz_` broke chronological neighborhoods despite a correct input manifest.
  Seed identity remains in that manifest; existing completed jobs are unchanged.
- After successful SIFT extraction, store a per-job receipt of prepared image
  SHA256s, image inventory, COLMAP version and extractor options. Completed
  matching adds its algorithm/pairing/vocabulary digest. GPU placement and
  thread count do not invalidate equivalent 2D work.
- Independent OPENCV SfM builds fresh camera/rig/frame metadata with the official
  database API, imports compatible keypoints/descriptors and raw matches, and
  uses COLMAP 4.2 `geometric_verification` under the new camera. It never copies
  old two-view geometry, calibrated relative poses or 3D points. Explicit WAL
  checkpoint and connection closure precede the atomic database rename.
- A completed, identical candidate graph avoids repeated SIFT matching and
  vocabulary-tree indexing/retrieval. Changed matcher options reuse features
  only; absent/stale receipts follow the existing normal SfM path.
- Phase markers declare actual work denominators: main mapping uses its
  bounded keyframe count (up to 400), remaining registration uses all real
  images minus the registered base. Extraction, index/retrieval, verification
  batches and undistortion report their counters. BA reports activity, not an
  invented time percentage. Queue waiting remains excluded from processing.
- Keep one-card WorldMirror / 32 seeds / target 952 / BF16, existing alignment
  and fallback decisions, four-card gsplat / batch 2 / 10K, preview and storage
  contracts unchanged. Images still retain every supplied training photo.

Validation: backend regression suite and the CPU-only
`scripts/verify_sfm_feature_cache.py` on the deployed CUDA/Ceres PyCOLMAP 4.2
installation. The latter uses synthetic correspondences to verify filename
ordering, camera-model rebuild, byte-identical 2D reuse and new geometry; it is
an ABI/correctness check, not a reconstruction-quality or performance score.
