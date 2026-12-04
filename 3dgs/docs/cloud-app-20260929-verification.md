# Cloud App API fixes and acceptance (2026-09-29)

The delivery package at the start of this record was updated to **1.3.6-cloud-ui**. Historical1.3.5 end-to-end acceptance is retained below;
see later sections for newer UI/viewer acceptance. Old package hashes do not identify the latest installer.

## Problem and fix

Platform login worked, but `/api/app/3dgs/*` returned404 at the current default platform address.
This is a prerequisite API issue when the App creates capture tasks/video datasets, not evidence that the previously integrated
platform → A100 reconstruction → Huawei Cloud artifacts → callback chain has failed.

Cloud App1.3.5 retains the documented API and, only when the task-list endpoint returns404, adapts to
the tenant capture APIs actually used by the platform's live web interface:

1. Log in and verify tenant identity.
2. Create a capture task and video dataset under the tenant's `SplatCapture 3DGS` project.
3. Use platform multipart APIs to upload MP4 directly to supplied Huawei Cloud URLs.
4. Call platform `upload-complete`; the platform dispatches the existing algorithm job without duplicate queuing.
5. Read processing state/cloud files from the platform, recognizing `uploaded_at` and `derived` artifact directories.

401/403, network failures, and server errors do not trigger compatibility switching. Platform backend,
tenant permissions, A100 training algorithms, and old NeuxScan services were unchanged.

## Real MP4 end-to-end acceptance

- Input: `a6bf004242c799699d1fc70075304e88.mp4`, 2,501,460 bytes.
- Capture task31; dataset136; original video file1616.
- Algorithm job: `3dgs_136_1790651411665`.
- After Huawei Cloud upload, full video redownload matched original byte count and MD5.
- A100 received/completed reconstruction with status `completed` and callback status `success`.
- New App client read `processing_status=success`, with PLY/SOG/MP4 ready.

| Cloud artifact | File ID | Bytes | Download check |
| --- | ---: | ---: | --- |
| model.ply | 1617 | 718,794,702 | HTTP206, correct PLY header |
| model.sog | 1618 | 36,432,686 | HTTP206, correct ZIP header |
| model.mp4 | 1619 | 5,023,170 | HTTP206, correct MP4 ftyp header |

Artifact checks read the first64 bytes from Huawei Cloud URLs rather than downloading all three complete models
locally. They establish neither reconstruction quality nor full-file integrity. The real integration script returned PASS.

## Client delivery and test scope (historical1.3.5 acceptance)

- Cloud installer: `/home/developer/SplatCapture-Cloud.apk`.
- Package: `com.labs4d.splatcapture.cloud`; version `1.3.5-cloud-api`, versionCode20.
- Signature matches the original cloud package, supporting in-place installation.
- SHA-256：`41d2cd05d47ef10848955d22838a6049d2d3f1c17b277ad3e8c507b3fd6fdaac`。
- Local installer unchanged; old cloud installer moved to recoverable local trash.

Passed: TypeScript/Vite build, client API regression, six web/native-bridge simulated layouts,
Android packaging, JVM unit tests, and lint. Real integration used the App's production API module,
not fabricated platform responses. Physical-phone capture/upload acceptance was not performed on the user's behalf.

Test scripts: `scripts/test_cloud_platform_api.mjs` (mock regression) and
`scripts/test_cloud_platform_live.mjs` (real MP4 integration, supporting read-only job continuation checks).
Credentials were entered without terminal echo and retained only in process memory. Repository, reports, and APK contain no account passwords,
long-lived server tokens, or signed download URLs.

## 1.3.6: align cloud records with local edition

- Remove top task selector, create button, and naming dialog; automatically create a platform
  Task on video submission. Retry after interruption reuses Task/Dataset/parts without duplicate submission.
- Reconstruction records use local-edition card/detail layouts. Successful jobs show original-video thumbnails;
  failed/cancelled jobs have no cover. Support interactive SOG, normal-speed preview video,
  reload, and full PLY/SOG download links using the shared local PlayCanvas viewer.
- The original video is HEVC; plain browsers decoded only audio and left covers blank, so readyState alone
  was insufficient thumbnail evidence. New Android code uses the built-in decoder to extract
  a small JPEG without extra plugins or copying the original video into a large JS buffer.
- Huawei Cloud model URLs did not return browser CORS headers. Android streams SOG natively into
  private phone cache with progress, byte-count verification, cancellation, and retry, then passes it to the same viewer.
  Originals/artifacts remain in cloud storage, not copied back to A100.
