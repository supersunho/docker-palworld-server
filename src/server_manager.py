#!/usr/bin/env python3
"""
Palworld server manager - Main orchestrator with API readiness verification
Waits for REST API to be ready before starting monitoring systems
"""

import asyncio
import contextlib
import signal
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import aiohttp

from .clients import SteamCMDManager
from .clients.steamcmd_client import is_state_0x6_failure
from .config_loader import PalworldConfig, get_config
from .container import ServiceContainer
from .logging_setup import get_logger, log_server_event, setup_logging
from .managers import ConfigManager, ProcessManager
from .managers.api_facade import ServerAPIFacade
from .managers.lifecycle_manager import ServerLifecycleManager
from .managers.settings_generator import SettingsGenerator
from .monitoring import MonitoringManager


@dataclass
class ServerDownloadResult:
    """Outcome contract of a SteamCMD download/update attempt (D-02).

    ``success`` records that the operation completed; ``can_start`` records
    that startup may proceed. They are independent (D-03): a terminal update
    that leaves no runnable installation reports ``success=True,
    can_start=False``. ``recovery_attempted`` is True only when the metadata
    reset actually executed (D-12). ``fallback_used`` is True only when
    startup proceeds from a deferred/possibly-older existing installation
    after a failed recovery (D-07/D-08).
    """

    success: bool
    can_start: bool
    was_updated: bool
    recovery_attempted: bool = False
    fallback_used: bool = False


# Console-only warning emitted when startup proceeds from an existing
# installation after a failed SteamCMD recovery (D-08). Exact literal stays
# stable as part of the BOOT-02 acceptance contract.
FALLBACK_WARNING = (
    "UPDATE DEFERRED: SteamCMD recovery failed; "
    "starting existing server build (may be older)"
)


def _is_newer_build(latest: str | None, installed: str | None) -> bool:
    """True only when the latest build id is newer than the installed one."""
    if not latest or not installed:
        return False
    try:
        return int(latest) > int(installed)
    except (TypeError, ValueError):
        return latest != installed


