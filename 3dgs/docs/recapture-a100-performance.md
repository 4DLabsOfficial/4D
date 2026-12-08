# A100 Recapture Performance

Only the A100 recapture pipeline changes,not initial reconstruction,platform
request bodies,or Apps.

## Preserved Algorithm/Budget

Full decoded-video Sharp Frames Best-N up to600;new-frame sequential matching,
original-project retrieval,and geometric loops;incremental mapping fixes existing
cameras/frames without changing BA iterations/tolerance/frequency by default;
standard Brush15K/1M. No frame/step reductions. One leased GPU0-5,never6/7.

## Video Camera Grouping

Previously selected video frames entered native recapture as ordinary image
directories. Without confirmed old-camera reuse,upstream made one camera per
image,causing600 extraction processes/repeated initialization.
The adapter accepts only service-generated Best-N manifests with per-file
SHA256/dimensions/index validation,identity-bound at preflight,admission,and
execution and tracked in image-origins.json. One new shared-intrinsic camera
groups the whole video batch for extraction;do not pretend a directory is MP4,
re-extract frames,or force old-video intrinsics. Ordinary ZIP grouping unchanged.
Pinned vendor stays clean;private Rust OUT_DIR overlay has one uniquely verified
insertion point and fails if upstream changes.

## Original Retrieval Cache

Use only vocab_tree_retriever output_index_path. Identity includes complete
original manifest,engine,registered images,vocabulary,and index parameters;
verify index SHA256. Queries,candidate counts,geometry unchanged. Later recaptures
of the same original version reuse it;first builds normally. Any source/code/
parameter change invalidates. Preserve corrupt evidence then rebuild.
Never pass populated index to vocab_tree_matcher,which reinserts all images in
the pinned implementation. Single-thread CPU indexing guard remains,without
changing CUDA extraction/matching.

## Verified Official GPU BA Selector

Production RecaptureSettings.engine_environment pins
SPLATCAPTURE_RECAPTURE_GPU_BA=upstream-060-v1:official0.6 local-Ceres/global-Caspar
selector plus execution probes. Database comes from actual native --database_path,
not external DB env variables;only the leased GPU is visible.
Recapture only:initial route,selection,matching,15K/1M,leases unchanged. Include
config in preflight identity;systemd env alone cannot enable it. Official size
gates/probes decide Caspar versus small Ceres;not all local BA is GPU. Known
solver failures may retry Ceres while retaining logs,never full rebuild/cold start.

2026-11-06 same-input/init/seed indoor comparison:incremental mapping+BA
29m48s ->6m59s.32shared held-out views PSNR18.939/18.869,SSIM0.79155/0.79057,
similar,not a quality upgrade. Two full15K models,two held-out trainings,and
PLY/SOG/full trajectories were verified. One scene cannot establish universal speedup.

## Safety and Progress

Original projects/artifacts read-only;new projects/results separate. Never
reimport an already-recaptured project as original baseline. Historical wrong
bindings require complete original-video/model identity checks,not a truncated
baseline. Report real stage changes immediately and repeat unchanged progress
every15seconds during quiet phases;never inflate with elapsed wait or overwrite
stage0% with overall progress. A100 liveness does not prove platform watchdog/
callback business-state changes. Deploy independent code/binaries/assets;
never replace an in-flight engine.

## Measurement Boundary (2026-11-06)

Same600frames:old per-image extraction33m17s;batch26.747s/27.294s. Both databases
retain old camera groups plus one new video group. This compares extraction,
not total time/visual quality. Full API/model/trajectory/GPU-BA evidence stays
in private reports;input/token/platform-link reports are not published.
