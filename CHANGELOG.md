# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.11] - 2026-12-15

### Added
- `palworld-backup create [--name <prefix>]` one-shot manual backup CLI with password masking and `0700`/`0600` permissions (included in the published `1.1.11` image; the `1.1.10` image predates it).
- `scripts/deploy.sh` host deploy script with preflight checks, image digest verification, graceful stop, pre-deploy snapshot of `palworld_data` and `.env.palworld`, health/REST verification, and a secret-free summary.
- `scripts/rollback.sh` host rollback script that restores the previous image and pre-deploy snapshot, preserves current data/env aside, verifies health/REST, and records rollback state.
- `docs/deployment.md` operator runbook covering local and remote SSH deployment, snapshots, rollback, secrets and permissions, Discord notifications, troubleshooting, and the `1.1.10` rehearsal.
- Compose image override via `${PALWORLD_IMAGE:-supersunho/palworld-server:1.1.11}` so the image tag can be selected without editing `docker-compose.yml`.

### Changed
- Added `stop_grace_period: 60s` to `docker-compose.yml` for graceful shutdown before Docker forces termination.

## [1.1.10] - 2026-12-15

### Added
- `palworld-backup restore <file>` CLI with archive validation, rollback support, and current-password injection on restore.
- `DISABLE_GENERATE_SETTINGS` support to preserve manual `PalWorldSettings.ini` edits across restarts (PR #26).

### Changed
- `CHECK_VERSION_UPDATE` now performs read-only detection and notification while the server runs; `UPDATE_ON_START` applies available updates at the next server start.
- `SERVER_PORT` is passed to `PalServer.sh` as `-port`; `MAX_PLAYERS` is the single source for `ServerPlayerMaxNum` (`SERVER_PLAYER_MAX_NUM` is retired).
- Health monitoring is alert-only; automatic recovery stubs were removed.
- Backup scheduling uses a single manager scheduler with interval mode by default; calendar mode is opt-in via `BACKUP_SCHEDULE_TYPE` and `BACKUP_SCHEDULE_TIME`.
- Removed unfinished local Admin UI work (never merged).
- Updated dependencies, removed `aiohttp-prometheus-exporter` and `discord-webhook`, and packaged `config/default.yaml` in the wheel.
- Removed the obsolete Compose `version` key and orphaned Prometheus/Grafana files (`.env.grafana.example`, `docker/prometheus/`, `docker/grafana/`).
- Tightened static gates and CI (single pytest run, Python 3.11/3.12 matrix, mypy/black/flake8 gates) and verified the Palworld 1.0 → 1.1 upgrade path on ARM64 Docker.

### Fixed
- Graceful shutdown ordering (`SIGTERM`/`__aexit__` stops the server before cleanup), stop state machine, and replacement of `SIGHUP` reload with safe deferred config reload.
- SteamCMD command timeouts and process-group handling; exact `0x6` recovery classifier with one metadata reset/retry per manager lifetime, collision-safe recovery snapshots, and deferred fallback.
- Idle pause guard for unknown player counts and player-count safety checks; RCON reachability probe and backoff cap; metrics collection off the event loop.
- Config validation, INI newline escaping, and `DISABLE_GENERATE_SETTINGS` behavior.
- Backup password masking, `0700`/`0600` permissions, rollback-safe restore, and removal of the duplicate supervisor backup scheduler.

### Security
- Pinned the base image by tag and digest in both build stages, pinned `rcon-cli` 1.7.7 with SHA-256 verification (1.10.0 hangs against Palworld 1.0.5; 1.7.7 keeps RCON and the healthcheck healthy), removed passwordless `steam` sudo, kept `/app` root-owned, and passed a minimal environment to the game-server child process.
- Masked `AdminPassword` and `ServerPassword` in backup archives and injected current passwords only during restore.

## [1.1.9] - 2026-09-08

### Added
- Transactional recovery for SteamCMD app state `0x6`: exact classifier, one metadata-reset retry per manager lifetime, collision-safe snapshots under `.steamcmd-recovery/`, `ServerDownloadResult` outcome contract, and deferred-update fallback.
- Calendar-based backup schedules (`daily`, `weekly`, `monthly`) with deduplication and interval alignment; restore method with archive validation, path-traversal/link defense, and rollback recovery.
- RCON reachability probing with capped retry backoff; idle SIGSTOP verification and safety-abort notifications; configurable startup grace with fast-fail.
- Helm improvements: query port sync and `QUERY_PORT` injection, single-replica guard, persistence-disabled `emptyDir` fallback, admin password preservation on upgrade, Service DNS/endpoint tests, and monitoring port wiring.
- Beta prerelease builds with promote-to-stable workflow, tiered semver changelog, ARM64 Docker/FEX runtime verification harness, and expanded test coverage.

### Changed
- Startup always runs SteamCMD to check for updates instead of skipping when server files exist.
- Config reload is atomic with snapshot rollback; validation is stricter and type conversion uses declared field types; hot-reload re-reads YAML from disk.
- Metrics collection runs off the event loop; health checks notify status and back off after supervisor failures; healthcheck respects REST/RCON enabled flags and passes the RCON password via environment.
- Backup creation saves the world before archiving, stages snapshots on `backup_dir` with `/tmp` fallback, and uses rollback-safe restore transactions.
- Logging and notification hardening: bounded locale fallback recursion, webhook token redaction, capped retry backoff with chained errors, and structured update-check logging.
- Packaging and runtime cleanup: project wheel installed for console scripts, supervisor `ENV_` defaults, query port `27018` exposed, builder `/tmp` cleanup, and scenario isolation/path guards in runtime verification.

### Fixed
- INI string escaping for backslashes and quotes; RCON header-only `ShowPlayers` responses return an empty list; configured query port is always passed.
- `RUN_TOKEN` translation and container teardown/cleanup issues in runtime verification.
- Flake8/black baseline, invalid Ruff configuration removal, Helm template whitespace/NUL handling, and CI coverage/test path fixes.

### Security
- Redacted Discord webhook tokens from error logs and hardened backup restore against path traversal and link attacks.

## [1.1.8] - 2026-07-18

### Fixed
- Added a player-count safety check before idle restart actions.
- Always start `PlayerMonitor` even when Discord notifications are disabled.

## [1.1.7] - 2026-07-18

### Added
- `FORCE_UPDATE` setting and SteamCMD skip-if-files-exist startup path (unless forced).

### Changed
- Removed Prometheus and Grafana services from `docker-compose.yml` and removed their documentation and validation references.
- Updated CI Compose tests for the Grafana-less Compose file.

### Fixed
- Reverted Prometheus `depends_on` condition from `service_healthy` to `service_started`.

## [1.1.6] - 2026-07-18

### Added
- REST API TLS/HTTPS support.
- Helm auto-generated admin password Secret with upgrade preservation, `queryPort` wiring, and updated NOTES.
- Tests for all seven game configuration dataclasses.

### Changed
- Unified dependency injection through `ServiceContainer`; auto-generated config factory via dataclass introspection.
- Converted `SteamCMDManager` and `HealthManager` to async execution.
- Unified line length to 100 across code, tests, and tooling; added pytest markers and Makefile targets.
- Removed build-time `ADMIN_PASSWORD` from the Docker build layer and synced Dockerfile defaults.

### Fixed
- Supervisor config now uses `%(ENV_VAR)s` interpolation, no longer references the missing `supervisor_stdout` listener, and invokes the metrics exporter as a module.
- Corrected `Optional` annotations and missing imports; added start/stop concurrency locking, `_paused` reset/resume retry, module-relative config path, and player count retrieval fixes.
- Updated `.gitignore` for Python caches and ignored `.worktrees`.

### Security
- Removed the hardcoded default admin password from `PalworldSettings`, stopped exposing the RCON password in process arguments, and removed build-time admin credentials from image layers.

## [1.1.5] - 2026-07-16

### Added
- Background periodic version check (`CHECK_VERSION_UPDATE`, initially `AUTO_UPDATE`) with notification-only update detection and Discord `DISCORD_EVENT_UPDATE` notifications.
- Persisted the entire Palworld server directory across container restarts.

### Changed
- Renamed `AUTO_UPDATE` to `CHECK_VERSION_UPDATE`; update checks no longer restart the server automatically.
- Documented update-check settings in README.

### Fixed
- DiscordNotifier attribute error on idle restart notifications (#17).
- Config generation failures now handled gracefully with logging.
- SteamCMD binary corruption detected during warm-up self-update.
- Updated tests for `SteamCMDClient.run_command` tuple return; ignored Compose runtime data directories.

## [1.1.4] - 2026-07-14

### Added
- Environment-file validation script and Compose env-file regression tests.
- `.env.palworld.example` as the canonical Palworld environment example.
- Previous-release tag selection script and tests.

### Changed
- Cleaned repository layout and env files; removed `.devcontainer` and `.vscode` configuration.
- Updated README and Compose configuration for the isolated env file.

### Fixed
- CI previous release tag selection.

## [1.1.3] - 2026-07-12

### Added
- Server management settings (ENABLE_BUILDING_PLAYER_UID_DISPLAY, SHOW_JOIN_LEFT_MESSAGE)
- Stat allocation configuration (ALLOW_ENHANCE_STAT_ATTACK/HEALTH/STAMINA/WEIGHT/WORK_SPEED)
- PvP map display settings, voice chat settings, PvP additional drops
- Respawn penalties configuration
- Guild rejoin cooldown setting
- Item corruption multiplier, monster farm action speed rate
- Player data storage update check interval
- Auto-transfer guild master settings
- Max guilds per frame, building name display cache TTL
- Engine performance configuration (LAN/Net tick rate, frame rate bounds, smooth frame rate)

### Changed
- Refactored imports to use direct module references instead of relative imports
- LifecycleManager now properly creates ProcessManager when not injected
- HealthManager uses LifecycleManager for process state checks

### Fixed
- ServerManager SIGHUP forwarding fixed for hot-reload
- API facade startup order and lifecycle references
- Quoted server commands with shlex and prevented log pipe deadlock

### Security
- Removed insecure deployment defaults from Helm, Compose, and documentation
- Hardened CI/CD workflow inputs

### Infrastructure
- Multi-stage Docker build for reduced image size
- ARM64 FEX emulation support
- Supervisor-based process management
- Prometheus metrics support with aiohttp exporter integration

## [1.1.2] - 2026-07-08

### Added
- Idle restart feature with Discord notification
- Monitoring system with configurable modes (logs, metrics, both)

### Fixed
- Process lifecycle edge cases
- RCON connection handling

## [1.1.1] - 2026-07-01

### Added
- Discord notification system with multi-language support
- Backup system with retention policies
- Enhanced logging with structlog

### Changed
- Configuration system refactored to use env var substitution in default.yaml
- Entrypoint script rewritten for better error handling

## [1.1.0] - 2026-06-15

### Added
- REST API health check with authentication
- Prometheus metrics exporter
- Hot-reload configuration support

### Fixed
- Process management race conditions
- Port validation logic

## [1.0.0] - 2026-06-01

### Added
- Initial Palworld dedicated server management system
- SteamCMD integration for server installation and updates
- RCON client for server command execution
- Basic configuration management
- Docker containerization with supervisor
- ARM64 support via FEX emulation
