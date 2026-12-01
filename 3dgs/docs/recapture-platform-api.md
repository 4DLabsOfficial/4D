# 3DGS recapture: platform API additions

Updated2026-11-05. Existing initial reconstruction, upload, progress, cancellation, artifact uploads, and callback protocols remain compatible; only new recapture behavior is described below.

## 1. Responsibilities and flow

The mobile App uses only the platform user's accessToken. Long-lived algorithm API tokens remain exclusively on the platform server, never in the App.

Flow:

1. User selects Recapture on a completed job card.
2. App asks the platform whether an intact A100 project exists; the platform authorizes and queries the algorithm service.
3. User records with guidance or selects video, multiple photos, or image ZIP.
4. Platform creates a **new dataset_id** under the original task_id. Existing multipart uploads send material to OBS; original dataset/model are not overwritten.
5. App calls the new platform recapture-start API. Platform confirms uploads and dispatches the existing algorithm request body with an added top-level recapture field.
6. A100 downloads added material, reads the specified original project, and performs recapture. Existing progress/cancellation/upload-URL/PLY/SOG/model.mp4/callback APIs remain in use.
7. After success, retain original result and latest recapture. Future recaptures start from the original project, never accumulate from the previous recapture; older recaptures leave retention under section6.

**Do not call ordinary upload-complete to dispatch initial reconstruction before recapture-start: this would create two different jobs.**
The new API must combine upload confirmation and recapture dispatch, with idempotent retries for the same new dataset_id.

## 2. App → platform: two new APIs required

