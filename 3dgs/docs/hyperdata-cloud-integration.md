# HyperData 3DGS cloud integration

This branch supports the contracts in `32_3DGS_APP_API.md` and
`31_3DGS_EXTERNAL_API.md`. Cloud App 1.5.3 follows the formal 2026-10-09
App contract using the tenant-scoped generic platform APIs only; there are no
`/app/3dgs/*` route probes. The source video and reconstruction artifacts remain in
platform object storage, not permanently on the A100 host.

## Request flow

Cloud App 1.5.3 connects only to the platform and its signed storage URLs.
It no longer contacts the public A100 entry for quality preregistration or
legacy job bridging. Fast/standard/high are selectable, with standard
(`balanced`, 15K) as the default. Quality is just an optional
top-level `quality` parameter of the existing App upload-complete request,
not a new endpoint or separate registration. The platform forwards it as
`algorithm.quality` in its A100 job request. These are two different contracts.
Client/mock validation does not mean that support has deployed upstream.

1. The App logs in through `POST /api/auth/login` and uses the returned platform
   access token for all platform requests.
2. It computes the required MD5 locally, automatically creates a platform Task
   named after the source and one Dataset for the MP4 or image ZIP, and uploads the file with
   the platform multipart APIs. There is no task selector or naming prompt.
   Retries reuse the existing Task/Dataset and multipart upload. Browser and
   bundled Android capture paths both support resume.
3. After multipart completion, the App calls
   `POST /api/datasets/{dataset_id}/upload-complete`; the platform dispatches
   its existing external algorithm job. No second A100 job is submitted.
   The standard request body is `{}`: formal section 8.1 explicitly defines its
   identical balanced15K default. Fast/high remain `{"quality":"fast|high"}`.
   Omitting the client argument defaults to balanced. The client neither changes tiers
   nor automatically replays rejected/ambiguous dispatches. No source download
   ticket is required before dispatch: the platform owns source GET descriptors.
   Old persisted App-mode sessions revalidate `/api/auth/profile` and migrate
   to the same tenant-scoped generic APIs without probing obsolete routes.
4. The Worker streams the signed source MP4 or ZIP into its temporary job
   workspace, validates byte length, MD5 and decodability/archive safety, and
   runs the existing main reconstruction pipeline without changing parameters.
5. The Worker asks `upload.url` for upload descriptors, streams `model.ply`,
   `model.sog` and `model.mp4` to exactly those URLs, then calls the supplied
   callback. The platform `job_id` is the idempotency key.
6. After a terminal callback, the temporary A100 job workspace is removed. Only
   small database status/event records remain; cloud-job artifacts are not
   registered in or served from the A100 artifact store.
7. If the platform deletes or cancels a Dataset, it calls
   `POST /v1/3dgs/jobs/{job_id}/cancel` with the same long-lived third-party
   Bearer token. Queued work is cancelled immediately; a running process group
   is stopped by the Worker. Repeated cancellation requests are idempotent.

The 2026-10-09 platform document supersedes the 2026-10-08 App-side nested
`algorithm` proposal and its old balanced-only fallback. No platform backend
source or A100 algorithm was changed by this client update. Strict mocked
contracts pass; real updated-platform uploads and fast/high training still
require integration acceptance.

Live checks on 2026-10-09 found the formal platform still rejects top-level
`quality`, `image_zip` and `zip` in its validation layer. Client support is not
upstream deployment. Version 1.5.3 restores the documented standard `{}` request;
it does not bypass ZIP validation or downgrade selected fast/high jobs. The
platform owner must update the actual DTOs and dispatch handler behind this domain.

The legacy local upload routes remain available for already-created jobs and
rollback, but the new App does not call them.

## Current Cloud App behavior (1.5.3)

- The camera icon starts the existing bundled guided capture. The two square
  buttons below it are video selection and image selection, matching the local
  App layout. Image selection supports multiple photos (lossless ZIP packing)
  and existing ZIPs. Each Dataset has exactly one MP4 or one ZIP source file.
- Both recorded and selected Android videos use native streaming multipart
  upload. Selected files are copied in bounded chunks into the private capture
  cache; no complete video is buffered across the WebView bridge.
- Completed guided recordings are also saved to the system video gallery,
  using the same implementation as the local App. Cleaning upload cache files
  does not delete this gallery copy.
- The Cloud App requires only `https://neux-omnidata.neuvision.cn/api` and the
  storage URLs returned by that platform. The platform calls the A100 service
  over its own network; its address is not part of the Cloud App session.
  Older sessions with an unused orchestration URL remain valid after upgrade.
  The Local App's public-entry configuration is unaffected.
- The cloud package remains `com.guanzhen.splatcapture.cloud`, separate from
  `com.guanzhen.splatcapture.local`; both can remain installed together.
