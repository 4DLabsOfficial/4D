# Stage2 adaptive scene reconstruction

`scripts/run_scene_hybrid_experiment.sh` keeps one coherent WorldMirror model
and chooses the safest refinement path from measured geometry. It never forces
independent coordinate systems together merely to keep WorldMirror enabled.

## Decision flow

1. Decode the real video at 8 FPS and select a bounded 300–400 frame SfM main
   map while retaining all WorldMirror seed frames.
2. Run one complete WorldMirror reconstruction on 8–32 motion-aware views.
3. Try to register the real frames with connected WorldMirror cameras fixed.
   If at least half of the WorldMirror seeds form triangulated tracks and the
   bounded main map is healthy, refine the original WorldMirror Gaussians on
   every registered real view.
4. If the fixed-seed graph is unhealthy, build an independent two-level COLMAP
   4.2 model: CUDA sequential/vocabulary-tree matching, at most 400 keyframes,
   bounded keyframe-only exhaustive recovery, remaining-image registration,
   all-view triangulation, and one CUDA/cuDSS global bundle adjustment.
5. Accept a whole-model WorldMirror Sim(3) only if it passes the center and
   rotation gates. The independent SfM model is considered complete only when
   it registers at least 85% of input views, has no leading/trailing gap longer
   than 16 decoded frames, and has no internal missing run longer than 16.
6. Select the training data:

   - healthy fixed seeds: native WorldMirror Gaussians plus all registered real
     views;
   - complete independent SfM and accepted Sim(3): aligned whole WorldMirror
     Gaussians plus the real SfM views;
   - complete independent SfM but rejected Sim(3): verified SfM points with the
     standard gsplat trainer;
   - incomplete independent SfM: the coherent native WorldMirror cameras and
     Gaussians, so the delivered model remains a complete scene instead of a
     sharp but truncated SfM component.

Every path uses 10,000 effective gsplat steps, SH degree 3, and the normalized
four-GPU configuration of two images per rank by default.

## Validation on 2026-09-24/25

Two difficult long videos previously stopped or produced incomplete SfM maps:

- 851 decoded views: fixed-seed validation retained only 9/32 connected seeds.
  Independent SfM registered 579/851 and contained a 67-frame missing run, so
  Stage2 selected native continuity. Four-GPU 10K refinement took 5m44s and
  produced 4,424,603 Gaussians; WorldMirror-view validation was PSNR 43.374 and
  SSIM 0.9941.
- 776 decoded views: fixed-seed validation retained only 7/31 connected seeds.
  Independent SfM registered 447/776 and contained a 117-frame missing run, so
  Stage2 selected native continuity. Four-GPU 10K refinement took 4m52s and
  produced 2,350,308 Gaussians; WorldMirror-view validation was PSNR 43.966 and
  SSIM 0.9917.

Both rendered camera paths were inspected and remained continuous. These
native-path metrics use held-out views from the 31/32 WorldMirror cameras and
must not be compared directly with validation over hundreds of dense SfM
views.

The short-video regression retained the main hybrid behavior: 19/23 connected
WorldMirror seeds, 137/137 registered views, 19,541 sparse points, and 0.603 px
mean reprojection error. The registration and final report completed in 184s.

The experiment branch is isolated from the online worker until it is explicitly
released.
