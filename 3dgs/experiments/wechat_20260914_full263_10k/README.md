# WeChat phone video: Graphdeco vs gsplat + PPISP

This experiment compares the existing A100 Graphdeco 3DGS backend with this repository's gsplat backend using the same morning phone-video data. Both enable NVIDIA PPISP, use one A100, and train for 10,000 steps.

## Fixed input

- Source video: `sample-video.mp4`
- SHA-256：`29616fd0a4ae604595d9b77d422843131fd9768de528ef55c08db7162a4ca32d`
- Existing COLMAP data: `/data/3dgs/3dgs_jobs/wechat_20260914_224303_661_full263`
- Registered images: 263/263
- Undistorted resolution: 718 x 1279
- Sparse points: 64,159
- Cameras: 1

## Output locations

```text
/data/3dgs/3dgs_compare/wechat_20260914_224303_661_full263_10k/
├── source/sample-video.mp4
├── graphdeco_ppisp/
└── gsplat_ppisp/
```

## Graphdeco + PPISP

```bash
source /home/developer/miniconda3/etc/profile.d/conda.sh
conda activate /data/conda_envs/gs310
export CUDA_DEVICE_ORDER=PCI_BUS_ID
export CUDA_VISIBLE_DEVICES=3
cd /home/developer/3DGS/gaussian-splatting

python train_ppisp.py \
  -s /data/3dgs/3dgs_jobs/wechat_20260914_224303_661_full263 \
  -m /data/3dgs/3dgs_compare/wechat_20260914_224303_661_full263_10k/graphdeco_ppisp/output \
  -r 1 \
  --iterations 10000 \
  --save_iterations 10000 \
  --disable_viewer \
  --ppisp_single_camera
```

## gsplat + PPISP

```bash
cd /data/3dgs/projects/gsplat-ppisp-pipeline

COLMAP_SOURCE=/data/3dgs/3dgs_jobs/wechat_20260914_224303_661_full263 \
GPU=4 FPS=8 ITERATIONS=10000 USE_PPISP=1 TEST_EVERY=263 \
  bash scripts/run_gsplat_ppisp.sh \
  /data/3dgs/3dgs_compare/wechat_20260914_224303_661_full263_10k/source/sample-video.mp4 \
  /data/3dgs/3dgs_compare/wechat_20260914_224303_661_full263_10k/gsplat_ppisp
```

`TEST_EVERY=263` gives gsplat 262 training images and 1 validation image. This is the closest the current upstream example trainer gets to Graphdeco's all-image training while retaining full evaluation outputs.

## Fair evaluation protocol

The upstream gsplat dataset split always reserves index 0 for validation, so gsplat trains on 262 images while Graphdeco trains on all 263. Cross-backend metrics use only shared original indices 1-262:

- Both sets contain 262 images at 718 x 1279.
- Spot checks at indices 1, 131, and 262 confirmed that both saved GT images exactly match the COLMAP inputs pixel by pixel.
- Both use Graphdeco's official `metrics.py`, giving identical PSNR, SSIM, and VGG-LPIPS implementations.
- Both pass training frame indices to PPISP and use the learned per-frame exposure/color parameters.

This resolves the earlier evaluation mismatch: normal gsplat validation and trajectory rendering pass `frame_idcs=None`, invoking the PPISP novel-view controller, which cannot be numerically compared directly with Graphdeco's per-frame training parameters.

## Final results

| Item | Graphdeco + PPISP | gsplat + PPISP | Relative gsplat change |
|---|---:|---:|---:|
| Complete training invocation | 324.04 s | 196.04 s | -39.50% (1.65x speedup) |
| Optimization loop | Approximately 297 s | 172.996 s | Approximately -41.75% (1.72x speedup) |
| Maximum RSS | 3,573,604 KiB | 2,292,480 KiB | -35.85% |
| Gaussian count | 609,992 | 588,143 | -3.58% |
| PLY size | 151,279,547 B (144.27 MiB) | 138,803,225 B (132.37 MiB) | -8.25% |
| Shared-set PSNR ↑ | **30.025913 dB** | 29.758976 dB | -0.266937 dB |
| Shared-set SSIM ↑ | **0.950565** | 0.950346 | -0.000219 |
| Shared-set LPIPS ↓ | **0.114138** | 0.117683 | +0.003545 |

For this single morning phone video, 10,000 steps, and identical COLMAP input, Graphdeco slightly led in training-view quality. gsplat looked very similar but trained faster, produced smaller models, and used less host memory. Retain Graphdeco + PPISP if quality is the only objective; gsplat + PPISP is preferable for iteration speed and engineering integration. This single-sequence, single-run result does not establish a general ranking across datasets.

The single gsplat held-out view, rendered through the PPISP controller, achieved PSNR 32.0997, SSIM 0.961230, and LPIPS(Alex) 0.121299. It is excluded from the table because it covers only one image and uses a different LPIPS network.

## Artifacts

Server root directory:

```text
/data/3dgs/3dgs_compare/wechat_20260914_224303_661_full263_10k/
├── graphdeco_ppisp/output/
│   ├── point_cloud/iteration_10000/point_cloud.ply
│   └── ppisp/iteration_10000/ppisp.pth
├── gsplat_ppisp/results/
│   ├── ply/point_cloud_9999.ply
│   ├── ckpts/ckpt_9999_rank0.pt
│   └── videos/traj_9999_color_8fps.mp4
└── comparison/
    ├── gt_graphdeco_gsplat_train_ppisp_8fps.mp4
    ├── gt_graphdeco_gsplat_8fps.mp4
    └── fair_train_views/
```

- `gt_graphdeco_gsplat_train_ppisp_8fps.mp4`: strictly matched training-view comparison, with GT on the left, Graphdeco in the center, and gsplat on the right.
- `gt_graphdeco_gsplat_8fps.mp4`: inspection video along original camera poses; gsplat uses the novel-view PPISP controller. Useful for deployment appearance, but not fair numerical comparison.
- Full values, paths, and SHA-256 hashes are in the adjacent `results.json`.

Locally viewable fair three-panel video:

```text
/home/developer/3dgs_a100_compare/fair_train_views/gt_graphdeco_gsplat_train_ppisp_8fps.mp4
```

Note: ordinary PLY files do not contain PPISP parameters. Graphdeco must retain `ppisp.pth`; gsplat must retain a checkpoint containing `post_processing` state to reproduce color processing completely.
