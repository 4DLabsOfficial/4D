#!/usr/bin/env bash
set -Eeuo pipefail
trap 'code=$?; printf "ERROR_LINE=%s CODE=%s\n" "$LINENO" "$code" >&2' ERR

if [ "$#" -ne 2 ]; then
    echo "Usage: $0 VIDEO COMPLETED_JOB_ID" >&2
    exit 2
fi

VIDEO="$(realpath -- "$1")"
COMPLETED_JOB_ID="$2"
PUBLIC_ROOT="${PUBLIC_ROOT:-http://47.100.214.203:7080}"
API_ROOT="${API_ROOT:-${PUBLIC_ROOT%/}/gsplat}"
TUS_ROOT="${TUS_ROOT:-${PUBLIC_ROOT%/}/uploads/files/}"
INTERNAL_API="${INTERNAL_API:-http://127.0.0.1:8765}"
SERVICE_CONFIG="${SERVICE_CONFIG:-/data/axzt/3dgs_app/config/service.env}"
ORIGIN="${ORIGIN:-https://localhost}"
TEMP_ROOT="${TEMP_ROOT:-/data/axzt/3dgs_app/tmp}"

for command in curl ffmpeg jq sha256sum; do
    if ! command -v "$command" >/dev/null; then
        echo "Required command is unavailable: $command" >&2
        exit 2
    fi
done
if [ ! -f "$VIDEO" ]; then
    echo "Video does not exist: $VIDEO" >&2
    exit 2
fi
if [ ! -f "$SERVICE_CONFIG" ]; then
    echo "Service config does not exist: $SERVICE_CONFIG" >&2
    exit 2
fi

curl_base=(curl -sS --connect-timeout 5 --max-time 20 --retry 2 --retry-delay 1)
mkdir -p "$TEMP_ROOT"
temp_dir="$(mktemp -d "$TEMP_ROOT/public-smoke.XXXXXX")"
location=""
token=""
upload_deleted=no
cleanup() {
    if [ -n "$location" ] && [ -n "$token" ] && [ "$upload_deleted" != yes ]; then
        curl -sS --connect-timeout 3 --max-time 10 -o /dev/null \
            -X DELETE "$location" -H "Authorization: Bearer $token" \
            -H 'Tus-Resumable: 1.0.0' || true
    fi
    find "$temp_dir" -maxdepth 1 -type f -delete 2>/dev/null || true
    rmdir "$temp_dir" 2>/dev/null || true
}
trap cleanup EXIT

sample="$temp_dir/public-smoke.mp4"
ffmpeg -hide_banner -loglevel error -y -ss 0 -i "$VIDEO" -t 1 \
    -vf 'scale=320:-2' -an -c:v libx264 -preset ultrafast -movflags +faststart "$sample"
size="$(stat -c %s "$sample")"
digest="$(sha256sum "$sample" | awk '{print $1}')"

# Authenticate over loopback so the password is never sent through the research HTTP ingress.
username="$(sed -n 's/^GSPLAT_ADMIN_USERNAME=//p' "$SERVICE_CONFIG")"
password="$(sed -n 's/^GSPLAT_ADMIN_PASSWORD=//p' "$SERVICE_CONFIG")"
login_body="$(jq -nc --arg username "$username" --arg password "$password" \
    '{username:$username,password:$password}')"
token="$("${curl_base[@]}" -f "$INTERNAL_API/api/v1/auth/token" \
    -H 'Content-Type: application/json' --data "$login_body" | jq -er .access_token)"
auth=(-H "Authorization: Bearer $token")

health="$("${curl_base[@]}" -f "$API_ROOT/api/v1/health/ready")"
[ "$(jq -r .status <<<"$health")" = ok ]

api_cors_headers="$temp_dir/api-cors.headers"
api_cors_code="$("${curl_base[@]}" -o /dev/null -D "$api_cors_headers" -w '%{http_code}' \
    -X OPTIONS "$API_ROOT/api/v1/uploads" \
    -H "Origin: $ORIGIN" \
    -H 'Access-Control-Request-Method: POST' \
    -H 'Access-Control-Request-Headers: authorization,content-type')"
