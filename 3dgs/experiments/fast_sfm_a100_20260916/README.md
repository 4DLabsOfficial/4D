# A100 fast SfM validation — 2026-09-16

This change addresses slow phone-video preprocessing and duplicated objects caused by incorrect camera poses. The Git baseline was
`baseline-before-fast-sfm-20260916` (`9332962`). The input was the same set that previously produced a duplicated car in fine mode:
263 images at 720 x 1280, sampled at 8 FPS.

## New pipeline

1. Keep the existing COLMAP 3.10 CUDA binary for GPU SIFT feature extraction.
2. Replace exhaustive matching with sequential matching using quadratic overlap.
3. Use GLOMAP in pycolmap 4.2 for global rotation averaging, global positioning, BA, and retriangulation.
4. Before training, check registration rate, sparse-point count, reprojection error, and adjacent pose jumps normalized by original frame gaps.
5. If the fast result fails validation, add exhaustive matching and fall back to incremental COLMAP; if that also fails, stop instead of training a bad model.
6. Cache validated `images/`, `sparse/`, and reports by the video SHA-256 and all preprocessing parameters.

The COLMAP 3.10 `pose_priors` table lacks the nullable `position_covariance` column required by the official pycolmap 4.2 migration
query. The new script uses SQLite online backup to preserve WAL contents, adds the column to the copy, and then runs
pycolmap migration. The original database is unchanged.

## Results

| Item | Previous exhaustive + incremental COLMAP | New sequential + GLOMAP |
|---|---:|---:|
| Complete SfM preprocessing | 450.84 s | 166.44 s |
| Registered images | 263/263 | 263/263 |
| Sparse points | 61,910 | 52,306 |
| Mean reprojection error | 0.8495 px | 0.6982 px |
| Abnormal temporal pose edges | 3 | 0 |

The new pipeline reduced time by 63.08%, a 2.71x speedup. After Sim(3) alignment to an independently known-good standard-mode trajectory, its RMSE was
0.0151, or 0.115% of the trajectory extent; the previous duplicated-car trajectory measured 2.1525, or 16.45%. Thus the result is not merely
visually smoother: it agrees with an independent successful reconstruction.

The validated data was then reused on physical GPU 7 for a complete 20,000-step PPISP fine-mode training run. Compared with the previous duplicated-car result
for the same video and the same 20,000 steps:

| Item | Previous duplicated-car result | New fast-SfM result |
|---|---:|---:|
| PSNR | 32.8973 dB | 33.2543 dB |
| SSIM | 0.967919 | 0.968707 |
| LPIPS (lower is better) | 0.094911 | 0.086591 |
| Gaussian count | 870,859 | 722,617 |
| PLY size | 205.52 MB | 170.54 MB |

The new model improved all three validation metrics while reducing both Gaussian count and PLY size by approximately 17.0%. Training took 5 minutes 30 seconds;
with the validated SfM reused, the complete invocation took 333 seconds. Full training artifacts are at:

```text
/data/3dgs/3dgs_experiments/fast_sfm_high_20k_67b626b
```

Offline replay of the quality gate covered 8 existing A100 jobs: 4 normal jobs passed and 4 with significant pose jumps were rejected.
All three abnormal edges in the known duplicated-car job were identified. CUDA pycolmap 4.2 was also tested in isolation, but its prebuilt Ceres
lacked CUDA/cuDSS solvers, fell back to CPU, and provided no speedup. Production therefore retains the smaller, more stable CPU
pycolmap package; feature extraction and matching remain CUDA-accelerated through the older COLMAP binary.

Full logs and models on the server are at:

```text
/data/3dgs/3dgs_experiments/fast_sfm_bad_high_v2_20260916
```

See `results.json` for structured data.
