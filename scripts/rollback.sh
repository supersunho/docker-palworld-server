#!/usr/bin/env bash
# Roll back the Palworld server to the previous image and pre-deploy snapshot.
set -euo pipefail

umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${REPO_ROOT}"

usage() {
    cat <<'EOF'
Usage: scripts/rollback.sh [--yes] [--state <file>] [--help]

Restore the previous container image and the pre-deploy data/env snapshot
recorded by scripts/deploy.sh.

Options:
  --yes           Skip the interactive confirmation (or set ASSUME_YES=1)
  --state <file>  Deploy state file (default: ${BACKUP_ROOT}/state/last-deploy.env)
  --help          Show this help

Environment overrides:
  BACKUP_ROOT     Snapshot/state root (default: ${HOME}/.palworld-deploy)
  COMPOSE_FILE    Compose file to use (default: <repo>/docker-compose.yml)
  CONTAINER_NAME  Container name (default: palworld-server)
  HEALTH_TIMEOUT  Seconds to wait for healthy status (default: 600)

The deploy state file supplies PREVIOUS_IMAGE, SNAPSHOT_DIR, DATA_PRESENT,
DATA_DIR and ENV_FILE. Current data and env are preserved next to the originals
with a .rollback-backup.<ROLLBACK_ID> suffix before restoring the snapshot.
Secret values are never printed.
EOF
}

ASSUME_YES="${ASSUME_YES:-0}"
STATE_FILE=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --yes|-y)
            ASSUME_YES=1
            shift
            ;;
        --state)
            if [[ $# -lt 2 || -z "$2" ]]; then
                printf '[rollback] ERROR: --state requires a file argument\n' >&2
                exit 2
            fi
            STATE_FILE="$2"
            shift 2
            ;;
        --state=*)
            STATE_FILE="${1#--state=}"
            if [[ -z "$STATE_FILE" ]]; then
                printf '[rollback] ERROR: --state requires a file argument\n' >&2
                exit 2
            fi
            shift
            ;;
        --help|-h)
            usage
            exit 0
            ;;
        *)
            printf '[rollback] ERROR: unknown argument: %s\n' "$1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

: "${HOME:?HOME must be set}"

COMPOSE_FILE="${COMPOSE_FILE:-${REPO_ROOT}/docker-compose.yml}"
BACKUP_ROOT="${BACKUP_ROOT:-${HOME}/.palworld-deploy}"
CONTAINER_NAME="${CONTAINER_NAME:-palworld-server}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-600}"

if [[ -z "$STATE_FILE" ]]; then
    STATE_FILE="${BACKUP_ROOT}/state/last-deploy.env"
fi

log() {
    printf '[rollback] %s\n' "$*"
}

fail() {
    printf '[rollback] ERROR: %s\n' "$*" >&2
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

state_value() {
    local file="$1"
    local key="$2"
    local line=""
    local value=""
    line="$(grep -E "^${key}=" "$file" | tail -n 1 || true)"
    if [[ -z "$line" ]]; then
        return 1
    fi
    value="${line#*=}"
    value="${value%$'\r'}"
    if [[ "$value" == \'*\' ]]; then
        value="${value#\'}"
        value="${value%\'}"
        value="$(printf '%s' "$value" | sed "s/'\\\\''/'/g")"
    fi
    printf '%s' "$value"
}

state_quote() {
    local escaped
    escaped="$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
    printf "'%s'" "$escaped"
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
            fail "container $CONTAINER_NAME does not exist after rollback start"
        fi
        running="$(docker inspect --format '{{.State.Running}}' "$CONTAINER_NAME" 2>/dev/null || true)"
        health="$(docker inspect --format '{{.State.Health.Status}}' "$CONTAINER_NAME" 2>/dev/null || true)"
        if [[ "$health" == "healthy" ]]; then
            log "Container $CONTAINER_NAME is healthy."
            return 0
        fi
        if [[ "$running" != "true" ]]; then
            diagnostics="$(docker inspect --format '{{.State.Status}} exit={{.State.ExitCode}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CONTAINER_NAME" 2>/dev/null || true)"
            fail "container $CONTAINER_NAME exited before becoming healthy (${diagnostics:-no diagnostics}); inspect logs with: docker logs $CONTAINER_NAME"
        fi
        now="$(date +%s)"
        if (( now - start_ts >= HEALTH_TIMEOUT )); then
            diagnostics="$(docker inspect --format '{{.State.Status}} exit={{.State.ExitCode}} health={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CONTAINER_NAME" 2>/dev/null || true)"
            fail "timed out after ${HEALTH_TIMEOUT}s waiting for $CONTAINER_NAME to become healthy (${diagnostics:-health=$health}); inspect logs with: docker logs $CONTAINER_NAME"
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
        fail "REST API verification failed: curl could not reach http://127.0.0.1:${port}/v1/api/info (exit ${curl_rc})"
    fi
    if [[ "$http_code" != "200" ]]; then
        fail "REST API verification failed: http://127.0.0.1:${port}/v1/api/info returned HTTP ${http_code:-<none>} (expected 200)"
    fi
    log "REST API verification succeeded: /v1/api/info returned HTTP 200."
}

# ---------------------------------------------------------------------------
# Preflight and state validation
# ---------------------------------------------------------------------------
require_command docker
require_command curl
require_command tar

docker compose version >/dev/null 2>&1 || fail "docker compose is not available"
[[ -f "$COMPOSE_FILE" ]] || fail "compose file not found: $COMPOSE_FILE"
[[ -f "$STATE_FILE" ]] || fail "deploy state file not found: $STATE_FILE"

case "$HEALTH_TIMEOUT" in
    ''|*[!0-9]*)
        fail "HEALTH_TIMEOUT must be a non-negative integer (got: $HEALTH_TIMEOUT)"
        ;;
