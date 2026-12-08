# 3DGS Progress and Public Errors

## Live Progress

Platform `GET /api/datasets/{dataset_id}/3dgs-progress` forwards algorithm
`GET /v1/3dgs/jobs/{job_id}`. Existing status/stage/progress/identity fields remain
compatible. Forward new `stage_label` and `timing.current_phase` unchanged;
never rename stages or infer them from percentages.

Example excerpt, with other fields unchanged:

```json
{
  "status": "running",
  "stage": "colmap",
  "stage_label": "Main-map reconstruction and BA",
  "progress": 55.2,
  "timing": {
    "schema_version": 2,
    "basis": "stage_interval_union",
    "processing_seconds": 214,
    "waiting_seconds": 8,
    "total_seconds": 222,
    "current_phase": {"stage": "main_mapping_ba", "label": "Main-map reconstruction and BA"},
    "stages": [
      {"stage": "feature_extraction", "label": "Feature extraction", "processing_seconds": 40},
      {"stage": "main_mapping_ba", "label": "Main-map reconstruction and BA", "processing_seconds": 174}
    ]
  }
}
```

Current phase and detailed timing share names/stages. Without reliable current
substage evidence, return null and let the App show the corresponding parent.
Historical durations/progress do not establish the current phase. Queued,
completed, failed, and cancelled retain status labels.

## Failures

Callback `error.code` is a machine string; `error.display_code` is a user-facing
business code, not HTTP status. New stage codes may use unknown-code fallback;
never parse exceptions for control flow. Store/forward `error` or equivalent flat
fields. Progress returns error_code/error_display_code/error_message/error_retryable,
empty for non-failures. Rejected submission retains accepted:false/error.
Server error messages use English; stage identifiers and machine codes are unchanged.

```json
{
  "status": "failed",
  "error": {
    "code": "SFM_FAILED",
    "display_code": "411",
    "message": "Could not determine enough camera positions. Please try again. If it still fails, move slowly while filming from different positions and keep consecutive views overlapping.",
    "retryable": true
  }
}
```

| Display | Machine code | Meaning/action |
| --- | --- | --- |
| 401 | INVALID_INPUT | Correct source files/settings and resubmit. |
| 402 | INPUT_VIDEO_INVALID | Use a normally playable MP4. |
| 403 | INPUT_ARCHIVE_INVALID | Check ZIP/images and upload again. |
| 404 | INPUT_DOWNLOAD_FAILED | Source temporarily unreadable; retry later. |
| 405 | INPUT_PREPARATION_FAILED | Preparation failed; verify file integrity. |
| 406 | INPUT_TOO_FEW_PHOTOS | Add photos of the same scene and upload again. |
| 411 | SFM_FAILED | Camera reconstruction failed; retry, then recapture slowly with overlap if needed. |
| 412 | TRAINING_FAILED | Training incomplete; retry later. |
| 413 | EXPORT_FAILED | Model/preview missing; retry later. |
| 414 | OUTPUT_UPLOAD_FAILED | Publication incomplete; retry or contact support. |
| 421 | QUEUE_UNAVAILABLE | Temporarily unable to accept work. Legacy submission may use INTERNAL_ERROR with display421. |
| 422 | WORKER_INTERRUPTED | Processing service interrupted; reprocess later. |
| 423 | PROCESSING_TIMEOUT | Timed out; contact support if persistent. |
| 431 | RECAPTURE_FAILED | Recapture failed; original reconstruction unaffected. |
| 432 | NO_NEW_REGISTRATIONS | New views cannot register; start from an overlapping original region. |
| 433 | SOURCE_CHANGED | Original changed; refresh and restart recapture. |
| 440 | CANCELLED | User/task cancellation, not algorithm failure. |
| 498 | INTERNAL_ERROR | Service temporarily unavailable; retry later. |
| 499 | RECONSTRUCTION_FAILED | Other failure; retry, then provide task ID to support. |

Show only business codes/friendly messages, never stacks, commands, paths, or
signed URLs. Even when historical records retain raw errors, new Apps map known
codes and use499 for unknown ones. Diagnose by task ID in internal logs/archives.
Retryable is advice, not permission for automatic replay; recapture requires
user initiation.
