#!/usr/bin/env bash
set -Eeuo pipefail

if [ "$#" -ne 2 ]; then
    echo "Usage: GPU=3 FPS=8 ITERATIONS=10000 USE_PPISP=1 $0 INPUT_VIDEO PROJECT_DIR" >&2
    exit 1
fi

INPUT_VIDEO="$(realpath -- "$1")"
PROJECT_DIR="$(realpath -m -- "$2")"
UPSTREAM_SCRIPT="${UPSTREAM_SCRIPT:-/home/developer/3DGS/run_video_to_3dgs.sh}"

case "$PROJECT_DIR" in
    /data/*) ;;
    *)
        echo "PROJECT_DIR must be located below /data: $PROJECT_DIR" >&2
        exit 2
        ;;
esac

if [ ! -f "$INPUT_VIDEO" ]; then
    echo "Input video not found: $INPUT_VIDEO" >&2
    exit 2
fi
if [ ! -f "$UPSTREAM_SCRIPT" ]; then
    echo "Existing A100 pipeline not found: $UPSTREAM_SCRIPT" >&2
    exit 2
fi
if [ -e "$PROJECT_DIR/input" ] || [ -e "$PROJECT_DIR/output" ]; then
    echo "Refusing to overwrite an existing Graphdeco run: $PROJECT_DIR" >&2
    exit 3
fi

mkdir -p "$PROJECT_DIR"
exec env \
    GPU="${GPU:-3}" \
    FPS="${FPS:-8}" \
    ITERATIONS="${ITERATIONS:-10000}" \
    USE_PPISP="${USE_PPISP:-1}" \
    bash "$UPSTREAM_SCRIPT" "$INPUT_VIDEO" "$PROJECT_DIR"