esac

DEPLOY_ID="$(state_value "$STATE_FILE" DEPLOY_ID || true)"
PREVIOUS_IMAGE="$(state_value "$STATE_FILE" PREVIOUS_IMAGE || true)"
SNAPSHOT_DIR="$(state_value "$STATE_FILE" SNAPSHOT_DIR || true)"
DATA_PRESENT="$(state_value "$STATE_FILE" DATA_PRESENT || true)"
ENV_FILE="$(state_value "$STATE_FILE" ENV_FILE || true)"
DATA_DIR="$(state_value "$STATE_FILE" DATA_DIR || true)"

if [[ -z "$PREVIOUS_IMAGE" ]]; then
    fail "state file has no PREVIOUS_IMAGE; cannot determine rollback image: $STATE_FILE"
fi
if [[ -z "$SNAPSHOT_DIR" ]]; then
    fail "state file has no SNAPSHOT_DIR: $STATE_FILE"
fi
if [[ ! -d "$SNAPSHOT_DIR" ]]; then
    fail "snapshot directory not found: $SNAPSHOT_DIR"
fi
if [[ -z "$ENV_FILE" ]]; then
    fail "state file has no ENV_FILE: $STATE_FILE"
fi
if [[ -z "$DATA_DIR" ]]; then
    fail "state file has no DATA_DIR: $STATE_FILE"
fi
if [[ "$DATA_DIR" != "/" ]]; then
    DATA_DIR="${DATA_DIR%/}"
fi

SNAPSHOT_ENV_FILE="${SNAPSHOT_DIR}/env.palworld"
SNAPSHOT_DATA_TAR="${SNAPSHOT_DIR}/palworld_data.tar.gz"
[[ -f "$SNAPSHOT_ENV_FILE" ]] || fail "env snapshot not found: $SNAPSHOT_ENV_FILE"

case "$DATA_PRESENT" in
    yes)
        [[ -f "$SNAPSHOT_DATA_TAR" ]] || fail "data snapshot archive not found: $SNAPSHOT_DATA_TAR"
        if ! tar -tzf "$SNAPSHOT_DATA_TAR" >/dev/null 2>&1; then
            fail "data snapshot archive is unreadable: $SNAPSHOT_DATA_TAR"
        fi
        ;;
    no)
        ;;
    *)
        fail "state file has invalid DATA_PRESENT value: ${DATA_PRESENT:-<empty>}"
        ;;
esac

# ---------------------------------------------------------------------------
# Confirmation
# ---------------------------------------------------------------------------
log "Prepared rollback to image $PREVIOUS_IMAGE using snapshot $SNAPSHOT_DIR"
if [[ "$ASSUME_YES" != "1" ]]; then
    printf 'Rollback? [y/N] '
    answer=""
    IFS= read -r answer || true
    case "$answer" in
        y|Y|yes|YES)
            ;;
        *)
            fail "rollback aborted"
            ;;
    esac
fi

ROLLBACK_ID="$(date -u +%Y%m%dT%H%M%SZ)"
ROLLBACK_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
ROLLBACK_SUFFIX="$ROLLBACK_ID"
if [[ -e "${DATA_DIR}.rollback-backup.${ROLLBACK_SUFFIX}" || -e "${ENV_FILE}.rollback-backup.${ROLLBACK_SUFFIX}" ]]; then
    ROLLBACK_SUFFIX="${ROLLBACK_ID}-$$"
fi

