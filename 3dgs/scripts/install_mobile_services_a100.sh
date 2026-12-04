#!/usr/bin/env bash
set -Eeuo pipefail

REPO_ROOT="${REPO_ROOT:-/data/3dgs/projects/gsplat-ppisp-pipeline}"
APP_ROOT="${APP_ROOT:-/data1/3dgs/3dgs_app}"
WORKER_GPUS="${GSPLAT_WORKER_GPUS:-0}"

if [ "$(id -un)" != "developer" ]; then
    echo "Run this script as developer." >&2
    exit 2
fi
if [ ! -f "$APP_ROOT/config/service.env" ]; then
    echo "Run scripts/bootstrap_mobile_service_a100.sh first." >&2
    exit 2
fi
if ! sudo -n true; then
    echo "Passwordless sudo is required to install systemd units." >&2
    exit 2
fi

sudo install -m 0644 "$REPO_ROOT/infra/a100/gsplat-api.service" /etc/systemd/system/
sudo install -m 0644 "$REPO_ROOT/infra/a100/gsplat-tusd.service" /etc/systemd/system/
sudo install -m 0644 "$REPO_ROOT/infra/a100/gsplat-worker@.service" /etc/systemd/system/
sudo install -m 0755 "$REPO_ROOT/infra/a100/restore-neuxscan-ingress.sh" \
    /usr/local/sbin/restore-neuxscan-ingress
sudo install -m 0644 "$REPO_ROOT/infra/a100/gsplat-neuxscan-ingress-restore.service" \
    /etc/systemd/system/
sudo install -m 0644 "$REPO_ROOT/infra/a100/gsplat-neuxscan-ingress-restore.timer" \
    /etc/systemd/system/
install -m 0644 "$REPO_ROOT/infra/a100/neuxscan-shared-ingress.locations.conf" \
    "$APP_ROOT/config/neuxscan-shared-ingress.locations.conf"
install -m 0644 "$REPO_ROOT/infra/a100/gsplat-external-ingress.location.conf" \
    "$APP_ROOT/config/gsplat-external-ingress.location.conf"
sudo systemctl daemon-reload
read -r -a worker_gpu_ids <<< "$WORKER_GPUS"
worker_units=()
for gpu_id in "${worker_gpu_ids[@]}"; do
    if [[ ! "$gpu_id" =~ ^[0-9]+$ ]]; then
        echo "Invalid GPU index in GSPLAT_WORKER_GPUS: $gpu_id" >&2
        exit 2
    fi
    worker_units+=("gsplat-worker@${gpu_id}.service")
done
if [ "${#worker_units[@]}" -eq 0 ]; then
    echo "GSPLAT_WORKER_GPUS must contain at least one GPU index." >&2
    exit 2
fi
if [ "${#worker_units[@]}" -ne 1 ]; then
    echo "The eight-GPU profile requires exactly one serial queue worker." >&2
    exit 2
fi
for gpu_id in {0..7}; do
    unit="gsplat-worker@${gpu_id}.service"
    if [ "$unit" != "${worker_units[0]}" ]; then
        sudo systemctl disable --now "$unit" 2>/dev/null || true
    fi
done
sudo systemctl enable --now gsplat-api.service gsplat-tusd.service "${worker_units[@]}"
sudo systemctl enable --now gsplat-neuxscan-ingress-restore.timer
sudo systemctl start gsplat-neuxscan-ingress-restore.service

for attempt in $(seq 1 60); do
    if curl -fsS http://127.0.0.1:8765/api/v1/health/ready >/dev/null; then
        break
    fi
    if [ "$attempt" -eq 60 ]; then
        echo "API did not become ready. Inspect: journalctl -u gsplat-api -n 100" >&2
        exit 3
    fi
    sleep 1
done

curl -fsS http://127.0.0.1:8765/api/v1/health/ready
printf '\nInstalled gsplat-api, gsplat-tusd, and workers on GPUs: %s.\n' "$WORKER_GPUS"
printf 'Installed the reboot-safe shared-ingress recovery timer.\n'