Paths are relative to existing platform API root (currently https://neux-omnidata.neuvision.cn/api).
The platform must implement them; phones must not directly call A100 using an algorithm token.

### 2.1 Query recapture source

```http
GET /datasets/{source_dataset_id}/recapture-source
Authorization: Bearer <platform-user-accessToken>
```

Platform first checks access to the original dataset, then queries section3. Return body directly or inside existing data envelope.

Project available:

```json
{
  "available": true,
  "dataset_id": 300,
  "source_job_id": "seed-task300-video600-20261104",
  "platform_job_id": "cloud-video-600-1793773957177",
  "model_sha256": "656bb75a032a3c2cb33c9a98f6eba371883bd337a8f897ea2289b9b4a961c9f2",
  "status": "completed",
  "storage": "a100-data1"
}
```

No intact project:

```json
{
  "available": false,
  "dataset_id": 300,
  "reason": "The complete project is not retained, or this historical job has only model artifacts"
}
```

The source_job_id above is an example from the latest retained experimental cache; normal new jobs usually use an A100 internal job ID. Never hardcode it or infer projects from filenames.

### 2.2 Complete upload and start recapture

Use existing dataset-creation and multipart-init / part-url / multipart-complete APIs for new material, then call:

```http
POST /datasets/{new_dataset_id}/3dgs-recapture
Authorization: Bearer <platform-user-accessToken>
Content-Type: application/json
```

```json
{
  "source_dataset_id": 300,
  "source_job_id": "seed-task300-video600-20261104",
  "quality": "balanced",
  "model_condition": "good",
  "camera_relation": "unsure"
}
```

The platform must:

- Verify access to both original and new output datasets.
- Confirm dataset_id differs from source_dataset_id and all material has uploaded.
- Persist source association/recapture parameters, then dispatch as in section4.
- Allow only balanced15,000-step recapture for now, never silently convert it to ordinary initial reconstruction.
- Reuse the accepted algorithm job_id on network retries; repeated taps must not create new algorithm jobs.
- Return an App-consumable result, for example:

```json
{
  "accepted": true,
  "platform_job_id": "3dgs_9001_1793779999000",
  "external_job_id": "0123456789abcdef0123456789abcdef",
  "message": "Recapture job accepted"
}
```

Failure example:

```json
{
  "accepted": false,
  "error": {
    "code": "INVALID_INPUT",
    "message": "The original job has no intact project available for recapture"
  }
}
```

Existing GET /datasets/{new_dataset_id}/3dgs-progress continues to drive App progress; new recapture datasets appear in existing task lists.

Initial/recapture progress may forward optional `stage_label` and `timing.current_phase` from algorithm GET /v1/3dgs/jobs/{job_id}. For example, machine `stage: "colmap"` can have `stage_label: "Main-map mapping and BA"` and `timing.current_phase: {"stage":"main_mapping_ba","label":"Main-map mapping and BA"}`; the same label is used in the corresponding `timing.stages` row. `current_phase` represents only reliably recorded current work and may be `null`. Existing job IDs, `status`, `stage`, `progress`, and `stage_progress` semantics are unchanged; labels are not state-machine conditions.

See [3DGS progress/public errors](./3dgs-public-progress-and-errors.md) for forwarded fields, failure callbacks, and business error codes.

Reprocess on a recapture dataset must retain the saved **original reconstruction** source/parameters. Never reconstruct only the added fragment as a separate scene or start from the previous recapture project.

## 3. Platform → A100: query latest successful cache

Use the **existing algorithm-service URL and long-lived token; do not replace the token**.
A100 business-network interface is currently10.18.101.25; platform may retain its already-working internal mapped address.127.0.0.1 is not a phone/platform-server address; do not append /app/.

```http
GET <THREE_DGS_SERVICE_URL>/v1/3dgs/datasets/{source_dataset_id}/recapture-source
Authorization: Bearer <THREE_DGS_THIRD_PARTY_API_TOKEN>
```

Response matches2.1. Missing intact project returns available=false; authentication failure returns401.

source_job_id identifies an immutable project version. Copy the queried value exactly into recapture requests so a changing latest version during queuing cannot select a different baseline.

## 4. Platform → A100: dispatch recapture

Endpoint and original protocol are unchanged:

```http
POST <THREE_DGS_SERVICE_URL>/v1/3dgs/jobs
Authorization: Bearer <THREE_DGS_THIRD_PARTY_API_TOKEN>
Content-Type: application/json
```

Only top-level recapture is added. Video example:

```json
{
  "job_id": "3dgs_9001_1793779999000",
  "dataset_id": 9001,
  "dataset_name": "Meeting room recapture",
  "source_type": "three_dgs",
  "source_format": "video_mp4",
  "algorithm": {
    "profile": "scene_reconstruction_v1",
    "rotation": "auto",
    "quality": "balanced"
  },
  "recapture": {
    "source_dataset_id": 300,
    "source_job_id": "seed-task300-video600-20261104",
    "model_condition": "good",
    "camera_relation": "unsure"
  },
  "expires_at": "2026-11-05T12:00:00Z",
  "input": {
    "type": "presigned_get_files",
    "files": [{
      "role": "source_video",
      "relative_path": "supplement.mp4",
      "object_key": "customers/9/raw/datasets/9001/3dgs/supplement.mp4",
      "url": "https://<platform-provided-download-url>",
      "method": "GET",
      "headers": {},
      "content_type": "video/mp4",
      "file_size": "720377012",
      "content_md5": "<actual-new-video-MD5-32-hex-characters>",
      "required": true
    }]
  },
  "upload": {
    "url": "https://<platform>/api/3dgs/jobs/3dgs_9001_1793779999000/upload-urls",
    "method": "POST",
    "headers": {
      "Authorization": "Bearer <per-job-upload-callback-token>",
      "Content-Type": "application/json"
    }
  },
  "callback": {
    "url": "https://<platform>/api/3dgs/jobs/3dgs_9001_1793779999000/callback",
    "method": "POST",
    "headers": {
      "Authorization": "Bearer <per-job-upload-callback-token>",
      "Content-Type": "application/json"
    }
  }
}
```

Generate expires_at, download URL, length, and MD5 for actual material; never copy example values. Download/upload/callback URLs must be complete HTTP/HTTPS addresses reachable from A100. Preserve signed URLs exactly with sufficient validity.

For image recapture, replace only these fields; other sections stay unchanged:

```json
{
  "source_format": "image_zip",
  "input": {
    "type": "presigned_get_files",
    "files": [{
      "role": "source_images_archive",
      "relative_path": "supplement.zip",
      "object_key": "customers/9/raw/datasets/9001/3dgs/supplement.zip",
      "url": "https://<platform-provided-ZIP-download-url>",
      "method": "GET",
      "headers": {},
      "content_type": "application/zip",
      "file_size": "12345678",
      "content_md5": "<actual-ZIP-MD5>",
      "required": true
    }]
  }
}
```

Constraints:

- Recapture video uses Best-N selection of at most600 frames from the fully decoded sequence.
- Image ZIP contains2-600 JPEG/PNG images of the same scene; never submit PLY/SOG as recapture input.
- Without recapture, requests remain ordinary initial reconstruction with existing invocation unchanged.
- source_dataset_id must match the cached original dataset; dataset_id identifies new artifacts and must differ.
- quality currently allows only balanced; reject unsupported values explicitly, never silently downgrade.
- Add no long-lived token and expose no A100 file paths to clients.

model_condition：

| Value | Meaning |
|---|---|
| good | Original geometry is sound; add real views, using incremental mapping/warm start when available |
| appearance | Geometry is sound but appearance poor; retrain according to recapture-core policy |
| geometry | Original geometry is problematic; full mapping according to recapture-core policy |
| unsure | Unknown; fixed recapture core applies its explicit policy |

camera_relation is same / different / unsure. Use same only after confirming identical device, lens, zoom, and working-pixel configuration; matching1080p alone does not establish shared intrinsics. Default unsure.

Accepted response retains the original protocol:

```json
{
  "accepted": true,
  "external_job_id": "0123456789abcdef0123456789abcdef",
  "message": "job accepted"
}
```

## 5. Progress, cancellation, artifacts, and callbacks

These APIs retain the original protocol without extra recapture tokens:

```http
GET <THREE_DGS_SERVICE_URL>/v1/3dgs/jobs/{new_job_id}
Authorization: Bearer <THREE_DGS_THIRD_PARTY_API_TOKEN>

POST <THREE_DGS_SERVICE_URL>/v1/3dgs/jobs/{new_job_id}/cancel
Authorization: Bearer <THREE_DGS_THIRD_PARTY_API_TOKEN>
Content-Type: application/json
```

Cancellation body:

```json
{
  "job_id": "3dgs_9001_1793779999000",
  "dataset_id": 9001,
  "reason": "User cancelled recapture"
}
```

Cancel the new recapture job, without deleting original project/model. Exiting the App is not algorithm cancellation.

Artifacts still declare/upload three required roles; upload-URL requests, direct PUT, and success/failed callback formats are unchanged:

| role | relative_path | Content |
|---|---|---|
| gaussian_ply | 3dgs/model.ply | New complete3DGS model |
| gaussian_sog | 3dgs/model.sog | Interactive mobile/browser model |
| preview_video | 3dgs/model.mp4 | Complete registered-camera trajectory rendered from the new model |

Recapture preview uses original-scan and added-observation cameras, not the uploaded video passed off as a model preview. Image inputs without real video timestamps use an explicit image-sequence display duration.

## 6. A100 cache retention

With recapture enabled, subsequent complete job workspaces are retained at:

```text
/data1/axzt/3dgs_app/jobs/<A100-internal-job-ID>/
  source/                       Original video/image inputs
  ooosplat/ or recapture-native/ Native project, originals, feature DB, cameras, training data
  results/                      PLY and trajectory preview
  output/                     SOG
  logs/                         Job logs
  camera-views.json              Actual camera trajectory
  summary.json
/data1/axzt/3dgs_app/recapture/sources/<source_job_id>/manifest.json
/data1/axzt/3dgs_app/recapture/datasets/<dataset_id>.json
```

- Policy `original-plus-latest-v1`: always retain original reconstruction and only the latest successful recapture; every recapture uses the original, never accumulates previous recapture.
- The **current successful version** of the original is recorded in `recapture/roots/<original-dataset_id>.json`. Reprocessing switches only after new original artifacts upload and success callback; failure/cancellation/publication failure retain the old baseline. Recapture still sends original source_dataset_id and queries current source_job_id before starting; never cache that ID forever. A100 rejects new recaptures from child projects or superseded originals, without silently rewriting requests or falling back to scratch.
- Querying recapture-source for a child dataset returns its original dataset/project IDs; clients must use the returned dataset_id as original baseline.
- Latest-recapture index updates only after three uploads and success callback. Failed/cancelled publication leaves the last successful cache; an older submission finishing later cannot replace a newer job.
- After successful original reprocessing, **delete the old original cache without a24-hour large-file copy**, retaining version tombstones, summaries, and bounded logs. Keep the current new original, existing latest recapture result, and its independent cache; do not automatically retrain/delete that recapture. Do not delete platform/OBS source material or other datasets.
- A100 checks caches only when no running/waiting/not-yet-exited jobs exist. Accepted recaptures pin the source version at admission and may finish after original baseline changes; new recaptures use the new baseline. Source validation/enqueue share a cache lock to prevent deletion between them. External file-link dependencies conservatively defer deletion.
- Registered recapture projects superseded by a newer recapture are still atomically quarantined for24-hour recovery. Current original, latest recapture, unpublished projects, and unregistered experiments are not cleaned. For legacy chained recapture, ancestors still needed by latest output remain temporarily. Old-original source strings are traceability metadata, not permanent cache-retention dependencies.
- Only verified service-owned `jobs/<job-ID>` directories may be quarantined. Do not overwrite original inputs/projects or modify platform records/OBS files.
- Historical jobs retaining only PLY/SOG cannot recreate deleted intermediate caches; reprocess original material.
- Platform manages OBS files for original/latest records. A100 independently manages recoverable algorithm caches under these rules, never cleaning data through platform DELETE.
- Latest completed experiment is explicitly retained as seed-task300-video600-20261104, the complete1,685-registered-view/1M-Gaussian project, not the earlier two-image test.

## 7. Integration acceptance sequence

1. Ordinary video without recapture: original pipeline works and successful completion exposes cache.
2. Query original dataset source and confirm available=true.
3. Create output dataset, upload recapture video, and dispatch with recapture.
4. Check new dataset progress and receive PLY, SOG, model.mp4, and callback.
5. Query new dataset source and confirm it returns the original project; next recapture still starts from original, not accumulated new model.
6. Test cancellation, duplicate requests, invalid source_job_id, and unauthorized access on the new recapture job.
7. Never fall back automatically from missing cache to initial reconstruction or overwrite original cloud models.

Real A100 algorithm/publication validation and real platform integration are separate. Before the platform implements both new APIs, the production App explicitly reports unavailable functionality rather than pretending ordinary upload performs recapture.

## 8. App presentation (existing platform queries validated2026-11-05)

`GET /datasets` returns original records by default and hides recapture children. App presents Original Result and Latest Recapture within one original card.
Use existing `GET /tasks/{task_id}` datasets relations and recapture_root_dataset_id to associate the current original; read latest child details, progress, and files. Never infer by name or search across projects/tenants.
Recapture button always binds the original dataset; material upload/dispatch and initial reconstruction APIs remain unchanged.

## 9. A100 recapture engine assets (deployment checks)

Deploying COLMAP/Brush/FFmpeg launchers alone is insufficient. The engine also requires pinned official offline vocabulary:

`<engine_dir>/linux/colmap/lib/colmap/vocab_tree_faiss_flickr100K_words256K.bin`

Identity follows pinned upstream `engines/colmap-runtime.json` offlineVocabulary:72,412,636 bytes, SHA256 `96ca8ec8ea60b1f73465aaf2c401fd3b3ca75cdba2d3c50d6a2f6f760f275ddc`.
Deployment, API/worker startup, and pre-recapture selection validate it; missing/truncated/mismatched assets stop processing early, not after extracting hundreds of images.
Atomically install an already-verified server asset without network downloads, overwriting unknown files, disabling loop closure, or changing algorithm/training budgets.
