#!/usr/bin/env bash
set -Eeuo pipefail

CONTAINER_NAME="${NEUXSCAN_H5_CONTAINER:-neuxscan-h5-host}"
CONTAINER_CONFIG="${NEUXSCAN_H5_CONFIG:-/usr/local/openresty/nginx/conf/conf.d/neuxscan.conf}"
LOCATIONS_FILE="${GSPLAT_INGRESS_LOCATIONS:-/data/3dgs/3dgs_app/config/neuxscan-shared-ingress.locations.conf}"
EXTERNAL_LOCATION_FILE="${GSPLAT_EXTERNAL_INGRESS_LOCATION:-/data/3dgs/3dgs_app/config/gsplat-external-ingress.location.conf}"
BACKUP_ROOT="${GSPLAT_INGRESS_BACKUP_ROOT:-/data/3dgs/3dgs_app/config/neuxscan-ingress-backups/automatic}"

if ! docker inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
    # NeuxScan may create its H5 container after this boot-time check. The
    # timer will retry without treating that startup ordering as a failure.
    exit 0
fi
if [ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER_NAME")" != "true" ]; then
    exit 0
fi
if [ ! -r "$LOCATIONS_FILE" ]; then
    echo "Missing ingress locations file: $LOCATIONS_FILE" >&2
    exit 2
fi

has_api=0
has_app=0
has_uploads=0
has_external=0
docker exec "$CONTAINER_NAME" grep -Fq 'location ^~ /gsplat/api/' "$CONTAINER_CONFIG" && has_api=1
docker exec "$CONTAINER_NAME" grep -Fq 'location ^~ /gsplat/app/' "$CONTAINER_CONFIG" && has_app=1
docker exec "$CONTAINER_NAME" grep -Fq 'location ^~ /uploads/files/' "$CONTAINER_CONFIG" && has_uploads=1
docker exec "$CONTAINER_NAME" grep -Fq 'location ^~ /gsplat/v1/' "$CONTAINER_CONFIG" && has_external=1

if [ "$has_api" -eq 1 ] && [ "$has_app" -eq 1 ] && [ "$has_uploads" -eq 1 ] \
    && [ "$has_external" -eq 1 ]; then
    exit 0
fi
insertion_file="$LOCATIONS_FILE"
if [ "$has_api" -eq 1 ] && [ "$has_app" -eq 1 ] && [ "$has_uploads" -eq 1 ] \
    && [ "$has_external" -eq 0 ]; then
    if [ ! -r "$EXTERNAL_LOCATION_FILE" ]; then
        echo "Missing external ingress location: $EXTERNAL_LOCATION_FILE" >&2
        exit 2
    fi
    insertion_file="$EXTERNAL_LOCATION_FILE"
elif [ "$has_api" -ne 0 ] || [ "$has_app" -ne 0 ] || [ "$has_uploads" -ne 0 ] \
    || [ "$has_external" -ne 0 ]; then
    echo "Refusing to modify a partially configured NeuxScan ingress" >&2
    exit 3
fi

work_dir="$(mktemp -d /tmp/gsplat-ingress-restore.XXXXXX)"
trap 'rm -rf "$work_dir"' EXIT
current_config="$work_dir/neuxscan.conf.current"
candidate_config="$work_dir/neuxscan.conf.candidate"

docker cp "$CONTAINER_NAME:$CONTAINER_CONFIG" "$current_config"

awk -v locations_file="$insertion_file" '
    BEGIN {
        while ((getline line < locations_file) > 0) {
            locations = locations line ORS
        }
        close(locations_file)
    }
    !inserted && /^[[:space:]]*location \/ \{/ {
        printf "%s", locations
        inserted = 1
    }
    { print }
    END {
        if (!inserted) exit 42
    }
' "$current_config" > "$candidate_config"

mkdir -p "$BACKUP_ROOT"
container_id="$(docker inspect -f '{{.Id}}' "$CONTAINER_NAME" | cut -c1-12)"
backup_path="$BACKUP_ROOT/$(date -u +%Y%m%dT%H%M%SZ)-${container_id}.conf"
install -m 0640 "$current_config" "$backup_path"

docker cp "$candidate_config" "$CONTAINER_NAME:/tmp/neuxscan-gsplat-candidate.conf"
if ! docker exec "$CONTAINER_NAME" sh -eu -c "
    cp '$CONTAINER_CONFIG' /tmp/neuxscan-pre-gsplat.conf
    cp /tmp/neuxscan-gsplat-candidate.conf '$CONTAINER_CONFIG'
    if ! openresty -t; then
        cp /tmp/neuxscan-pre-gsplat.conf '$CONTAINER_CONFIG'
        exit 1
    fi
    openresty -s reload
"; then
    echo "Failed to validate or reload the restored ingress; original config retained" >&2
    exit 4
fi

for attempt in $(seq 1 15); do
    if curl -fsS --max-time 5 http://127.0.0.1:8080/gsplat/api/v1/health/ready \
        | grep -Fq '"status":"ok"'; then
        echo "Restored Splat Capture routes in $CONTAINER_NAME; backup: $backup_path"
        exit 0
    fi
    sleep 1
done

echo "Restored config did not pass the local readiness check; rolling back" >&2
docker cp "$current_config" "$CONTAINER_NAME:$CONTAINER_CONFIG"
docker exec "$CONTAINER_NAME" openresty -t
docker exec "$CONTAINER_NAME" openresty -s reload
exit 5
