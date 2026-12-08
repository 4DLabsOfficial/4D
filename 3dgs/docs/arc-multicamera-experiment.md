# Arc de Triomphe Multi-Camera Experiment

Originally isolated on experiment/arc-multicamera from old main4c408b2.
On2026-10-06 the user authorized promotion: implementation merged into main,
online API/worker load the existing main directory, stage untouched. Independent
experiment worktree/in-flight tests retain their versions.

## Data and Download Issues

NeRF On-the-go original on-the-go.zip returned403 from local,A100,and normal
browser requests. This is explicit denial,not evidence identifying permission,
policy,or maintenance and not evidence A100 cannot reconstruct. Official-SHA
verified7.31GB RobustSplat processed package contains corner/fountain/mountain/
patio/patio_high/spot,not this scene.

Use [official SfM Disambiguation](https://github.com/cvg/sfm-disambiguation-colmap)
heinly2014/arc_de_triomphe/images instead. ZIP lists435 JPG names,but0388.jpg
contains434-entry filename-mapping JSON,not an image. Preserve its original
metadata separately; all434 actual photos are retained with mixed devices,
focal lengths,orientations,and sizes,so one SIMPLE_RADIAL is inappropriate.
Download only this scene's original ZIP byte ranges,verify each ZIP CRC32 then
SHA256,preserve pixels/EXIF. No author poses/points or other-scene queue entries.

## Adaptation

- Build-output Rust overlay leaves pinned vendor clean. Explicit
  OOOSPLAT_MULTICAMERA_PROFILE=per-image-v1 permits mixed dimensions;otherwise
  retain old validation.
- Official ImageReader.single_camera=0 and single_camera_per_image=1 create
  independent SIMPLE_RADIAL intrinsics. COLMAP reads original EXIF;missing EXIF
  is not fabricated known calibration.
-434<500 retains official exhaustive matching/incremental SfM and single-card
  CUDA extraction/matching/GPU BA.
- Official image_undistorter before Brush uses max_image_size=-1,without another
  size reduction. Keep original data/model;output separate corrected images and
  corresponding PINHOLE cameras,never original distorted intrinsics.
  Brush0.3.0 balanced15K unchanged.
- Per-camera rendering uses its own dimensions/intrinsics;MP4 letterboxing
  preserves aspect/FOV without stretch/crop. PSNR/SSIM are training-view fits.

See [COLMAP intrinsics](https://colmap.github.io/faq.html#share-intrinsics).
Per-image calibration adds BA unknowns/time;repeated facades,symmetry,clutter,
and cross-device exposure remain quality risks.

## Isolated Execution

OOOSPLAT_QUEUE_NAMESPACE=ooosplat-arc-multicamera,API127.0.0.1:8773,not production
8765/8080/public ingress. Existing auth/database/App contracts make experiment
jobs visible in the original App. Consumers use their private queue/cgroup and
existing physical GPU locks0-5. Production cannot claim experiment jobs;child
processes inherit namespace. Experiment API reads its own timing ledger,excluding
waits. After merge,production read-only access preserves historical experiment
timing without artifact rewrites. Independent systemd PATH includes existing
gsplat-service bin so startup finds Node;no new Node or production-env changes.

CLI:/data1/3dgs/toolchains/ooosplat-full/releases/arc-multicamera-v1/splatstudio,
without replacing linux-cuda-health-v1. Build/test reuse installed offline cache.
163Rust,519post-merge backend,six CPU adapters,and native GPU extraction/
undistortion smoke checks passed. Arc434 registered417,finished15K,and passed
three-artifact SHA/SOG CRC/MP4 decode/App Range in39m34s processing. Six additional
MipMap comparisons started;four completed,two still running before deployment.
Tests/fitting metrics do not replace full quality acceptance or prove universal
improvement over shared intrinsics.
