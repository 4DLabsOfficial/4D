# Input-aware result preview

The completed-task viewer uses the original input kind to choose its result
presentation. Video uploads keep the existing rendered trajectory MP4 player.
Photo datasets show individual **rendered** views with Previous/Next controls,
not an automatically playing slideshow. The interactive SOG model is unchanged.

The photo gallery reads `results/trajectory_color.json` and extracts each
corresponding frame from `trajectory_color.mp4` with FFmpeg. Stage5/stage6
render stages started after this update produce one frame for **every original photo** in input order; missing
camera poses are interpolated from adjacent registered views, and unobserved
ends use the nearest known pose. Existing completed jobs keep their older
registered-view-only previews unless explicitly regenerated. The photo
gallery needs no additional training or persistent image cache.

For video uploads, stage5/stage6 render stages started after this update render a smooth camera trajectory at
8 FPS for the **entire source-video duration**. Camera translation is linear
and rotation uses SLERP between observed poses; an unobserved prefix/suffix is
clamped. Intermediate poses are estimates for preview, not recovered
measurements or additional scene detail. Every output frame is rendered by
gsplat, so this costs more render time than repeating a few views; it does not
change training or the saved PLY/SOG model. Preview metadata records each
frame's provenance (`observed`, `interpolated`, `boundary_clamped`).

The App shows only stage-ledger `processing_seconds` as task time. Queue and
between-stage waiting are omitted from the UI; the backend retains them for
diagnostics and the public API schema remains compatible.
The JPEG stills inherit the MP4's H.264 compression, so they are for preview,
not a lossless quality metric or replacement for the PLY/SOG/checkpoint.

Only authenticated owners of completed local image jobs can call
`GET /api/v1/jobs/{id}/rendered-images` and
`GET /api/v1/jobs/{id}/rendered-images/{index}`. The latter returns one
bounded JPEG data URL; no raw input media or filesystem path is exposed.
