# Phone App to A100 3DGS API: end-to-end acceptance

A real phone video completed login, resumable tus upload, video validation, queuing, COLMAP, gsplat + PPISP, SOG export, and mobile viewing. The A100 LAN service and Android debug package were available. The existing NeuxScan 7080 research entry point was subsequently reused through isolated routes without replacing the old `/api/` or algorithm services.

## Fixed input and job

- Source video: `1746763300.mp4`
- SHA-256：`29616fd0a4ae604595d9b77d422843131fd9768de528ef55c08db7162a4ca32d`
- File size: 9,342,006 B
- Video: H.264, 720 x 1280, 30 FPS, 32.940479 s; AAC audio
- API upload ID: `6b23cb0e6b17415ba0dc77883e9b524d`
- Successful job ID: `a579c64fec544a19bad977ef5e7497ce`
- Preset: `standard`, 8 FPS, 10,000 iterations, PPISP enabled at iteration 8,000
- Orientation: `auto`
- Service code commit during training: `a3081ad94a70dc6f6d896da332e277613cfe7359`
- Public/mobile deployment commit at acceptance: `858f96a88a9ae7627fb03d20b25031bb389c7f5e`

Server job directory:

```text
/data/axzt/3dgs_app/jobs/a579c64fec544a19bad977ef5e7497ce
```

## Measured results

| Item | Result |
|---|---:|
| API queue entry to completion | 651.60 s |
| Total pipeline script time | 636 s |
| COLMAP | Approximately 456.19 s |
| Registered images | 263/263 |
| gsplat + PPISP training command | 175.40 s |
| Optimization loop | 154.63 s |
| SOG GPU compression | 12.882 s |
| Gaussian count | 638,106 |
| PLY | 150,594,493 B |
| SOG | 10,020,808 B |
| PLY to SOG compression ratio | Approximately 15.0x |

The trainer's single held-out image achieved PSNR 30.8829 dB, SSIM 0.959007, and LPIPS(Alex) 0.115251. This one-image result is a run-health check, not overall dataset quality, and must not be compared directly with Graphdeco's 262-image shared-set metrics.

## GPU binding evidence

The training Worker was fixed to `GPU=3` and `concurrency=1`. The training process was observed on physical GPU 3 at runtime. SOG export was also repeated for the same PLY while querying NVML:

```text
GPU 3 PCI bus:     00000000:1D:00.0
splat-transform:   PID 1368568, 00000000:1D:00.0, 164 MiB
converter report:  12.592 s, peak GPU 137.7 MB
```

This verifies that `DRI_PRIME=3` combined with `--gpu -1` selects physical GPU 3. When all A100 adapters share the same name, `--gpu 3` alone can be misdirected by WebGPU adapter-name matching, so this binding must be retained.

## Artifacts and integrity

| Type | File | Size | SHA-256 |
|---|---|---:|---|
| Full model | `model.ply` | 150,594,493 B | `0f776df6fc00663f8d276da50b479a7925d464eff099fa3550383c311de1e71d` |
| Checkpoint | `checkpoint.pt` | 151,580,117 B | `6a16e386fc384ea8c31f15c5c9e78aa5e1d0304a8e4b8e317b4d1318bb58f8d1` |
| Mobile model | `model.sog` | 10,020,808 B | `32c0e0ca72e1e42287fc28b7a07371041b8bb6c5c1def4b5537026a2a684b631` |
| PPISP preview | `trajectory_color.mp4` | 6,066,995 B | `e8e5773d1939632b0bc0558fdfddbdd36f88650fde5abdd4774b348e96f8d71d` |
| Run summary | `summary.json` | 1,063 B | `6aca7c89934789c408cf11604993ee8894ba947d27613c501fceaff8e989a01a` |
| Artifact manifest | `manifest.json` | 1,124 B | `47e039908e2762032ee38258af84b953fc22c7117c4734a51cd00c744c16e7c2` |

Server-side SHA-256 recomputation matched every database record. `splat-transform --info` read the SOG and reported 638,106 Gaussians, 3 SH bands, and 1 LOD.

## API and mobile acceptance

- `/health/ready` reported both the database and Redis queue as `ok`.
- Short-lived, single-artifact access tickets worked for both SOG and PPISP video.
- `Range: bytes=0-15` returned HTTP 206 with correct `Content-Range` for both artifacts.
- The SOG header matched a ZIP container; the PPISP video header contained MP4 `ftyp`.
- The App refreshed the completed job, opened the interactive SOG model, and established a WebGL context without context loss.
- The PPISP video had browser `readyState=4`, duration 31.625 s, and no decoding error.
- The earlier job was correctly marked `failed` after CPU SOG export timed out. After fixing GPU export configuration, `retry` on the same upload succeeded, validating the failure/retry state machine.

Local Android debug package: `/home/cgz/SplatCapture-debug.apk`, 6,591,184 B, SHA-256 `f07720c6c55717523b4455f2a14099e55e4e853bd6c77bf88476febef6b18694`. Its research entry point is `http://47.100.214.203:7080/gsplat/app/`; cleartext and mixed-content permissions are enabled only in debug builds. No physical Android device was connected, so installation acceptance still requires a phone.

## Public research entry point

FastAPI, tusd, PostgreSQL, and Redis still listen only on A100 loopback. Public `47.100.214.203:7080` gained three isolated routes: `/gsplat/app/`, `/gsplat/api/`, and `/uploads/files/`. The original NeuxScan homepage, static-asset hashes, old `/api/` response status, port-8001 PID, and container master PID were unchanged across reload.

Public regression covered more than health checks: real Chrome on the current computer restored login from `/gsplat/app/`, read 3 jobs, found `a579c64fec544a19bad977ef5e7497ce`, and completed a 16 B SOG Range request with a short-lived ticket (HTTP 206). A valid 2,786 B MP4 then completed TUS create 201, PATCH 204, video validation 200, and DELETE 204. Its final database state was `terminated`, with no GPU training job created. A100 also passed the same regression with a 759,754 B video.

The outer 7080 gateway drops external-client `OPTIONS` requests. The debug APK therefore directly loads `/gsplat/app/` on the same public origin, keeping the page, API, and TUS same-origin. This preserves tus-js-client streaming and resume support while avoiding CORS preflight. tusd still allows only localhost and that exact public origin.

This entry point currently supports HTTP only. The debug APK is temporary research tooling; production requires a controlled domain, TLS, public port-443 mapping, release signing, and phone acceptance. Never expose ports 8765, 1080, PostgreSQL, or Redis directly to the public Internet.

See the adjacent `results.json` for exact machine-readable data.
