#!/usr/bin/env bash
# Deploy the Palworld server on the Docker host with a graceful stop,
# a consistent pre-deploy snapshot, and health/REST verification.
set -euo pipefail

umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

usage() {
    cat <<'EOF'
Usage: scripts/deploy.sh [--help]

Deploy a Palworld server image with a pre-deploy snapshot and verification.

Environment overrides:
  ENV_FILE          Env file to use (default: <repo>/.env.palworld)
  COMPOSE_FILE      Compose file to use (default: <repo>/docker-compose.yml)
  DATA_DIR          Host data directory (default: <repo>/palworld_data)
  BACKUP_ROOT       Snapshot/state root (default: ${HOME}/.palworld-deploy)
  PALWORLD_IMAGE    Target image (default: supersunho/palworld-server:1.1.11)
  EXPECTED_DIGEST   Expected RepoDigest; set to empty to skip verification
                    (default: sha256:6ef1ce89247dabc0a6fb541f0f9b5411e7f3c0dfc46da28822ca1fb953ad27e8)
  HEALTH_TIMEOUT    Seconds to wait for healthy status (default: 600)
  CONTAINER_NAME    Container name (default: palworld-server)
  REST_API_PORT     REST API port read from ENV_FILE (default: 8212)

The pre-deploy snapshot is stored under ${BACKUP_ROOT}/snapshots/<DEPLOY_ID>
with mode 0700. State is written atomically to
${BACKUP_ROOT}/state/last-deploy.env before the target image starts so
scripts/rollback.sh can restore the previous image and data. Secret values
are never printed.
EOF
}

case "${1:-}" in
    --help|-h)
        usage
        exit 0
        ;;
