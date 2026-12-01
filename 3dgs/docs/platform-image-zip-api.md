# Platform image ZIP input

The A100 external API accepts both `video_mp4` and `image_zip` at the existing
`POST /v1/3dgs/jobs`. The `/gsplat` prefix belongs to the reverse proxy, not to
the service listening on port 8765. Authentication, job IDs, cancellation,
quality selection, output uploads and callbacks are unchanged.

For an image dataset, use exactly the previously supplied platform contract:

```json
{
  "source_format": "image_zip",
  "input": {
    "type": "presigned_get_files",
    "files": [{
      "role": "source_images_archive",
      "relative_path": "source/photos.zip",
      "object_key": "customers/1/raw/datasets/202/3dgs/photos.zip",
      "url": "https://storage.example.com/photos.zip?signature=EXAMPLE",
      "method": "GET",
      "headers": {},
      "content_type": "application/zip",
      "file_size": 23456789,
      "content_md5": "0123456789abcdef0123456789abcdef",
      "required": true
    }]
  }
}
```

This snippet contains **only the changed input fields**. A real request must
also include the existing `job_id`, `dataset_id`, `dataset_name`,
`source_type: "three_dgs"`, `expires_at`, `upload`, and `callback` fields.
`algorithm.quality` accepts `fast`, `balanced`, `high`; omission defaults to
standard/balanced unless the dataset has an existing explicit quality selection.
The source URL and task-specific headers are supplied by the platform. Existing
HTTP integration URLs remain supported as well as HTTPS.
`file_size` may be a positive JSON integer or a decimal integer string, such as
`"136374321"`; it is parsed and compared as the full byte count. A bare ZIP
filename is valid as `relative_path`. Download, upload-request and callback
hosts need not match. For private MinIO/platform addresses, the A100 host must
be able to reach both the storage GET port and platform POST port. App login
tokens, algorithm service tokens and task-specific headers remain separate.

The worker verifies the downloaded ZIP's complete byte count and MD5, applies
the existing local ZIP extraction rules, and passes `source/input.images` to
the **same** reconstruction pipeline as local datasets. It does not encode the
photos as a video, apply video FPS sampling, discard alpha, or alter training
presets. Queued and completed records are classified as image input in the
administrator task monitor.

New cloud reconstructions require 20–10,000 verified JPG/JPEG, PNG or WebP
photos in one directory, unique case-insensitive names, no traversal,
symlinks, encryption or corrupt entries. Non-image metadata is ignored. Both
compressed and decompressed image sizes respect `GSPLAT_MAX_UPLOAD_BYTES`.
Recaptures and the legacy local upload/import endpoints retain their existing
minimum of two. MP4 submission and video frame selection are unchanged.
Invalid envelopes return the existing `accepted: false`/`INVALID_INPUT` response
or schema HTTP 422. Transfer/size/MD5 errors use `INPUT_DOWNLOAD_FAILED`;
invalid archives use `INPUT_ARCHIVE_INVALID` with `retryable: false` in failure
callbacks. An underfilled archive uses `INPUT_TOO_FEW_PHOTOS` (display code
406, `retryable: false`). A100 already has to download the signed ZIP before
it can enforce this rule; callers with direct access to their ZIP should
validate before upload/dispatch. Neither failure enters COLMAP or training.

All three outputs are declared and PUT to the platform's signed upload URLs:
`gaussian_ply` → `3dgs/model.ply`, `gaussian_sog` → `3dgs/model.sog`,
`preview_video` → `3dgs/model.mp4`. The genuine existing image-trajectory render
is the MP4 deliverable. On successful callback, the A100 job-owned ZIP, decoded
images and results are removed by the existing cloud-workspace cleanup. The
small job/callback record remains for monitoring; raw cloud objects are owned
by the platform. No storage AccessKey is required.

Backend regression tests include acceptance/authentication/idempotency, all
three budgets, cancellation/monitoring, HTTP/HTTPS signed downloads, exact
RGBA pixels, size/MD5 and archive failures, worker directory handoff, three
streaming PUTs, callback and workspace cleanup. These tests stub native training
and cloud HTTP; they are not evidence of a platform/OBS full reconstruction run.
The cloud SplatCapture App now supports selecting multiple photos (packed into
a lossless ZIP) or an existing ZIP on Android, iOS and the web. It reserves an
`image_zip` dataset and a `zip` file through the existing platform APIs, then
uses the same resumable multipart upload and single `/upload-complete` dispatch
as videos. The App checks the minimum before creating or uploading a new
dataset, reading only ZIP metadata for existing archives. It never calls the
public algorithm gateway or embeds algorithm
service tokens. The generic Dataset API must echo `source_format: "image_zip"`;
the App stops before uploading if an old platform misclassifies the source.
The App displays progress and the returned `model.mp4` for image datasets,
alongside PLY/SOG. It never attempts to play a source ZIP as a video. Existing
video upload, deletion and result rendering remain supported. Cloud App 1.5.3
enables fast/standard/high and sends fast/high as
`{"quality":"fast|high"}` or standard as the documented default `{}` in the **existing**
`POST /api/datasets/{dataset_id}/upload-complete` request. It adds no quality
registration endpoint, job-body assembly, public A100 call or second dispatcher.
Omission at the client entry defaults to `balanced`. This top-level App parameter
matches section 8.1 of the formal 2026-10-09 `32_3DGS_APP_API.md`. The platform
still sends `algorithm.quality` to A100, whose protocol is unchanged. The client
uses only generic platform APIs, with no `/app/3dgs/*` route probes or source
download verification before dispatch. All rejection/transport/permission
errors preserve the uploaded material, without automatic replays or downgrades.
Dataset source `relative_path` is the basename, without a leading slash. Whole
file MD5/size match multipart-init; the default part size is 5 MiB, resuming only
missing parts and preserving real ETags and the exact signed PUT URL/headers.

`scripts/test_cloud_official_contract.mjs`, `scripts/test_cloud_images_api.mjs`
and the cloud capture/history browser tests
cover these contracts with mocked platform responses and native bridges. They
are not evidence of real phone, platform storage or reconstruction acceptance.

On 2026-10-09, actual calls to the formal Cloud App domain still reject ZIP
reservation (`image_zip`/`zip`) and explicit upload-complete `quality` with HTTP
400. This is a platform validation/deployment blocker, not an A100 archive or
training failure. Standard video uses the documented `{}` default; the other
cases need the platform owner's runtime DTO/dispatch update, then live acceptance.