async def wait_for_api_ready(manager, max_wait_time: int = 60, check_interval: int = 2) -> bool:
    """Wait for REST API to become available before starting monitoring"""
    logger = get_logger("palworld.api_readiness")

    api_host = manager.config.rest_api.host
    api_port = manager.config.rest_api.port
    api_tls = manager.config.rest_api.tls_enabled
    admin_password = manager.config.server.admin_password

    logger.info(f"Checking REST API readiness at {api_host}:{api_port}")
    logger.info(f"Maximum wait time: {max_wait_time} seconds")

    start_time = time.time()
    attempt = 0

    _auth_header = aiohttp.encode_basic_auth("admin", admin_password)
    _headers = {"Authorization": _auth_header} if _auth_header else {}
    timeout = aiohttp.ClientTimeout(total=5)

    async with aiohttp.ClientSession(headers=_headers, timeout=timeout) as session:
        while (time.time() - start_time) < max_wait_time:
            attempt += 1
            elapsed = int(time.time() - start_time)

            try:
                scheme = "https" if api_tls else "http"
                test_url = f"{scheme}://{api_host}:{api_port}/v1/api/info"

                async with session.get(test_url) as response:
                    if response.status == 200:
                        logger.info(
                            f"REST API is ready and responding (attempt {attempt}, {elapsed}s elapsed)"
                        )
                        return True
                    elif response.status == 401:
                        logger.info(
                            f"REST API is responding (attempt {attempt}, {elapsed}s elapsed)"
                        )
                        logger.warning("Authentication issue detected, but API is ready")
                        return True
                    else:
                        logger.debug(
                            f"API responding with status {response.status} (attempt {attempt})"
                        )

            except aiohttp.ClientConnectorError as e:
                logger.debug(
                    f"API not ready - connection failed (attempt {attempt}, {elapsed}s): {str(e)[:50]}..."
                )

            except asyncio.TimeoutError:
                logger.debug(f"API not ready - timeout (attempt {attempt}, {elapsed}s)")

            except Exception as e:
                logger.debug(f"API check error (attempt {attempt}, {elapsed}s): {str(e)[:50]}...")

            if attempt % (10 // check_interval) == 0:
                remaining = max_wait_time - elapsed
                logger.info(
                    f"Still waiting for API... ({elapsed}s elapsed, {remaining}s remaining)"
                )

            await asyncio.sleep(check_interval)

    logger.error(
        f"REST API did not become ready within {max_wait_time} seconds (total attempts: {attempt})"
    )
    return False


class PalworldServerManager:
    """Main Palworld server orchestrator with enhanced startup verification"""

    def __init__(
        self, config: Optional[PalworldConfig] = None, container: Optional[ServiceContainer] = None
    ):
        """Initialize server manager with dependency injection container"""
        self.config = config or get_config()
        self.logger = get_logger("palworld.server")

        # Use provided container or create a new one
        self.container = container or ServiceContainer()

        # Register services if not already registered
        self._setup_container_services()

        # Resolve all dependencies from container
        self.lifecycle_manager = self.container.resolve(ServerLifecycleManager)
        self.process_manager = self.container.resolve(ProcessManager)
        self.api_facade = self.container.resolve(ServerAPIFacade)
        self.settings_generator = self.container.resolve(SettingsGenerator)
        self.steamcmd_manager = self.container.resolve(SteamCMDManager)
        self.config_manager = self.container.resolve(ConfigManager)
        self.monitoring_manager = self.container.resolve(MonitoringManager)

        self._backup_manager: Optional[Any] = None
        self._startup_completed = False
        # Serializes the full update/recovery transaction so periodic and
        # startup calls cannot interleave metadata moves or SteamCMD runs.
        self._steamcmd_update_lock = asyncio.Lock()

        # BOOT-04/D-13: one metadata reset + retry per manager-instance
        # lifetime. Consumed at recovery-transaction entry so even a rollback
        # (ok=False) cannot let the next periodic cycle re-run the same reset.
        # NOT reset on successful start.
        self._recovery_used = False

    def _setup_container_services(self):
        """Setup default services in the container if not already registered"""
        if not self.container.has_service(ProcessManager):
            pm = ProcessManager(self.config, self.logger)
            self.container.register(ProcessManager, pm)

        if not self.container.has_service(ServerLifecycleManager):
            # Let LifecycleManager create or accept the ProcessManager
            pm = self.container.resolve(ProcessManager)
            lm = ServerLifecycleManager(self.config, self.logger, pm)
            self.container.register(ServerLifecycleManager, lm)

        if not self.container.has_service(ServerAPIFacade):
            af = ServerAPIFacade(self.config, self.logger)
            self.container.register(ServerAPIFacade, af)

        if not self.container.has_service(SettingsGenerator):
            sg = SettingsGenerator(self.config, self.logger)
            self.container.register(SettingsGenerator, sg)

        if not self.container.has_service(SteamCMDManager):
            sc = SteamCMDManager(self.config.paths.steamcmd_dir, self.logger)
            self.container.register(SteamCMDManager, sc)

        if not self.container.has_service(ConfigManager):
            cm = ConfigManager(self.config, self.logger)
            self.container.register(ConfigManager, cm)

        if not self.container.has_service(MonitoringManager):
            pm = self.container.resolve(ProcessManager)
            af = self.container.resolve(ServerAPIFacade)
            mm = MonitoringManager(self.config, pm, af)
            self.container.register(MonitoringManager, mm)

    async def __aenter__(self):
        """Initialize all components"""
        await self.api_facade.initialize_clients()

        self._ensure_directories()

        if self.config.backup.enabled:
            from .backup.backup_manager import EnhancedBackupManager

            self._backup_manager = EnhancedBackupManager(
                self.config,
                save_world_callback=self.save_world_any,
            )
            await self._backup_manager.start_backup_scheduler()

            if hasattr(self._backup_manager, "add_completion_callback"):
                self._backup_manager.add_completion_callback(
                    self.monitoring_manager.handle_backup_completion
                )

            self.logger.info(
                f"Backup system started with {self.config.backup.interval_seconds}s interval"
            )

        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Cleanup all components.

        The running server is stopped gracefully *before* API clients are
        cleaned up so REST/RCON remain available for announce/save/shutdown.
        """
        if hasattr(self, "monitoring_manager"):
            await self.monitoring_manager.stop_monitoring()

        if self.process_manager.is_server_running():
            await self.stop_server("System shutdown")

        if getattr(self, "_backup_manager", None):
            await self._backup_manager.stop_backup_scheduler()

        config_manager = getattr(self, "config_manager", None)
        if config_manager is not None and hasattr(config_manager, "stop_watching"):
            try:
                await config_manager.stop_watching()
            except Exception as e:
                self.logger.warning(f"Failed to stop config watcher: {e}")

        await self.api_facade.cleanup_clients()

    def _ensure_directories(self) -> None:
        """Create necessary directories for server operation"""
        directories = [
            self.config.paths.server_dir,
            self.config.paths.backup_dir,
            self.config.paths.log_dir,
            self.config.paths.server_dir / "Pal" / "Saved" / "Config" / "LinuxServer",
        ]

        for directory in directories:
            directory.mkdir(parents=True, exist_ok=True)
            self.logger.debug("Directory check/create", path=str(directory))

    async def start_server_with_verification(self) -> bool:
        """Start Palworld server and wait for full readiness"""
        success = await self.lifecycle_manager.start()
        if not success:
            self.logger.error("Failed to start server process")
            await self.monitoring_manager.handle_error("Failed to start Palworld server")
            return False

        self.logger.info("Server process started, verifying startup...")

        # Use the lifecycle manager's verify method
        process_stable = await self.lifecycle_manager.verify_startup()
        if not process_stable:
            self.logger.error("Server process is not stable")
            await self.monitoring_manager.handle_error("Server process unstable after startup")
            return False

        if self.config.rest_api.enabled:
            self.logger.info("Waiting for REST API to become ready...")
            api_ready = await wait_for_api_ready(self, max_wait_time=60, check_interval=2)

            if api_ready:
                self.logger.info("REST API is ready")
            else:
                self.logger.warning(
                    "REST API not ready within timeout, starting with limited monitoring"
                )
                await self.monitoring_manager.handle_error(
                    "REST API failed to become ready within timeout"
                )

        self.logger.info("Starting monitoring systems...")
        try:
            await self.monitoring_manager.start_monitoring()
            self.logger.info("Monitoring systems started successfully")
        except Exception as e:
            self.logger.error(f"Failed to start monitoring systems: {e}")
            await self.monitoring_manager.handle_error(f"Failed to start monitoring: {str(e)}")

        self._startup_completed = True
        return True

    def _build_update_commands(self) -> list[str]:
        """Construct the SteamCMD update command for the configured app.

        Identical whether or not FORCE_UPDATE is enabled -- force only changes
        logging. Recovery retries reuse this exact command.
        """
        commands = [
            "+force_install_dir",
            str(self.config.paths.server_dir),
            "+login",
            "anonymous",
            "+app_update",
            str(self.config.steamcmd.app_id),
        ]
        if self.config.steamcmd.validate:
            commands.append("validate")
        commands.append("+quit")
        return commands

    def _steamcmd_recovery_targets(self) -> list[Path]:
        """Allowed SteamCMD metadata targets for the configured app.

        Only the app manifest and the per-app ``downloading``/``temp``
        entries may be moved by recovery. All paths derive from the
        configured server directory and numeric app id.
        """
        server_dir = self.config.paths.server_dir
        app = str(self.config.steamcmd.app_id)
        return [
            server_dir / "steamapps" / f"appmanifest_{app}.acf",
            server_dir / "steamapps" / "downloading" / app,
            server_dir / "steamapps" / "temp" / app,
        ]

    def _recover_steamcmd_metadata(
        self,
    ) -> tuple[bool, Optional[Path], list[Path], Optional[str]]:
        """Move allowed SteamCMD metadata into a retained recovery snapshot.

        Returns (ok, snapshot, moved_paths, failure_reason).

        - Rejects symlinked targets and any symlinked parent entry below the
          server directory.
        - Preserves each target's original relative path beneath the snapshot
          so equal basenames cannot collide.
        - On a mid-transaction move failure, rolls back earlier moves using
          the recorded (original, snapshot) mapping and returns ``ok=False``.
        - Never deletes the snapshot automatically.
        """
        server_dir = self.config.paths.server_dir
        targets = [
            t for t in self._steamcmd_recovery_targets() if t.exists() or t.is_symlink()
        ]
        if not targets:
            return True, None, [], None

        for target in targets:
            # Reject symlinks for the target itself and every parent below
            # the configured server directory (the root may be a bind mount).
            if target.is_symlink():
                return False, None, [], f"refusing symlinked target: {target}"
            # Containment guard: every target must live beneath the
            # configured server directory (REC-03 path derivation).
            try:
                target.relative_to(server_dir)
            except ValueError:
                return False, None, [], f"target outside server dir: {target}"
            parent = target.parent
            while parent != server_dir:
                if parent.is_symlink():
                    return False, None, [], f"refusing symlinked parent: {parent}"
                parent = parent.parent

        # Reject a pre-existing symlinked recovery root: snapshot.mkdir() and
        # target.rename() would follow it out of the configured server
        # directory, moving metadata outside the root (REC-03 containment).
        recovery_root = server_dir / ".steamcmd-recovery"
        if recovery_root.is_symlink():
            return False, None, [], f"refusing symlinked recovery root: {recovery_root}"

        base_timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        # Create the snapshot directory exclusively so a pre-existing or
        # colliding app-<id>-<timestamp> entry can never be reused/merged,
        # guaranteeing a unique retained snapshot (REC-02). On collision,
        # retry with a counter suffix a bounded number of times.
        snapshot = recovery_root / f"app-{self.config.steamcmd.app_id}-{base_timestamp}"
        for attempt in range(100):
            try:
                snapshot.mkdir(parents=True, exist_ok=False)
                break
            except FileExistsError:
                snapshot = recovery_root / f"app-{self.config.steamcmd.app_id}-{base_timestamp}-{attempt + 1}"
            except OSError as exc:
                return False, None, [], f"snapshot creation failed: {exc}"
        else:
            return False, None, [], "snapshot creation failed: could not allocate a unique snapshot"

        moved: list[tuple[Path, Path]] = []
        try:
            for target in targets:
                destination = snapshot / target.relative_to(server_dir)
                destination.parent.mkdir(parents=True, exist_ok=True)
                target.rename(destination)
                moved.append((target, destination))
        except OSError as exc:
            # Roll back earlier moves in reverse order to their exact
            # original locations, then report failure -- no retry.
            rollback_failures: list[str] = []
            for original, destination in reversed(moved):
                try:
                    destination.rename(original)
                except OSError as rb_exc:
                    rollback_failures.append(f"{destination} -> {original}: {rb_exc}")
            reason = f"metadata move failed: {exc}"
            if rollback_failures:
                reason += "; rollback incomplete: " + "; ".join(rollback_failures)
            return False, None, [o for o, _ in moved], reason

        return True, snapshot, [o for o, _ in moved], None

    def _has_valid_server_executable(self) -> bool:
        """True when a runnable existing installation is available (D-06).

        The PalServer.sh entry must exist as a regular file and carry an
        executable bit. Used to decide whether a startup may fall back to a
        deferred/possibly-older install after a failed recovery rather than
        failing fatally (D-07/D-08).
        """
        path = self.config.paths.server_dir / "PalServer.sh"
        return path.is_file() and bool(path.stat().st_mode & 0o111)

    async def _fallback_or_fatal(self, recovery_attempted: bool) -> ServerDownloadResult:
        """Decide startup after a failed recovery (BOOT-02/BOOT-04).

        Shared by the retry-failure path (a reset did run this transaction,
        ``recovery_attempted=True``) and the already-exhausted-gate path (no
        reset ran this call, ``recovery_attempted=False``). Fall back to an
        existing runnable build with a deferred-update warning, otherwise fail
        fatally (success=True, can_start=False per D-03).
        """
        if self._has_valid_server_executable():
            print(FALLBACK_WARNING)
            log_server_event(self.logger, "server_fallback", FALLBACK_WARNING)
            return ServerDownloadResult(
                success=True,
                can_start=True,
                was_updated=False,
                recovery_attempted=recovery_attempted,
                fallback_used=True,
            )
        message = "Server file download failed after recovery; no valid executable"
        log_server_event(self.logger, "server_download_fail", message)
        await self.monitoring_manager.handle_error(message)
        return ServerDownloadResult(
            success=True,
            can_start=False,
            was_updated=False,
            recovery_attempted=recovery_attempted,
            fallback_used=False,
        )

    async def download_server_files(self) -> ServerDownloadResult:
        """Download/update Palworld server files via SteamCMD.
        Always runs SteamCMD to check for and apply updates, even when
        server files already exist on disk. Set FORCE_UPDATE=true in
        .env.palworld to force a full re-download when files exist.
        Returns a ServerDownloadResult (D-02). ``success`` records that the
        operation completed; ``can_start`` records whether startup may
        proceed (D-03). ``was_updated`` is True only when SteamCMD actually
        downloaded new files. On the exact Issue #25 state (app id + ``state
        0x6``), moves only the disposable SteamCMD metadata into a retained
        snapshot and runs the same update command exactly once more.
        ``recovery_attempted`` is True only when that reset actually ran
        (D-12). Non-``0x6`` failures keep the previous behavior.
        """
        async with self._steamcmd_update_lock:
            server_exe = self.config.paths.server_dir / "PalServer.sh"
            should_force = self.config.steamcmd.force_update
            if server_exe.exists() and not should_force:
                log_server_event(
                    self.logger,
                    "server_update_check",
                    "Server files exist, checking for updates via SteamCMD...",
                )
            elif server_exe.exists() and should_force:
                log_server_event(
                    self.logger,
                    "server_download_force",
                    "Forcing full re-download of server files...",
                )
            log_server_event(
                self.logger, "server_download_start", "Starting Palworld server file download"
            )
            commands = self._build_update_commands()
            success, output_lines = await self.steamcmd_manager.run_command(
                commands, timeout=1800
            )
            if success:
                was_updated = True
                for line in output_lines:
                    if "already up to date" in line.lower():
                        was_updated = False
                        break
                log_server_event(
                    self.logger,
                    "server_download_complete",
                    "Server file download completed",
                )
                return ServerDownloadResult(
                    success=True, can_start=True, was_updated=was_updated
                )

            # Initial command failed. Exact Issue #25 recovery applies only to
            # the exact app + state 0x6 marker; any other failure preserves
            # the previous behavior.
            if is_state_0x6_failure(output_lines, self.config.steamcmd.app_id):
                if not self._recovery_used:
                    # Consume the instance's one reset/retry at transaction
                    # entry (BOOT-04/D-13): even a rollback (ok=False) must
                    # not let the next periodic cycle re-run the same reset.
                    self._recovery_used = True
                    ok, snapshot, moved_paths, failure_reason = self._recover_steamcmd_metadata()
                    log_server_event(
                        self.logger,
                        "steamcmd_recovery",
                        "SteamCMD state 0x6 metadata recovery attempted",
                        app_id=self.config.steamcmd.app_id,
                        snapshot_path=str(snapshot) if snapshot else None,
                        moved_paths=[str(p) for p in moved_paths],
                        recovery_ok=ok,
                        failure_reason=failure_reason,
                    )
                    if not ok:
                        # Incomplete transaction -- never retry, reset never
                        # ran (D-12: recovery_attempted=False).
                        log_server_event(
                            self.logger,
                            "server_download_fail",
                            "Server file download failed (recovery rolled back)",
                        )
                        await self.monitoring_manager.handle_error(
                            "Server file download failed (recovery rolled back)"
                        )
                        return ServerDownloadResult(
                            success=False,
                            can_start=False,
                            was_updated=False,
                            recovery_attempted=False,
                        )
                    # Reset succeeded: run the exact same command exactly once
                    # more.
                    retry_success, retry_output = await self.steamcmd_manager.run_command(
                        commands, timeout=1800
                    )
                    log_server_event(
                        self.logger,
                        "steamcmd_recovery_retry",
                        "SteamCMD retry after metadata recovery",
                        app_id=self.config.steamcmd.app_id,
                        snapshot_path=str(snapshot) if snapshot else None,
                        retry_success=retry_success,
                    )
                    if retry_success:
                        was_updated = True
                        for line in retry_output:
                            if "already up to date" in line.lower():
                                was_updated = False
                                break
                        log_server_event(
                            self.logger,
                            "server_download_complete",
                            "Server file download completed after recovery",
                        )
                        return ServerDownloadResult(
                            success=True,
                            can_start=True,
                            was_updated=was_updated,
                            recovery_attempted=True,
                        )
                    # Reset executed but the identical retry also failed
                    # (D-02). A reset did run this transaction, so
                    # recovery_attempted=True (D-12).
                    return await self._fallback_or_fatal(True)
                # Instance already consumed its one reset/retry: skip reset and
                # retry, go straight to the fallback/fatal decision (BOOT-04).
                # No reset ran this call -> recovery_attempted=False (D-12).
                return await self._fallback_or_fatal(False)

            log_server_event(self.logger, "server_download_fail", "Server file download failed")
            await self.monitoring_manager.handle_error("Server file download failed")
            return ServerDownloadResult(
                success=False,
                can_start=False,
                was_updated=False,
                recovery_attempted=False,
            )

    async def check_update_available(self) -> tuple[bool, Optional[str], Optional[str]]:
        """Read-only update check for the running server.

        Compares the installed build id from the local appmanifest with the
        latest public build id reported by SteamCMD ``app_info_print``.
        Never downloads files or modifies the live installation. Returns
        ``(update_available, installed_build_id, latest_build_id)``.
        """
        app_id = self.config.steamcmd.app_id
        manifest_path = (
            self.config.paths.server_dir / "steamapps" / f"appmanifest_{app_id}.acf"
        )
        installed = self.steamcmd_manager.read_installed_build_id(manifest_path)
        if installed is None:
            log_server_event(
                self.logger,
                "update_check_unavailable",
                "Installed build id unavailable; skipping update check",
                app_id=app_id,
                manifest_path=str(manifest_path),
            )
            return False, None, None

        latest = await self.steamcmd_manager.fetch_latest_build_id(app_id)
        if latest is None:
            log_server_event(
                self.logger,
                "update_check_unavailable",
                "Latest build id unavailable; skipping update check",
                app_id=app_id,
                installed_build=installed,
            )
            return False, installed, None

        if _is_newer_build(latest, installed):
            return True, installed, latest
        return False, installed, latest

    def is_server_running(self) -> bool:
        """Check if server is currently running"""
        return self.process_manager.is_server_running()

    async def start_server(self) -> bool:
        """Start Palworld server"""
        success = await self.process_manager.start_server()

        if not success:
            asyncio.create_task(
                self.monitoring_manager.handle_error("Failed to start Palworld server")
            )

        return success

    async def stop_server(self, message: str = "Server is shutting down") -> bool:
        """Stop Palworld server gracefully"""
        return await self.process_manager.stop_server(message, self.api_facade.get_api_client())

    def get_server_status(self) -> dict:
        """Get detailed server process status"""
        return self.lifecycle_manager.get_server_status()

    def generate_server_settings(self) -> bool:
        """Generate server settings file"""
        try:
            self.settings_generator.generate_server_settings()
            success = self.settings_generator.write_server_settings()
            return success
        except Exception as e:
            self.logger.error(f"Failed to generate server settings: {e}")
            return False

    def generate_engine_settings(self) -> bool:
        """Generate engine settings file"""
        try:
            self.settings_generator.generate_engine_settings()
            success = self.settings_generator.write_engine_settings()
            return success
        except Exception as e:
            self.logger.error(f"Failed to generate engine settings: {e}")
            return False

    async def get_server_info_any(self):
        """Get server info using available API"""
        return await self.api_facade.get_server_info()

    async def announce_message_any(self, message: str) -> bool:
        """Announce message using available API"""
        return await self.api_facade.announce(message)

    async def save_world_any(self) -> bool:
        """Save world using available API"""
        return await self.api_facade.save_world()

    async def api_get_server_info(self):
        """Get server information via REST API"""
        return await self.api_facade.get_server_info()

    async def api_get_players(self):
        """Get online player list via REST API"""
        return await self.api_facade.get_players()

    async def api_get_server_settings(self):
        """Get server settings via REST API"""
        return await self.api_facade.get_server_settings()

    async def api_get_server_metrics(self):
        """Get server metrics via REST API"""
        return await self.api_facade.api_get_server_metrics()

    async def api_announce_message(self, message: str) -> bool:
        """Announce message to all players via REST API"""
        return await self.api_facade.announce(message)

    async def api_kick_player(self, player_uid: str, message: str = "") -> bool:
        """Kick player from server via REST API"""
        return await self.api_facade.kick_player(player_uid, message)

    async def api_ban_player(self, player_uid: str, message: str = "") -> bool:
        """Ban player from server via REST API"""
        return await self.api_facade.ban_player(player_uid, message)

    async def api_unban_player(self, player_uid: str) -> bool:
        """Unban player from server via REST API"""
        return await self.api_facade.unban_player(player_uid)

    async def api_save_world(self) -> bool:
        """Save world data via REST API"""
        return await self.api_facade.save_world()

    async def api_shutdown_server(
        self, waittime: int = 1, message: str = "Server shutdown"
    ) -> bool:
        """Shutdown server gracefully via REST API"""
        return await self.api_facade.shutdown_server(waittime, message)

    def get_api_manager(self) -> ServerAPIFacade:
        """Get API facade for direct API access"""
        return self.api_facade

    def get_process_manager(self) -> ProcessManager:
        """Get process manager for direct process control"""
        return self.process_manager

    def get_config_manager(self) -> ConfigManager:
        """Get config manager for direct configuration control"""
        return self.config_manager

    def get_steamcmd_manager(self) -> SteamCMDManager:
        """Get SteamCMD manager for direct SteamCMD operations"""
        return self.steamcmd_manager

    def get_monitoring_manager(self) -> MonitoringManager:
        """Get monitoring manager for direct monitoring control"""
        return self.monitoring_manager

    def get_overall_status(self) -> dict:
        """Get comprehensive server status including startup state"""
        server_status = self.get_server_status()
        monitoring_status = self.monitoring_manager.get_monitoring_status()

        status = {
            "server": server_status,
            "monitoring": monitoring_status,
            "startup_completed": self._startup_completed,
            "backup_enabled": self.config.backup.enabled,
            "api_enabled": self.config.rest_api.enabled,
            "rcon_enabled": self.config.rcon.enabled,
            "discord_enabled": self.config.discord.enabled,
            "server_name": self.config.server.name,
            "max_players": self.config.server.max_players,
            "language": self.config.language,
        }

        if self._backup_manager:
            try:
                backup_stats = self._backup_manager.get_backup_statistics()
                status["backup_stats"] = backup_stats
            except Exception as e:
                status["backup_error"] = str(e)

        return status

    def is_startup_completed(self) -> bool:
        """Check if full server startup process is completed"""
        return self._startup_completed


def _install_shutdown_signal_handlers(loop, shutdown_event):
    """Install SIGTERM/SIGINT handlers for graceful shutdown.

    The signal handler only records the request; the running coroutine
    performs the announce/save/REST shutdown and process wait in order.
    """
    installed = []

    def _request_shutdown(sig):
        if not shutdown_event.is_set():
            print(f"Received {sig.name}; initiating graceful shutdown...")
            shutdown_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _request_shutdown, sig)
            installed.append(sig)
        except (NotImplementedError, RuntimeError):
            continue
    return installed


def _remove_shutdown_signal_handlers(loop, installed_signals):
    """Remove shutdown signal handlers installed on the event loop."""
    for sig in installed_signals:
        try:
            loop.remove_signal_handler(sig)
        except (NotImplementedError, RuntimeError):
            pass


async def _run_manager(config, shutdown_event):
    """Run the server manager until it stops or shutdown is requested."""
    async with PalworldServerManager(config) as manager:
        if config.steamcmd.update_on_start:
            print("Downloading/updating server files...")
            result = await manager.download_server_files()
            if not result.can_start:
                print("Server file download failed")
                return 1

        if shutdown_event.is_set():
            print("Shutdown requested; exiting before server start")
            return 0

        print("Generating server settings...")
        if not manager.generate_server_settings():
            print("Server settings generation failed")
            return 1
        if not manager.generate_engine_settings():
            print("Engine settings generation failed")
            return 1

        print("Starting Palworld server...")
        startup_success = await manager.start_server_with_verification()

        if startup_success:
            print("Palworld server started successfully!")

            status = manager.get_overall_status()
            print(f"Monitoring active: {status['monitoring']['monitoring_active']}")
            print(f"Startup completed: {status['startup_completed']}")

            # Start config file watching for in-process regeneration
            config_hot_reload = manager.config.monitoring.mode in ("logs", "prometheus", "both")
            if config_hot_reload:

                async def on_config_change():
                    """Callback when config files have been regenerated.

                    ConfigManager has already validated and atomically replaced
                    the INI files in-process. PalServer cannot safely reload INI
                    via a signal, so the change applies on the next restart.
                    """
                    log_server_event(
                        manager.logger,
                        "config_reload_deferred",
                        "Configuration files regenerated in-process; "
                        "changes apply on next server restart",
                    )

                await manager.config_manager.start_watching(
                    check_interval=30, on_change=on_config_change
                )
                print("Config hot-reload watcher started (30s polling)")

            update_check_task: Optional[asyncio.Task] = None
            try:
                # Start update-check background task if enabled
                if manager.config.steamcmd.check_version_update:

                    async def _check_update_loop():
                        """Periodically check for a newer build and notify only.

                        Read-only while the server runs: never downloads or
                        modifies live install files. UPDATE_ON_START applies
                        the update on the next server start.
                        """
                        check_interval = 6 * 3600  # Every 6 hours
                        await asyncio.sleep(5 * 60)  # Initial delay: wait 5 min after startup
                        while True:
                            try:
                                if not manager.is_server_running():
                                    await asyncio.sleep(check_interval)
                                    continue

                                log_server_event(
                                    manager.logger,
                                    "update_check",
                                    "Periodic update check started",
                                )
                                update_available, current_build, latest_build = (
                                    await manager.check_update_available()
                                )
                                if update_available:
                                    log_server_event(
                                        manager.logger,
                                        "update_available",
                                        "Palworld update detected",
                                        current_build=current_build,
                                        latest_build=latest_build,
                                    )
                                    # Notify in-game via RCON
                                    await manager.announce_message_any(
                                        "A new Palworld update is available. "
                                        "It will be applied on next server restart."
                                    )
                                    # Notify via Discord
                                    discord = (
                                        manager.get_monitoring_manager().event_dispatcher.discord_notifier
                                    )
                                    if discord and discord.enabled:
                                        async with discord as notifier:
                                            await notifier.notify_update_available(
                                                current_version=current_build or "current",
                                                new_version=latest_build or "new",
                                                language=manager.config.language,
                                            )
                                else:
                                    log_server_event(
                                        manager.logger,
                                        "update_noop",
                                        "Server files are up to date",
                                    )
                            except Exception as e:
                                log_server_event(
                                    manager.logger,
                                    "update_check_fail",
                                    f"Periodic version check failed: {e}",
                                )
                            await asyncio.sleep(check_interval)

                    update_check_task = asyncio.create_task(_check_update_loop())

                print("Server operational. Monitoring in progress...")

                _last_status_time = 0

                if shutdown_event.is_set():
                    print("Received shutdown signal...")
                    await manager.stop_server("Server shutdown requested")

                while manager.is_server_running() and not shutdown_event.is_set():
                    try:
                        await asyncio.wait_for(shutdown_event.wait(), timeout=60)
                    except asyncio.TimeoutError:
                        pass

                    if shutdown_event.is_set():
                        print("Received shutdown signal...")
                        await manager.stop_server("Server shutdown requested")
                        break

                    monitoring_status = manager.get_monitoring_manager().get_monitoring_status()
                    current_players = monitoring_status.get("player_count", 0)
                    current_time = time.time()

                    if _last_status_time == 0:
                        _last_status_time = current_time

                    if (current_time - _last_status_time) >= 300:
                        print(f"Server operational - Players: {current_players}")
                        _last_status_time = current_time

            except KeyboardInterrupt:
                print("Received shutdown signal...")
                await manager.stop_server("Server shutdown requested")
            finally:
                if update_check_task is not None and not update_check_task.done():
                    update_check_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await update_check_task
        else:
            print("Failed to start Palworld server")
            return 1

    print("Palworld server manager stopped")
    return 0


async def _async_main():
    """Main production server function with API readiness verification"""
    config = get_config()
    setup_logging(
        log_level=config.monitoring.log_level,
        log_format_style=config.monitoring.log_format_style,
        log_dir=config.paths.log_dir,
        enable_console=True,
        enable_file=True,
    )
    print("Starting Palworld Dedicated Server")
    print(f"   Server: {config.server.name}")
    print(f"   Port: {config.server.port}")
    print(f"   Max Players: {config.server.max_players}")

    loop = asyncio.get_running_loop()
    shutdown_event = asyncio.Event()
    installed_signals = _install_shutdown_signal_handlers(loop, shutdown_event)
    try:
        return await _run_manager(config, shutdown_event)
    finally:
        _remove_shutdown_signal_handlers(loop, installed_signals)


def main():
    """Sync entry point for console_scripts: wraps the async main."""
    return asyncio.run(_async_main())


if __name__ == "__main__":
    import sys

    exit_code = asyncio.run(_async_main())
    sys.exit(exit_code)