esac
if [[ $# -gt 0 ]]; then
    printf '[deploy] ERROR: unknown argument: %s\n' "$1" >&2
    usage >&2
    exit 2
fi

: "${HOME:?HOME must be set}"

ENV_FILE="${ENV_FILE:-${REPO_ROOT}/.env.palworld}"
COMPOSE_FILE="${COMPOSE_FILE:-${REPO_ROOT}/docker-compose.yml}"
DATA_DIR="${DATA_DIR:-${REPO_ROOT}/palworld_data}"
BACKUP_ROOT="${BACKUP_ROOT:-${HOME}/.palworld-deploy}"
PALWORLD_IMAGE="${PALWORLD_IMAGE:-supersunho/palworld-server:1.1.11}"
EXPECTED_DIGEST="${EXPECTED_DIGEST-sha256:6ef1ce89247dabc0a6fb541f0f9b5411e7f3c0dfc46da28822ca1fb953ad27e8}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-600}"
CONTAINER_NAME="${CONTAINER_NAME:-palworld-server}"

if [[ "${DATA_DIR}" != "/" ]]; then
    DATA_DIR="${DATA_DIR%/}"
fi

log() {
    printf '[deploy] %s\n' "$*"
}

warn() {
    printf '[deploy] WARNING: %s\n' "$*" >&2
}

fail() {
    printf '[deploy] ERROR: %s\n' "$*" >&2
    exit 1
}

require_command() {
    command -v "$1" >/dev/null 2>&1 || fail "required command not found: $1"
}

env_file_value() {
    local file="$1"
    local key="$2"
    local line=""
    line="$(grep -E "^${key}=" "$file" | tail -n 1 || true)"
    if [[ -z "$line" ]]; then
        return 1
    fi
    line="${line#*=}"
    line="${line%$'\r'}"
    printf '%s' "$line"
}

file_mode() {
    local path="$1"
    if stat -c '%a' "$path" >/dev/null 2>&1; then
        stat -c '%a' "$path"
    else
        stat -f '%Lp' "$path"
    fi
}

state_quote() {
    local escaped
    escaped="$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
    printf "'%s'" "$escaped"
}

check_env_permissions() {
    local mode=""
    mode="$(file_mode "$ENV_FILE" 2>/dev/null || true)"
    case "$mode" in
        ''|*[!0-7]*)
            return 0
            ;;
    esac
    if (( (8#${mode} & 8#077) != 0 )); then
        warn "ENV_FILE $ENV_FILE has permissions $mode (group/other accessible); consider chmod 600"
    fi
}

wait_for_healthy() {
    local start_ts=""
    local now=""
    local running=""
    local health=""
    local diagnostics=""
    start_ts="$(date +%s)"
    while :; do
        if ! docker inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
            fail "container $CONTAINER_NAME does not exist after start; rollback with scripts/rollback.sh --yes"
        fi
        running="$(docker inspect --format '{{.State.Running}}' "$CONTAINER_NAME" 2>/dev/null || true)"
        health="$(docker inspect --format '{{.State.Health.Status}}' "$CONTAINER_NAME" 2>/dev/null || true)"
        if [[ "$health" == "healthy" ]]; then
            log "Container $CONTAINER_NAME is healthy."
            return 0
        fi
        if [[ "$running" != "true" ]]; then
            diagnostics="$(docker inspect --format '{{.State.Status}} exit={{.State.ExitCode}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CONTAINER_NAME" 2>/dev/null || true)"
            fail "container $CONTAINER_NAME exited before becoming healthy (${diagnostics:-no diagnostics}); inspect logs with: docker logs $CONTAINER_NAME; rollback with scripts/rollback.sh --yes"
        fi
        now="$(date +%s)"
        if (( now - start_ts >= HEALTH_TIMEOUT )); then
            diagnostics="$(docker inspect --format '{{.State.Status}} exit={{.State.ExitCode}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CONTAINER_NAME" 2>/dev/null || true)"
            fail "timed out after ${HEALTH_TIMEOUT}s waiting for $CONTAINER_NAME to become healthy (${diagnostics:-health=$health}); inspect logs with: docker logs $CONTAINER_NAME; rollback with scripts/rollback.sh --yes"
        fi
        sleep 5
    done
}

verify_rest_api() {
    local port="$1"
    local password="$2"
    local escaped=""
    local http_code=""
    local curl_rc=0
    escaped="${password//\\/\\\\}"
    escaped="${escaped//\"/\\\"}"
    http_code="$(
        printf 'url = "http://127.0.0.1:%s/v1/api/info"\nuser = "admin:%s"\n' "$port" "$escaped" \
            | curl --config - --silent --show-error --max-time 15 --output /dev/null --write-out '%{http_code}'
    )" || curl_rc=$?
    if [[ "$curl_rc" -ne 0 ]]; then
        fail "REST API verification failed: curl could not reach http://127.0.0.1:${port}/v1/api/info (exit ${curl_rc}); rollback with scripts/rollback.sh --yes"
    fi
    if [[ "$http_code" != "200" ]]; then
        fail "REST API verification failed: http://127.0.0.1:${port}/v1/api/info returned HTTP ${http_code:-<none>} (expected 200); rollback with scripts/rollback.sh --yes"
    fi
    log "REST API verification succeeded: /v1/api/info returned HTTP 200."
}

# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------
require_command docker
require_command curl
require_command tar

docker compose version >/dev/null 2>&1 || fail "docker compose is not available"

[[ -f "$ENV_FILE" ]] || fail "env file not found: $ENV_FILE"
[[ -f "$COMPOSE_FILE" ]] || fail "compose file not found: $COMPOSE_FILE"

case "$HEALTH_TIMEOUT" in
    ''|*[!0-9]*)
        fail "HEALTH_TIMEOUT must be a non-negative integer (got: $HEALTH_TIMEOUT)"
        ;;
esac

for required_key in SERVER_NAME ADMIN_PASSWORD MAX_PLAYERS SERVER_PORT; do
    if [[ -z "$(env_file_value "$ENV_FILE" "$required_key" || true)" ]]; then
        fail "required environment variable $required_key is missing or empty in $ENV_FILE"
    fi
done

ADMIN_PASSWORD="$(env_file_value "$ENV_FILE" ADMIN_PASSWORD || true)"
if [[ -z "$ADMIN_PASSWORD" ]]; then
    fail "required environment variable ADMIN_PASSWORD is missing or empty in $ENV_FILE"
fi

REST_API_PORT="$(env_file_value "$ENV_FILE" REST_API_PORT || true)"
if [[ -z "$REST_API_PORT" ]]; then
    REST_API_PORT="8212"
fi
case "$REST_API_PORT" in
    *[!0-9]*)
        fail "REST_API_PORT must be numeric in $ENV_FILE"
        ;;
esac

if [[ -e "$DATA_DIR" && ! -d "$DATA_DIR" ]]; then
    fail "DATA_DIR exists but is not a directory: $DATA_DIR"
fi
if [[ -d "$DATA_DIR" ]]; then
    [[ -w "$DATA_DIR" ]] || fail "data directory is not writable: $DATA_DIR"
else
    data_parent="$(dirname "$DATA_DIR")"
    [[ -d "$data_parent" && -w "$data_parent" ]] || fail "data directory parent is not writable: $data_parent"
fi

