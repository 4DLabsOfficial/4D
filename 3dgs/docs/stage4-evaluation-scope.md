# Stage4 Metric Scope

Checked actual A100 source/results on2026-09-26. This corrects reporting only:
no training/evaluation images, algorithms, budgets, gates, or queues changed.

## PSNR/SSIM Are Not Independent Held-Out Results

Actual training entry directory:
`/data/3dgs/projects/3dgs-deps/HunyuanWorld-Mirror/submodules/gsplat/examples/`.
Both simple_trainer_worldmirror.py and simple_trainer.py import datasets.colmap.
Deployed datasets/colmap.py sorts filenames; train uses every registered image
(`self.indices = indices`), other splits use indices % test_every ==0 with
test_every=8. Evaluation images therefore also participate in training.

Full-eval means evaluation after merging all GPU shards, not all images or an
independent test set. Old logs saying held-out real views are inaccurate.
Queued batches pin entrypoint hashes, so logs remain until a separate fixed
release updates wording. Actual meaning: evaluate reference views with the full
model. Do not rewrite historical logs or claim unseen-view generalization.
No dataset split changed in this batch.

API validation_scope=real_sfm_views/native-WorldMirror scope identifies camera
origin, not split isolation. Different branches/camera counts/poses cannot be
ranked directly. Generalization requires fixed shared test views excluded from
training; the ongoing full queue was not temporarily changed.

## Verified Counterexample: drjohnson

Job c43a61d1049c4b64b0b5461cf44cf647 registered240/263 images with3,605,231
Gaussians. full-eval/stats/val_step9999.json reports PSNR30.89039/SSIM0.910097
on30 views, yet the full trajectory shows ghosting/local blur.

Trajectory_color.json maps views to encoded frames:

| Source | Training image | Encoded frame, zero-based | Sorted index | Scored? |
| --- | --- | ---: | ---: | --- |
| IMG_6315.jpg | zz_frame_00000018.png | 74 | 70 | No |
| IMG_6380.jpg | zz_frame_00000078.png | 314 | 115 | No |
| IMG_6583.jpg | zz_frame_00000252.png | 1010 | 233 | No |

Training images are sharp; corresponding renders ghost. Same-size MP4-to-input
PSNR is18.929/24.767/18.474dB, a lossy-video diagnostic, not standard checkpoint
render evaluation. The summary misses bad views; this does not prove all regions
failed. Reference camera audits also show local anomalies, but supplied COLMAP
estimates are not instrument ground truth. Mean reprojection error, point count,
checksums, and API success cannot replace visual/geometric acceptance.

## Batch Evidence

- Full SHA/format/public Range for every PLY/SOG/MP4/summary.
- Complete local MP4 decoding/frame count and real video PTS or photo interval checks.
- Manual trajectory screenshots, with source/camera follow-up for anomalies.
- Same-name reference matches, global Sim(3), coverage, and retained outliers;
  never delete views to improve reported errors.
- Unioned execution intervals; queue/stage waits separate. See
  [timing](stage4-processing-time.md).

Local evidence root /home/developer/stage4_online_benchmark_20260926/ contains
visual-review.md, artifact-validation.json, reference-pose-audit.json, and
verified-previews/<job_id>/. At this review not all49 inputs had finished;
this is not complete quality acceptance.
