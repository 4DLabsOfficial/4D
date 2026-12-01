# Stage Release and Rollback Runbook

Fast-forward an end-to-end accepted `stage` to `main`. Until release, leave
production main and systemd services unchanged.

## Release Gates

- All backend tests and mobile production builds pass.
- A100 dependencies match pins.env; scene jobs use all eight GPUs0-7.
- A real-video end-to-end job is completed.
- Artifacts include source_ply, mobile_sog, checkpoint, preview_video, summary,
  and manifest.
- summary.json has meaningful COLMAP registration, Sim(3) inliers, held-out
  metrics, and Gaussian counts.
- PLY, SOG, and preview video can actually be read.
- main is an ancestor of stage, permitting fast-forward.

## Configuration Before Release

The private production service.env must explicitly contain:

```dotenv
GSPLAT_SCENE_GPUS=0,1,2,3,4,5,6,7
GSPLAT_SCENE_GPU_LOCK_FILE=/data/axzt/3dgs_app/locks/scene-accuracy.lock
GSPLAT_WORKER_GPU_POOL=0
GSPLAT_SPLAT_TRANSFORM_NODE_BIN=/data/axzt/conda_envs/gsplat-service/bin/node
```

Keep one serial systemd Worker0, with each reconstruction exclusively using
eight cards. Verify executable Node before release; API startup checks it to
avoid discovering a missing SOG runtime only after training.

## Release Sequence

1. Let running jobs finish; pause new claims.
2. Record current main and create a dated rollback tag.
3. Fast-forward main to accepted stage and push main.
4. In the production A100 worktree run only `git pull --ff-only origin main`.
5. Install backend dependencies/build mobile static assets; leave old NeuxScan untouched.
6. Restart API then the sole Worker0, checking logs/health at each step.
7. Resume claims; submit a short-video smoke job and verify status, SOG Range
   download, and browser rendering.

Do not switch production directly to stage or force-push main. The release
commit should exist in both branches for experiments/audit.

## Rollback

If health, creation, or real smoke testing fails, pause claims, restore the
recorded commit/tag in production, rebuild mobile assets, and restart API/Worker0.
Verify old listings/downloads before reopening. Old retries must use the current
single algorithm. Do not retry unfinished new-version jobs on old code: cancel
and recreate them to avoid mixed artifacts in one task directory.
