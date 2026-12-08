# Recapture: Unified Joint SfM

One path: original SuperPoint map -> new SuperPoint features -> retrieval and
covisibility LightGlue pairs -> incremental extension -> joint old/new
triangulation/BA -> standard Brush retraining.

- No warm/cold, model-condition, or same-camera selector; no old Gaussian initialization.
- Each attempt copies the original reconstruction, preserves it, and writes new
  PLY/SOG/full model.mp4.
- Video Best-N at most600 frames; photos2-600; standard15K, upstream1M budget,
  and1920 long edge.
- SIFT vocabulary only proposes old/new candidates. Geometry uses SuperPoint +
  LightGlue, without mixing feature indices.
- New video images use temporal neighbors; photos use all pairs. Separate
  videos are not joined as consecutive frames.
- Reuse original features/matches/maps rather than rebuilding a500-image main
  map. Only legacy SIFT projects build a SuperPoint reference in this copy using
  stored original cameras. There is no alternate SIFT recapture/full-rebuild fallback.
- New images get independent intrinsic groups by acquisition/dimensions, avoiding
  forced shared intrinsics for equal dimensions but different zoom.
- Main500 mapper, later mapper, and recapture mapper all use local Caspar GPU BA.
  Global BA retains GPU-size selection and actual execution probes. Never silently
  use CPU while reporting local GPU BA.
- Joint BA adjusts old cameras/structure, followed by fresh undistortion and
  training. Do not paste old PLY into new coordinates.
- Platform API/auth/callback/cancel/uploads/version management are unchanged.
  Legacy `model_condition`/`camera_relation` parse compatibly but select no branch.

Successful registration does not guarantee improved quality. Captures must be
static and overlap; original-region preservation and new-region quality need
real verification.
