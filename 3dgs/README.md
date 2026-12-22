# SplatCapture: Mobile Capture and Cloud 3DGS Reconstruction

4D is a 3D Gaussian Splatting (3DGS) reconstruction system for the BNB Smart Chain (BSC) ecosystem.

Guided capture, video/image upload, camera reconstruction, Gaussian training,
and interactive viewing for static scenes recorded with a phone. Cloud platform
and local service access are supported. Outputs are PLY, SOG, and full
camera-trajectory preview videos.

The architecture described here was updated on **2026-11-16**. Paths are relative
to `3dgs/`. Source synchronization, App distribution, and A100 service deployment
are independent operations. Pushing documentation does not restart production.

## External platform dependency

**The current cloud App is not a standalone, ready-to-run application.** Its
login, upload, task management, and cloud result retrieval workflows require an
external data platform implementing the documented API contract. The public
repository does not include that platform or hosted accounts.

- Configure `VITE_PLATFORM_API_BASE_URL` in `apps/mobile/.env.local` to point to a
  compatible platform deployment, and obtain credentials from its operator.
- Configure the reconstruction service and storage integration required by that
  platform. Replacing the example URL alone does not provide the missing APIs.
- The 3DGS processing code also requires GPU drivers/runtime, reconstruction
  tools, model assets, and service configuration. Building the App does not
  install these dependencies.
- A clean-machine, standalone capture-to-reconstruction workflow has not yet
  been validated. Cloning this repository alone does not provide an operational
  end-to-end system.

See the [platform integration contract](docs/hyperdata-cloud-integration.md) and
[deployment guide](infra/a100/README.md). Example endpoints are placeholders;
replace them with your own authorized services.

## Features

- Guided recording, original video selection, multiple photos, and image ZIPs.
- Platform-managed sources/artifacts and direct A100 artifact upload.
- Stage progress, registered views, Gaussian counts, and fitting metrics.
- Processing time separated from waits, with expandable timing details.
- Reprocessing, recapture, and platform-managed recapture versions.
- Interactive phone/browser SOG viewing, `model.mp4` playback, PLY/SOG download.

## Algorithm Pipeline

```text
Original video                         Image dataset
      |                                      |
Analyze all decoded frames             Validate/unpack; retain source images
Sharp Frames Best-N: up to 600          Best-N: up to 600 photos
      |                                      |
SIFT main map: up to 250 images         Matching strategy by image count
      |                                      |
SuperPoint + LightGlue extension              |
Temporal neighbors + main-map links + retrieval loops
      +--------------------+-----------------+
                           |
           COLMAP 4.2.1 registration, triangulation, BA
                           |
           Matched camera/image undistortion
                           |
           Brush standard preset: 15,000 steps
                           |
           model.ply / model.sog / model.mp4
```

### Frame Selection and Mapping

[Sharp Frames Best-N](scripts/ooosplat_sharp_frames.py) evaluates low-resolution
sharpness for every decoded source frame and combines sharpness with temporal
coverage. It does not first sample at 8 FPS. Short videos use the same 600-frame
ceiling, subject to source length and minimum spacing. Analysis thumbnails are
not training data: selected source indices are extracted again, with scores,
lists, and verification receipts. Longer inputs need more analysis time; image
datasets skip video decoding and use the same Best-N limit. No additional source frames are later extracted: the
native Bridge is disabled. Unregistered selected images are not training views.

For videos above 250 prepared images, choose at most 250 SIFT main-map images and
exhaustively match that subset. Smaller videos use exhaustive matching without an extension pass.
SuperPoint features cover the complete selected set; temporal neighbors,
main-map links, and vocabulary retrieval propose LightGlue pairs, followed by
COLMAP geometric verification. Original calibration/poses establish SuperPoint
tracks before incremental registration, joint triangulation, global BA, and
observation filtering.

The current video profile skips full-video SIFT sequential matching. SIFT still
serves the main map, retrieval, and limited recapture compatibility caches.
Explicit configuration can enhance weak main-map matches with SIFT LightGlue.
SIFT and SuperPoint databases/feature indices remain separate. Retrieval alone
does not establish camera relationships.

