#!/usr/bin/env python3
"""
Idle-based server auto-restart/pause manager
Restarts or pauses (SIGSTOP/SIGCONT) the server if no players
are online for a configurable duration.
"""

import asyncio
import os
import time
from typing import Optional
from dataclasses import dataclass

from ..config_loader import PalworldConfig
from ..logging_setup import get_logger, log_server_event
from ..notifications import get_discord_notifier, NotificationLevel


@dataclass
class IdleRestartStats:
    """Idle restart statistics"""

    total_restarts: int = 0
    total_pauses: int = 0
    total_resumes: int = 0
    last_restart_time: Optional[float] = None
    last_pause_time: Optional[float] = None
    current_idle_duration: float = 0.0
    longest_idle_duration: float = 0.0


class IdleRestartManager:
    """
    Monitors player activity and automatically restarts or pauses
    the server when idle. Integrates with Discord notifications.

    Two modes:
    - 'restart': Full server restart (stop + start, ~120s)
    - 'pause':   SIGSTOP/SIGCONT freeze (~0.1s resume)
    """

    def __init__(self, config: PalworldConfig, player_monitor, process_manager, api_manager=None):
        """Initialize idle restart manager with configuration"""
        self.config = config
        self.player_monitor = player_monitor
        self.process_manager = process_manager
        self.api_manager = api_manager
        self.logger = get_logger("palworld.idle_restart")

        idle_config = getattr(config.monitoring, "idle_restart", None)
        if idle_config:
            self.enabled = idle_config.enabled
            try:
                self.idle_minutes = (
                    int(idle_config.idle_minutes) if hasattr(idle_config, "idle_minutes") else 30
                )
            except (TypeError, ValueError):
                self.idle_minutes = 30
            self.mode = getattr(idle_config, "mode", "restart")
        else:
            self.enabled = True
            self.idle_minutes = 30
            self.mode = "restart"

        self.discord_notify = config.discord.events.get("idle_restart", True)
        self.idle_seconds = self.idle_minutes * 60
        self.check_interval = 30

        self._idle_start: Optional[float] = None
        self._running = False
        self._monitoring_task: Optional[asyncio.Task] = None
        self._paused = False
        self._pause_start_time: Optional[float] = None
        self.stats = IdleRestartStats()

        if self.enabled:
            log_server_event(
                self.logger,
                "idle_restart_init",
                "Idle restart manager initialized",
                idle_minutes=self.idle_minutes,
                mode=self.mode,
                discord_enabled=self.discord_notify,
            )
        else:
            self.logger.info("Idle restart manager disabled by configuration")

    async def start_monitoring(self) -> None:
        """Start idle monitoring loop"""
        if not self.enabled:
            self.logger.warning("Idle restart monitoring is disabled")
            return

        if self._running:
            self.logger.warning("Idle restart monitoring already running")
            return

        self._running = True
        self._monitoring_task = asyncio.create_task(self._monitoring_loop())

        log_server_event(
            self.logger,
            "idle_monitoring_start",
            f"Idle monitoring started (threshold: {self.idle_minutes} min, mode: {self.mode})",
        )

    async def stop_monitoring(self) -> None:
        """Stop idle monitoring loop"""
        if not self._running:
            return

        self._running = False

        if self._monitoring_task:
            self._monitoring_task.cancel()
            try:
                await self._monitoring_task
            except asyncio.CancelledError:
                pass

        log_server_event(self.logger, "idle_monitoring_stop", "Idle monitoring stopped")

    async def _monitoring_loop(self) -> None:
        """Main monitoring loop for idle detection"""
        while self._running:
            try:
                await self._check_idle_status()
                await asyncio.sleep(self.check_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error("Idle monitoring loop error", error=str(e))
                await asyncio.sleep(10)

    async def _check_idle_status(self) -> None:
        """Check current idle status and trigger action if needed"""
        if not self.process_manager.is_server_running():
            if self._idle_start is not None:
                self.logger.debug("Server not running, resetting idle timer")
                self._idle_start = None
            if self._paused:
                self.logger.debug("Server not running, resetting paused state")
                self._paused = False
                self._pause_start_time = None
            return

        current_player_count = self.player_monitor.get_current_player_count()
        current_time = time.time()

        if not self.player_monitor.is_player_count_known():
            self.logger.warning(
                "Player count unknown — resetting idle timer to avoid unsafe action"
            )
            self._idle_start = None
            if self._paused:
                # A paused (SIGSTOPped) server cannot answer REST/RCON probes,
                # so its player count is always unknown. Still evaluate the
                # paused state so the max-pause guard can restart/resume it
                # instead of leaving the server frozen forever.
                await self._handle_paused_state(current_time)
            return

        if current_player_count == 0:
            await self._handle_zero_players(current_time)
        else:
            await self._handle_active_players(current_player_count)

    async def _handle_zero_players(self, current_time: float) -> None:
        """Handle server state when no players are online"""
        # If currently paused, check if it's time to do a full restart
        if self._paused:
            await self._handle_paused_state(current_time)
            return

        if self._idle_start is None:
            self._idle_start = current_time
            self.logger.info("No players online - idle timer started")
            return

        idle_duration = current_time - self._idle_start
        self.stats.current_idle_duration = idle_duration

        if idle_duration > self.stats.longest_idle_duration:
            self.stats.longest_idle_duration = idle_duration

        minutes_elapsed = int(idle_duration // 60)

        if minutes_elapsed > 0 and minutes_elapsed % 5 == 0:
            remaining_minutes = self.idle_minutes - minutes_elapsed
            if remaining_minutes > 0:
                self.logger.debug(
                    f"Server idle for {minutes_elapsed}m " f"({remaining_minutes}m until action)"
                )

        if idle_duration >= self.idle_seconds:
            await self._trigger_idle_action()

    async def _handle_paused_state(self, current_time: float) -> None:
        """Handle server state when already paused (idle action already taken)"""
        if self._pause_start_time is None:
            self._pause_start_time = current_time

        paused_duration = current_time - self._pause_start_time
        max_pause_hours = 24  # Full restart after 24h of pause (memory leak safety)
        max_pause_seconds = max_pause_hours * 3600

        if paused_duration >= max_pause_seconds:
            self.logger.warning(f"Server paused for {max_pause_hours}h — performing full restart")
            await self._perform_restart()
            self._paused = False
            self._pause_start_time = None

    async def _handle_active_players(self, player_count: int) -> None:
        """Handle server state when players are online"""
        # If paused, resume immediately
        if self._paused:
            self.logger.info("Player detected — resuming server from pause")
            # Retry resume up to 3 times with 30s sleep between attempts
            resume_ok = False
            for attempt in range(3):
                resume_ok = await self.process_manager.resume_server()
                if resume_ok:
                    break
                self.logger.warning(f"Resume attempt {attempt + 1}/3 failed — retrying in 30s")
                await asyncio.sleep(30)

            if resume_ok:
                self._paused = False
                self._pause_start_time = None
                self.stats.total_resumes += 1
                await self._send_discord_notification(
                    "resume", "Player detected — server resumed from pause"
                )
            else:
                self.logger.error("Resume failed after 3 attempts — forcing full restart")
                await self._perform_restart()
                self._paused = False
                self._pause_start_time = None
            return

        # Normal active state — reset idle timer
        if self._idle_start is not None:
            idle_duration = time.time() - self._idle_start
            minutes_idle = int(idle_duration // 60)
            self.logger.info(
                f"Players online ({player_count}) — idle timer reset "
                f"(was idle for {minutes_idle}m)"
            )
            self._idle_start = None
            self.stats.current_idle_duration = 0.0

    async def _trigger_idle_action(self) -> None:
        """Trigger idle action (restart or pause) depending on mode.

        Before acting, re-checks the current player count as a safety
        guard against stale player-monitor state or a player connecting
        between the last idle check and the trigger.
        """
        # Safety check: verify with a fresh API call when possible
        current_count = self.player_monitor.get_current_player_count()
        if current_count == 0 and self.api_manager is not None:
            try:
                players = await asyncio.wait_for(self.api_manager.get_players(), timeout=10)
                if isinstance(players, list):
                    current_count = len(players)
                elif players is None:
                    self.logger.warning(
                        "Player count unknown — REST and RCON both failed during safety check, aborting idle action"
                    )
                    self._idle_start = None
                    self.stats.current_idle_duration = 0.0
                    await self._send_safety_abort_notification(
                        "Player count unknown (REST and RCON both failed)"
                    )
                    return
            except Exception as e:
                self.logger.warning(
                    "Player count unknown — API call failed during safety check, aborting idle action"
                )
                self._idle_start = None
                self.stats.current_idle_duration = 0.0
                await self._send_safety_abort_notification(
                    f"Player count unknown (API call failed: {e})"
                )
                return

        if current_count > 0:
            self.logger.info(
                f"Idle action cancelled — {current_count} player(s) detected "
                f"during safety check"
            )
            self._idle_start = None
            self.stats.current_idle_duration = 0.0
            return

        self.logger.warning(f"Server idle for {self.idle_minutes}m — triggering {self.mode}")

        await self._send_discord_notification(
            self.mode, f"Server idle for {self.idle_minutes}m — triggering {self.mode}"
        )

        try:
            if self.mode == "pause":
                success = await self._perform_pause()
            else:
                success = await self._perform_restart()

            if success:
                if self.mode == "pause":
                    self.stats.total_pauses += 1
                    self.stats.last_pause_time = time.time()
                else:
                    self.stats.total_restarts += 1
                    self.stats.last_restart_time = time.time()

                log_server_event(
                    self.logger,
                    "idle_action_success",
                    f"Idle action ({self.mode}) completed successfully",
                    total_pauses=self.stats.total_pauses,
                    total_restarts=self.stats.total_restarts,
                )
            else:
                log_server_event(
                    self.logger, "idle_action_fail", f"Idle action ({self.mode}) failed"
                )

        except Exception as e:
            self.logger.error(f"Idle action failed: {e}")
        finally:
            self._idle_start = None
            self.stats.current_idle_duration = 0.0

    async def _perform_pause(self) -> bool:
        """Pause the server via SIGSTOP.

        Beyond asking the process manager to send the signal, this method
        performs a lightweight post-check so a recycled PID (where the new
        owner happens to accept SIGSTOP too) cannot silently flip our
        ``_paused`` flag and mislead ``_handle_paused_state``.

        The check reads ``/proc/<pid>/status`` on Linux, which reports the
        kernel task state as ``T (stopped)`` when SIGSTOP has taken effect.
        On non-Linux platforms (or when the file is unreadable) the check
        is skipped and the signal-level success is trusted.
        """
        self.logger.info("Pausing server (SIGSTOP)...")
        signal_ok = await self.process_manager.pause_server()
        if not signal_ok:
            return False

        verified = await self._verify_stopped_state()
        if not verified:
            self.logger.error(
                "SIGSTOP sent but process did not enter stopped state "
                "within the verification window — aborting pause"
            )
            # Best-effort: undo the pause so the server keeps running.
            await self.process_manager.resume_server()
            return False

        self._paused = True
        self._pause_start_time = time.time()
        self.logger.info("Server paused — CPU usage will be 0%")
        return True

    async def _verify_stopped_state(
        self, retries: int = 5, delay_seconds: float = 0.05
    ) -> bool:
        """Confirm the server process actually entered the T (stopped) state.

        Returns True if /proc/<pid>/status shows ``State:	T (stopped)``
        within ``retries`` attempts. Returns False on permission errors,
        missing files (PID already exited/recycled), or timeout. Skips
        the check entirely on non-Linux platforms where /proc is absent.
        """
        proc = self.process_manager.server_process
        if proc is None or proc.pid is None:
            return False
        if not os.path.isdir("/proc"):
            # No /proc on this platform — trust the signal-level success.
            return True

        status_path = f"/proc/{proc.pid}/status"
        for _ in range(retries):
            try:
                with open(status_path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        if line.startswith("State:"):
                            # Examples: "State:\tT (stopped)" / "State:\tR (running)"
                            if "(stopped)" in line:
                                return True
                            break
            except (FileNotFoundError, ProcessLookupError):
                # PID gone — definitely not stopped by us.
                return False
            except PermissionError:
                # Cannot inspect; do not claim verification succeeded.
                return False
            await asyncio.sleep(delay_seconds)

        return False

    async def _perform_restart(self) -> bool:
        """Perform the actual server restart"""
        try:
            stop_success = await self.process_manager.stop_server(
                f"Automatic restart after {self.idle_minutes}m of inactivity"
            )
            if not stop_success:
                self.logger.error("Failed to stop server gracefully")
                return False

            await asyncio.sleep(5)
            start_success = await self.process_manager.start_server()
            if not start_success:
                self.logger.error("Failed to start server after idle restart")
                return False

            return True
        except Exception as e:
            self.logger.error("Error during server restart", error=str(e))
            return False

    async def _send_discord_notification(self, action: str, message: str) -> None:
        """Send Discord notification about idle action"""
        if not self.config.discord.enabled:
            return

        try:
            notifier = get_discord_notifier(self.config)
            async with notifier:
                await notifier._send_notification(
                    f"idle_{action}",
                    f"idle.{action}",
                    level=NotificationLevel.WARNING,
                    language=self.config.language,
                    minutes=self.idle_minutes,
                    server=self.config.server.name,
                )
                self.logger.info(f"Discord notification sent for idle {action}")
        except Exception as e:
            self.logger.error(f"Failed to send Discord notification: {e}")

    async def _send_safety_abort_notification(self, reason: str) -> None:
        """Notify Discord when an idle action is aborted by the safety check.

        Distinct from ``_send_discord_notification`` (which reports a completed
        action) so operators can see the rare case where the safety re-check
        failed and no action was taken.
        """
        if not self.config.discord.enabled:
            return

        try:
            notifier = get_discord_notifier(self.config)
            async with notifier:
                await notifier._send_notification(
                    "idle_safety_abort",
                    "idle.safety_abort",
                    level=NotificationLevel.WARNING,
                    language=self.config.language,
                    minutes=self.idle_minutes,
                    server=self.config.server.name,
                    reason=reason,
                )
                self.logger.info("Discord notification sent for idle safety abort")
        except Exception as e:
            self.logger.error(f"Failed to send safety abort Discord notification: {e}")

    def get_idle_status(self) -> dict:
        """Get current idle status information"""
        current_time = time.time()

        if self._idle_start is None:
            idle_duration = 0.0
            remaining_time = self.idle_seconds
        else:
            idle_duration = current_time - self._idle_start
            remaining_time = max(0, self.idle_seconds - idle_duration)

        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "monitoring_active": self._running,
            "is_paused": self._paused,
            "idle_threshold_minutes": self.idle_minutes,
            "current_idle_seconds": idle_duration,
            "remaining_seconds_until_action": remaining_time,
            "is_currently_idle": self._idle_start is not None,
            "discord_notifications": self.discord_notify,
            "statistics": {
                "total_restarts": self.stats.total_restarts,
                "total_pauses": self.stats.total_pauses,
                "total_resumes": self.stats.total_resumes,
                "last_restart_time": self.stats.last_restart_time,
                "last_pause_time": self.stats.last_pause_time,
                "longest_idle_duration": self.stats.longest_idle_duration,
            },
        }

    def is_monitoring_active(self) -> bool:
        """Check if idle monitoring is currently active"""
        return self._running

    def force_resume(self) -> bool:
        """Forcefully resume a paused server from external call"""
        if not self._paused:
            return False

        import asyncio

        try:
            asyncio.create_task(self._force_resume())
            return True
        except Exception:
            return False

    async def _force_resume(self) -> None:
        """Internal force resume implementation"""
        resume_ok = await self.process_manager.resume_server()
        if resume_ok:
            self._paused = False
            self._pause_start_time = None
            self.logger.info("Server forcefully resumed")
        else:
            self.logger.warning("Force resume failed -- server did not resume successfully")
