# Stage3 majority-aligned scene reconstruction

Stage3 is branched directly from the validated Stage2 release. Frame extraction,
WorldMirror inference, two-level COLMAP 4.2 reconstruction, four-GPU gsplat
DefaultStrategy SH3 10K training, export, and all fixed-seed behavior remain
unchanged. Stage3 changes only the fallback decision profile and exposes the
selected reconstruction path plus metrics in the mobile result view.

## Product-level paths

Every completed task is reported as one of three product algorithms:

1. `worldmirror_sfm`: complete WorldMirror Gaussians refined with real SfM
   cameras. This includes both the healthy fixed-seed path and the independent
   SfM path with an accepted whole-model Sim(3).
2. `sfm_only`: independent COLMAP points and real SfM cameras when SfM is usable
   but the complete WorldMirror model cannot be aligned safely.
3. `native_worldmirror`: native WorldMirror cameras and Gaussians when the SfM
   reconstruction is too fragmented to use.

## Relaxed fallback gates

Stage2 required at least 85% SfM registration, no temporal hole longer than 16
8-FPS images, a 3% RANSAC center threshold, a 2% median center error, and a
3-degree median rotation error. This caused a globally useful SfM model with one
short weak-texture interval to discard hundreds of real cameras.

Stage3 uses:

- minimum SfM registration ratio: 55%;
- maximum leading, trailing, or internal missing run: 160 8-FPS images;
- temporal correspondence search distance: 8 processed images;
- Sim(3) RANSAC center threshold: 8% of scene radius;
- minimum Sim(3) inliers: 6;
- maximum median center error: 8% of scene radius;
- maximum median rotation error: 6 degrees.

The six-inlier floor remains in place. It rejects a measured failure whose four
inliers were all clustered at the end of the video, while admitting two measured
fallbacks whose six inliers span useful portions of the capture. The native
WorldMirror path also remains available when an independent SfM is genuinely
fragmented.

## Measured effect on the Stage2 16-video batch

Before retraining, the saved camera reconstructions were replayed through the
new gates:

- 12 fixed-seed jobs remain `worldmirror_sfm`;
- jobs `616b9a40...` and `affae42b...` change from native WorldMirror to
  globally aligned WorldMirror plus real SfM cameras;
- job `b9079a73...` has usable SfM but no valid global Sim(3), so it selects
  `sfm_only`;
- job `851fd089...` retains `native_worldmirror`, because its candidate Sim(3)
  has only four inliers clustered near the end of the trajectory.

The predicted distribution is therefore 14/16 `worldmirror_sfm`, 1/16
`sfm_only`, and 1/16 `native_worldmirror`. Full reruns are still required because
the final photometric metrics and Gaussian counts cannot be inferred from a gate
replay.
