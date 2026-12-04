# End-to-end acceptance of the `stage` release candidate (2026-09-21)

## Conclusion

The complete `stage` scene-scanning pipeline passed acceptance with a real phone video in an isolated A100 server directory. `main`, the production worktree, API, tusd, and Workers 3/4/5 were neither switched nor stopped during acceptance.

Accepted commit:

```text
37e4cb654f3a1b9473e1b038aca3c44b74ddd18a
```

Job and output directory:

```text
Job ID: ad2e627bbb0b4e32bb22fefbad0b5353
/data/3dgs/3dgs_stage_validation/e87492c.FaenIE/runtime/jobs/ad2e627bbb0b4e32bb22fefbad0b5353
```

## Input

```text
File: sample-video.mp4
Size: 9,342,006 bytes
SHA-256：29616fd0a4ae604595d9b77d422843131fd9768de528ef55c08db7162a4ca32d
```

This is the same video used in earlier algorithm comparisons, allowing direct comparison of metrics and model appearance.

## Actual execution configuration

- WorldMirror: 46 motion-aware keyframes, longest side 952, four-GPU FSDP, BF16.
- Real supervision frames: 8 FPS, full-resolution PNG, 263 images total.
- Cameras: CUDA PyCOLMAP 4.2, one OPENCV camera, exhaustive SIFT matching, incremental mapper.
- Alignment: camera-center RANSAC + Umeyama Sim(3).
- Training: gsplat DefaultStrategy, SH3, packed, full resolution, 10,000 global steps.
- GPUs: 0, 1, 2, 6; four real views per step, totaling 40,000 view observations.
- PPISP: disabled.

## Results

| Metric | Result |
|---|---:|
| COLMAP registered images | 263 / 263 |
| COLMAP sparse points | 57,814 |
| WorldMirror cameras | 46 |
| Sim(3) inliers | 42 / 46 |
| Median camera-center error / scene radius | 1.3362% |
| Median rotation error | 0.6629 degrees |
| Final Gaussians | 2,386,533 |
| Held-out PSNR | 31.7566 |
| Held-out SSIM | 0.964232 |
| Four-GPU 10K training | 7 minutes 44.79 seconds |
| Algorithm pipeline through summary completion | 19 minutes 24 seconds |
| SOG compression | Approximately 29 seconds |

PSNR/SSIM closely match the earlier independent same-video experiment's 31.7961/0.964406, indicating that product integration did not change the validated algorithm's results.

## Release artifacts

| Type | Size | Validation |
|---|---:|---|
| `model.ply` | 563,223,266 bytes | 2,386,533 PLY vertices |
| `checkpoint.pt` | 563,224,697 bytes | Merged model state from four ranks |
| `model.sog` | 29,242,351 bytes | ZIP integrity passed |
| `trajectory_color.mp4` | 9,094,093 bytes | H.264, 720 x 1282, 8 FPS, 32.875 seconds |
| `summary.json` | 2,227 bytes | Complete metric fields |
| `manifest.json` | 1,289 bytes | All six artifact types registered |

The final job status is `completed`; registered backend types are:

```text
source_ply
checkpoint
mobile_sog
preview_video
summary
manifest
```

## Issues found and fixed during acceptance

1. The noninteractive service environment did not inherit the login shell's Node path, so SOG conversion after training failed with `/usr/bin/env: node: No such file or directory`. The backend now supports and validates an explicit Node executable. The A100 service has a fixed entry point, verified with `splat-transform v3.4.2`.
2. After training reached 100%, shard merge/evaluation events could briefly reduce the App's displayed progress. The backend now guarantees nondecreasing global and same-stage progress, covered by automated tests.

The acceptance run first exposed issue 1 after completing training, then reused the same job's existing model to rerun the fixed SOG conversion and artifact registration; no 10K retraining was required. Final backend tests returned `27 passed` both locally and on A100, and the mobile production build passed.

## Service isolation

- Scene computation used only GPUs 0/1/2/6 with exclusive file locks.
- Production Workers continued using GPUs 3/4/5.
- After acceptance, GPUs 0/1/2/6 returned to 0 MiB and 0% utilization.
- `gsplat-api`, `gsplat-tusd`, and `gsplat-worker@3/4/5` were all `active` at the end.
- The A100 production worktree remained `main@d26e719`; `stage` was not deployed.
