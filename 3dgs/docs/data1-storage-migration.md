# A100 data storage on /data1

The canonical service data root is `/data1/3dgs/3dgs_app`:

- `uploads/`: local-App source videos and imported image datasets.
- `jobs/<job_id>/`: extracted frames, SfM, WorldMirror, gsplat checkpoints,
  metrics, logs and final `results/model.ply`, `output/model.sog`,
  `results/trajectory_color.mp4`.
- `postgres/`, `redis/`: the isolated service databases and queue state.
- `stage4/`, `stage5/`, `stage6/`: persisted stage queues and receipts.

Our experiment/input directories retain their names below `/data1/3dgs/`.
WorldMirror and COLMAP model assets use `/data1/3dgs/models/`; reconstruction
caches use `/data1/3dgs/.cache/`. Code, Conda environments and CUDA toolchains
remain on `/data/3dgs/`. Unrelated model directories and NeuxScan are not moved.

Cloud jobs still use the platform-provided object storage for permanent inputs
and outputs. Only their temporary A100 workspaces move. Phone gallery copies
and existing downloads on the desktop are unaffected.

## Compatibility and deployment

1. Pre-copy owned data with rsync `-aH --numeric-ids`, preserving permissions,
   symlinks and hard links. Exclude live PostgreSQL and Redis until shutdown.
2. Verify no active jobs or stage leases, briefly stop only our API, tusd,
   scheduler and the isolated PostgreSQL/Redis containers, then do a final sync.
   Pause our ingress watchdog during the cutover: it otherwise pulls API/tusd
   back up before their new systemd environment is loaded. Restore its prior
   timer state after the services start.
3. Keep compatibility symlinks at the exact old paths; existing database
   artifact paths, hard-coded upload roots and Docker bind sources continue
   to resolve to the migrated files. Do not globally rewrite historical logs.
4. Install `infra/a100/data1-storage.env.example` as the private
   `config/data1-storage.env` and `data1-storage.conf` as the final systemd
   environment override for the API and scheduler. Guard the mount with
   `RequiresMountsFor` so a missing disk cannot redirect writes to `/`.
   Keep the currently selected web release: the storage override must not
   reset `GSPLAT_MOBILE_WEB_DIR` to an older `mobile-web` symlink target.
5. Restart the isolated containers and our services. Confirm health, counts,
   actual mount devices, authentication, old artifact access and new uploads
   before removing verified source copies.

The migration is storage-only: WorldMirror input cap, precision, SfM methods,
gsplat strategy, four-GPU/batch-2/10K budget and the GPU6/7 exclusion stay unchanged.

Migration completion and validation evidence must be reported separately;
this document does not by itself assert that all bytes have already moved.

## Verified deployment: 2026-09-28

The Stage5 service has been cut over. Both API and scheduler use the canonical
data root, and the two database containers' physical mounts are on `/data1`.
All 272 job records survived; existing PLY/SOG/MP4 SHA-256 checks and local/public
Range requests passed. A new TUS video upload was validated on the new disk and
then its exact test reservation/files were removed. WorldMirror/COLMAP model
checksums match. The selected web release was preserved.

The verified old copies were removed; `/data` free space increased from about
170 to 862 GiB. Live data remains on the new disk, and old paths stay as
compatibility symlinks. Reports and the pre-cutover database backup are under
`/data1/3dgs/migration_20260928/`; private configuration and database dumps are
not committed. No NeuxScan restart or GPU6/7 use was involved.
