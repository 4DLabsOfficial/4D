# A100 mobile-service deployment

The production layout keeps code, environments, databases, uploads and results
on `/data`:

```text
/data/axzt/projects/gsplat-ppisp-pipeline
/data/axzt/conda_envs/gsplat-service
/data/axzt/conda_envs/hyworld2
/data/axzt/models/HY-World-2.0
/data/axzt/tools/{tusd,splat-transform}
/data/axzt/3dgs_app/{config,postgres,redis,uploads,jobs,logs,releases,mobile-web}
```

Run on the A100 host from the repository root:

```bash
bash scripts/bootstrap_worldmirror_a100.sh
bash scripts/bootstrap_mobile_service_a100.sh
bash scripts/install_mobile_services_a100.sh
```

The bootstrap is idempotent and creates a private service environment at
`/data/axzt/3dgs_app/config/service.env`. It binds API, tusd, PostgreSQL and
Redis to loopback only. Retrieve the generated initial login locally on the
server with:

```bash
sed -n 's/^GSPLAT_ADMIN_//p' /data/axzt/3dgs_app/config/service.env
```

Check the services:

```bash
systemctl status gsplat-api gsplat-tusd gsplat-worker@0
curl -fsS http://127.0.0.1:8765/api/v1/health/ready
```

The installer starts one concurrency-1 queue worker on GPU 0. Product jobs are
therefore serialized: object scans use GPU 0, while scene scans use
`GSPLAT_SCENE_GPUS=0,1,2,3,4,5,6,7` for WorldMirror scheduling, COLMAP CUDA and
distributed gsplat. This is intentional; multiple queue workers would let an
object job contend with an eight-GPU scene job. `GSPLAT_SCENE_GPU_LOCK_FILE`
also protects against concurrent manual scene launches. `DRI_PRIME=%i` is
intentional because all eight A100 adapters have the same name.

For a phone outside the host, first assign a domain and TLS certificate, edit
the two public URLs and CORS origins in `service.env`, then install the supplied
Nginx example. Do not expose PostgreSQL, Redis, or the internal tus hook.

## Existing NeuxScan research ingress

This A100 also receives `http://47.100.214.203:7080` at the host's port 8080.
The `neuxscan-h5-host` OpenResty container owns that port and keeps the legacy
routes below unchanged:

```text
/                    NeuxScan H5
/api/                legacy backend on 127.0.0.1:8001
/storage/            legacy backend on 127.0.0.1:8001
/viewer-runtime/     legacy backend on 127.0.0.1:8001
```

Splat Capture shares only the ingress, under separate routes:

```text
/gsplat/api/          FastAPI on 127.0.0.1:8765
/gsplat/v1/           HyperData external 3DGS job endpoint
/gsplat/app/          mobile web bundle served by FastAPI
/uploads/files/       tusd on 127.0.0.1:1080
```

The location blocks are in `neuxscan-shared-ingress.locations.conf`. They are
inserted before the existing generic `location /` block; validate with
`openresty -t` and use a graceful `openresty -s reload`. Do not restart the
legacy backend or replace its `/api/` route. The deployed H5 build template is
also updated so a future image rebuild retains the routes.

The H5 container does not mount its OpenResty configuration from the host and
can therefore lose these extra routes when NeuxScan recreates the container.
`install_mobile_services_a100.sh` installs a one-minute systemd recovery timer.
It checks for all three isolated route groups, inserts them only when all are
absent, validates the resulting OpenResty configuration, reloads gracefully,
and rolls back if the local gsplat readiness check fails. It never changes the
legacy `/api/`, `/storage/`, or `/viewer-runtime/` blocks.

`neuxscan-public-ingress.env.example`, `gsplat-api-public-ingress.conf` and
`gsplat-tusd-public-ingress.conf` provide
non-secret URL and Origin overrides loaded after the private `service.env`.
The App API base and debug web entry are:

```text
http://47.100.214.203:7080/gsplat
http://47.100.214.203:7080/gsplat/app/
```

The outer gateway does not forward external `OPTIONS` requests. The debug APK
therefore loads `/gsplat/app/` as its top-level page so API and tus requests are
same-origin and resumable uploads do not require a preflight. Build the hosted
web bundle with a relative Vite base and deploy it below
`/data/axzt/3dgs_app/releases`, with `mobile-web` pointing at the active release.

The existing endpoint is plain HTTP. The Android debug manifest permits
cleartext only for research builds, and the Java bridge enables mixed content
only when the APK is debuggable. Release builds continue to deny it. Move to
the TLS configuration in `nginx-gsplat.conf.example` before production use.