- Login validates the tenant through `/api/auth/profile`; 401/403, transport
  failures and server errors are surfaced, not routed around.
- Compatibility requires a tenant account with a positive `customer_id`.
  Tasks and Datasets are limited to its dedicated `SplatCapture 3DGS` project.
  Merely viewing an empty list does not create a project; the first video
  submission creates it through `/api/projects` if needed.
- Task/Dataset creation follows the deployed website's `/api/tasks`,
  `/api/datasets` and `/api/files/multipart-init` flow. Dataset `relative_path`
  is the source basename, without a leading slash; ZIP uses `source_format:
  "image_zip"` and `file_type: "zip"`. Multipart metadata keeps the whole-file
  byte length and MD5. Default part size is 5 MiB; signed PUT URLs, signing
  headers and real ETags are preserved, with no invented Content-Type or
  platform Authorization on storage PUTs. ZIP never triggers cover extraction.
- Generic file responses use `uploaded_at` to indicate upload completion.
  Reserved files with no completion time are not considered uploaded. A raw
  video named `model.mp4` is not mistaken for the rendered preview artifact.
- Listing or task-creation errors are displayed instead of silently showing
  an empty list. “Submitted for cloud reconstruction” indicates platform acceptance, not a claim that
  a GPU has already started.
- Reconstruction cards follow the local App's layout: input preview for
  completed jobs, status, source filename, timestamp and dataset/task ID.
  Failed/cancelled cards have no thumbnail. When the platform has no cover,
  Android extracts and caches a small JPEG from the signed source video using
  its system video decoder and metadata/range reads. This handles
  phone HEVC inputs without relying on WebView video/canvas CORS. The browser
  fallback displays a paused source frame when its codec is supported.
- Tapping a completed card opens the same PlayCanvas SOG renderer as the local
  App, with an interactive-model tab, normal-speed preview-video playback,
  retry controls and full PLY/SOG download links. URLs are requested lazily
  through `/api/files/{file_id}/download`, renewed on retry, and do not reset
  on list polling. Source `model.mp4` and derived `model.mp4` remain distinct.
- OBS currently does not return browser CORS headers for these objects. The
  Android `CloudResults` bridge streams SOG directly into its private phone
  cache with bounded buffers, byte-length validation and download progress;
  it then renders through the local WebView file handler. Closing/switching
  away cancels an unfinished download; retries do not reuse an incomplete
  file. Cache entries expire after three days and are size-pruned. This does
  not store cloud artifacts on A100 or change the reconstruction algorithm.
- Missing platform progress/quality/actual-processing-time values are not
  fabricated. In particular callback `duration_sec` is not shown as actual
  processing time because it can include waits.
- Both Apps now import the very same `ProcessingTimeSummary` and
  `ReconstructionSummary` components from the local App. Fields, order,
  formatting and explanatory text are identical: actual processing time,
  method, PSNR, SSIM, Gaussian count, training views versus prepared input
  images, and SfM registration ratio. Like local, missing metric fields are
  hidden, absent timing hides its box, and audited incomplete timing says
  “Timing records incomplete”. No separate cloud-only
  LPIPS, input-frame, registered-image or alignment-inlier rows are displayed.
  Real zero measurements remain visible. No legacy input-frame count is
  guessed to be the prepared-input image count.
- New success callbacks carry those measurements inside the existing `metrics`
  object, using the same reconstruction-summary parser as the local API.
  The original upload/callback endpoints and three artifacts remain unchanged.
  The small persisted callback keeps the measurements available after cloud
  workspaces are purged; no source video or model is retained for that purpose.
- Callback `processing_seconds` is an interval-union snapshot at callback
  creation, excluding queue/resource waits and counting parallel stages only
  once. Final callback network acknowledgement is outside the snapshot.
  `duration_sec` remains the legacy wall time and is not relabelled. The
  validation note is verbatim local: the existing pipeline evaluates its
  `--test-every 8` held-out views. This is not a new independent benchmark.

## Cloud App 1.4.3: delete a dataset

The deployed-platform Cloud App shows a **Delete** button beside each reconstruction
record. A confirmation dialog identifies the dataset and warns that deletion
removes the platform record, original cloud video and PLY/SOG/preview artifacts.
The default focused action preserves the data. This is not a cancel-only button
and not a local-only hidden record; users must save required files first.

The App uses the logged-in platform account and existing
`DELETE /api/datasets/{dataset_id}` route. It first checks the dataset's source
type, tenant and parent project; it never deletes a parent Task or calls the
public algorithm entry. The platform owns cloud object deletion and any
algorithm cancellation required by its existing deletion workflow. Unsupported
legacy App API sessions do not show an invented deletion route.

