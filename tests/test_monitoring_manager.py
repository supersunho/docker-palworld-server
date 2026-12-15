"""Tests for the monitoring manager."""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch

from src.monitoring.monitoring_manager import MonitoringManager
import asyncio
from src.monitoring.player_monitor import PlayerEventType

pytestmark = pytest.mark.unit


class TestMonitoringManager:
    """FS-13.2.x: Monitoring manager behavior."""

    @pytest.fixture
    def manager(self, palworld_config, mock_process_manager, mock_api_facade):
        return MonitoringManager(palworld_config, mock_process_manager, mock_api_facade)

    def test_initialization(self, manager):
        """FS-13.2.1: All monitors initialized."""
        assert manager.player_monitor is not None
        assert manager.server_monitor is not None
        assert manager.event_dispatcher is not None
        assert manager.idle_restart_manager is not None

    def test_initialization_sets_api_manager(self, manager, mock_api_facade):
        """FS-13.2.1: api_manager is retained for the RCON reachability probe."""
        assert manager.api_manager is mock_api_facade

    def test_setup_event_callbacks(self, manager):
        """FS-13.2.5: Event callbacks registered (system callbacks only)."""
        # Verify that after init, callbacks are set up properly
        cb_count = len(manager.player_monitor._event_callbacks.get(PlayerEventType.JOINED, []))
        assert cb_count > 0

    def test_get_monitoring_status(self, manager):
        """FS-13.2: Full monitoring status."""
        manager.player_monitor.get_current_players = MagicMock(return_value=set())
        manager.player_monitor.get_current_player_count = MagicMock(return_value=0)
        manager.server_monitor.get_last_status = MagicMock(return_value=None)
        manager.idle_restart_manager.get_idle_status = MagicMock(return_value={"enabled": True})
        manager._monitoring_active = True

        status = manager.get_monitoring_status()
        assert "monitoring_active" in status
        assert status["monitoring_active"] is True
        assert "player_count" in status
        assert "background_tasks" in status

    @pytest.mark.asyncio
    async def test_start_stop_monitoring(self, manager):
        """FS-13.2.1: Start and stop monitoring lifecycle."""
        with (
            patch.object(manager.player_monitor, "start_monitoring", AsyncMock()),
            patch.object(manager.server_monitor, "start_monitoring", AsyncMock()),
            patch.object(manager.idle_restart_manager, "start_monitoring", AsyncMock()),
            patch.object(manager, "_rcon_reachability_loop", AsyncMock()),
        ):

            await manager.start_monitoring()
            assert manager._monitoring_active is True

            # start_monitoring uses asyncio.create_task internally, so yield to event loop
            await asyncio.sleep(0)

            # player_monitor, server_monitor, and idle_restart are always started
            manager.player_monitor.start_monitoring.assert_called()
            manager.server_monitor.start_monitoring.assert_called()
            manager.idle_restart_manager.start_monitoring.assert_called()
            manager._rcon_reachability_loop.assert_called()

            await manager.stop_monitoring()
            assert manager._monitoring_active is False

    @pytest.mark.asyncio
    async def test_rcon_reachability_loop_probes_and_exits(self, manager):
        """FS-rc: _rcon_reachability_loop probes the RCON client and exits
        cleanly when the shutdown event is set."""
        mock_rcon = MagicMock()
        mock_rcon.probe_reachable = AsyncMock(return_value=True)
        manager.api_manager = MagicMock()
        manager.api_manager.get_rcon_client = MagicMock(return_value=mock_rcon)
        manager._monitoring_active = True
        manager._shutdown_event.set()  # pre-set so the first wait_for returns

        await manager._rcon_reachability_loop()
        # Shutdown was already set, so the loop should not have probed.
        mock_rcon.probe_reachable.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rcon_reachability_loop_handles_missing_client(self, manager):
        """FS-rc: When api_manager has no RCON client, the probe loop is a no-op."""
        manager.api_manager = None
        manager._monitoring_active = True
        manager._shutdown_event.set()
        # Should return cleanly without raising.
        await manager._rcon_reachability_loop()

    @pytest.mark.asyncio
    async def test_rcon_reachability_loop_uses_initialized_api_manager(
        self, manager, mock_api_facade
    ):
        """FS-rc: The probe loop uses the api_manager stored at initialization."""
        mock_rcon = MagicMock()
        mock_rcon.probe_reachable = AsyncMock(return_value=True)
        mock_api_facade.get_rcon_client = MagicMock(return_value=mock_rcon)
        manager._monitoring_active = True

        async def stop_after_probe(*args, **kwargs):
            manager._shutdown_event.set()
            raise asyncio.TimeoutError()

        with patch(
            "src.monitoring.monitoring_manager.asyncio.wait_for",
            side_effect=stop_after_probe,
        ):
            await manager._rcon_reachability_loop()

        mock_api_facade.get_rcon_client.assert_called_once()
        mock_rcon.probe_reachable.assert_awaited_once_with(force=True)

    def test_is_monitoring_active(self, manager):
        """FS-13.2: Active state tracking."""
        assert manager.is_monitoring_active() is False
        manager._monitoring_active = True
        assert manager.is_monitoring_active() is True

    @pytest.mark.asyncio
    async def test_handle_backup_completion(self, manager):
        """FS-13.2.5: Backup events forwarded to dispatcher."""
        manager.event_dispatcher.handle_backup_completion = AsyncMock()
        await manager.handle_backup_completion({"file": "backup.tar.gz"})
        manager.event_dispatcher.handle_backup_completion.assert_awaited_with(
            {"file": "backup.tar.gz"}
        )

    @pytest.mark.asyncio
    async def test_handle_error(self, manager):
        """FS-13.2.5: Errors forwarded to dispatcher."""
        manager.event_dispatcher.handle_error_event = AsyncMock()
        await manager.handle_error("Something went wrong")
        manager.event_dispatcher.handle_error_event.assert_awaited_with(
            "Something went wrong", None
        )

    def test_reset_callbacks(self, manager):
        """FS-13.2.5: Callback reset."""
        manager._setup_event_callbacks = MagicMock()
        manager.reset_callbacks()
        manager._setup_event_callbacks.assert_called_once()

    @pytest.mark.asyncio
    async def test_start_monitoring_already_active(self, manager):
        """FS-13.2.2: start_monitoring warns when already active."""
        manager._monitoring_active = True
        with patch.object(manager.logger, "warning") as mock_warn:
            await manager.start_monitoring()
            mock_warn.assert_called_once_with("Monitoring already active")

    @pytest.mark.asyncio
    async def test_start_monitoring_discord_enabled(self, manager):
        """FS-13.2.2: start_monitoring starts player monitor when discord enabled."""
        with (
            patch.object(manager.config.discord, "enabled", True),
            patch.object(manager.player_monitor, "start_monitoring", AsyncMock()),
            patch.object(manager.server_monitor, "start_monitoring", AsyncMock()),
            patch.object(manager.idle_restart_manager, "start_monitoring", AsyncMock()),
        ):

            await manager.start_monitoring()
            await asyncio.sleep(0)

            manager.player_monitor.start_monitoring.assert_called()
            manager.server_monitor.start_monitoring.assert_called()

            await manager.stop_monitoring()

    @pytest.mark.asyncio
    async def test_stop_monitoring_not_active(self, manager):
        """FS-13.2.2: stop_monitoring is no-op when not active."""
        assert manager._monitoring_active is False
        await manager.stop_monitoring()  # should not raise
        assert manager._monitoring_active is False

    @pytest.mark.asyncio
    async def test_start_monitoring_exception_cleanup(self, manager):
        """FS-13.2.x: start_monitoring calls stop_monitoring when create_task fails."""
        # Mock the monitor methods to avoid creating unawaited coroutines
        manager.player_monitor.start_monitoring = MagicMock(return_value=AsyncMock())
        manager.server_monitor.start_monitoring = MagicMock(return_value=AsyncMock())
        manager.idle_restart_manager.start_monitoring = MagicMock(return_value=AsyncMock())
        with patch.object(manager, "stop_monitoring", AsyncMock()) as mock_stop:
            with patch("asyncio.create_task", side_effect=Exception("task failed")):
                with pytest.raises(Exception, match="task failed"):
                    await manager.start_monitoring()
                mock_stop.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_stop_monitoring_twice_safe(self, manager):
        """FS-13.2.x: calling stop twice is safe (second call early-returns)."""
        manager._monitoring_active = True
        manager.player_monitor.stop_monitoring = AsyncMock()
        manager.server_monitor.stop_monitoring = AsyncMock()
        manager.idle_restart_manager.stop_monitoring = AsyncMock()
        await manager.stop_monitoring()
        assert manager._monitoring_active is False
        # Second call should early-return since already stopped
        await manager.stop_monitoring()
        assert manager._monitoring_active is False

    @pytest.mark.asyncio
    async def test_handle_backup_completion_skips_discord(self, manager):
        """FS-13.2.5: Backup completion dispatches to event_dispatcher."""
        manager.event_dispatcher.handle_backup_completion = AsyncMock()
        await manager.handle_backup_completion({"file": "test.tar.gz"})
        manager.event_dispatcher.handle_backup_completion.assert_awaited_once_with(
            {"file": "test.tar.gz"}
        )
        await asyncio.sleep(0)  # yield to let the loop clean up