api_allow_origin="$(awk 'BEGIN{IGNORECASE=1} /^access-control-allow-origin:/ {sub(/\r$/, "", $2); print $2}' \
    "$api_cors_headers" | tail -1)"
api_allow_methods="$(awk 'BEGIN{IGNORECASE=1} /^access-control-allow-methods:/ \
    {$1=""; sub(/^ /, ""); sub(/\r$/, ""); print}' "$api_cors_headers" | tail -1)"

tus_cors_headers="$temp_dir/tus-cors.headers"
tus_cors_code="$("${curl_base[@]}" -o /dev/null -D "$tus_cors_headers" -w '%{http_code}' \
    -X OPTIONS "$TUS_ROOT" \
    -H "Origin: $ORIGIN" \
    -H 'Access-Control-Request-Method: POST' \
    -H 'Access-Control-Request-Headers: authorization,tus-resumable,upload-length,upload-metadata')"
tus_allow_origin="$(awk 'BEGIN{IGNORECASE=1} /^access-control-allow-origin:/ {sub(/\r$/, "", $2); print $2}' \
    "$tus_cors_headers" | tail -1)"
tus_allow_methods="$(awk 'BEGIN{IGNORECASE=1} /^access-control-allow-methods:/ \
    {$1=""; sub(/^ /, ""); sub(/\r$/, ""); print}' "$tus_cors_headers" | tail -1)"

filename="public-smoke-$(date +%s).mp4"
reservation_body="$(jq -nc --arg filename "$filename" --argjson size "$size" --arg sha "$digest" \
    '{filename:$filename,size_bytes:$size,content_type:"video/mp4",sha256:$sha}')"
reservation="$("${curl_base[@]}" -f "$API_ROOT/api/v1/uploads" "${auth[@]}" \
    -H "Origin: $ORIGIN" -H 'Content-Type: application/json' --data "$reservation_body")"
upload_id="$(jq -er .id <<<"$reservation")"
returned_tus="$(jq -er .tus_endpoint <<<"$reservation")"
[ "$returned_tus" = "$TUS_ROOT" ]

metadata="uploadId $(printf %s "$upload_id" | base64 -w0),filename $(printf %s "$filename" | base64 -w0),filetype $(printf %s 'video/mp4' | base64 -w0)"
post_headers="$temp_dir/tus-post.headers"
post_code="$(curl -sS --connect-timeout 5 --max-time 30 -o /dev/null -D "$post_headers" -w '%{http_code}' \
    -X POST "$TUS_ROOT" "${auth[@]}" -H "Origin: $ORIGIN" \
    -H 'Tus-Resumable: 1.0.0' -H "Upload-Length: $size" -H "Upload-Metadata: $metadata")"
if [ "$post_code" != 201 ]; then
    printf 'ERROR=tus_post_http_%s\n' "$post_code" >&2
    awk 'BEGIN{IGNORECASE=1} /^HTTP\// || /^(server|content-type|location|tus-resumable):/ {sub(/\r$/, ""); print}' \
        "$post_headers" >&2
    exit 9
fi
location="$(awk 'BEGIN{IGNORECASE=1} /^Location:/ {sub(/\r$/, "", $2); print $2}' \
    "$post_headers" | tail -1)"
case "$location" in
    "$TUS_ROOT"*) ;;
    *) echo "ERROR=tus_location_not_public"; exit 10 ;;
esac

patch_code="$(curl -sS --connect-timeout 5 --max-time 60 -o /dev/null -w '%{http_code}' \
    -X PATCH "$location" "${auth[@]}" -H "Origin: $ORIGIN" \
    -H 'Tus-Resumable: 1.0.0' -H 'Content-Type: application/offset+octet-stream' \
    -H 'Upload-Offset: 0' --data-binary "@$sample")"
[ "$patch_code" = 204 ]

