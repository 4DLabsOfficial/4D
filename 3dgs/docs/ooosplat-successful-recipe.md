# Pinning a successfully validated OOOSplat configuration

## Restoration target

The first successful result imported into the App was `81d1571430214f45b129e3904edeaf93`:
90 original RGBA images, COLMAP 90/90 registration, 10,897 sparse points, and 214,151 Brush Gaussians.
Standalone experiment directory:
`/data1/3dgs/3dgs_experiments/photos90_ooosplat_original_20261004`。
This result independently reproduced original-image/OOOSplat parameters. It must not be described as having already
run from scratch through the complete upstream CLI and upload API at that time.

## Restored execution environment

- COLMAP：`/data/3dgs/toolchains/colmap4-ceres-cudss/prefix/bin/colmap`。
- Binary SHA256: `31cf33bbc17d03369c3c1378cd9e9ae18a1e27fbaad700c35c1b676cabc56de6`.
- Dynamic-library order: native prefix/lib, native prefix/thirdparty, conda colmap4/lib,
  gsplat-ppisp/lib、gsplat-ppisp/targets/x86_64-linux/lib。
- One GPU per job, physical GPU0-5; local CUDA index 0; SIFT extraction/matching GPU=1.
- OMP=8, OpenBLAS=1, MKL=1; do not pass this library environment to Brush.
- Shared SIMPLE_RADIAL, feature resolution1600, 8192 features; original images and Alpha masks unchanged except as described below.
- Restore earliest successful experiment's Pillow `getchannel("A")` decoding for 16-bit RGBA PNG;
  change only new jobs' derived masks, not original-image bytes, 8-bit masks, or other masks.
  Retain upstream masks separately and record per-image Alpha pixel hashes; this adds no blur/quality filtering.
- Keep original SfM algorithm, camera model, intrinsic constraints, and camera filtering without a new registration-rate gate.
  New jobs only select official seed/thread parameters described below; these are not identical to upstream defaults.
- Official Brush 0.3.0: Balanced, 15,000 steps, maximum1920, SH3, original densification parameters.

New pipelines explicitly pass `OOOSPLAT_COLMAP_BACKEND=native-success42`. A binary hash mismatch
reports an environment error, never silently changes backend. Already-started old CLIs without the variable retain conda42,
preventing mid-job mixing of two COLMAP builds after hot updates. New-job command receipts and summaries record
the actual backend, path, hash, and library path.

## From-scratch reproduction evidence (2026-10-04)

Use the three retained successful commands and original90 images to extract/match/map from an empty database:

- 90/90 registered, 11,391 sparse points.
- SIMPLE_RADIAL focal length 27,357.756 px, distortion coefficient 0.4547976.
- Native PyCOLMAP `has_bogus_params(.1, 10, 1)` returned false.
- No old features, matches, 3D points, or camera poses were reused.
- Audit: `/data1/3dgs/3dgs_experiments/ooosplat_success_recipe_retest_20261004/reproduction.json`.

This shows the restored configuration succeeded again on the same difficult input. One reproduction does not guarantee full registration on every scene,
or prove binary differences were the sole cause of the earlier3/90 result: conda42 had also previously achieved90/90,
and two-view verification/incremental initialization vary between runs. Full App training/artifacts require separate real-job acceptance;
do not present this SfM reproduction as a complete cloud end-to-end test.

### Second difference exposed by full-CLI retesting

Full API job `cde51ca23ccf4a579225f24f8906c243`, restoring only the native build, still registered just3 images.
That owned incomplete test was cancelled with evidence retained. Originals were16-bit RGBA PNG:
the successful standalone experiment used Pillow8-bit Alpha, while the original CLI used Rust image `to_rgba8()`.
Decoded mask pixels actually differed, not merely PNG compression.
Image1's old mask had4,774,144 zero pixels and the new one4,754,344, with594,282 pixel values differing;
images45/90 differed too. Initial cameras and all90 image names/IDs matched, but all90 keypoint/
descriptor records and3,999 raw-match records differed. One SfM success after restoring the binary cannot
establish that the complete CLI was fixed.

Therefore new jobs also restore16-bit Alpha decoding to the successful experiment's actual behavior.
This is compatibility handling requested to restore the successful path, **not original OOOSplat default behavior**.
Third-party source files are unchanged, but effective masks are corrected by the adapter, so the end-to-end pipeline is not exactly stock upstream.
Explicit local CUDA index0 is also supplied instead of only changing use_gpu from0 to1 and leaving default gpu_index=-1.

