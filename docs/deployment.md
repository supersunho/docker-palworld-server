# Deployment and rollback runbook

This runbook covers deploying a Palworld server release image on a Docker host,
taking a consistent pre-deploy snapshot, verifying the result, and rolling back
to the previous image and data. The same scripts are used for local rehearsal
on this Mac's Docker host and for a remote Docker host accessed over SSH.

## Overview

The default Compose image is pinned to the `1.1.11` release:

- Image: `supersunho/palworld-server:1.1.11`
- Docker Hub digest: published in the `1.1.11` GitHub Release `digest.txt`
  (set `EXPECTED_DIGEST` to that value for digest verification)
- Compose image reference:
  `${PALWORLD_IMAGE:-supersunho/palworld-server:1.1.11}`

`PALWORLD_IMAGE` overrides the image without editing `docker-compose.yml`. For
example, start the previous release with
`PALWORLD_IMAGE=supersunho/palworld-server:1.1.9 docker compose --env-file
.env.palworld up -d --force-recreate`. `docker-compose.yml` also sets
`stop_grace_period: 60s`, so Docker gives the manager 60 seconds to save and
stop the game server before forcing termination. The deploy and rollback
scripts stop the container with `-t 60` to match this grace period.

The host workflow has two scripts in the repository:

| Script | Purpose |
|---|---|
| `scripts/deploy.sh` | Preflight checks, image pull and digest verification, graceful stop, pre-deploy snapshot, recreate with the target image, health and REST verification, secret-free summary. |
| `scripts/rollback.sh` | Reads the latest deploy state, stops the current container, restores the previous image and pre-deploy snapshot, verifies health and REST, and records rollback state. |

