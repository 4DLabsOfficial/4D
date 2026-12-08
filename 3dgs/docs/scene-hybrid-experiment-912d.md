# WorldMirror + More Real Frames + gsplat Scene Experiment

Date2026-09-20;branch experiment/scene-worldmodel-hybrid-bf16.
Production unchanged:release/object-colmap42-cuda-ppisp-viewer@d26e719.

## Conclusion

On this8K phone video,the hybrid improved over direct WorldMirror. On the same
23 real validation views,full four-shard metrics rose from17.1266PSNR/0.6068SSIM
to26.2855/0.8619. The historical experiment describes these as held-out views;
later evaluation-scope audits should be consulted before generalizing.

All180 candidate real frames registered,covering source1-1206,max gap12frames
(0.399s),with no gap>1s. Conditional WorldStereo filling therefore did not run:
zero generated frames. Do not inject generated content merely to complete a
nominal third stage. This is repository engineering,not an official complete
HY-World phone-video recipe. FSDP/BF16 and refinement use pinned upstream;
extra-frame registration,coordinate linkage,and conditional generation are
experiment-specific.

## Input and Configuration

| Item | Actual value |
| --- | --- |
| Source | 912ddea271b148969a3958c96d37623c/source/input.mp4 |
| Video | 7680x4320 HEVC,1209frames,30.0885FPS,40.181seconds |
| Bytes | 373,957,257 |
| GPUs | 0,1,2,6;not production workers3,4,5 |
| WorldMirror | BF16,requested48-64 frames,official selector retained48 |
| Processing resolution | 532x952 |
| Extra real frames | 132 |
| Final real training views | 180 |
| Effective gsplat work | 10,000;four ranks each2,500 distributed steps |

## Procedure

Official motion/sharpness selection ->four-A100 FSDP/BF16 initialization/cameras
->132 additional sharp frames from the full video ->COLMAP/PyCOLMAP4.2 CUDA
features/all-pairs ->hold48 WorldMirror seed cameras fixed while registering
extras in the same coordinates ->180/180 real views plus dense initialization
->four-A100 refinement and shard merge ->coverage audit ->zero WorldStereo views.

## Results

| Metric | WorldMirror | Real frames + gsplat | Change |
| --- | ---: | ---: | ---: |
| PSNR | 17.1266 | 26.2855 | +9.1589dB |
| SSIM | 0.6068 | 0.8619 | +0.2551 |
| Gaussians | 4,900,159 | 4,034,309 | -17.7% |
| PLY bytes | 333,211,229 | 225,921,667 | -32.2% |

Registration180/180,including132/132 extras;10,386 sparse points;mean track7.4781;
reprojection0.9572px.48 seeds fixed;median source gap7,max12.
Triptychs show sharper cabinet doors,boxes,monitor edges,desk,and room structure.
Glass/transparent trolley,occlusion edges,and unobserved sides remain weak.
Unconditional generated imagery may look complete without being accurate.

## Timing

Wall1109s(18m29s).8K decoding/official sparse-motion selection/sharpness reselection
consume about11minutes. WorldMirror forward20.73s,complete case109.19s;
COLMAP registration about2m45s;multi-GPU training/merge about2minutes.

## Artifacts

A100 root:/data/3dgs/3dgs_experiments/scene-hybrid-912d-64f-0b05850/results/:
model.ply,checkpoint.pt,real_worldmirror_refined.mp4,registered-camera-render.mp4,
coverage.json. Local:/home/developer/scene_hybrid_912d_48f_real180/ contains model.ply
and both videos. Triptych labels REAL|WORLDMIRROR|REAL+GSPLAT;trajectory orders
all180 real cameras. PLY SHA256:
e1a31be77991d62ec1f6e443db38576cedc0cccfd0296e2b00c6afaf0f6a1ef6.

## Next Decision

Keep dense initialization/coordinates plus real-frame refinement. Optimize8K
preprocessing rather than forcing WorldStereo here. Generation belongs only
to real long missing intervals,broken trajectories,or unobserved views,with
low weights and evaluation separated from real frames.
