# WorldMirror + COLMAP Poses + Full Multi-GPU Training

Date2026-09-21;branch experiment/scene-worldmirror-colmap-multigpu-accuracy@3bda4d9.
Production unchanged:release/object-colmap42-cuda-ppisp-viewer@d26e719.

## Goal and Pipeline

Keep WorldMirror dense Gaussian initialization,but do not fix predicted cameras.
Final training cameras come from independent globally optimized COLMAP4.2.

WorldMirror46views ->4,900,143Gaussians;263real8FPS full-resolution images
->COLMAP263/263;46time-matched centers ->RANSAC/Umeyama Sim(3);transform dense
Gaussians to COLMAP coordinates ->fourA100,full resolution,globalbatch4,actual
10K global steps,SH3.

Compared with the earlier hybrid,WorldMirror seeds are mutable;training grows
from149images at532x952 to263around720x1280;all ranks perform10K global steps,
not10K divided by four.

## Alignment

46WorldMirror cameras;263COLMAP;42/46Sim(3)inliers;median center1.337%scene radius;
median orientation0.649degrees;scale5.633626.

## Matched Evaluation

Same video,263-frame COLMAP data,and test_every=8 split:33 identical validation
views,described as held-out in this historical experiment. Consult later split
audits when interpreting generalization.

| Method | PSNR | SSIM | LPIPS Alex | Gaussians |
| --- | ---: | ---: | ---: | ---: |
| Production object:COLMAP+Default+PPISP10K | 29.7187 | 0.950689 | 0.090676 | 566,566 |
| WorldMirror init+COLMAP+four-GPU SH3/10K | 31.7961 | 0.964406 | 0.061346 | 2,378,993 |

Gain2.0774dB,+0.013717SSIM,LPIPS down32.35%.Four-card training about6m49s,
PLY561,443,826bytes. PPISP disabled:upstream restricts it to single GPU and it
calibrates exposure/color/vignetting/response,not geometric poses. This isolates
multi-GPU real views and dense geometric initialization.

## Artifacts

A100 root:/data/3dgs/3dgs_experiments/scene-wm-colmap-1746763300-263f-9af2f38/results/:
model.ply,checkpoint.pt,registered-camera-render-sh3.mp4,
real_object_worldmirror_multigpu.mp4.
Local:/home/developer/scene_wm_colmap_multigpu_1746763300/ contains model.ply and both
videos. SHA256:b704a6a9e270eeeb186344b39999419d51fed770823e97dc32b8538d65a50126.
Reproduce via scripts/run_worldmirror_colmap_multigpu.sh with existing
WorldMirror outputs/independent COLMAP data. TRAINING_STEPS always means actual
global optimizer updates.