## Unchanged components

Complete OOOSplat CLI pinned source: `aad3b3242b372cb51841a45fc4064c6d03ce5250`.
No WorldMirror, gsplat training, or PPISP. gsplat is used only for additional PLY trajectory previews/fitting metrics.
Retain App/API, cloud three-artifact uploads/callbacks, cancellation/deletion, and FIFO six-job single-GPU queues;
never use GPU6/7 or interrupt existing old jobs.

## Fix geometry sampling and bound threads (2026-10-04)

Controlled repeats on the same90 images showed700 image-pair differences across two default two-view verification runs;
with explicit `--TwoViewGeometry.random_seed 42`, all4,005 pair results matched byte-for-byte.
On identical fixed geometry, two mapper runs with default mapper seed and8 threads both registered90/90,
taking104.534/103.480 seconds with the same initial-pair sequence. Other initialization comparisons also registered90/90,
but fixed mapper seed42 with multithreading still varied initialization paths; fully single-threaded execution was reproducible but slower.
These are same-input SfM comparisons, not evidence of universal stability or final Brush quality.

New jobs explicitly pass `OOOSPLAT_SFM_PROFILE=seed42-bounded-v1`:

- `exhaustive_matcher` / `sequential_matcher` / upstream recovery `matches_importer`:
  `--FeatureMatching.num_threads 32 --TwoViewGeometry.random_seed 42`。
- `mapper`: `--Mapper.num_threads 8`; **do not override** upstream's default mapper random seed.
- Help probes, feature extraction, undistortion, and Brush training parameters remain unchanged.
- Still run complete upstream `splatstudio generate --quality balanced`;
  both images/videos start from an empty database, without borrowing old cameras or cached reconstructions.
- Effective parameters appear in engine logs, `ooosplat-command.json`, and `summary.json`.
  Already-started old CLIs without the profile retain original parameters, avoiding mid-job hot changes.

These are explicit selections of existing COLMAP parameters, **not exact upstream OOOSplat defaults**,
and fixed seeds are not claimed to eliminate every multithreaded floating-point/initialization variation. Full App API Brush,
PLY/SOG/MP4 acceptance must be independently run and recorded, not replaced by these SfM results.

### Two complete App API acceptance runs (completed)

Create two new jobs through production `POST /api/v1/jobs/{failed_job_id}/retry`, reusing only the validated
original90-image ZIP, never old feature databases, matches, 3D points, or camera poses.
Both run complete upstream CLI, official Brush15K, preview rendering, SOG compression, and normal artifact publication.

| Item | First run GPU0 | Second run GPU1 |
| --- | ---: | ---: |
| App job | `4652ebebf9c94feba7227019ccf42824` | `e7e2e9a0925845c98891c7f5d05f9e70` |
| Registered cameras | 90/90 | 90/90 |
| SfM points | 11,212 | 11,229 |
| Default intrinsic validity check | Passed | Passed |
| Gaussians | 215,535 | 214,238 |
| PLY bytes | 50,867,811 | 50,561,719 |
| Fitting PSNR / SSIM | 26.3082 / 0.910298 | 26.1841 / 0.909727 |
| Actual processing time (excluding queue) | 1249.643 seconds | 1237.674 seconds |
| Full trajectory MP4 | 90 views / 45 seconds | 90 views / 45 seconds |

Both preserved original90-image bytes. Whole-table hashes for cameras/images/keypoints/descriptors/matches and4,005
two_view_geometries matched the seed42 control. Mapper/Brush outputs were not byte-identical,
but both had full coverage and quality close to the earliest successful result (PSNR26.322/SSIM0.910656).
PSNR/SSIM here are training-view fitting at longest side952, not held-out or ground-truth geometry metrics.

Both App jobs completed. All three artifacts were fully downloaded through normal APIs and SHA-verified. Public A100
PLY/SOG/MP4 Range requests returned206 with first4096 bytes matching local files; SOG CRC and full MP4 decoding passed.
Original Stage5 baseline, App/API cloud contracts, GPUs6/7, and NeuxScan were unchanged; no new APK required.
This validates two complete repeats on the same data, not a guarantee that every new scene initializes successfully.

A100 audit directory: `/data1/3dgs/3dgs_app/api-tests/20261004_ooosplat_full/`
with `seed42-full-api` and `seed42-full-api-repeat`. Reports and all three artifacts were downloaded locally
under same-named directories in `/home/developer/3dgs_api_tests/20261004_ooosplat_full/`.