`scripts/deploy.sh` and `scripts/rollback.sh` must run on the Docker host. They
do not open SSH connections, copy files to remote hosts, or run Docker against a
remote daemon. See [Local rehearsal](#local-rehearsal) and
[Remote Docker host over SSH](#remote-docker-host-over-ssh).

The scripts do not print secret values. `.env.palworld` is read only for
required-key checks, `ADMIN_PASSWORD` (passed to `curl` on standard input), and
`REST_API_PORT`; it is never echoed.

## Local rehearsal

Local rehearsal uses this Mac's Docker host and the repository checkout:

1. Keep the existing `.env.palworld` values unchanged. Restrict its permissions
   and do not print it.
2. Start from the `1.1.9` baseline, if needed:
   `PALWORLD_IMAGE=supersunho/palworld-server:1.1.9 docker compose --env-file
   .env.palworld up -d --force-recreate`.
3. Run `scripts/deploy.sh` from the repository root. It snapshots the existing
   `palworld_data` and `.env.palworld`, pulls the `1.1.11` image (set `EXPECTED_DIGEST` to the published digest to verify it), recreates
   the container, and verifies health and REST.
4. Run `scripts/rollback.sh --yes` to restore `1.1.9` and the pre-deploy data
   snapshot.
5. After verification, stop and remove the rehearsal container and temporary
   data, retaining logs and verification evidence. Do not remove snapshots or
   state files until the rehearsal is accepted.

Rehearsal uses the existing `./palworld_data`, `./palworld_backups`, and
`./palworld_logs` directories unless `DATA_DIR` is explicitly overridden. The
default snapshot root is `${HOME}/.palworld-deploy`.

## Remote Docker host over SSH

No automatic SSH execution is built into the scripts. Connect to the Docker
host over SSH and run the same scripts there:

```bash
ssh user@docker-host
cd /path/to/docker-palworld-server
bash scripts/deploy.sh
```

Before the first remote deploy:

- Put the same repository checkout on the Docker host, including
  `docker-compose.yml`, `scripts/deploy.sh`, `scripts/rollback.sh`, and the
  required test files if you want to run them on the host.
- Place `.env.palworld` on the Docker host with mode `0600`. Transfer it
  securely (for example, create it on the host or use `scp`); never paste its
  contents into tickets, chat, or logs. After copying, run
  `chmod 600 .env.palworld` on the host.
- Confirm the remote host's existing data directory matches the script default
  (`<repo>/palworld_data`). If the deployment uses another path, set
  `DATA_DIR` when running the script; `ENV_FILE` and `COMPOSE_FILE` can also be
  overridden.
- Confirm the remote `HOME` has room for snapshots under
  `$HOME/.palworld-deploy`, or set `BACKUP_ROOT` to a suitable host directory.
- Use the same commands for rollback on the host:
  `bash scripts/rollback.sh --yes` (or run without `--yes` for the interactive
  confirmation).

Snapshot and state paths are host-local. Do not copy `last-deploy.env` or a
snapshot directory between hosts and expect rollback to use them without
adjusting the paths recorded in the state file.

## Preflight

Run these checks on the Docker host before deploying. Do not print `.env.palworld`
values or run commands that dump the container's environment.

### Environment file and permissions

- `.env.palworld` must exist and be readable by the operator.
- Set mode `0600`:

  ```bash
  chmod 600 .env.palworld
  stat -f '%Lp' .env.palworld   # macOS: expect 600
  stat -c '%a' .env.palworld    # Linux: expect 600
  ```

  `scripts/deploy.sh` warns if group or other permission bits are set but does
  not fail; fix the mode before running it.

- Required keys (non-empty) for `scripts/deploy.sh`:
  `SERVER_NAME`, `ADMIN_PASSWORD`, `MAX_PLAYERS`, `SERVER_PORT`.
  `REST_API_PORT` defaults to `8212` when absent and must be numeric when set.
  `scripts/validate_env_files.sh .env.palworld` additionally requires
  `REST_API_PORT`. To inspect which keys are present without printing values:

  ```bash
  awk -F= '/^[A-Za-z_][A-Za-z0-9_]*=/{print $1}' .env.palworld
  ```

  `REST_API_ENABLED=true` is required for the script's REST verification to
  succeed.

- Validate the Compose file without rendering values:

  ```bash
  bash scripts/validate_env_files.sh .env.palworld
  docker compose --env-file .env.palworld config -q
  ```

  Do not run `docker compose config` without `-q`: it prints resolved values,
  including secrets.

### Docker and Compose

```bash
docker --version
docker compose version
docker info >/dev/null
```

The scripts require the Docker CLI, the `docker compose` v2 plugin, `curl`, and
`tar`. The operator must be able to talk to the Docker daemon (for example,
through the `docker` group or an equivalent permission).

### Data and backup paths

- `DATA_DIR` defaults to `<repo>/palworld_data`; if it exists it must be a
  directory writable by the operator. If it does not exist, its parent must be
  writable.
- `ENV_FILE` defaults to `<repo>/.env.palworld`; `COMPOSE_FILE` defaults to
  `<repo>/docker-compose.yml`.
- `BACKUP_ROOT` defaults to `${HOME}/.palworld-deploy`. The script creates
  `snapshots/` and `state/` under it with mode `0700`. Verify it is on a
  filesystem with free space and writable by the operator.
- `./palworld_backups` (container path `/home/steam/backups`) holds app-level
  backup archives; it is separate from the host pre-deploy snapshot.

### Free disk space for the snapshot

The host snapshot archives the whole `palworld_data` directory, which includes
the server installation and saves. Estimate the required space before deploying:

```bash
du -sh palworld_data
df -h . "$HOME"
```

Allow space for the compressed snapshot under `$BACKUP_ROOT/snapshots/` and for
a rollback extraction (the restored data is extracted into a staging directory
before being moved into place). As a conservative rule, keep at least twice the
data size free on the relevant filesystem, plus room for the Docker image pull.
A full `palworld_data` is several gigabytes; compression is not guaranteed to
shrink the installed game files much.

### Image digest verification

`scripts/deploy.sh` pulls the target image and verifies that its `RepoDigests`
contain the expected digest. The default `EXPECTED_DIGEST` is empty until the
published `1.1.11` digest is pinned; set it to the digest shown in the `1.1.11`
GitHub Release `digest.txt` before deploying a published release. The previous
`1.1.10` release digest was
`sha256:6d7a93b33d1ba7579093c6e10d37dc2cb977b270fe0c258eec71375b3c1ae280`
(used by the historical `1.1.10` rehearsal below).

To check manually before a deploy:

```bash
docker pull supersunho/palworld-server:1.1.11
docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' \
  supersunho/palworld-server:1.1.11
```

The output must include `supersunho/palworld-server@` followed by the `1.1.11`
digest from `digest.txt`. Override `PALWORLD_IMAGE` for another tag and set
`EXPECTED_DIGEST` to that release's digest. Setting `EXPECTED_DIGEST=""` skips
digest verification; use it only intentionally for local or test images, never
to bypass a mismatch for a published release.

## Pre-deploy snapshot

`scripts/deploy.sh` performs a host-level snapshot before starting the target
image:

1. Preflight checks and image pull/digest verification run first.
2. If the existing container `palworld-server` is present, the script stops it
   gracefully with `docker compose ... stop -t 60` (falling back to
   `docker stop -t 60` if needed) and refuses to continue while it is still
   running.
3. The entire `palworld_data` directory is archived to
   `$BACKUP_ROOT/snapshots/<DEPLOY_ID>/palworld_data.tar.gz` (mode `0600`). If
   the data directory does not exist, no archive is created and
   `DATA_PRESENT=no` is recorded.
4. `.env.palworld` is copied to
   `$BACKUP_ROOT/snapshots/<DEPLOY_ID>/env.palworld` (mode `0600`).
5. `$BACKUP_ROOT/snapshots/<DEPLOY_ID>` is created with mode `0700`.
6. `$BACKUP_ROOT/state/last-deploy.env` is written atomically (mode `0600`)
   before the target image starts. It records `DEPLOY_ID`, `PREVIOUS_IMAGE`,
   `PREVIOUS_CONTAINER_EXISTED`, `SNAPSHOT_DIR`, `DATA_PRESENT`, `TARGET_IMAGE`,
   `TARGET_DIGEST`, `ENV_FILE`, and `DATA_DIR`.

`DEPLOY_ID` is a UTC timestamp (`YYYYMMDDTHHMMSSZ`); a suffix is added if the
directory already exists. Old snapshot directories are not deleted by the
scripts, so keep them until the deployment is confirmed and manual recovery is
no longer needed. The snapshot contains a plaintext copy of `.env.palworld` and
must be protected accordingly.

### Host snapshot vs. in-container app backup archive

These are separate mechanisms and are not interchangeable:

| | Host pre-deploy snapshot | In-container app backup |
|---|---|---|
| Created by | `scripts/deploy.sh` (host) | `palworld-backup create` CLI (inside the image/container) |
| Location | `$BACKUP_ROOT/snapshots/<DEPLOY_ID>/` | `/home/steam/backups` (`./palworld_backups` on the host) |
| Contents | Whole `palworld_data` directory (install, config, saves) plus `.env.palworld` | Server `SaveGames/` and `Config/` archive |
| Passwords | `.env.palworld` copy is plaintext, mode `0600` | `AdminPassword`/`ServerPassword` are masked as `__MASKED_PASSWORD__` |
| Used by | `scripts/rollback.sh` | Manual restore with `palworld-backup restore <file>` |

`palworld-backup create` creates a one-shot manual backup archive and exits
without starting the backup scheduler:

```bash
docker compose --env-file .env.palworld run --rm \
  --entrypoint palworld-backup palworld-server \
  create --name pre-upgrade
```

`--name` is an optional prefix for the archive filename. Archives are written
under `/home/steam/backups` with mode `0600`; the backup directory is mode
`0700`. Backup archives mask `AdminPassword` and `ServerPassword`; the live
config is not modified.

Restore with `palworld-backup restore <file>` after stopping the server, using
the same environment and volumes:

```bash
docker compose --env-file .env.palworld stop palworld-server
docker compose --env-file .env.palworld run --rm \
  --entrypoint palworld-backup palworld-server \
  restore /home/steam/backups/<archive>.tar.gz
docker compose --env-file .env.palworld up -d palworld-server
```

The restore CLI validates archive paths, rejects links and special entries,
stages extraction with rollback recovery, restores `SaveGames/` and `Config/`,
and injects the current `AdminPassword` and `ServerPassword` from `.env.palworld`
into the restored `PalWorldSettings.ini` (mode `0600`). The published `1.1.11`
image includes the `create` subcommand; the `1.1.10` image predates it. Do not
make `palworld-backup create` a prerequisite for deploying `1.1.10` (for
rehearsal on that image, use the image's backup manager directly and verify
`palworld-backup restore`).

## Deploy and verification

From the repository root on the Docker host:

```bash
bash scripts/deploy.sh
```

`scripts/deploy.sh` accepts these environment overrides:

| Variable | Default | Purpose |
|---|---|---|
| `ENV_FILE` | `<repo>/.env.palworld` | Environment file passed to Compose. |
| `COMPOSE_FILE` | `<repo>/docker-compose.yml` | Compose file to use. |
| `DATA_DIR` | `<repo>/palworld_data` | Host data directory to snapshot and restore. |
| `BACKUP_ROOT` | `${HOME}/.palworld-deploy` | Root for `snapshots/` and `state/`. |
| `PALWORLD_IMAGE` | `supersunho/palworld-server:1.1.11` | Target image; exported to Compose. |
| `EXPECTED_DIGEST` | *(empty)* | Required image `RepoDigest`; empty skips verification. Set to the published `1.1.11` digest from `digest.txt`. |
| `HEALTH_TIMEOUT` | `600` | Seconds to wait for Docker health `healthy`. |
| `CONTAINER_NAME` | `palworld-server` | Container name. |
| `REST_API_PORT` | from `ENV_FILE`, else `8212` | REST API port for `/v1/api/info` verification. |

What the script does after preflight and snapshot:

1. Pulls `PALWORLD_IMAGE` and verifies its `RepoDigests` contain
   `EXPECTED_DIGEST` (when non-empty).
2. Starts the target image with
   `PALWORLD_IMAGE="$PALWORLD_IMAGE" docker compose --env-file "$ENV_FILE" -f
   "$COMPOSE_FILE" up -d --force-recreate`, then checks that the container's
   image matches the target.
3. Waits for Docker health status `healthy`, polling every 5 seconds up to
   `HEALTH_TIMEOUT` (default 600 seconds). If the container exits or times out,
   the script fails and points to `docker logs` and `scripts/rollback.sh --yes`.
4. Verifies `http://127.0.0.1:<REST_API_PORT>/v1/api/info` returns HTTP 200.
   The request, including Basic auth, is supplied to
   `curl --config -` on standard input so the password does not appear in the
   process argument list or output.
5. Prints a secret-free summary: deploy ID, previous image, snapshot directory,
   target image, and state file.

Expected duration: the graceful stop can take up to 60 seconds; pulling the
image and starting the container with `UPDATE_ON_START=true` (including any
SteamCMD update/validation) can take several minutes, especially on ARM64/FEX
hosts. The healthcheck uses a 5-minute start period, and the deploy script's
default `HEALTH_TIMEOUT` is 600 seconds. For a slower host, raise it, for
example `HEALTH_TIMEOUT=900 bash scripts/deploy.sh`. If the script fails after
the state file is written, inspect logs and roll back with
`bash scripts/rollback.sh --yes`.

The compose file's default `stop_grace_period: 60s` applies to normal Compose
stops as well. If the server does not stop within that window, Docker sends
`SIGKILL`; the deploy script attempts a graceful `docker stop -t 60` fallback
and fails rather than snapshotting a still-running container.

## Rollback

From the repository root on the Docker host:

```bash
bash scripts/rollback.sh --yes
```

Without `--yes` (or `ASSUME_YES=1`), the script prints the planned rollback and
asks `Rollback? [y/N]`; only `y`, `Y`, `yes`, or `YES` proceeds. `--state
<file>` selects a deploy state file other than
`$BACKUP_ROOT/state/last-deploy.env`. `HEALTH_TIMEOUT` (default `600`),
`COMPOSE_FILE`, `CONTAINER_NAME`, and `BACKUP_ROOT` can be overridden.

Rollback steps:

1. Validates the state file and snapshot: `PREVIOUS_IMAGE` must be non-empty,
   `SNAPSHOT_DIR` must exist, `env.palworld` must be present, and for
   `DATA_PRESENT=yes` the data archive must be readable.
2. Stops the current container gracefully with `docker compose ... stop -t 60`
   (or `docker stop -t 60` if the env file is unavailable), with the same
   fallback check as deploy.
3. Moves the current data directory aside to
   `$DATA_DIR.rollback-backup.<ROLLBACK_ID>` (if `DATA_PRESENT=yes`), extracts
   the snapshot into a staging directory (mode `0700`), and moves the restored
   directory into place. If pre-deploy data was absent (`DATA_PRESENT=no`),
   the data directory is left untouched.
4. Preserves the current `.env.palworld` as
   `$ENV_FILE.rollback-backup.<ROLLBACK_ID>` (mode `0600`), then restores the
   snapshot `.env.palworld` atomically with mode `0600`.
5. Starts the previous image with
   `PALWORLD_IMAGE="$PREVIOUS_IMAGE" docker compose ... up -d --force-recreate`,
   checks the container image, waits for health `healthy`, and verifies REST
   `/v1/api/info` HTTP 200 using the restored env file.
6. Writes `$BACKUP_ROOT/state/last-rollback.env` atomically (mode `0600`) with
   rollback ID, timestamp, deploy ID, restored image, rolled-back-from image,
   snapshot directory, data/env backup paths, and the deploy state file path.

Rollback limits and cautions:

- The scripts restore the latest recorded deploy state
  (`$BACKUP_ROOT/state/last-deploy.env`). Each deploy overwrites that state
  file, so rollback cannot automatically walk back through older deployments.
  Older snapshot directories remain under `$BACKUP_ROOT/snapshots/<DEPLOY_ID>/`
  for manual recovery; keep them until the deployment is confirmed.
- If the deploy state has no `PREVIOUS_IMAGE` (for example, the very first
  deploy when no previous container existed), rollback fails with
  `state file has no PREVIOUS_IMAGE`. Restore the previous image manually or
  start the desired image and restore data from the snapshot.
- The current data and env are preserved with `.rollback-backup.<ROLLBACK_ID>`
  suffixes, not deleted. Use them if you need to recover the state after the
  failed deploy.
- The restored env file is the pre-deploy snapshot; any `.env.palworld` changes
  made after the snapshot are reverted (the post-deploy version is preserved in
  the env backup path). Reapply intentional changes after rollback.
- Rollback does not manage in-container app backup archives in
  `./palworld_backups`; use `palworld-backup restore <file>` for those.

## Secrets and permissions

- `.env.palworld` must be mode `0600`. Never print its contents, pass it to
  `docker compose config` without `-q`, or dump it into logs or tickets.
- Snapshot directories are mode `0700`; snapshot archives, env copies, deploy
  state, rollback state, and `.rollback-backup` env copies are mode `0600`.
  The host snapshot's `env.palworld` copy contains plaintext secrets.
- App backup directories are mode `0700` and archives are mode `0600`. Backup
  archives mask `AdminPassword` and `ServerPassword` as
  `__MASKED_PASSWORD__`; restore injects the current passwords from the active
  environment. Treat archives as sensitive anyway because they contain world
  and configuration data.
- Scripts use `set -euo pipefail` and `umask 077` and do not print secret
  values. Do not add `set -x` or shell tracing to `deploy.sh`, `rollback.sh`,
  or any wrapper that sources `.env.palworld`.
- Inspect container logs with `docker compose logs` or `docker logs` and avoid
  dumping full `docker inspect` output, which includes container environment
  variables. Use targeted `--format` expressions such as
  `docker inspect --format '{{.State.Health.Status}}' palworld-server`.
- If `.env.palworld`, a host snapshot, or the REST admin password is exposed,
  rotate `ADMIN_PASSWORD` (and `SERVER_PASSWORD` if used) in `.env.palworld`,
  recreate the container so the generated `PalWorldSettings.ini` is updated,
  and update any RCON/API consumers. Rotate the Discord webhook if its URL may
  have been exposed.

## Discord notifications

The manager's Discord notifications are configured by `DISCORD_ENABLED`,
`DISCORD_WEBHOOK_URL`, and the `DISCORD_EVENT_*` switches (start, stop, join,
leave, backup, errors, idle restart, update) in `.env.palworld`. For the local
`1.1.10` rehearsal, real notifications remain enabled per the approved plan
(`DISCORD_ENABLED=true`); do not disable them for the rehearsal. The deploy and
rollback scripts do not send Discord messages themselves; notifications come
from the container manager on start, stop, backup, and error events.

Never print `DISCORD_WEBHOOK_URL` or webhook tokens. Do not dump the environment
or run traced commands. The manager redacts webhook tokens from error logs, but
logs should still be reviewed before sharing.

## Troubleshooting

### Digest mismatch

`scripts/deploy.sh` fails with `image digest mismatch for ...` and prints the
expected digest and the image's `RepoDigests`. Common causes are a moved tag, a
locally built image with no `RepoDigest`, a registry mirror, or an overridden
`PALWORLD_IMAGE` without a matching `EXPECTED_DIGEST`. Verify the release
digest from the release metadata, pull the exact tag, and check
`docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' <image>`.
Do not rebuild or re-tag the published `1.1.11` image. Only clear
`EXPECTED_DIGEST` for an intentional local/test image.

### Health timeout or unhealthy container

If the script reports `timed out after ... waiting for palworld-server to become
healthy` or the container exits, inspect status and logs:

```bash
docker inspect --format '{{.State.Status}} {{.State.ExitCode}} {{.State.Health.Status}}' palworld-server
docker inspect --format '{{json .State.Health}}' palworld-server
docker compose --env-file .env.palworld logs --tail 200 palworld-server
```

The healthcheck runs every 30 seconds with a 10-second timeout, 3 retries, and
a 5-minute start period. Slow ARM64/FEX hosts or a SteamCMD update on start can
exceed the default window; raise `HEALTH_TIMEOUT` (for example `900`) and check
`SERVER_STARTUP_GRACE_SECONDS`, disk space, and network access to Steam. If the
image is unhealthy or the container exited, roll back with
`bash scripts/rollback.sh --yes`. Avoid `docker inspect palworld-server`
without a `--format` filter because it includes environment values.

### REST API returns 401 or connection refused

The deploy and rollback scripts verify `http://127.0.0.1:<REST_API_PORT>/v1/api/info`
and expect HTTP 200. They send the Basic auth credentials through
`curl --config -` on standard input, so the password is not in `argv`.

- **HTTP 401**: the REST API rejected the password. Confirm `ADMIN_PASSWORD` in
  the active `.env.palworld` matches what the container is using without
  printing either value. If `DISABLE_GENERATE_SETTINGS=true` preserved an older
  `PalWorldSettings.ini`, regenerate the settings or update the INI through a
  normal recreate; if credentials were exposed, rotate `ADMIN_PASSWORD`.
- **Connection refused**: the container may still be starting, the REST API may
  be disabled (`REST_API_ENABLED=false`), or `REST_API_PORT` may differ from
  the published port. Check the container's port mapping, health status, and
  logs (`docker compose --env-file .env.palworld logs --tail 200
  palworld-server`). Keep REST bound to `127.0.0.1` unless a protected private
  network is used.

### Rollback state missing or invalid

If `scripts/rollback.sh` reports `deploy state file not found`, `no
PREVIOUS_IMAGE`, `snapshot directory not found`, or an unreadable archive,
check the state file and snapshot directory:

```bash
ls -l "$HOME/.palworld-deploy/state/last-deploy.env"
ls -l "$HOME/.palworld-deploy/snapshots/"
```

Use `--state <file>` to point at a saved deploy state file if available. If
`PREVIOUS_IMAGE` is empty, automatic rollback cannot determine the image;
start the desired image manually and restore data from the snapshot, or use the
preserved `.rollback-backup.<ROLLBACK_ID>` paths. Do not delete snapshots or
rollback backups during an incident.

### `palworld-backup create` or `palworld-backup restore` failure

Both commands exit non-zero with a `Backup create failed:` or
`Backup restore failed:` message on standard error.

- `create`: verify `BACKUP_DIR` exists/is writable (mode `0700`), the source
  data directory exists, disk space is available, and password masking can read
  and write every `PalWorldSettings.ini`. Check the command output and
  `docker compose logs`. The published `1.1.10` image does not include the
  `create` subcommand; `1.1.11` includes it. For `1.1.10`, use a build that
  includes it or invoke the image's backup manager directly.
- `restore`: verify the archive path exists inside the container
  (`/home/steam/backups/<archive>.tar.gz`), stop the server first, and confirm
  the archive is a valid `.tar`/`.tar.gz` produced by the backup manager. The
  CLI rejects symlinks, hard links, `..`, and absolute paths. On extraction or
  config failure, check the reported recovery directory and logs; current
  passwords are injected from the active environment on restore.

### Container logs and snapshot disk space

Inspect logs without exposing secrets:

```bash
docker compose --env-file .env.palworld logs --tail 200 palworld-server
docker compose --env-file .env.palworld ps
```

Manager and server logs are also written under `./palworld_logs`
(`/home/steam/logs` in the container). Never `cat .env.palworld`, run
`docker inspect` without a `--format` filter, or enable `set -x` when
diagnosing.

Snapshot failures often come from a full filesystem. Check space before and
after a deploy:

```bash
df -h .
df -h "$HOME"
du -sh palworld_data "$HOME/.palworld-deploy"
```

If the snapshot archive cannot be written, stop and free space; do not start the
target image without a valid pre-deploy snapshot. Rollback extraction also
needs free space for the restored directory. Prune old snapshots only after the
deployment is confirmed and manual recovery is no longer needed.

## Rehearsal 1.1.10

This is the historical record of the 1.1.10 release rehearsal; the current default image is 1.1.11.

Performed on 2026-12-15 on the local Apple Silicon Mac Docker host: macOS
27.2.1 (arm64), Docker 29.9.3, Docker Compose v5.7.0. The rehearsal used an
isolated workspace `/tmp/palworld-deploy-rehearsal` containing copies of
`docker-compose.yml`, `scripts/deploy.sh`, `scripts/rollback.sh`, and
`.env.palworld` (mode `0600`), with
`BACKUP_ROOT=/tmp/palworld-deploy-rehearsal/backups` so data, snapshots,
backups, and logs stayed under `/tmp` and the repository stayed clean. The
real repository `.env.palworld` was not modified (mode `0600`, checksum
unchanged); Discord notifications remained enabled per the approved plan.

Images pulled from Docker Hub and verified with `docker image inspect`:

| Image | RepoDigest | Pull time |
|---|---|---:|
| `supersunho/palworld-server:1.1.9` | `sha256:174b01435813b39bd5bb428243bac93054623cb7154db9ee91e9099325e59d43` | 18 s |
| `supersunho/palworld-server:1.1.10` | `sha256:6d7a93b33d1ba7579093c6e10d37dc2cb977b270fe0c258eec71375b3c1ae280` (matches expected release digest) | 20 s |

### 1. Baseline 1.1.9 deploy

Command (from `/tmp/palworld-deploy-rehearsal`):

```bash
PALWORLD_IMAGE=supersunho/palworld-server:1.1.9 EXPECTED_DIGEST= \
  HEALTH_TIMEOUT=1200 BACKUP_ROOT=/tmp/palworld-deploy-rehearsal/backups \
  ./scripts/deploy.sh
```

Result: exit code `0` in `493 s` (including the initial SteamCMD download of
~4.9 GB because `UPDATE_ON_START=true`), deploy ID `20261215T064944Z`.
Container image was `supersunho/palworld-server:1.1.9`, Docker health
`healthy`, and REST `/v1/api/info` returned HTTP `200`. The state file
`/tmp/palworld-deploy-rehearsal/backups/state/last-deploy.env` (mode `0600`)
contained keys `DEPLOY_ID`, `PREVIOUS_IMAGE`, `PREVIOUS_CONTAINER_EXISTED`,
`SNAPSHOT_DIR`, `DATA_PRESENT`, `TARGET_IMAGE`, `TARGET_DIGEST`, `ENV_FILE`,
and `DATA_DIR`; it recorded `DATA_PRESENT=no` and `PREVIOUS_IMAGE=''` (empty
baseline). The snapshot directory had mode `0700` and contained only the
`env.palworld` copy (mode `0600`, 14,928 bytes); no data archive was created.

### 2. Upgrade to 1.1.10

Command (from `/tmp/palworld-deploy-rehearsal`):

```bash
HEALTH_TIMEOUT=1200 BACKUP_ROOT=/tmp/palworld-deploy-rehearsal/backups \
  ./scripts/deploy.sh
```

Result: exit code `0` in `198 s`, deploy ID `20261215T065812Z`. The script
verified the `1.1.10` image digest
(`sha256:6d7a93b33d1ba7579093c6e10d37dc2cb977b270fe0c258eec71375b3c1ae280`)
before starting. The pre-deploy snapshot directory
`/tmp/palworld-deploy-rehearsal/backups/snapshots/20261215T065812Z` had mode
`0700`; it contained `palworld_data.tar.gz` (mode `0600`, 4,561,898,537 bytes)
and `env.palworld` (mode `0600`, 14,928 bytes). The state file (mode `0600`)
recorded `PREVIOUS_IMAGE='supersunho/palworld-server:1.1.9'`,
`DATA_PRESENT='yes'`, and `TARGET_IMAGE='supersunho/palworld-server:1.1.10'`.
Container image was `supersunho/palworld-server:1.1.10`, Docker health
`healthy`, and REST `/v1/api/info` returned HTTP `200`.

### 3. App backup and restore on 1.1.10

The published `1.1.10` image predates the `palworld-backup create`
subcommand, so the rehearsal invoked the image's internal backup manager
directly inside the running container:

```bash
docker exec -u steam palworld-server python3 -c 'import asyncio, json; from src.config_loader import get_config; from src.backup.backup_manager import EnhancedBackupManager; r = asyncio.run(EnhancedBackupManager(get_config()).create_backup(name="rehearsal", backup_type="manual")); print(json.dumps({k: r.get(k) for k in ("success","filename","size_bytes","duration_seconds","error")}))'
```

Result: exit code `0`, manager duration `0.15 s`; archive
`rehearsal_20261215_160141.tar.gz` (9,139 bytes, mode `0600`) was created in
the mounted `palworld_backups` directory (mode `0700`). The archive contained
96 members under `Config/` and `SaveGames/`, including two
`PalWorldSettings.ini` members. In both, `AdminPassword` and `ServerPassword`
were replaced with `"__MASKED_PASSWORD__"`; no plaintext passwords were
present.

The server was stopped gracefully:

```bash
docker compose --env-file .env.palworld -f docker-compose.yml stop -t 60 palworld-server
```

Exit code `0` in `35 s`. The archive was restored with the published
`palworld-backup restore` CLI in a one-off container using the same env file
and volumes:

```bash
docker compose --env-file .env.palworld -f docker-compose.yml run --rm \
  --no-deps --entrypoint palworld-backup palworld-server \
  restore /home/steam/backups/rehearsal_20261215_160141.tar.gz
```

Result: exit code `0` in `0.23 s` (`Backup restored successfully:
/home/steam/backups/rehearsal_20261215_160141.tar.gz in 0.23s`). The restored
`PalWorldSettings.ini` had mode `0600` and `AdminPassword`/`ServerPassword`
re-injected from the active environment; `__MASKED_PASSWORD__` was absent.
The server was started again with
`docker compose --env-file .env.palworld -f docker-compose.yml up -d`
(exit code `0`), became `healthy` in `46 s`, still ran
`supersunho/palworld-server:1.1.10`, and REST `/v1/api/info` returned HTTP
`200`.

### 4. Rollback to 1.1.9 plus pre-deploy snapshot

Command (from `/tmp/palworld-deploy-rehearsal`):

```bash
BACKUP_ROOT=/tmp/palworld-deploy-rehearsal/backups ./scripts/rollback.sh --yes
```

Result: exit code `0` in `132 s`, rollback ID `20261215T070400Z`. The script
stopped the `1.1.10` container, restored the pre-deploy data snapshot
(`DATA_PRESENT=yes`) from
`/tmp/palworld-deploy-rehearsal/backups/snapshots/20261215T065812Z`, moved the
current data directory aside to
`/tmp/palworld-deploy-rehearsal/palworld_data.rollback-backup.20261215T070400Z`,
restored the snapshot `.env.palworld` with mode `0600` (preserving the current
env as `.env.palworld.rollback-backup.20261215T070400Z`, mode `0600`), and
started `supersunho/palworld-server:1.1.9`. Container image was
`supersunho/palworld-server:1.1.9`, Docker health `healthy`, and REST
`/v1/api/info` returned HTTP `200`. Rollback state was written to
`/tmp/palworld-deploy-rehearsal/backups/state/last-rollback.env` (mode `0600`)
with keys `ROLLBACK_ID`, `ROLLBACK_AT`, `DEPLOY_ID`, `PREVIOUS_IMAGE`,
`RESTORED_IMAGE`, `ROLLED_BACK_FROM_IMAGE`, `SNAPSHOT_DIR`, `DATA_PRESENT`,
`DATA_DIR`, `DATA_BACKUP_PATH`, `ENV_FILE`, `ENV_BACKUP_PATH`, and
`DEPLOY_STATE_FILE`; it recorded
`RESTORED_IMAGE='supersunho/palworld-server:1.1.9'` and
`ROLLED_BACK_FROM_IMAGE='supersunho/palworld-server:1.1.10'`.

### 5. Cleanup and notes

`docker compose --env-file .env.palworld -f docker-compose.yml down
--remove-orphans` (exit code `0`) removed the `palworld-server` container and
the rehearsal network. `/tmp/palworld-deploy-rehearsal` was removed entirely,
including the copied `.env.palworld`, data directories, backups, snapshots,
and logs. Confirmed: `docker ps -a` has no `palworld-server` or other
palworld container; the repository has no `palworld_data`,
`palworld_backups`, or `palworld_logs` directories; `git status` shows only
the `.sense/` session directory and this `docs/deployment.md` change; the
repository `.env.palworld` is unchanged (mode `0600`). The pulled public
images `supersunho/palworld-server:1.1.9` and `:1.1.10` were left in local
Docker.

Caveats:

- The published `1.1.10` image lacks `palworld-backup create`; the rehearsal
  used the internal backup manager. `create` remains a next-patch source
  feature and is not a prerequisite for deploying `1.1.10`.
- Rollback restored both the previous image and the host pre-deploy snapshot;
  it did not restore from the app-level backup archive (that path was
  verified separately with `palworld-backup restore`).
- Discord notifications remained enabled (`DISCORD_ENABLED=true`); real
  start/stop/backup notifications were sent to the configured webhook during
  the rehearsal.
- Timings include network/SteamCMD and FEX startup variance; the first
  `1.1.9` start performed the ~4.9 GB SteamCMD download while the `1.1.10`
  upgrade reused the existing server data.