- If the platform supplies no numeric progress, display Processing rather than invented percentages. Missing quality scores
  or actual processing duration are hidden; callback wall-clock time including waits is not treated as active processing.
- No new cloud-data deletion operation, algorithm/local-client changes, or Worker restarts.

Passed: builds, Android JVM/lint, responsive layouts for both Apps, automatic naming/double-click deduplication,
recovery after upload failure, failed/cancelled cards, download progress/poll stability, MP4 playback/retry.
Read-only cloud acceptance also used existing Dataset136/Task31: real original/preview video read,
complete36,432,686-byte SOG loaded in actual PlayCanvas, and PLY link available.
No new cloud task/training or cloud-data deletion.

Viewer tests used temporary loopback media transport to simulate native cache; thumbnail bridges used a small JPEG generated by FFmpeg
from the real source video. These do not replace physical Android network,
hardware-decoder, or plugin acceptance; no physical phone was connected locally.

- Latest installer at this step: `/home/developer/SplatCapture-Cloud.apk`.
- Version `1.3.6-cloud-ui`; versionCode21; original package/signature unchanged.
- SHA-256：`e8b23025e1b2e84312759e1432c3a4741e57944fd4bba04eabe25d4c5fd24ded`。
- Local package unchanged; old cloud package moved to recoverable trash.

Test script: `scripts/test_cloud_history.mjs`; `--live 136 31` performs read-only media acceptance only.

## 1.3.7: detailed cloud metrics

- Detail view matches local fields for actual processing duration, three reconstruction methods, PSNR, SSIM,
  Gaussian count, training views/input frames, and SfM registration rate; additionally exposes LPIPS, SfM registered images,
  and alignment inliers. Missing historical values display Not available, never inferred from total duration/input count.
- New success callbacks return measured values from the same training summary in existing `metrics` JSON,
  parsed by the shared local-API parser. Small callback data is retained in existing ExternalJob
  records. Workspace cleanup still follows cloud-file transfer, retaining no video/model copies and adding no DB table.
- `processing_seconds` is the union of execution intervals in the same phase ledger: parallel work counts once,
  queue/resource waits are excluded, and the value is cut at callback creation. Final callback network acknowledgment is outside
  this snapshot. Preserve original `duration_sec` semantics; it is not actual processing duration.
- No changes to Stage5 models, matching, training, budgets, GPU policy, or three-path fallback conditions;
  cloud image input remains disabled by user decision, and local installer unchanged.

Offline checks passed: backend211 passed,3 environment-dependent skips; API mapping, three-path methods,
zero/missing values, narrow-screen metrics, stable model polling, normal-speed previews, and download retries.
TypeScript/Vite, Android assemble/JVM/lint passed. Screenshot numbers are explicitly labeled
UI regression fixtures, not real task-quality metrics. Physical-phone networking still needs in-place installation testing.

- Version `1.3.7-cloud-metrics`, versionCode22, original package/signature.
- New package SHA-256: `1b43ff4cb8f2a45a8fc46654329142c18cce2f3eeecfee8c7d9364b5b12f58ac`.

### Real-platform extended-metric acceptance: passed

On2026-09-29, real phone video `/home/developer/sample-video.mp4` completed a new cloud
App pipeline:32.941 seconds,9,342,006 bytes. An initial historical-video attempt was correctly rejected by platform
`DUPLICATE_VIDEO_MD5`, without rerunning algorithms. The owned Task32 was retained/reused,
with the different original video above, without bypassing deduplication or re-encoding fake new input.

- Tenant9, project18, Task32, Dataset138, source file1624.
- Algorithm job `3dgs_138_1790666239951`, A100 internal job
  `11ce1e83876f4473b45f3ac60fa9e392`。
- Original video uploaded directly to Huawei Cloud in parts, then fully redownloaded; byte count and MD5
  `05a7eec28c5daca79d3d71d014418214` matched.
- A100 job `completed`, progress100, platform callback `success`; all three cloud
  artifacts ready. The platform actually persisted and returned these extended metrics through the production App API.

