#!/usr/bin/env bash
set -Eeuo pipefail

DATA_ROOT="${DATA_ROOT:-/data/3dgs}"
STORAGE_ROOT="${STORAGE_ROOT:-/data1/3dgs}"
APP_ROOT="${APP_ROOT:-$STORAGE_ROOT/3dgs_app}"
REPO_ROOT="${REPO_ROOT:-$DATA_ROOT/projects/gsplat-ppisp-pipeline}"
CONDA_ROOT="${CONDA_ROOT:-/home/developer/miniconda3}"
SERVICE_ENV_DIR="${SERVICE_ENV_DIR:-$DATA_ROOT/conda_envs/gsplat-service}"
TOOLS_ROOT="${TOOLS_ROOT:-$DATA_ROOT/tools}"
CONFIG_DIR="$APP_ROOT/config"
SERVICE_CONFIG="$CONFIG_DIR/service.env"
POSTGRES_CONFIG="$CONFIG_DIR/postgres.env"
TUSD_VERSION="2.9.2"
TUSD_SHA256="1f7d4d93c7318aa2741d88d2bb558409937471b5e8a1aa2db003a1e520e82cb8"
POSTGRES_IMAGE="postgres:17-alpine@sha256:18cfe3ef5e6815560c98237d6216d1e5119702fb0f3894c8785dd58b8bbe5d73"
REDIS_IMAGE="redis:7.4-alpine@sha256:ff02b58f971e7d7d156a1267e283fcbbeee91773b6aa36c49dac28ecfe28eadf"

if [ "$(id -un)" != "developer" ]; then
    echo "Run this script as developer (it uses passwordless sudo only for Docker and systemd)." >&2
    exit 2