| Image input | Processing |
| --- | --- |
| At most 250 images | Exhaustive SIFT matching and incremental reconstruction |
| More than 250 images | Retrieval matching, up to 250 main-map images, then remaining-view registration |

250 is a main-map budget, not an input/training-view ceiling. Features, matching,
and applicable BA use GPU; local mapper BA uses Caspar GPU and global BA follows
the verified backend selector. SfM also contains CPU work.

### Cameras and Training

Fixed-lens phone video shares intrinsics with per-image poses. Image datasets
also default to shared intrinsics, switching to per-image calibration for mixed
dimensions; same-size mixed-lens input can explicitly request separate cameras.
Images and cameras are undistorted together. Real alpha is preserved; there is
no automatic cutout or black/checkerboard-to-transparency conversion.

Brush initializes from sparse SfM points, retaining 3D filtering and splitting
oversized Gaussians. New jobs/reprocessing use the standard configuration:

| Parameter | Value |
| --- | --- |
| Training steps | 15,000 |
| Working/training image maximum long edge | 1920, not forced 1920 x 1080 |
| SfM maximum long edge | 1600 |
| Configured Gaussian budget | 1,000,000 |
| Densification cutoff | 13,000 steps |
| Refinement interval | 200 steps |

The budget is not a target count and the effective ceiling is at least the
initial point count. Actual settings are in `ooosplat-training-config.json` and
`summary.json`. WorldMirror is not the current initializer. `gsplat` renders
trajectories and metrics; it is not the current trainer. Export uses bounded
chunks and releases training resources without changing loss/budgets. Final
export OOM alone permits one same-parameter retraining attempt reusing SfM,
without silent quality reduction. See [scheduling](docs/SCHEDULING_AND_TIMING.md).

## Input Requirements

Use original MP4s without messaging-app recompression. Orientation is automatic.
Keep one lens/focal length, move slowly with overlap and translation rather than
rotating in place. Capture connecting doors/corners continuously between rooms.
Blur, reflection, weak texture, motion, zoom, and inadequate parallax remain
failure risks; guidance is not a reconstruction guarantee.

Photos accept JPG/JPEG, PNG, WebP, or ZIP. Use one scene per archive, unique
case-insensitive filenames, and no thumbnails/masks/duplicate resolutions.
Prefer capture-order names such as `000001.jpg`; upload click order is irrelevant
and numeric names do not establish a video sequence. Initial reconstruction
validates 2-10,000 images subject to size/resources and rejects encrypted/corrupt
archives, traversal, and symlinks. This is not a fixed-time completion guarantee.

## Apps and Installers

| Component | Purpose |
| --- | --- |
| `apps/mobile` | Cloud login, upload, progress, artifacts |
| `apps/mobile-local` | Historical local source; no longer updated with cloud releases |
| `apps/ios-native` | ARKit, recording, media, native upload/cache |
| `apps/android-guidance` | Android native capture/guidance |
| `services/backend` | Authentication, queues, execution, cancellation, progress, callbacks |

React, TypeScript, Capacitor, and PlayCanvas provide the client. Cloud clients
hold platform user tokens, never long-lived algorithm tokens. Documented public
progress/error releases are Android **1.6.31/code71** and iOS **1.7.21/build40**:
stage names are shared by progress/timing, unavailable substages use their
parent, and failures show readable messages/codes while server diagnostics stay
server-side. See [the contract](docs/3dgs-public-progress-and-errors.md).

Android uses ARCore and iOS ARKit. RGB/intrinsics/poses and bundled metric-depth
models generate accumulated point-cloud previews without extra guidance authorization,
LiDAR, or runtime model downloads. Preview is not final 3DGS and is neither
recorded nor uploaded. Only capture checks Android ARCore, not gallery import.

Room guidance is panorama -> middle orbit -> high orbit -> low orbit -> optional
gap filling. Establish chest-height baseline; walk the room perimeter facing
inward at chest height, then eye height looking roughly 45 degrees down, then
knee height looking roughly 45 degrees up. Help/corrections/recapture agree.
Angles do not alter existing tracking/height criteria. Only encoded frames with
valid tracking update coverage. UI is absent from normal encoded MP4; recording
is not lossless RAW or a complete system-camera replacement.