Only a confirmed subsequent dataset GET 404 removes the card. Permission,
network and incomplete-deletion errors remain visible and preserve the record
for retry. Double taps are blocked, confirmed deletions cannot be resurrected
by an older list response, and only the matching local upload-resume entry is
cleared. Android and iOS use the same bundled web UI; iOS still needs signing
and physical-device validation before installation is claimed.

Offline frontend regressions can be run after building both web Apps:

```sh
node scripts/test_mobile_capture_layout.mjs
CAPTURE_LAYOUT_APP=cloud node scripts/test_mobile_capture_layout.mjs
node scripts/test_cloud_platform_api.mjs
node scripts/test_cloud_delete_api.mjs
node scripts/test_cloud_history.mjs
```

These offline checks cover responsive layout, browser/native-bridge dispatch,
automatic Task creation, upload interruption/resume, thumbnail/media playback,
SOG rendering, playback retries and model-download stability on polling.
The history test additionally renders both Apps with the same inputs and
compares actual summary DOM and computed styles at 320, 390 and 680 pixels,
including all three methods, valid zeros, partial and missing historical data,
and the distinction between absent timing and an audited incomplete ledger.
They do not authenticate against the real platform or record on physical phones.
The history test's local fixture media paths can be changed using
`SPLAT_UI_TEST_VIDEO` and `SPLAT_UI_TEST_SOG`.

`node scripts/test_cloud_history.mjs --live DATASET_ID TASK_ID` is a separate
read-only check using completed cloud media: it verifies ownership, loads the
full signed SOG in the actual renderer and plays the signed MP4. Its temporary
loopback test server simulates the native cache transport around browser CORS;
it does not verify Android network behaviour on a physical phone or create,
upload, dispatch, cancel or delete cloud jobs. Real credentials remain in the
test process; Chrome receives only mock login data and loopback media URLs.

The separate live test creates one real Task/Dataset, uploads its MP4 to the
platform-provided OBS URLs, downloads and verifies the original size/MD5,
requests processing, polls platform PLY/SOG/MP4 readiness and checks their
signed downloads using small byte-range reads:

```sh
node scripts/test_cloud_platform_live.mjs /path/to/video.mp4
```

Add `--require-metrics` to verify that the real platform also stores/returns the
extended measurements. This is a separate real-upload/reconstruction test,
not part of the offline App tests.

Credentials are entered through non-echoing terminal input and kept only in
process memory. Never put them into command arguments, source code or fixtures.
`--resume DATASET_ID TASK_ID` monitors an already-submitted test without
creating another Task, uploading another video or submitting another job.
Android unit/lint tests do not replace recording and upload checks on a real
phone.

The 2026-09-29 real-video acceptance result is recorded in
[`cloud-app-20260929-verification.md`](cloud-app-20260929-verification.md).

## Security boundary

`GSPLAT_EXTERNAL_API_TOKEN` is held only by the A100 service and must be shared
with HyperData through a separate secure channel. It is never compiled into the
web bundle or APK. Job callback tokens and signed URLs are scrubbed from the
database after a terminal callback.

The documented App-specific path transmits its short-lived HyperData access
token to the server-side bridge. The deployed-platform compatibility path
does not send this token to A100: the platform authenticates its own external
algorithm request. Both the App and `/v1/3dgs/jobs` should be published through
HTTPS in production; the historical `47.100.214.203:7080` HTTP research ingress
is a controlled-test endpoint, not a production transport.

For the current controlled joint-test environment, the external job descriptor
accepts absolute `http://` as well as `https://` URLs for the source MP4,
`upload.url`, `callback.url`, and returned artifact PUT descriptors. This is a
transport compatibility measure only: Token, size, MD5, media validation and
callback authentication remain mandatory. All of these URLs must move to HTTPS
before production launch.

Required server settings are documented in
`infra/a100/service.env.example`. The external endpoint is:

```text
POST <THIRD_PARTY_BASE_URL>/v1/3dgs/jobs
POST <THIRD_PARTY_BASE_URL>/v1/3dgs/jobs/{job_id}/cancel
```

## Platform prerequisites

- CORS must allow the hosted web App origin. The Android package enables
  Capacitor's native HTTP path so API calls are not blocked by WebView CORS.
- Object-storage multipart PUT responses must expose `ETag` to browser code.
- A production HTTPS URL for the A100 orchestrator must be configured as
  `VITE_ORCHESTRATOR_BASE_URL` when building the App.
- The deployed platform file-list and `/api/files/{file_id}/download` APIs
  provide signed PLY/SOG/MP4 downloads. Browser-hosted interactive viewing also
  requires OBS CORS for that browser's origin; the bundled Android App uses its
  native direct-download bridge and does not require these object CORS headers.
