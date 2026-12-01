# Phone-video 3DGS branch comparison (A100, 2026-09-16)

Training strategies and camera-pose methods were validated on separate Git branches without switching or changing the live A100
`main` production directory. All 3DGS runs used the same 263-frame phone video, the same quality-gated COLMAP data,
10,000 steps, and PPISP enabled at step 8,000, with one A100 40 GB per run.

## Branches

| Method | Branch | Commit |
|---|---|---|
| AbsGrad | `experiment/mobile-absgrad` | `6e38b2d` |
| MCMC 750k | `experiment/mobile-mcmc` | `b5231d5` |
| 3DGUT + MCMC 750k | `experiment/mobile-3dgut` | `b681862` |
| VGGT pose experiment | `experiment/mobile-vggt` | `9873cc2` |
| MASt3R-SfM pose experiment | `experiment/mobile-mast3r` | `0dbeba0` |
| Taming SelectiveAdam component | `experiment/mobile-taming` | `6cd7a18` |
| Antialiased rasterization | `experiment/mobile-antialiased` | `8e7df26` |

## 3DGS training results

| Method | PSNR ↑ | SSIM ↑ | LPIPS ↓ | Gaussians | PLY | SOG | Training time |
|---|---:|---:|---:|---:|---:|---:|---:|
| Default + PPISP | 29.5076 | 0.946641 | 0.099027 | 566,170 | 133.62 MB | 9.33 MB | 210.08 s |
| AbsGrad + PPISP | 29.6162 | 0.947328 | 0.093530 | 380,846 | 89.88 MB | 7.35 MB | 211.15 s |
| MCMC 750k + PPISP | **30.0334** | **0.948931** | 0.092605 | 750,000 | 177.00 MB | 10.52 MB | 229.71 s |
| 3DGUT + MCMC 750k + PPISP | 30.0027 | 0.948704 | **0.092243** | 750,000 | 177.00 MB | 10.58 MB | 317.83 s |
| Taming SelectiveAdam + PPISP | 29.1845 | 0.945323 | 0.102801 | 586,966 | 138.53 MB | 9.43 MB | 195.08 s |
| Antialiased + PPISP (matching renderer) | 29.6350 | 0.947602 | 0.097387 | 583,861 | 137.79 MB | 9.46 MB | 188.21 s |

Relative to Default, AbsGrad improved PSNR by 0.109 dB and reduced LPIPS by 5.55%, Gaussian count and PLY size by 32.7%,
and SOG size by 21.2%, with only 0.5% more training time. It was the best overall option for phone standard mode in this experiment.

MCMC improved PSNR by 0.526 dB and reduced LPIPS by 6.48%, at the cost of 32.5% larger PLY, 12.8% larger SOG,
and 9.3% longer training, making it a fine-mode candidate. On these already-undistorted pinhole images, 3DGUT was nearly equivalent to ordinary MCMC
but 38.4% slower; it is worth retesting only if future inputs preserve the original distorted camera model.
The first 3DGUT launch also confirmed a gsplat limitation: `Eval3D` does not support `--packed`. The final branch explicitly disables that option;
failed artifacts remain in `3dgut_mcmc_750k_10k/` for traceability.

The Taming branch tested only the SelectiveAdam component incorporated into gsplat from the paper implementation, not the complete Taming 3DGS method. Compared with
Default, training was 7.1% faster, but PSNR dropped 0.323 dB, LPIPS worsened 3.81%, and Gaussian count increased 3.7%,
so it was unsuitable for the current phone workload. The pinned gsplat version also passed an unsupported `fused=True` argument to SelectiveAdam;
commit `6cd7a18` ignores that redundant argument in a branch-local compatibility layer without changing shared gsplat or production.
The first failed artifacts remain in `taming_visible_adam_10k/`; successful results are in the directory ending in `_v2`.

With its matching renderer, Antialiased improved PSNR by 0.127 dB over Default and reduced training time by 10.4%. However,
PLY/SOG does not record the gsplat renderer mode, and the current mobile PlayCanvas/SuperSplat pipeline does not automatically reproduce
that setting. Retesting the same checkpoint with the classic renderer produced PSNR 28.3582, SSIM 0.937120,
and LPIPS 0.106588, 1.149 dB below Default. It therefore cannot directly replace current mobile models; reevaluation requires
an equivalent antialiased renderer on the client.

## Learned poses

MASt3R-SfM processed all 263 frames on GPU 1 with a `logwin-5` graph and 300 + 300 global-optimization iterations:

- Total time: 1,804.96 seconds versus 166.44 seconds for sequential matching + GLOMAP, approximately 10.8x slower.
- Passed the continuity gate with no jumps across 262 temporal edges.
- After Sim(3) alignment to the current GLOMAP trajectory, camera-center RMSE was 1.760% of trajectory diameter; median rotation error
  was 2.960 degrees, with P90 at 3.703 degrees.
- The upstream CC BY-NC-SA 4.0 license prevents inclusion in the commercial backend.

VGGT was skipped under the current experiment plan; downloading and execution were not continued. The originally planned public
[`facebook/VGGT-1B`](https://huggingface.co/facebook/VGGT-1B) weights use CC BY-NC 4.0. Meta also provides
weights requiring login, sharing contact information, and accepting terms before download:
[`facebook/VGGT-1B-Commercial`](https://huggingface.co/facebook/VGGT-1B-Commercial).
If testing resumes, commercial deployment must use the latter and undergo a separate terms review.

Both new branches completed A100 10k training, PPISP, SOG export, and artifact validation. Earlier standalone CUDA smoke tests on the same gsplat 1.6.0 /
`28e794c` also passed: SelectiveAdam's visibility mask updated only the specified Gaussians,
and antialiased rasterization produced finite forward and backward outputs.

## Recommendation at the time of this experiment

Use **AbsGrad + PPISP** for standard mode and **MCMC 750k + PPISP** for fine mode. Retain sequential matching + GLOMAP
as the default pose pipeline. Do not merge MASt3R into the commercial product, and leave 3DGUT, Taming SelectiveAdam, and Antialiased
disabled for now. Structured raw data is in
`results.json`; A100 artifacts are under:

```text
/data/axzt/3dgs_experiments/mobile_methods_20260916
```