| Metric | Actual platform response |
| --- | --- |
| Reconstruction method | `worldmirror_sfm`, complete WorldMirror Gaussians + real SfM cameras |
| PSNR / SSIM | 30.05332374572754 dB / 0.9417824745178223 |
| Gaussians | 1,733,580 |
| Training views / prepared input images | 232 / 232 |
| SfM registered images / registration rate | 232 / 100% |
| LPIPS / alignment inliers | Not provided; displayed as Not available |
| Actual processing duration | 1005.7525923252106 seconds; UI shows16 minutes46 seconds |
| Metric evaluation scope | `real_sfm_views`, real SfM views |

232 is the deduplicated input-image count prepared by existing extraction, not every encoded source-video frame.
Processing duration is the execution-interval union snapshot at callback creation, including actual processing stages,
excluding queue wait. It is not pure GPU training time. No new independent held-out set was added,
and no quality ranking against earlier versions is claimed.

| Cloud artifact | File ID | Bytes | Download check |
| --- | ---: | ---: | --- |
| model.ply | 1625 | 409,126,358 | HTTP206, correct PLY header |
| model.sog | 1626 | 21,533,059 | HTTP206, correct ZIP header |
| model.mp4 | 1627 | 6,928,275 | HTTP206, correct MP4 ftyp header |

`scripts/test_cloud_platform_live.mjs --require-metrics --task-id=32` returned PASS,
covering real upload, original-file redownload verification, training dispatch, artifact return, and metric reads.
After completion, `scripts/test_cloud_history.mjs --live 138 32` passed read-only UI acceptance:
complete21,533,059-byte real SOG loaded in actual PlayCanvas; real MP4
played at1x with retry; PLY link worked; measured detail metrics aligned with local edition.
This read-only UI check created, modified, or deleted no cloud data.

Loopback native-cache simulation and real-video first-frame simulation boundaries still apply;
no physical Android phone was connected, so these are not hardware tests.
The user must install1.3.7 in place for phone inspection. Previous cloud packages and owned duplicate builds moved to recoverable trash;
only the newest Cloud/Local package remained at root, with local installer unchanged.

## 1.3.8: metric presentation identical to local edition

The user requested identical presentation, not merely similar metrics. Existing local
`ProcessingTimeSummary` / `ReconstructionSummary` were extracted as the sole components, reused directly by both Apps.
Local fields, wording, and behavior remain unchanged; cloud no longer maintains a separate template.

- Fields retain original order: actual processing duration, method used, PSNR, SSIM, Gaussian count,
  training views, SfM registration rate.
- Remove LPIPS, separate input-frame count, SfM registered-image count, and alignment-inlier rows absent from local UI;
  callbacks still retain those measured values; they are not removed from the API.
- Duration has no spaces (historical localized example translated here as `16m46s`); compact Gaussian counts retain up to two decimal places,
  with this real model shown as173.36 ten-thousands rather than rounded173 ten-thousands in the historical localized UI.
- Hide unavailable quality fields as local does. Without a timing record, omit the time section;
  with an existing but incomplete ledger, show Timing record incomplete rather than extra Not available cells.
  Actual measured zeros remain visible.
- Evaluation wording exactly matches local. Existing training/validation scripts' `--test-every 8`
  hold-out policy is unchanged; no new/changed algorithms, parameters, GPU scheduling, or data retention.

Both TypeScript/Vite builds and cloud Android assemble/JVM/lint passed;
both App layouts and cloud API regression passed. Updated history tests render identical inputs
in both real interfaces and compare summary HTML/computed styles field-by-field:
complete, SfM-only, native WorldMirror, valid zeros, partial metrics, missing historical data, and audited
but incomplete timing: seven cases,
each passed at320/390/680px. Tests still check actual SOG rendering,1x preview
playback/retry, and metric polling without restarting model download.

Another real-platform read-only acceptance on existing Task32/Dataset138 returned PASS:
real metrics, full SOG, and preview video loaded; cloud/local metric areas for the same data
had identical DOM/computed styles at all three widths. No reupload, retraining, or creation,
modification, or deletion of cloud data. Physical Android acceptance still requires user installation.

- Latest cloud package: `/home/developer/SplatCapture-Cloud.apk`.
- Version `1.3.8-cloud-identical`; versionCode23; original package/signature unchanged.
- SHA-256：`88ae9e2c894425da2d85e5445d6a557244ff05406d6da37051d851faff095682`。
- Local package remains1.3.4, SHA-256
  `30d56b1ff18964b22bbf1cbebfddf43da8960fabfe4696a72a1b9f6ef27dd5d8`，
  No local reinstall needed. Old cloud packages and owned duplicate builds moved to recoverable trash.
