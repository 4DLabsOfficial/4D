# Submitting extracted images as production App jobs

An image dataset is treated as input that has already completed video frame extraction. It is not wrapped into video, resampled by FPS, or filtered through video clarity windows. Keep all images, apply downstream-required dimension normalization, then use the same WorldMirror seeds, two-level SfM, and gsplat training. Images not selected for the main map remain available for later registration; keeping every candidate does not guarantee every pose will register.

## SfM main-map budget for large image sets

The manifest explicitly marks `input_kind=images`. The selector recognizes that marker rather than interpreting missing real
FPS as video at 8 FPS. The SfM main map remains capped at 400 images, preserves all WorldMirror seeds and endpoints,
and uses the existing optical-flow/clarity policy. Remaining originals stay available for registration and training, rather than being deleted from the dataset.

The maximum image-index gap starts at 3 for historical compatibility. If image count, protected seeds, and the 400-image budget cannot all
fit, compute the smallest feasible gap instead of fixing it at 3. Perform the integer feasibility check before optical-flow analysis.
For example, Mill19 Building has 1,920 training images and 32 seeds: gap 3 requires at least 652 images, and gap 5 still requires 404,
so use gap 6 with at most 400 main-map views. This is not mechanical every-sixth-image sampling and does not guarantee overlapping views.
`sfm_keyframes.json` records input kind, budget, actual gap, protected seeds, and minimum required keyframes.
For images, `analysis_fps` / `min_output_fps` / `effective_selected_fps` are all `null`.

Video retains its hard-gap rule derived from FPS / minimum temporal sampling density; the image fix must not automatically
relax it. Fail early when mathematically infeasible. Main-map cap, WorldMirror configuration, the three reconstruction routes,
and gsplat GPU allocation/training steps are unchanged by this fix.

## App / web upload

The Stage4 local client provides multiple-photo and photo-ZIP selection for JPG, PNG, and WebP from one scene.
Multiple selection only streams ZIP packaging, without re-encoding. Android uses its native picker and OkHttp/TUS upload;
the web client uses File.stream for CRC calculation and Blob slices for ZIP assembly, then the existing resumable TUS upload.

1. Reserve with `POST /api/v1/uploads`, a filename ending in `.zip`, the actual size_bytes,
   and content_type `application/zip`.
2. Upload using the existing TUS protocol and returned upload_id; do not send ZIP binary data in that reservation POST.
3. `POST /api/v1/uploads/{upload_id}/complete` validates and extracts the archive, returning ready and
   `probe.input_kind=images`、`probe.image_count`。
4. `POST /api/v1/jobs` creates a production job with that upload_id and orientation auto.

Limits: 2-10,000 images; do not mix image directories, scenes, or duplicate resolution variants. Filenames must be unique case-insensitively.
Reject path escapes, symlinks, encrypted/corrupt ZIPs, and corrupt images. Both uploaded and extracted total sizes are limited by server configuration.
Android multiselect permits at most 4,000,000,000 original bytes. Web packaging follows ZIP32 limits and reserves header space upfront,
so its maximum is slightly below 4 GiB. Existing ZIPs use a separate selection entry but remain subject to actual server limits, not unlimited upload.

### Image names and ordering

Dataset and ZIP names have no required template. Individual images need not be renamed, but the pipeline establishes input order by
natural filename sorting: `frame_1.jpg`, `frame_2.jpg`, `frame_10.jpg`, rather than
`frame_1.jpg`, `frame_10.jpg`, `frame_2.jpg`. It does not reorder by picker click sequence or EXIF capture time.

Prefer names matching actual capture order, such as `000001.jpg`, `000002.jpg`, `000003.jpg`;
sequence gaps are allowed. Existing `IMG_0001.JPG` or monotonically timestamped original filenames usually need no change.
Avoid random filenames or mixed counters, which can detach adjacent views and preview trajectories from capture order.
Keep one set of original images from one scene; do not mix thumbnails, masks, or duplicate copies at different sizes.
Names must remain unique when case is ignored. Supported formats: JPG/JPEG, PNG, WebP; ZIP photos must share one directory.

The current Stage5 web and local clients share one UI: a camera button at the top, followed by Select Video and
Select Images. The cloud image entry remains disabled under the existing platform protocol; local web changes do not enable it.

New entries are bundled into the APK; refreshing an old self-contained APK does not add the new picker. The historical 2026-09-27 test package was
`/home/developer/SplatCapture-stage4-1.3.1.apk` (1.3.1-stage4 / versionCode 16), including per-stage timing UI.
The original `/home/developer/SplatCapture-stage4.apk` (1.3.0 / 15) remains for traceability and already supports image uploads.
Both packages share a signature and support in-place installation. The [timing document](stage4-processing-time.md) records hashes and validation scope.
The cloud platform contract remains MP4; this change does not independently expand that protocol.

## Administrator import from a server directory

Administrators can import an image directory within the configured asset library:

```http
POST /api/v1/admin/image-datasets
Authorization: Bearer <administrator-login-token>
Content-Type: application/json

{"relative_path":"db/drjohnson/images","name":"DrJohnson"}
```

Enabled only when `GSPLAT_IMAGE_DATASET_IMPORT_ROOT` is configured; disabled by default. Reject path escapes, image symlinks, corrupt images, and oversized inputs. Create a separate service-owned upload snapshot and return ordinary `UploadRead` (status=ready, probe.input_kind=images). The original asset library is excluded from job deletion.

After receiving the upload ID, use existing `POST /api/v1/jobs` with body `{"upload_id":"<32-character-ID>","orientation":"auto"}`. This is a production job, not a display record for an external script. With Stage4 enabled, it enters the persistent staged scheduler and shares the ordered queue with video jobs; only older versions use Celery Workers. List, events, cancellation, retry, artifact tickets, and deletion APIs are unchanged; PNG/JPEG inputs go directly into the pipeline's directory-input path.

Job responses add backward-compatible `input_kind` and `input_name`. Web cards show the asset name; old self-contained APKs can still display new jobs, progress, and artifacts without an upgrade being required to execute jobs. Exported model previews are separate from original-image thumbnails: without real timestamps, image-model trajectories display 0.5 seconds per image and do not claim original capture speed.

Regression covers image import → production queue → Worker directory input → PLY/SOG/MP4 publication → original thumbnails → deletion, plus permissions, path escapes, corrupt images, cancellation/retry, and source preservation. The compute core is separately validated on real batches.

## Evidence scope (2026-09-27)

- Android emulator: native two-photo selection → ZIP → native upload → server ready, with original-byte validation;
  those two protocol-test images were not submitted for expensive reconstruction, and no claim is made about large files on the user's physical phone.
- Isolated service: 301 real Train photos in a 127,015,587-byte ZIP uploaded through HTTP/TUS;
  job `88baeffe7f6f49008b9b856c92365368` completed reconstruction and published artifacts.
- Full online batch: 31 sets and 10,067 photos created jobs through the administrator directory-import API above;
  original SHA hashes, ordering, and preparation were verified. This bypasses phone ZIP/TUS and is not phone-upload load evidence.
- `node scripts/test_image_archive.mjs`: Python ZipFile cross-checks Unicode, CRC, original bytes,
  streaming, the 10,000-entry boundary, rejection of 10,001 entries, invalid names, monotonic progress, and early rejection of virtual oversized inputs.
  Boundary files are arbitrary-byte fixtures, not real photos or a real 4 GiB network upload; no GPU was requested.
- Backend, native-upload, and algorithm evidence are not interchangeable; full quality acceptance was still in progress.
