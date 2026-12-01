# Mobile 3DGS Reconstruction API

Five steps: reserve upload, resumable tus, validate video, queue reconstruction,
retrieve artifacts. This historical product specification has one fixed
algorithm, with no client-selected mode or arbitrary shell arguments.

## Service Entry

- OpenAPI: GET /api/openapi.json
- Swagger: GET /api/docs
- Liveness: GET /api/v1/health/live
- Readiness: GET /api/v1/health/ready

Business routes require Authorization: Bearer <token>, except health, login,
and ticketed artifact content.

## 1. Login

```http
POST /api/v1/auth/token
Content-Type: application/json

{"username":"admin","password":"<password>"}
```

Returns an expiring JWT. Always use HTTPS in production.

## 2. Reserve and Upload

```http
POST /api/v1/uploads
Authorization: Bearer <token>
Content-Type: application/json

{"filename":"scene.mp4","size_bytes":9342006,"content_type":"video/mp4"}
```

Pass response id,tus_endpoint,tus_metadata to the tus client. MP4/MOV/M4V are
accepted,default limit8GiB. Interrupted uploads resume the same id.

```http
POST /api/v1/uploads/{upload_id}/complete
Authorization: Bearer <token>
```

Verifies bytes,computes SHA256,and probes video with ffprobe. Only ready uploads
can create jobs.

## 3. Create Reconstruction

```http
POST /api/v1/jobs
Authorization: Bearer <token>
Content-Type: application/json

{"upload_id":"<32-character-id>","orientation":"auto"}
```

This historical service runs chunked WorldMirror initialization,COLMAP4.2 real
poses,robust Sim(3),and four-GPU gsplat SH3/10K/batch2 per card. Legacy preset is
ignored; old jobs remain viewable and retry through the current single algorithm.
Orientation:auto(default),0,90,180,270. Only Worker0/concurrency1 is enabled;
each serial task exclusively leases GPUs0-7.

## 4. Status, Cancellation, Retry

```text
GET  /api/v1/jobs
GET  /api/v1/jobs/{job_id}
GET  /api/v1/jobs/{job_id}/event-log?after=0
GET  /api/v1/jobs/{job_id}/events?after=0
POST /api/v1/jobs/{job_id}/cancel
POST /api/v1/jobs/{job_id}/retry
```

events is SSE; the App polls every3seconds to send Bearer headers directly.
Cancellation kills the complete process group,including SOG export. Retry creates
a new directory and retains the old record. States:queued ->running ->completed,
failed,or cancelled. Stages:probing_video,extracting_frames,worldmirror,colmap,
aligning,training,exporting.

## 5. Results

- mobile_sog:compressed PlayCanvas model.
- preview_video:complete SH3 registered-camera trajectory;preview_ppisp is legacy only.
- source_ply:full Gaussian PLY.
- checkpoint:merged four-rank gsplat state.
- summary/manifest:metrics,versions,SHA256.

```http
POST /api/v1/artifacts/{artifact_id}/access
Authorization: Bearer <token>
```

Return URL works with video/SOG and HTTP Range. Tickets authorize one artifact
owned by that user and default to15minutes.

## Network Boundary

FastAPI,tusd,PostgreSQL,Redis default to A100 loopback. Use one HTTPS Nginx
domain proxying /api/ and /uploads/files/; never expose databases,Redis,or tus
internal hooks. Template:infra/a100/nginx-gsplat.conf.example.

Historical research ingress reused NeuxScan public7080,not its algorithms:
/gsplat/app/ and /gsplat/api/ ->8765;/uploads/files/ ->tusd1080;existing NeuxScan
/api/ remains8001. App base:http://47.100.214.203:7080/gsplat.
Because the outer gateway drops external OPTIONS,the debug APK loads the
same-origin /gsplat/app/ top-level page. API/TUS avoid preflight while tus-js-client
retains streaming/resume. This temporary HTTP ingress is debug-only; production
requires independent domain/HTTPS.