complete_code=""
complete_response="$temp_dir/complete.json"
for attempt in $(seq 1 30); do
    complete_code="$("${curl_base[@]}" -o "$complete_response" -w '%{http_code}' \
        -X POST "$API_ROOT/api/v1/uploads/$upload_id/complete" "${auth[@]}" -H "Origin: $ORIGIN")"
    if [ "$complete_code" = 200 ]; then
        break
    fi
    if [ "$complete_code" != 409 ]; then
        echo "ERROR=complete_http_$complete_code"
        exit 11
    fi
    sleep 1
done
[ "$complete_code" = 200 ]
[ "$(jq -r .status "$complete_response")" = ready ]
[ "$(jq -r .sha256 "$complete_response")" = "$digest" ]
[ "$(jq -r .received_bytes "$complete_response")" = "$size" ]

delete_code="$(curl -sS --connect-timeout 5 --max-time 20 -o /dev/null -w '%{http_code}' \
    -X DELETE "$location" "${auth[@]}" -H "Origin: $ORIGIN" -H 'Tus-Resumable: 1.0.0')"
[ "$delete_code" = 204 ]
upload_deleted=yes

upload_status=""
for attempt in $(seq 1 20); do
    upload_status="$("${curl_base[@]}" -f "$API_ROOT/api/v1/uploads/$upload_id" "${auth[@]}" | jq -r .status)"
    [ "$upload_status" = terminated ] && break
    sleep 1
done
[ "$upload_status" = terminated ]
[ ! -e "/data/axzt/3dgs_app/uploads/$upload_id" ]

job="$("${curl_base[@]}" -f "$API_ROOT/api/v1/jobs/$COMPLETED_JOB_ID" "${auth[@]}" -H "Origin: $ORIGIN")"
[ "$(jq -r .status <<<"$job")" = completed ]
artifact_id="$(jq -er '.artifacts[] | select(.kind=="mobile_sog") | .id' <<<"$job")"
access="$("${curl_base[@]}" -f -X POST "$API_ROOT/api/v1/artifacts/$artifact_id/access" \
    "${auth[@]}" -H "Origin: $ORIGIN")"
access_url="$(jq -er .url <<<"$access")"
case "$access_url" in
    "$API_ROOT/api/v1/artifacts/"*) artifact_url_prefix_ok=yes ;;
    *) artifact_url_prefix_ok=no; exit 12 ;;
esac
range_headers="$temp_dir/range.headers"
range_code="$(curl -sS --connect-timeout 5 --max-time 30 -o "$temp_dir/range.bin" \
    -D "$range_headers" -w '%{http_code}' -H 'Range: bytes=0-15' -H "Origin: $ORIGIN" "$access_url")"
[ "$range_code" = 206 ]
[ "$(stat -c %s "$temp_dir/range.bin")" = 16 ]
range_allow_origin="$(awk 'BEGIN{IGNORECASE=1} /^access-control-allow-origin:/ {sub(/\r$/, "", $2); print $2}' \
    "$range_headers" | tail -1)"

printf 'PUBLIC_HEALTH=%s\n' "$(jq -r '.status + "/" + .database + "/" + .queue' <<<"$health")"
printf 'API_CORS_HTTP=%s ALLOW_ORIGIN=%s ALLOW_METHODS=%s\n' \
    "$api_cors_code" "$api_allow_origin" "$api_allow_methods"
printf 'TUS_CORS_HTTP=%s ALLOW_ORIGIN=%s ALLOW_METHODS=%s\n' \
    "$tus_cors_code" "$tus_allow_origin" "$tus_allow_methods"
printf 'UPLOAD_ID=%s BYTES=%s POST=%s PATCH=%s COMPLETE=%s DELETE=%s FINAL=%s SHA_MATCH=yes FILE_ABSENT=yes\n' \
    "$upload_id" "$size" "$post_code" "$patch_code" "$complete_code" "$delete_code" "$upload_status"
printf 'KNOWN_JOB=%s STATUS=completed MOBILE_SOG_RANGE=%s RANGE_BYTES=16 URL_PREFIX=%s RANGE_CORS=%s\n' \
    "$COMPLETED_JOB_ID" "$range_code" "$artifact_url_prefix_ok" "$range_allow_origin"