The documented Android build passed unit/lint/signature checks. The iOS
development build passed signature checks and installed on a registered iPhone
12 with version readback; long recording, 4K, and multiple devices were not
reaccepted. Historical development provisioning is not distributed.
Other devices require registration/re-signing; forwarding an IPA is insufficient.

- [Android installers/checksums](installers/android/README.md)
- [iOS development IPA/checksums](installers/ios/README.md)
- [Depth models/builds](apps/android-guidance/README.md)
- [Mac signing/testing](docs/ios-cloud-m1.md)

Current assets in `models/mobile-depth/` are verified and bundled at build time.
Archived resources do not participate in new builds. ARCore is a separate
installer backup, not bundled in the App. Signing keys/account credentials are
excluded. No TestFlight invitation or App Store release is claimed. Both require
Apple enrollment, distribution signing, and applicable review; TestFlight allows
up to 10,000 external testers and 90 days per build. See
[TestFlight](https://developer.apple.com/testflight/),
[distribution](https://developer.apple.com/help/app-store-connect/manage-your-apps-availability/set-distribution-methods),
and [enrollment](https://developer.apple.com/programs/enroll/).
Platform accounts/data permissions are still required; public installation is
not anonymous A100 access and does not require a different algorithm.

## Platform Integration

Cloud App -> platform login/source upload -> platform dispatch -> A100 download
and reconstruction -> direct PLY/SOG/MP4 uploads -> platform callback.

| Method | Route | Purpose |
| --- | --- | --- |
| POST | `/v1/3dgs/jobs` | Accept platform dispatch |
| GET | `/v1/3dgs/jobs/{job_id}` | Query progress |
| POST | `/v1/3dgs/jobs/{job_id}/cancel` | Cancel |

Formats `video_mp4` and `image_zip` use roles `source_video` and
`source_images_archive`. Requests include identity, downloads, `upload`, and
`callback`. Apps do not construct A100 requests. Platform progress is
`GET /api/datasets/{dataset_id}/3dgs-progress`; completion/caches must match the
current processing job, never stale progress. APIs retain fast/balanced/high,
with local `quality`, platform `algorithm.quality`, and default balanced; the App
does not expose three choices. Login, algorithm, and storage tokens are distinct.

Proxies may add `/gsplat`; native algorithm routes do not. Loopback addresses
are not remote ingress, and historical addresses are not availability promises.
Local mode uses login -> reservation -> resumable TUS -> validation -> job ->
polling -> artifact ticket. Routes under `/api/v1` are documented by deployed
`/api/openapi.json` and `/api/docs`. Local/cloud share algorithms, not credentials
or upload protocols.

## Recapture

Original SuperPoint map -> new SuperPoint/LightGlue matches -> incremental
extension -> joint triangulation/BA -> standard Brush retraining. No warm/cold
selector. Each attempt copies the original, not the previous recapture, and
never overwrites the original model. Recapture video selects up to 300 frames; photos
accept 2-600 JPEG/PNG. Standard 15K/one-million/1920 settings remain.

Reuse features/maps/retrieval caches rather than rebuilding the 250-image main
map. Legacy SIFT projects get separate SuperPoint references from original
cameras. Real overlap is required; joint BA may modify original cameras and
does not guarantee improvement or unchanged old regions. Complete images,
databases, cameras, and models are required; PLY/SOG alone are insufficient.

The platform manages independent source datasets and results. Do not first
dispatch ordinary reconstruction. Version viewing/deletion/reprocessing follows
platform permissions. A100 protects in-flight work, retains original/latest
successful recapture caches, and safely expires older caches. Only successful
original reprocessing updates the baseline. Cache cleanup is separate from
platform-record/OBS deletion. See [joint SfM](docs/recapture-joint-sfm.md) and
[platform recapture](docs/recapture-platform-api.md). Legacy model/camera fields
are compatibility inputs, not selectors; experimental ports/packages are not
production ingress.

## Outputs and Metrics

`model.ply` is the full model; `model.sog` is compressed interactive output;
`model.mp4` is rendered along registered cameras, not the original capture.
Internally it is `results/trajectory_color.mp4`. Image inputs also produce it,
but playback duration is not capture time. `summary.json` records registration,
parameters, counts, strategy, and fitting metrics; additional receipts record
selection, matching, main-map, solver, and execution settings.

PSNR/SSIM evaluate registered training views at maximum long edge 952, not held-out
views. Inspect geometry, coverage, novel views, and trajectories alongside scores.
The platform stores cloud sources/deliverables; A100 caches necessary projects
under `/data1/3dgs/3dgs_app`. Local-mode storage belongs to its service.

## Runtime Configuration

Require Linux, NVIDIA drivers, CUDA COLMAP, Brush Vulkan, FFmpeg/FFprobe, Python
3.10+, PyCOLMAP, rendering PyTorch/gsplat, SOG tools, and checksum-pinned engines
and feature assets. Cloning does not install these dependencies.

| Setting | Purpose |
| --- | --- |
| `OOOSPLAT_DYNAMIC_FRAME_PROFILE=sharp-frames-best-n-2000-v1` | Historical identifier; effective ceiling 600 |
| `OOOSPLAT_MAIN_MAP_MATCHING_PROFILE=exhaustive-then-sequential-v1` | Main-map-first, not full-video SIFT |
| `OOOSPLAT_MAIN_MAP_IMAGES=250` | Main-map budget; keep the exhaustive matching threshold at 250 as well |
| `OOOSPLAT_PLAIN_SFM_PROFILE=plain-seeded-superpoint-lightglue-v1` | Video map extension |
| `OOOSPLAT_CANDIDATE_PROFILE=main-temporal-retrieval-v1` | Temporal/main-map/retrieval candidates |
| `OOOSPLAT_FEATURE_REUSE_PROFILE=gpu-lru-exact-v1` | Feature-tensor reuse without threshold changes |
| `OOOSPLAT_LOCAL_BA_PROFILE=caspar-local-v1` | Local mapper GPU BA |
| `GSPLAT_RUNTIME_SFM_SLOTS=6` / `GSPLAT_RUNTIME_SFM_THREADS=12` | Documented deployment slot/thread limits |

Use actual `effective_input_budget`, not historical `total_budget=2000`. Verify
CLI/engine/model/vocabulary/Python/manifest SHA as well. Image and video settings
are not interchangeable. Production modules are `gsplat_service.ooosplat_experiment`
and `gsplat_service.ooosplat_pool`; do not blindly reuse old WorldMirror/GPU6-7
deployment templates.

The documented scheduler permits GPUs 0-7, FIFO up to eight concurrent jobs,
one full-pipeline card per job. External compute processes or less than 32 GiB
free VRAM prevent admission, regardless of name or low utilization. Recheck
before launch: external occupation keeps the job queued without processing time
or reconstruction failure. Documented SfM limits are six slots/12 native threads
with smaller pools and single-thread indexing; newer runtime notes describe
automatic-thread changes. Concurrency is not guaranteed lower single-job latency.

`timing.schema_version=2` separates processing from evidenced waits and unions
overlapping intervals. Missing ledgers cannot justify guessed processing time.
Parent mapping stages are not pure BA. The App keeps total time and collapsible
details. See [timing](docs/SCHEDULING_AND_TIMING.md).

## Development and Verification

```bash
git clone --branch main --recurse-submodules https://github.com/4DLabsOfficial/4D.git 4d-dev
cd 4d-dev/3dgs
python3 -m venv .venv/backend
.venv/backend/bin/python -m pip install -e 'services/backend[dev]'
cd apps/mobile
npm ci
npm run build
```

Local frontend commands are identical under `apps/mobile-local`. Synchronize
native assets before Android packaging. Mac scripts are
`scripts/verify_ios_cloud_macos.sh` and `scripts/build_ios_cloud_device.sh`.
Backend tests are under `services/backend/tests`. Use reviewed mock-only client
tests: some scripts call live APIs or dispatch jobs. Isolate data/queues and do
not load production credentials. Compilation, mocks, device launch, and real
reconstruction are separate acceptance levels.

## Repository and Security

This public snapshot includes reconstruction source and submodule declarations.
Deployment endpoints and developer-specific paths are anonymized examples.
Configure your own infrastructure, accounts, app identifiers, and signing setup.
Never commit signing keys, tokens, raw captures, private results, or sessions.
Historical experiments are not current deployment commands.
See [third-party notices](THIRD_PARTY_NOTICES.md).
