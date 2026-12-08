# Task Time Display

Cards show completion of the latest reconstruction. During reprocessing they
show the current submission time, not the dataset's original upload time.
Historical records lacking reconstruction timestamps explicitly say "Uploaded".

The compatible `stages` field is added to `timing` in
`GET /v1/3dgs/jobs/{job_id}` and successful callback `metrics.timing`:

```json
{
  "processing_seconds": 120,
  "waiting_seconds": 30,
  "total_seconds": 150,
  "basis": "stage_interval_union",
  "stages": [
    {"stage": "source_download", "label": "Source download", "processing_seconds": 10},
    {"stage": "training", "label": "3DGS training", "processing_seconds": 110}
  ]
}
```

These numbers illustrate the schema, not typical duration. All stages derive
from scheduler execution intervals: union overlaps, subtract recorded resource
waits, then partition using live stage events. Never double-count parallel work.

New jobs record download, frame selection, feature extraction, matching,
geometric verification, mapping/triangulation/BA, undistortion, training,
export/preview rendering, SOG compression, and publication. Mapping and BA stay
combined without a reliable boundary. Durations are processing wall time, not
CUDA kernel execution time.

Old jobs show only stages actually recorded. Missing ledgers display "Timing
records incomplete", rather than passing off submission-to-completion or
`duration_sec` as processing. Success callbacks snapshot timing when created;
final acknowledgement and cleanup can appear only in final progress queries.

The platform forwards the existing `timing` object without new request fields.
`created_at`, `started_at`, and `completed_at` describe algorithm jobs; dataset
upload timestamps retain their original meaning.

# Branch Conventions

- `main`: complete production App and algorithm.
- `old`: previous main before reorganization.
- `stage`: independent experiment starting point from current main.

The development repository keeps these three branches. Delivery repositories
sync main only; 4D updates only its 3dgs directory. Historical private data,
sessions, packages, weights, and credentials do not enter the source repository.