# ---------------------------------------------------------------------------
# Stop current container gracefully
# ---------------------------------------------------------------------------
ROLLED_BACK_FROM_IMAGE=""
if docker inspect "$CONTAINER_NAME" >/dev/null 2>&1; then
    ROLLED_BACK_FROM_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$CONTAINER_NAME" 2>/dev/null || true)"
    log "Stopping container $CONTAINER_NAME gracefully (timeout 60s)..."
    if [[ -f "$ENV_FILE" ]]; then
        if ! docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" stop -t 60; then
            fail "failed to stop container $CONTAINER_NAME gracefully"
        fi
    else
        if ! docker stop -t 60 "$CONTAINER_NAME"; then
            fail "failed to stop container $CONTAINER_NAME gracefully"
        fi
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

# ---------------------------------------------------------------------------
# Restore data directory from snapshot (preserving current data aside)
# ---------------------------------------------------------------------------
DATA_BACKUP_PATH=""
if [[ "$DATA_PRESENT" == "yes" ]]; then
    log "Restoring data directory $DATA_DIR from snapshot..."
    if [[ -e "$DATA_DIR" ]]; then
        DATA_BACKUP_PATH="${DATA_DIR}.rollback-backup.${ROLLBACK_SUFFIX}"
        if [[ -e "$DATA_BACKUP_PATH" ]]; then
            fail "rollback backup path already exists: $DATA_BACKUP_PATH"
        fi
        if ! mv "$DATA_DIR" "$DATA_BACKUP_PATH"; then
            fail "failed to move current data directory aside: $DATA_DIR"
        fi
        log "Preserved current data directory at $DATA_BACKUP_PATH"
    fi

    data_parent="$(dirname "$DATA_DIR")"
    data_name="$(basename "$DATA_DIR")"
    mkdir -p "$data_parent" || fail "failed to create data parent directory: $data_parent"
    DATA_RESTORE_STAGING="${DATA_DIR}.rollback-restore.${ROLLBACK_SUFFIX}"
    if [[ -e "$DATA_RESTORE_STAGING" ]]; then
        fail "rollback staging path already exists: $DATA_RESTORE_STAGING"
    fi
    mkdir -p "$DATA_RESTORE_STAGING" || fail "failed to create rollback staging directory: $DATA_RESTORE_STAGING"
    chmod 700 "$DATA_RESTORE_STAGING" || fail "cannot set mode 0700 on $DATA_RESTORE_STAGING"
    if ! tar -xpzf "$SNAPSHOT_DATA_TAR" -C "$DATA_RESTORE_STAGING"; then
        fail "failed to extract data snapshot $SNAPSHOT_DATA_TAR into $DATA_RESTORE_STAGING"
    fi
    if [[ ! -e "${DATA_RESTORE_STAGING}/${data_name}" ]]; then
        fail "data snapshot $SNAPSHOT_DATA_TAR did not contain expected directory: $data_name"
    fi
    if ! mv "${DATA_RESTORE_STAGING}/${data_name}" "$DATA_DIR"; then
        fail "failed to move restored data directory into place: $DATA_DIR"
    fi
    rmdir "$DATA_RESTORE_STAGING" 2>/dev/null || true
    log "Restored data directory: $DATA_DIR"
else
    log "Pre-deploy data was absent (DATA_PRESENT=no); leaving $DATA_DIR untouched."
fi

# ---------------------------------------------------------------------------
# Restore env file from snapshot (preserving current env aside)
# ---------------------------------------------------------------------------
ENV_BACKUP_PATH=""
env_parent="$(dirname "$ENV_FILE")"
mkdir -p "$env_parent" || fail "failed to create env file parent directory: $env_parent"
if [[ -e "$ENV_FILE" ]]; then
    ENV_BACKUP_PATH="${ENV_FILE}.rollback-backup.${ROLLBACK_SUFFIX}"
    if [[ -e "$ENV_BACKUP_PATH" ]]; then
        fail "env backup path already exists: $ENV_BACKUP_PATH"
    fi
    if ! cp "$ENV_FILE" "$ENV_BACKUP_PATH"; then
        fail "failed to preserve current env file at $ENV_BACKUP_PATH"
    fi
    chmod 600 "$ENV_BACKUP_PATH" || fail "cannot set mode 0600 on $ENV_BACKUP_PATH"
    log "Preserved current env file at $ENV_BACKUP_PATH"
fi

ENV_RESTORE_TMP="${ENV_FILE}.rollback-restore.${ROLLBACK_SUFFIX}"
if [[ -e "$ENV_RESTORE_TMP" ]]; then
    fail "env restore path already exists: $ENV_RESTORE_TMP"