fi
if [[ "$APP_ROOT" != /data/* && "$APP_ROOT" != /data1/* ]] || \
   [[ "$SERVICE_ENV_DIR" != /data/* && "$SERVICE_ENV_DIR" != /data1/* ]]; then
    echo "Application data and service environment must stay below /data or /data1." >&2
    exit 2
fi
if [ ! -f "$REPO_ROOT/services/backend/pyproject.toml" ]; then
    echo "Repository not found at $REPO_ROOT" >&2
    exit 2
fi
# shellcheck source=../pins.env
source "$REPO_ROOT/pins.env"
COLMAP_VOCAB_TREE_PATH="$STORAGE_ROOT/models/COLMAP/$COLMAP_VOCAB_TREE_FILENAME"
if ! sudo -n true; then
    echo "Passwordless sudo is required for container and service setup." >&2
    exit 2
fi

umask 0077
mkdir -p \
    "$CONFIG_DIR" \
    "$APP_ROOT/uploads" \
    "$APP_ROOT/jobs" \
    "$APP_ROOT/logs" \
    "$APP_ROOT/postgres" \
    "$APP_ROOT/redis" \
    "$STORAGE_ROOT/.cache/gsplat-service/conda-pkgs" \
    "$STORAGE_ROOT/.cache/gsplat-service/pip" \
    "$(dirname "$COLMAP_VOCAB_TREE_PATH")" \
    "$TOOLS_ROOT/tusd" \
    "$TOOLS_ROOT/splat-transform"

if [ ! -f "$COLMAP_VOCAB_TREE_PATH" ]; then
    vocab_tree_temp="$(mktemp "${COLMAP_VOCAB_TREE_PATH}.tmp.XXXXXX")"
    curl -fsSL "$COLMAP_VOCAB_TREE_URL" -o "$vocab_tree_temp"
    printf '%s  %s\n' "$COLMAP_VOCAB_TREE_SHA256" "$vocab_tree_temp" | sha256sum -c -
    mv "$vocab_tree_temp" "$COLMAP_VOCAB_TREE_PATH"
fi

if [ ! -f "$SERVICE_CONFIG" ]; then
    postgres_password="$(openssl rand -hex 24)"
    redis_password="$(openssl rand -hex 24)"
    jwt_secret="$(openssl rand -hex 48)"
    hook_secret="$(openssl rand -hex 48)"
    admin_password="${GSPLAT_BOOTSTRAP_ADMIN_PASSWORD:-$(openssl rand -hex 12)}"
    {
        printf 'GSPLAT_ENVIRONMENT=production\n'
        printf 'GSPLAT_HOST=127.0.0.1\n'
        printf 'GSPLAT_PORT=8765\n'
        printf 'GSPLAT_PUBLIC_BASE_URL=http://127.0.0.1:8765\n'
        printf 'GSPLAT_TUS_PUBLIC_URL=http://127.0.0.1:1080/uploads/files/\n'
        printf 'GSPLAT_CORS_ORIGINS=https://localhost,capacitor://localhost,http://localhost,http://localhost:5173\n'
        printf 'GSPLAT_DATABASE_URL=postgresql+psycopg://gsplat:%s@127.0.0.1:15432/gsplat\n' "$postgres_password"
        printf 'GSPLAT_REDIS_URL=redis://:%s@127.0.0.1:16379/0\n' "$redis_password"
        printf 'GSPLAT_JWT_SECRET=%s\n' "$jwt_secret"
        printf 'GSPLAT_JWT_TTL_MINUTES=1440\n'
        printf 'GSPLAT_ARTIFACT_TICKET_TTL_MINUTES=15\n'
        printf 'GSPLAT_ADMIN_USERNAME=admin\n'
        printf 'GSPLAT_ADMIN_PASSWORD=%s\n' "$admin_password"
        printf 'GSPLAT_HOOK_SECRET=%s\n' "$hook_secret"
        printf 'GSPLAT_DATA_ROOT=%s\n' "$APP_ROOT"
        printf 'GSPLAT_MAX_UPLOAD_BYTES=8589934592\n'
        printf 'GSPLAT_WORLDMIRROR_PIPELINE_SCRIPT=%s/scripts/run_worldmirror_3dgs.sh\n' "$REPO_ROOT"
        printf 'GSPLAT_WORKER_GPU_ID=0\n'
        printf 'GSPLAT_WORLDMIRROR_PYTHON=%s/conda_envs/hyworld2/bin/python\n' "$DATA_ROOT"
        printf 'GSPLAT_WORLDMIRROR_REPO=%s/projects/3dgs-deps/HY-World-2.0\n' "$DATA_ROOT"
        printf 'GSPLAT_WORLDMIRROR_MODEL_ROOT=%s/models/HY-World-2.0\n' "$STORAGE_ROOT"
        printf 'GSPLAT_SCENE_CACHE_ROOT=%s/.cache/scene-hybrid\n' "$STORAGE_ROOT"
        printf 'GSPLAT_SCENE_GPUS=0,1,2,3,4,5,6,7\n'
        printf 'GSPLAT_SCENE_GPU_LOCK_FILE=%s/locks/scene-accuracy.lock\n' "$APP_ROOT"
        printf 'GSPLAT_WORKER_GPU_POOL=0\n'
        printf 'GSPLAT_SPLAT_TRANSFORM_BIN=%s/splat-transform/node_modules/.bin/splat-transform\n' "$TOOLS_ROOT"
        printf 'GSPLAT_SPLAT_TRANSFORM_NODE_BIN=%s/bin/node\n' "$SERVICE_ENV_DIR"
        printf 'GSPLAT_SPLAT_TRANSFORM_GPU=-1\n'
        printf 'GSPLAT_SPLAT_TRANSFORM_DRI_PRIME=0\n'
        printf 'GSPLAT_REQUIRE_SOG=true\n'
        printf 'GSPLAT_FFPROBE_BIN=/usr/bin/ffprobe\n'
        printf 'TUSD_CORS_ALLOW_ORIGIN=https?://(localhost|127\\.0\\.0\\.1)(:[0-9]+)?\n'
    } > "$SERVICE_CONFIG"
    {
        printf 'POSTGRES_DB=gsplat\n'
        printf 'POSTGRES_USER=gsplat\n'
        printf 'POSTGRES_PASSWORD=%s\n' "$postgres_password"
    } > "$POSTGRES_CONFIG"
    chmod 600 "$SERVICE_CONFIG" "$POSTGRES_CONFIG"
fi

postgres_password="$(sed -n 's#^GSPLAT_DATABASE_URL=postgresql+psycopg://gsplat:\([^@]*\)@.*#\1#p' "$SERVICE_CONFIG")"
redis_password="$(sed -n 's#^GSPLAT_REDIS_URL=redis://:\([^@]*\)@.*#\1#p' "$SERVICE_CONFIG")"
if [ -z "$postgres_password" ] || [ -z "$redis_password" ]; then
    echo "Could not read database credentials from $SERVICE_CONFIG" >&2
    exit 3
fi

export CONDA_PKGS_DIRS="$STORAGE_ROOT/.cache/gsplat-service/conda-pkgs"
export PIP_CACHE_DIR="$STORAGE_ROOT/.cache/gsplat-service/pip"
if [ ! -x "$SERVICE_ENV_DIR/bin/python" ]; then
    "$CONDA_ROOT/bin/conda" create -y -p "$SERVICE_ENV_DIR" python=3.10 pip nodejs=24
fi
if [ ! -x "$SERVICE_ENV_DIR/bin/node" ]; then
    "$CONDA_ROOT/bin/conda" install -y -p "$SERVICE_ENV_DIR" nodejs=24
fi
export PATH="$SERVICE_ENV_DIR/bin:$PATH"
"$SERVICE_ENV_DIR/bin/python" -m pip install --upgrade pip
"$SERVICE_ENV_DIR/bin/python" -m pip install "$REPO_ROOT/services/backend"

if [ ! -x "$TOOLS_ROOT/splat-transform/node_modules/.bin/splat-transform" ]; then
    "$SERVICE_ENV_DIR/bin/npm" install \
        --prefix "$TOOLS_ROOT/splat-transform" \
        --save-exact \
        @playcanvas/splat-transform@3.4.2
fi

if [ ! -x "$TOOLS_ROOT/tusd/tusd" ]; then
    archive="$(mktemp --suffix=.tar.gz)"
    trap 'rm -f -- "$archive"' EXIT
    curl -fsSL \
        "https://github.com/tus/tusd/releases/download/v${TUSD_VERSION}/tusd_linux_amd64.tar.gz" \
        -o "$archive"
    printf '%s  %s\n' "$TUSD_SHA256" "$archive" | sha256sum -c -
    tar -xzf "$archive" -C "$TOOLS_ROOT/tusd" --strip-components=1 tusd_linux_amd64/tusd
    chmod 755 "$TOOLS_ROOT/tusd/tusd"
fi

sudo docker pull "$POSTGRES_IMAGE"
sudo docker pull "$REDIS_IMAGE"

postgres_uid="$(sudo docker run --rm --entrypoint id "$POSTGRES_IMAGE" -u postgres)"
postgres_gid="$(sudo docker run --rm --entrypoint id "$POSTGRES_IMAGE" -g postgres)"
redis_uid="$(sudo docker run --rm --entrypoint id "$REDIS_IMAGE" -u redis)"
redis_gid="$(sudo docker run --rm --entrypoint id "$REDIS_IMAGE" -g redis)"
sudo chown "$postgres_uid:$postgres_gid" "$APP_ROOT/postgres"
sudo chown "$redis_uid:$redis_gid" "$APP_ROOT/redis"

if ! sudo docker container inspect gsplat-postgres >/dev/null 2>&1; then
    sudo docker run -d \
        --name gsplat-postgres \
        --restart unless-stopped \
        --env-file "$POSTGRES_CONFIG" \
        -p 127.0.0.1:15432:5432 \
        -v "$APP_ROOT/postgres:/var/lib/postgresql/data" \
        "$POSTGRES_IMAGE"
else
    sudo docker start gsplat-postgres >/dev/null
fi

if ! sudo docker container inspect gsplat-redis >/dev/null 2>&1; then
    sudo docker run -d \
        --name gsplat-redis \
        --restart unless-stopped \
        -p 127.0.0.1:16379:6379 \
        -v "$APP_ROOT/redis:/data" \
        "$REDIS_IMAGE" \
        redis-server --appendonly yes --requirepass "$redis_password"
else
    sudo docker start gsplat-redis >/dev/null
fi

for attempt in $(seq 1 60); do
    if sudo docker exec gsplat-postgres pg_isready -U gsplat -d gsplat >/dev/null 2>&1; then
        break
    fi
    if [ "$attempt" -eq 60 ]; then
        echo "PostgreSQL did not become ready." >&2
        exit 4
    fi
    sleep 1
done
for attempt in $(seq 1 60); do
    if sudo docker exec gsplat-redis redis-cli -a "$redis_password" ping 2>/dev/null \
        | grep -qx PONG; then
        break
    fi
    if [ "$attempt" -eq 60 ]; then
        echo "Redis did not become ready." >&2
        exit 4
    fi
    sleep 1
done

printf 'Bootstrap complete. Secrets are stored only in %s\n' "$CONFIG_DIR"
