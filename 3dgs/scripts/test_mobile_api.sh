#!/usr/bin/env bash
set -Eeuo pipefail

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo "Usage: $0 VIDEO [ORIENTATION]" >&2
    exit 2
fi

VIDEO="$(realpath -- "$1")"
ORIENTATION="${2:-auto}"
API_URL="${API_URL:-http://127.0.0.1:8765}"
TUS_URL="${TUS_URL:-http://127.0.0.1:1080/uploads/files/}"
SERVICE_CONFIG="${SERVICE_CONFIG:-/data/3dgs/3dgs_app/config/service.env}"

if [ ! -f "$VIDEO" ]; then
    echo "Video does not exist: $VIDEO" >&2
    exit 2
fi
if [ ! -f "$SERVICE_CONFIG" ]; then
    echo "Service config does not exist: $SERVICE_CONFIG" >&2
    exit 2
fi
if ! command -v jq >/dev/null; then
    echo "jq is required for this smoke test." >&2
    exit 2
fi

username="$(sed -n 's/^GSPLAT_ADMIN_USERNAME=//p' "$SERVICE_CONFIG")"
password="$(sed -n 's/^GSPLAT_ADMIN_PASSWORD=//p' "$SERVICE_CONFIG")"
token="$(curl -fsS "$API_URL/api/v1/auth/token" \
    -H 'Content-Type: application/json' \
    --data "$(jq -nc --arg username "$username" --arg password "$password" \
        '{username:$username,password:$password}')" | jq -r .access_token)"

size="$(stat -c %s "$VIDEO")"
filename="$(basename -- "$VIDEO")"
content_type="video/mp4"
reservation="$(curl -fsS "$API_URL/api/v1/uploads" \
    -H "Authorization: Bearer $token" \
    -H 'Content-Type: application/json' \
    --data "$(jq -nc --arg filename "$filename" --argjson size "$size" \
        --arg type "$content_type" \
        '{filename:$filename,size_bytes:$size,content_type:$type}')")"
upload_id="$(jq -r .id <<<"$reservation")"
metadata="uploadId $(printf %s "$upload_id" | base64 -w0),filename $(printf %s "$filename" | base64 -w0),filetype $(printf %s "$content_type" | base64 -w0)"

headers="$(mktemp)"
trap 'rm -f -- "$headers"' EXIT
curl -fsS -D "$headers" -o /dev/null "$TUS_URL" \
    -X POST \
    -H 'Tus-Resumable: 1.0.0' \
    -H "Authorization: Bearer $token" \
    -H "Upload-Length: $size" \
    -H "Upload-Metadata: $metadata"
location="$(awk 'BEGIN{IGNORECASE=1} /^Location:/ {sub(/\r$/, "", $2); print $2}' "$headers" | tail -1)"
if [ -z "$location" ]; then
    echo "tusd did not return an upload Location." >&2
    exit 3
fi
if [[ "$location" == /* ]]; then
    location="${TUS_URL%%/uploads/files/*}$location"
fi

curl -fsS -o /dev/null "$location" \
    -X PATCH \
    -H 'Tus-Resumable: 1.0.0' \
    -H "Authorization: Bearer $token" \
    -H 'Content-Type: application/offset+octet-stream' \
    -H 'Upload-Offset: 0' \
    --data-binary "@$VIDEO"

for attempt in $(seq 1 30); do
    if curl -fsS "$API_URL/api/v1/uploads/$upload_id/complete" \
        -X POST -H "Authorization: Bearer $token" >/dev/null 2>&1; then
        break
    fi
    if [ "$attempt" -eq 30 ]; then
        echo "Upload validation did not complete." >&2
        exit 4
    fi
    sleep 1
done

job="$(curl -fsS "$API_URL/api/v1/jobs" \
    -H "Authorization: Bearer $token" \
    -H 'Content-Type: application/json' \
    --data "$(jq -nc --arg upload "$upload_id" --arg orientation "$ORIENTATION" \
        '{upload_id:$upload,orientation:$orientation}')")"
job_id="$(jq -r .id <<<"$job")"
printf 'UPLOAD_ID=%s\nJOB_ID=%s\n' "$upload_id" "$job_id"

while true; do
    job="$(curl -fsS "$API_URL/api/v1/jobs/$job_id" -H "Authorization: Bearer $token")"
    status="$(jq -r .status <<<"$job")"
    stage="$(jq -r .stage <<<"$job")"
    progress="$(jq -r .progress <<<"$job")"
    printf '\r%-12s %-22s %6.2f%%' "$status" "$stage" "$progress"
    case "$status" in
        completed)
            printf '\n'
            jq '{id,status,artifacts:[.artifacts[]|{kind,filename,size_bytes,sha256}]}' <<<"$job"
            for kind in mobile_sog; do
                artifact_id="$(jq -r --arg kind "$kind" '.artifacts[] | select(.kind == $kind) | .id' <<<"$job")"
                if [ -z "$artifact_id" ]; then
                    echo "Required artifact is missing: $kind" >&2
                    exit 6
                fi
                access_url="$(curl -fsS "$API_URL/api/v1/artifacts/$artifact_id/access" \
                    -X POST -H "Authorization: Bearer $token" | jq -r .url)"
                range_status="$(curl -fsS -o /dev/null -w '%{http_code}' \
                    -H 'Range: bytes=0-15' "$access_url")"
                if [ "$range_status" != "206" ]; then
                    echo "Artifact range request failed for $kind: HTTP $range_status" >&2
                    exit 6
                fi
                printf 'Verified artifact ticket and byte range: %s\n' "$kind"
            done
            break
            ;;
        failed|cancelled)
            printf '\n'
            jq '{id,status,error_code,error_message}' <<<"$job" >&2
            exit 5
            ;;
    esac
    sleep 3
done
