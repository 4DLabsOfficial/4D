#!/usr/bin/env bash
# Run only after the two precopy units have finished. No source bytes are deleted.
set -Eeuo pipefail
umask 0077

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
REPORT_ROOT=/data1/3dgs/migration_20260928
BACKUP_ROOT=/data/3dgs/.data1-original-20260928

if [ "$(findmnt -n -o TARGET -T /data1)" != /data1 ]; then
    echo "/data1 is not mounted" >&2
    exit 2
fi
if [ -e "$BACKUP_ROOT" ] || [ -L /data/3dgs/3dgs_app ]; then
    echo "Cutover has already begun; inspect its existing backup before resuming" >&2
    exit 2
fi
for unit in gsplat-data1-precopy-app-20260928 gsplat-data1-precopy-assets-20260928; do
    if systemctl is-active --quiet "$unit"; then
        echo "Precopy is still running: $unit" >&2
        exit 2
    fi
done

mapfile -t assets < <(bash "$SCRIPT_DIR/precopy_a100_data1_assets.sh" --list)
[ "${#assets[@]}" -eq 18 ]
relative_paths=(3dgs_app "${assets[@]}")
for relative in "${relative_paths[@]}"; do
    [ -d "/data/3dgs/$relative" ]
    [ -d "/data1/3dgs/$relative" ]
done

# This isolated ingress watchdog Wants=api,tusd. During maintenance it must
# not restart them with the old environment before daemon-reload completes.
ingress_timer_was_active=false
if systemctl is-active --quiet gsplat-neuxscan-ingress-restore.timer; then
    ingress_timer_was_active=true
fi
resume_ingress_timer() {
    if "$ingress_timer_was_active"; then
        sudo -n systemctl start gsplat-neuxscan-ingress-restore.timer
    fi
}

query() { sudo -n docker exec gsplat-postgres psql -U gsplat -d gsplat -Atc "$1"; }
if [ "$(query "SELECT count(*) FROM jobs WHERE status NOT IN ('completed','failed','cancelled')")" != 0 ]; then
    echo "An admitted job is still active. Let it finish before cutover." >&2
    exit 42
fi
python3 - <<'PY'
import sqlite3
with sqlite3.connect('file:/data/3dgs/3dgs_app/stage5/queue.db?mode=ro', uri=True) as db:
    assert db.execute('SELECT count(*) FROM gpu_leases').fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM stage_runs WHERE status IN ('running','suspect')").fetchone()[0] == 0
PY

resume() {
    sudo -n docker start gsplat-postgres gsplat-redis >/dev/null || true
    sudo -n systemctl start gsplat-api.service gsplat-tusd.service gsplat-stage4-worker.service || true
    resume_ingress_timer || true
}
trap 'resume' ERR

# Close admission first, then recheck to cover a request arriving during the check.
sudo -n systemctl stop gsplat-neuxscan-ingress-restore.timer gsplat-neuxscan-ingress-restore.service
sudo -n systemctl stop gsplat-tusd.service gsplat-api.service
if [ "$(query "SELECT count(*) FROM jobs WHERE status NOT IN ('completed','failed','cancelled')")" != 0 ]; then
    sudo -n systemctl start gsplat-api.service gsplat-tusd.service
    resume_ingress_timer
    echo "New work arrived; services resumed and cutover deferred." >&2
    exit 42
fi
sudo -n systemctl stop gsplat-stage4-worker.service
query 'SELECT status,count(*) FROM jobs GROUP BY status ORDER BY status' > "$REPORT_ROOT/jobs-before.txt"
query 'SELECT id,status FROM jobs ORDER BY id' > "$REPORT_ROOT/job-identities-before.txt"
sudo -n docker exec gsplat-postgres pg_dump -U gsplat -d gsplat -Fc > "$REPORT_ROOT/gsplat-before.dump"
sudo -n docker inspect gsplat-postgres gsplat-redis --format '{{.Name}} {{.Id}}' > "$REPORT_ROOT/containers-before.txt"
sudo -n docker stop gsplat-postgres gsplat-redis