STATE_DIR="${BACKUP_ROOT}/state"
mkdir -p "${BACKUP_ROOT}/snapshots" "$STATE_DIR" || fail "cannot create backup directories under $BACKUP_ROOT"
chmod 700 "$BACKUP_ROOT" "${BACKUP_ROOT}/snapshots" "$STATE_DIR" 2>/dev/null || true
[[ -w "${BACKUP_ROOT}/snapshots" ]] || fail "snapshot directory is not writable: ${BACKUP_ROOT}/snapshots"
[[ -w "$STATE_DIR" ]] || fail "state directory is not writable: $STATE_DIR"

check_env_permissions

# ---------------------------------------------------------------------------
# Pull target image and verify its digest
# ---------------------------------------------------------------------------
log "Pulling target image: $PALWORLD_IMAGE"
if ! docker pull "$PALWORLD_IMAGE"; then
    fail "failed to pull image: $PALWORLD_IMAGE"
fi

if [[ -n "$EXPECTED_DIGEST" ]]; then
    repo_digests="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$PALWORLD_IMAGE" 2>/dev/null || true)"
    digest_matched=no
    while IFS= read -r ref; do
        [[ -n "$ref" ]] || continue
        if [[ "$ref" == *@"$EXPECTED_DIGEST" ]]; then
            digest_matched=yes
            break
        fi
    done <<EOF
${repo_digests}
EOF
    if [[ "$digest_matched" != "yes" ]]; then
        fail "image digest mismatch for $PALWORLD_IMAGE: expected $EXPECTED_DIGEST; got: ${repo_digests:-<no RepoDigests>}"
    fi
    log "Verified image digest: $EXPECTED_DIGEST"
else
    log "EXPECTED_DIGEST is empty; skipping digest verification."
fi

# ---------------------------------------------------------------------------
# Record previous state and prepare the snapshot directory
# ---------------------------------------------------------------------------
PREVIOUS_IMAGE=""
PREVIOUS_CONTAINER_EXISTED=no
if docker inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
    PREVIOUS_CONTAINER_EXISTED=yes
    PREVIOUS_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$CONTAINER_NAME" 2>/dev/null || true)"
fi

DATA_PRESENT=no
if [[ -d "$DATA_DIR" ]]; then
    DATA_PRESENT=yes
fi

log "Previous container exists: $PREVIOUS_CONTAINER_EXISTED; previous image: ${PREVIOUS_IMAGE:-<none>}; data present: $DATA_PRESENT"

DEPLOY_ID="$(date -u +%Y%m%dT%H%M%SZ)"
SNAPSHOT_DIR="${BACKUP_ROOT}/snapshots/${DEPLOY_ID}"
if [[ -e "$SNAPSHOT_DIR" ]]; then
    DEPLOY_ID="${DEPLOY_ID}-$$"
    SNAPSHOT_DIR="${BACKUP_ROOT}/snapshots/${DEPLOY_ID}"
fi
if [[ -e "$SNAPSHOT_DIR" ]]; then
    fail "snapshot directory already exists: $SNAPSHOT_DIR"
fi
mkdir "$SNAPSHOT_DIR" || fail "cannot create snapshot directory: $SNAPSHOT_DIR"
chmod 700 "$SNAPSHOT_DIR" || fail "cannot set mode 0700 on snapshot directory: $SNAPSHOT_DIR"

# ---------------------------------------------------------------------------
# Stop container gracefully, then snapshot data and env
# ---------------------------------------------------------------------------
if [[ "$PREVIOUS_CONTAINER_EXISTED" == "yes" ]]; then
    log "Stopping container $CONTAINER_NAME gracefully (timeout 60s)..."
    if ! docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" stop -t 60; then
        fail "failed to stop container $CONTAINER_NAME gracefully"
    fi
    still_running="$(docker inspect --format '{{.State.Running}}' "$CONTAINER_NAME" 2>/dev/null || true)"
    if [[ "$still_running" == "true" ]]; then
        log "Compose stop did not stop $CONTAINER_NAME; trying docker stop -t 60..."
        if ! docker stop -t 60 "$CONTAINER_NAME"; then
            fail "failed to stop container $CONTAINER_NAME gracefully"
        fi
    fi
    still_running="$(docker inspect --format '{{.State.Running}}' "$CONTAINER_NAME" 2>/dev/null || true)"
    if [[ "$still_running" == "true" ]]; then
        fail "container $CONTAINER_NAME is still running after graceful stop"
    fi
else
    log "No existing container $CONTAINER_NAME; skipping graceful stop."
