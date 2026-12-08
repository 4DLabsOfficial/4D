# 500-Image Routing and Official OOOSplat Main Map

Current main routes by actual prepared images, not raw video frames, ZIP entries,
or duration estimates. stage retains old Stage5. Pin OOOSplat aad3b3242,
Brush0.3.0,and official three presets.

- <=500: upstream matching/mapper directly; exhaustive photos,sequential video,
  official overlap10. No extra seed42,threads,vocabulary loops,or model counts.
- >500: retain full input/existing candidate matching,select<=500 main images.
  Match/map that subset through official small-input commands, not old custom
  PyCOLMAP parameters, then register the rest,triangulate all,run global BA.
- Preserve explicitly authorized COLMAP4.2 CUDA extraction/matching and Ceres
  GPU BA. Official small-scale CPU thresholds and GPU-failure fallback remain;
  not every BA is guaranteed GPU.

Independent main-map DB copies same-job original SIFT,cameras,stable image IDs,
removes large-input matches,and rematches officially. No old-upload poses/maps
are reused. Merge subset matches back into full same-job snapshot for extension.
Source DB/images remain read-only and unregistered images stay. Main-map failure
returns honestly without custom reruns/gates.

Required adapters remain:one GPU0-5 per job,Linux VRAM detection,alpha
compatibility,App/platform API,cancel,durable timing. Never6/7. This is not an
unqualified desktop byte-for-byte clone. No extra undistortion in this comparison.
Balanced means official15K/1920 without forcing point count. Retest Church507,
Courthouse1106,Palace509,Temple302,Museum301,Louvre127 while preserving old high
results. Both quality tier and routing changed; differences cannot all be
attributed to routing.

## Execution Evidence

- ooosplat-command.json: parent optional profiles/activation conditions.
- work/colmap/splatcapture-processing.json: actual commands,threshold500,count,
  route,GPU; parent potential settings are not actual execution.
- Large inputs: .../distorted/upstream-main-map.json records images,independent
  DB,official matching/mapper commands,and merged match counts.
- summary.json records actual small/large route; two-level main_map.upstream_audit
  includes the same proof. Queues excluded from algorithm time; metrics are fitting.

Tests cover500/501,types,read-only DB,stable IDs/cameras,rematching,extension
matches,localGPU0,unchanged old no-selector jobs,and cloud APIs. Small native
checks prove compatibility,not complete six-scene timing/quality.

2026-10-06:backend513passed/3skipped. Isolated90-frame video reused same-job SIFT,
selected37 main images,and tested official video-sequential and photo-exhaustive
native flows. Both registered90/90 with23,574/23,541 sparse points,unchanged
source DB/images,singleGPU1,in approximately31/30seconds. No Brush or500-image
scale comparison was included.