# The database containers are now stopped: include their physical files in the sync.
for relative in "${relative_paths[@]}"; do
    # These destinations were created exclusively by this migration. Remove
    # stale snapshot entries (e.g. a cloud workspace cleaned during precopy)
    # before switching authority; never sync again after the services restart.
    sudo -n rsync -aH --numeric-ids --delete-delay "/data/3dgs/$relative/" "/data1/3dgs/$relative/"
    changes="$(sudo -n rsync -aHn --numeric-ids --delete --itemize-changes "/data/3dgs/$relative/" "/data1/3dgs/$relative/")"
    if [ -n "$changes" ]; then
        echo "Post-copy verification found changes in $relative" >&2
        exit 3
    fi
    echo "Verified: $relative"
done

# Preserve every original as a recoverable same-disk rename until API validation.
sudo -n install -d -m 0700 -o developer -g developer "$BACKUP_ROOT"
for relative in "${relative_paths[@]}"; do
    source_path="/data/3dgs/$relative"
    target_path="/data1/3dgs/$relative"
    backup_path="$BACKUP_ROOT/$relative"
    sudo -n install -d -m 0700 -o developer -g developer "$(dirname -- "$backup_path")"
    sudo -n mv -- "$source_path" "$backup_path"
    ln -s -- "$target_path" "$source_path"
    [ "$(realpath -- "$source_path")" = "$target_path" ]
done

install -m 0600 "$REPO_ROOT/infra/a100/data1-storage.env.example" \
    /data1/3dgs/3dgs_app/config/data1-storage.env
for unit in gsplat-api.service gsplat-stage4-worker.service; do
    sudo -n install -d -m 0755 "/etc/systemd/system/$unit.d"
    sudo -n install -m 0644 "$REPO_ROOT/infra/a100/data1-storage.conf" \
        "/etc/systemd/system/$unit.d/zzzzzz-data1-storage.conf"
done
sudo -n install -m 0644 "$REPO_ROOT/infra/a100/data1-tusd.conf" \
    /etc/systemd/system/gsplat-tusd.service.d/zzzzzz-data1-storage.conf
sudo -n systemctl daemon-reload
sudo -n docker start gsplat-postgres gsplat-redis
for attempt in $(seq 1 30); do
    if sudo -n docker exec gsplat-postgres pg_isready -U gsplat -d gsplat >/dev/null; then
        break
    fi
    [ "$attempt" -lt 30 ]
    sleep 1
done
sudo -n systemctl start gsplat-api.service gsplat-tusd.service gsplat-stage4-worker.service
resume_ingress_timer
for attempt in $(seq 1 30); do
    if curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:8765/api/v1/health/ready; then
        break
    fi
    [ "$attempt" -lt 30 ]
    sleep 1
done
query 'SELECT status,count(*) FROM jobs GROUP BY status ORDER BY status' > "$REPORT_ROOT/jobs-after.txt"
query 'SELECT id,status FROM jobs ORDER BY id' > "$REPORT_ROOT/job-identities-after.txt"
# A legitimate new platform request may arrive after restart; require that all
# pre-existing terminal records survive, rather than rejecting new work.
missing="$(LC_ALL=C comm -23 "$REPORT_ROOT/job-identities-before.txt" "$REPORT_ROOT/job-identities-after.txt")"
[ -z "$missing" ]
sudo -n docker inspect gsplat-postgres gsplat-redis --format '{{.Name}} {{.Id}}' > "$REPORT_ROOT/containers-after.txt"
cmp "$REPORT_ROOT/containers-before.txt" "$REPORT_ROOT/containers-after.txt"
trap - ERR
echo "Cutover complete. Source backups remain at $BACKUP_ROOT pending API validation."