fi
if ! cp "$SNAPSHOT_ENV_FILE" "$ENV_RESTORE_TMP"; then
    fail "failed to copy env snapshot: $SNAPSHOT_ENV_FILE"
fi
chmod 600 "$ENV_RESTORE_TMP" || fail "cannot set mode 0600 on restored env file"
if ! mv "$ENV_RESTORE_TMP" "$ENV_FILE"; then
    fail "failed to install restored env file: $ENV_FILE"
fi
log "Restored env file from snapshot: $ENV_FILE (mode 0600)"

ADMIN_PASSWORD="$(env_file_value "$ENV_FILE" ADMIN_PASSWORD || true)"
if [[ -z "$ADMIN_PASSWORD" ]]; then
    fail "restored env file is missing ADMIN_PASSWORD: $ENV_FILE"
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

# ---------------------------------------------------------------------------
# Start previous image and verify health + REST API
# ---------------------------------------------------------------------------
log "Starting previous image $PREVIOUS_IMAGE ..."
if ! PALWORLD_IMAGE="$PREVIOUS_IMAGE" docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" up -d --force-recreate; then
    fail "failed to start previous image $PREVIOUS_IMAGE"
fi

actual_image="$(docker inspect --format '{{.Config.Image}}' "$CONTAINER_NAME" 2>/dev/null || true)"
if [[ "$actual_image" != "$PREVIOUS_IMAGE" ]]; then
    fail "container $CONTAINER_NAME image is '${actual_image:-<unknown>}', expected '$PREVIOUS_IMAGE'"
fi

wait_for_healthy
verify_rest_api "$REST_API_PORT" "$ADMIN_PASSWORD"

# ---------------------------------------------------------------------------
# Write rollback state atomically
# ---------------------------------------------------------------------------
STATE_DIR="${BACKUP_ROOT}/state"
ROLLBACK_STATE_FILE="${STATE_DIR}/last-rollback.env"
mkdir -p "$STATE_DIR" || fail "cannot create state directory: $STATE_DIR"
chmod 700 "$STATE_DIR" 2>/dev/null || true
rollback_tmp="${ROLLBACK_STATE_FILE}.tmp.$$"
{
    printf 'ROLLBACK_ID=%s\n' "$(state_quote "$ROLLBACK_ID")"
    printf 'ROLLBACK_AT=%s\n' "$(state_quote "$ROLLBACK_AT")"
    printf 'DEPLOY_ID=%s\n' "$(state_quote "$DEPLOY_ID")"
    printf 'PREVIOUS_IMAGE=%s\n' "$(state_quote "$PREVIOUS_IMAGE")"
    printf 'RESTORED_IMAGE=%s\n' "$(state_quote "$PREVIOUS_IMAGE")"
    printf 'ROLLED_BACK_FROM_IMAGE=%s\n' "$(state_quote "$ROLLED_BACK_FROM_IMAGE")"
    printf 'SNAPSHOT_DIR=%s\n' "$(state_quote "$SNAPSHOT_DIR")"
    printf 'DATA_PRESENT=%s\n' "$(state_quote "$DATA_PRESENT")"
    printf 'DATA_DIR=%s\n' "$(state_quote "$DATA_DIR")"
    printf 'DATA_BACKUP_PATH=%s\n' "$(state_quote "$DATA_BACKUP_PATH")"
    printf 'ENV_FILE=%s\n' "$(state_quote "$ENV_FILE")"
    printf 'ENV_BACKUP_PATH=%s\n' "$(state_quote "$ENV_BACKUP_PATH")"
    printf 'DEPLOY_STATE_FILE=%s\n' "$(state_quote "$STATE_FILE")"
} > "$rollback_tmp" || fail "failed to write rollback state file: $ROLLBACK_STATE_FILE"
chmod 600 "$rollback_tmp" || fail "cannot set mode 0600 on rollback state file"
if ! mv "$rollback_tmp" "$ROLLBACK_STATE_FILE"; then
    fail "failed to finalize rollback state file: $ROLLBACK_STATE_FILE"
fi
log "Rollback state written: $ROLLBACK_STATE_FILE"

printf '\nRollback succeeded.\n'
printf '  Rollback ID:    %s\n' "$ROLLBACK_ID"
printf '  Restored image: %s\n' "$PREVIOUS_IMAGE"
printf '  Snapshot dir:   %s\n' "$SNAPSHOT_DIR"
printf '  Data backup:    %s\n' "${DATA_BACKUP_PATH:-<none>}"
printf '  Env backup:     %s\n' "${ENV_BACKUP_PATH:-<none>}"
printf '  Rollback state: %s\n' "$ROLLBACK_STATE_FILE"
exit 0