fi

TAR_PATH="${SNAPSHOT_DIR}/palworld_data.tar.gz"
ENV_SNAPSHOT="${SNAPSHOT_DIR}/env.palworld"
if [[ "$DATA_PRESENT" == "yes" ]]; then
    log "Snapshotting data directory $DATA_DIR ..."
    data_parent="$(dirname "$DATA_DIR")"
    data_name="$(basename "$DATA_DIR")"
    if ! tar -czf "$TAR_PATH" -C "$data_parent" "$data_name"; then
        fail "failed to snapshot data directory $DATA_DIR"
    fi
    chmod 600 "$TAR_PATH" || fail "cannot set mode 0600 on $TAR_PATH"
    log "Data snapshot written: $TAR_PATH"
else
    log "DATA_DIR does not exist ($DATA_DIR); recording DATA_PRESENT=no without a data archive."
fi

env_tmp="${ENV_SNAPSHOT}.tmp.$$"
if ! cp "$ENV_FILE" "$env_tmp"; then
    fail "failed to copy env file into snapshot: $ENV_FILE"
fi
chmod 600 "$env_tmp" || fail "cannot set mode 0600 on $env_tmp"
if ! mv "$env_tmp" "$ENV_SNAPSHOT"; then
    fail "failed to finalize env snapshot: $ENV_SNAPSHOT"
fi
log "Env snapshot written: $ENV_SNAPSHOT"

# ---------------------------------------------------------------------------
# Write deploy state atomically BEFORE starting the target image
# ---------------------------------------------------------------------------
TARGET_IMAGE="$PALWORLD_IMAGE"
TARGET_DIGEST="$EXPECTED_DIGEST"
STATE_FILE="${STATE_DIR}/last-deploy.env"
state_tmp="${STATE_FILE}.tmp.$$"
{
    printf 'DEPLOY_ID=%s\n' "$(state_quote "$DEPLOY_ID")"
    printf 'PREVIOUS_IMAGE=%s\n' "$(state_quote "$PREVIOUS_IMAGE")"
    printf 'PREVIOUS_CONTAINER_EXISTED=%s\n' "$(state_quote "$PREVIOUS_CONTAINER_EXISTED")"
    printf 'SNAPSHOT_DIR=%s\n' "$(state_quote "$SNAPSHOT_DIR")"
    printf 'DATA_PRESENT=%s\n' "$(state_quote "$DATA_PRESENT")"
    printf 'TARGET_IMAGE=%s\n' "$(state_quote "$TARGET_IMAGE")"
    printf 'TARGET_DIGEST=%s\n' "$(state_quote "$TARGET_DIGEST")"
    printf 'ENV_FILE=%s\n' "$(state_quote "$ENV_FILE")"
    printf 'DATA_DIR=%s\n' "$(state_quote "$DATA_DIR")"
} > "$state_tmp" || fail "failed to write deploy state file: $STATE_FILE"
chmod 600 "$state_tmp" || fail "cannot set mode 0600 on deploy state file"
if ! mv "$state_tmp" "$STATE_FILE"; then
    fail "failed to finalize deploy state file: $STATE_FILE"
fi
log "Deploy state written: $STATE_FILE"

# ---------------------------------------------------------------------------
# Start target image and verify health + REST API
# ---------------------------------------------------------------------------
log "Starting target image $PALWORLD_IMAGE ..."
if ! PALWORLD_IMAGE="$PALWORLD_IMAGE" docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" up -d --force-recreate; then
    fail "failed to start target image $PALWORLD_IMAGE; state retained at $STATE_FILE for rollback"
fi

actual_image="$(docker inspect --format '{{.Config.Image}}' "$CONTAINER_NAME" 2>/dev/null || true)"
if [[ "$actual_image" != "$PALWORLD_IMAGE" ]]; then
    fail "container $CONTAINER_NAME image is '${actual_image:-<unknown>}', expected '$PALWORLD_IMAGE'; state retained at $STATE_FILE for rollback"
fi

wait_for_healthy
verify_rest_api "$REST_API_PORT" "$ADMIN_PASSWORD"

printf '\nDeploy succeeded.\n'
printf '  Deploy ID:      %s\n' "$DEPLOY_ID"
printf '  Previous image: %s\n' "${PREVIOUS_IMAGE:-<none>}"
printf '  Snapshot dir:   %s\n' "$SNAPSHOT_DIR"
printf '  Target image:   %s\n' "$TARGET_IMAGE"
printf '  State file:     %s\n' "$STATE_FILE"
exit 0
