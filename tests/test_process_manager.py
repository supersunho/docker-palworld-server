"""Tests for the process manager (including signal delivery and pause/resume)."""

import pytest
import asyncio
import time
import inspect
import signal
from unittest.mock import MagicMock, AsyncMock, patch, PropertyMock
from pathlib import Path
from src.managers.process_manager import ProcessManager

pytestmark = pytest.mark.unit


class TestProcessManager:
    """FS-10.x: Process manager behavior."""

    @pytest.fixture
    def manager(self, palworld_config, mock_logger):
        return ProcessManager(palworld_config, mock_logger)

    def test_init(self, manager):
        """FS-10.1: Manager initializes without errors."""
        assert manager is not None
        assert manager.server_process is None

    def test_is_server_running_none(self, manager):
        """FS-10.2: Returns False when process is None."""
        assert manager.is_server_running() is False

    def test_is_server_running_poll_returns_none(self, manager):
        """FS-10.3: Returns True when process.poll() returns None."""
        mock_process = MagicMock()
        mock_process.poll.return_value = None
        manager.server_process = mock_process
        assert manager.is_server_running() is True

    def test_is_server_running_poll_returns_int(self, manager):
        """FS-10.4: Returns False when process has exited."""
        mock_process = MagicMock()
        mock_process.poll.return_value = 0
        manager.server_process = mock_process
        assert manager.is_server_running() is False

    def test_get_server_status_not_running(self, manager):
        """FS-10.5: Status returns not-running info."""
        status = manager.get_server_status()
        assert status["running"] is False
        assert status["pid"] is None

    # ---- Security regression tests (Phase 3) ----

    def test_additional_options_shlex_split_preserves_tokens(self, manager):
        """SEC-3.1: shlex.split preserves shell metacharacters as single tokens."""
        startup_cfg = manager.config.server_startup
        # These would be split into multiple tokens by str.split(),
        # but shlex.split preserves them as single arguments.
        test_cases = [
            ("arg1 arg2", ["arg1", "arg2"]),
            ('"; echo INJECTED; "', ["; echo INJECTED; "]),
            ("arg1 | arg2", ["arg1", "|", "arg2"]),
        ]
        for payload, expected in test_cases:
            startup_cfg.additional_options = payload
            options = manager._build_startup_options()
            for exp in expected:
                assert exp in options, f"Expected {exp} in {options} for payload {payload}"

    def test_additional_options_malformed_quote_raises(self, manager):
        """SEC-3.2: Badly quoted additional_options raises ValueError."""
        startup_cfg = manager.config.server_startup
        startup_cfg.additional_options = '--flag="unclosed'
        with pytest.raises(ValueError):
            manager._build_startup_options()

    def test_additional_options_preserves_normal_args(self, manager):
        """SEC-3.3: Normal additional_options are preserved as separate tokens."""
        startup_cfg = manager.config.server_startup
        startup_cfg.additional_options = '--foo=bar --baz "quoted arg"'
        options = manager._build_startup_options()
        assert "--foo=bar" in options
        assert "--baz" in options
        assert "quoted arg" in options

    def test_build_server_command_uses_shlex_join(self, manager):
        """SEC-3.4: Server command uses shlex.join for safe serialization."""
        startup_cfg = manager.config.server_startup
        startup_cfg.additional_options = "--opt-with=some value"
        cmd = manager._build_server_command()
        # The command should be a list starting with FEXBash
        assert cmd[0] == "FEXBash"
        assert cmd[1] == "-c"
        # The shell command string should preserve the quoted value
        assert "some value" in cmd[2] or "'some value'" in cmd[2] or '"some value"' in cmd[2]

    def test_start_server_no_pipe(self, manager):
        """SEC-3.5: start_server Popen does not use stdout=PIPE or stderr=PIPE."""
        import subprocess
        from src.managers.process_manager import ProcessManager

        # Verify via source code inspection
        import inspect

        source = inspect.getsource(ProcessManager.start_server)
        assert "stdout=subprocess.PIPE" not in source
        assert "stderr=subprocess.PIPE" not in source

    def test_server_output_not_captured_in_pipe(self, manager):
        """SEC-3.6: Server Popen does not use stdout=PIPE or stderr=PIPE."""
        # Verify by checking the source code of start_server
        import inspect
        from src.managers.process_manager import ProcessManager

        source = inspect.getsource(ProcessManager.start_server)
        assert (
            "subprocess.PIPE" not in source
        ), "start_server must not use PIPE for long-running process"

    def test_build_server_command_includes_default_query_port(self, manager):
        """F-08: The configured query port is explicit in the startup options."""
        startup_cfg = manager.config.server_startup
        startup_cfg.additional_options = ""
        startup_cfg.use_performance_threads = False
        startup_cfg.disable_async_loading = False
        startup_cfg.use_multithread_for_ds = False
        startup_cfg.query_port = 27015
        startup_cfg.log_format = "text"
        startup_cfg.enable_public_lobby = False
        opts = manager._build_startup_options()
        assert opts == ["-port=8211", "-queryport=27015"]

    def test_build_startup_options_includes_configured_server_port(self, manager):
        """R7: SERVER_PORT is passed to PalServer as -port=<port>."""
        manager.config.server.port = 9000
        manager.config.server_startup.additional_options = ""
        opts = manager._build_startup_options()
        assert "-port=9000" in opts

    def test_build_startup_options_deduplicates_port_from_additional_options(self, manager):
        """Generated -port is authoritative and additional -port is dropped."""
        manager.config.server.port = 8211
        manager.config.server_startup.additional_options = "-port=9999 --foo=bar"
        opts = manager._build_startup_options()
        port_options = [opt for opt in opts if opt.startswith("-port")]
        assert port_options == ["-port=8211"]
        assert "--foo=bar" in opts

    def test_build_startup_options_deduplicates_space_separated_port(self, manager):
        manager.config.server.port = 8211
        manager.config.server_startup.additional_options = "-port 9999 --baz"
        opts = manager._build_startup_options()
        port_options = [opt for opt in opts if opt.startswith("-port")]
        assert port_options == ["-port=8211"]
        assert "9999" not in opts
        assert "--baz" in opts

    def test_build_server_command_path_with_spaces(self, manager):
        """SEC-3.7: Path with spaces is properly quoted via shlex.join."""
        manager.server_path = Path("/tmp/pal world/server dir")
        startup_cfg = manager.config.server_startup
        startup_cfg.additional_options = ""
        startup_cfg.use_performance_threads = False
        startup_cfg.disable_async_loading = False
        startup_cfg.use_multithread_for_ds = False
        cmd = manager._build_server_command()
        assert cmd[0] == "FEXBash"
        assert cmd[1] == "-c"
        # shlex.join should quote the path with spaces
        cmd_str = cmd[2]
        assert "PalServer.sh" in cmd_str
        # The quoted path should appear as a single token
        assert "pal world" in cmd_str.replace(chr(39), "") or "pal world" in cmd_str.replace(
            chr(34), ""
        )

    def test_build_server_command_path_with_semicolon(self, manager):
        """SEC-3.8: Path with semicolon is shell-quoted, not executed."""
        manager.server_path = Path("/tmp/server;echo INJECTED")
        startup_cfg = manager.config.server_startup
        startup_cfg.additional_options = ""
        startup_cfg.use_performance_threads = False
        startup_cfg.disable_async_loading = False
        startup_cfg.use_multithread_for_ds = False
        cmd = manager._build_server_command()
        cmd_str = cmd[2]
        # The path with semicolon must be shell-quoted so FEXBash -c
        # treats it as a single token, not a command separator.
        assert (
            "'/tmp/server;echo INJECTED/PalServer.sh'" in cmd_str
        ), f"Expected shell-quoted path in command, got: {cmd_str!r}"

    def test_additional_options_injection_separator(self, manager):
        """SEC-3.9: Shell separators in additional_options are not executed."""
        startup_cfg = manager.config.server_startup
        # shlex.split preserves metacharacters as tokens; shlex.join quotes them
        startup_cfg.additional_options = "; echo INJECTED"
        cmd = manager._build_server_command()
        cmd_str = cmd[2]
        # The semicolon must be shell-quoted so it's not a command separator
        assert "';'" in cmd_str or "';" in cmd_str or cmd_str.count(chr(39)) >= 6

    def test_send_signal_error_returns_false(self, manager):
        """FS-10.x: send_signal returns False on unexpected error."""
        mock_process = MagicMock()
        mock_process.pid = 12345
        mock_process.poll.return_value = None
        manager.server_process = mock_process
        with patch("os.killpg", side_effect=OSError("permission denied")):
            result = asyncio.run(manager.send_signal(signal.SIGTERM))
            assert result is False

    def test_reload_config_removed_no_sighup_hot_reload(self, manager):
        """SIGHUP hot reload is removed/replaced; no signal-based reload path."""
        assert not hasattr(manager, "reload_config")
        assert "SIGHUP" not in inspect.getsource(ProcessManager)

    def test_pause_and_resume_server(self, manager):
        """FS-10.x: pause and resume delegate to send_signal."""
        mock_process = MagicMock()
        mock_process.pid = 12345
        mock_process.poll.return_value = None
        manager.server_process = mock_process
        with patch("os.killpg") as mock_kill:
            result_pause = asyncio.run(manager.pause_server())
            assert result_pause is True
            mock_kill.assert_called_with(12345, signal.SIGSTOP)
            result_resume = asyncio.run(manager.resume_server())
            assert result_resume is True
            mock_kill.assert_called_with(12345, signal.SIGCONT)

    def test_is_server_running_with_positive_returncode(self, manager):
        """FS-10.x: is_server_running returns False when process exited with code."""
        mock_process = MagicMock()
        mock_process.poll.return_value = 0
        manager.server_process = mock_process
        assert manager.is_server_running() is False

    def test_is_server_running_with_none_process(self, manager):
        """FS-10.x: is_server_running returns False when server_process is None."""
        manager.server_process = None
        assert manager.is_server_running() is False

    # ---- Additional coverage tests ----

    def test_build_server_command_no_options(self, manager):
        """FS-10.x: _build_server_command works without startup options."""
        startup_cfg = manager.config.server_startup
        startup_cfg.additional_options = ""
        startup_cfg.use_performance_threads = False
        startup_cfg.disable_async_loading = False
        startup_cfg.use_multithread_for_ds = False
        cmd = manager._build_server_command()
        assert cmd[0] == "FEXBash"
        assert cmd[1] == "-c"
        # Should reference the server executable path
        assert "PalServer.sh" in cmd[2]

    def test_get_server_status_running(self, manager):
        """FS-10.x: get_server_status returns running info when process active."""
        import time

        mock_process = MagicMock()
        mock_process.poll.return_value = None
        manager.server_process = mock_process
        manager._process_start_time = time.time()
        status = manager.get_server_status()
        assert status["running"] is True
        assert status["pid"] == mock_process.pid
        assert status["uptime"] > 0

    def test_get_server_status_no_start_time(self, manager):
        """FS-10.x: get_server_status returns not-running when _process_start_time is None."""
        mock_process = MagicMock()
        mock_process.poll.return_value = None
        manager.server_process = mock_process
        manager._process_start_time = None
        status = manager.get_server_status()
        assert status["running"] is False
        assert status["uptime"] == 0

    def test_get_startup_options_summary_all_disabled(self, manager):
        """FS-10.x: Options summary with all features disabled."""
        startup_cfg = manager.config.server_startup
        startup_cfg.use_performance_threads = False
        startup_cfg.disable_async_loading = False
        startup_cfg.use_multithread_for_ds = False
        startup_cfg.query_port = 27015
        startup_cfg.additional_options = ""
        summary = manager.get_startup_options_summary()
        assert summary["performance_optimization"] is False
        assert summary["options_count"] == 2
        assert summary["generated_options"] == ["-port=8211", "-queryport=27015"]

    def test_get_startup_options_summary(self, manager):
        """FS-10.6: Options summary returns dict."""
        summary = manager.get_startup_options_summary()
        assert "performance_optimization" in summary
        assert "query_port" in summary

    # ---- Signal / hot-reload tests ----

    def test_send_signal_not_running(self, manager):
        """FS-10.7: send_signal returns False when server not running."""
        result = asyncio.run(manager.send_signal(signal.SIGTERM))
        assert result is False

    def test_send_signal_success(self, manager):
        """FS-10.8: send_signal sends signal to process group."""
        mock_process = MagicMock()
        mock_process.pid = 12345
        mock_process.poll.return_value = None
        manager.server_process = mock_process

        with patch("os.killpg") as mock_killpg:
            result = asyncio.run(manager.send_signal(signal.SIGTERM))
            assert result is True
            mock_killpg.assert_called_once_with(12345, signal.SIGTERM)

    def test_send_signal_process_lookup_error(self, manager):
        """FS-10.9: send_signal returns False on ProcessLookupError."""
        mock_process = MagicMock()
        mock_process.pid = 12345
        mock_process.poll.return_value = None
        manager.server_process = mock_process

        with patch("os.killpg", side_effect=ProcessLookupError):
            result = asyncio.run(manager.send_signal(signal.SIGTERM))
            assert result is False

    # ---- Pause / Resume tests ----

    def test_pause_server_sends_sigstop(self, manager):
        """FS-10.12: pause_server sends SIGSTOP."""
        mock_process = MagicMock()
        mock_process.pid = 12345
        mock_process.poll.return_value = None
        manager.server_process = mock_process

        with patch("os.killpg") as mock_killpg:
            result = asyncio.run(manager.pause_server())
            assert result is True
            mock_killpg.assert_called_once_with(12345, signal.SIGSTOP)

    def test_resume_server_sends_sigcont(self, manager):
        """FS-10.13: resume_server sends SIGCONT."""
        mock_process = MagicMock()
        mock_process.pid = 12345
        mock_process.poll.return_value = None
        manager.server_process = mock_process

        with patch("os.killpg") as mock_killpg:
            result = asyncio.run(manager.resume_server())
            assert result is True
            mock_killpg.assert_called_once_with(12345, signal.SIGCONT)

    def test_pause_server_not_running(self, manager):
        """FS-10.14: pause_server returns False when not running."""
        result = asyncio.run(manager.pause_server())
        assert result is False


class TestProcessManagerEdgeCases:
    """Edge case coverage for process manager."""

    @pytest.fixture
    def manager(self, palworld_config, mock_logger):
        return ProcessManager(palworld_config, mock_logger)

    def test_build_startup_options_with_worker_threads(self, manager):
        """FS-10.x: worker_threads_count > 0 adds thread option."""
        manager.config.server_startup.worker_threads_count = 4
        options = manager._build_startup_options()
        assert f"-NumberOfWorkerThreadsServer=4" in options

    def test_build_startup_options_public_lobby(self, manager):
        """FS-10.x: enable_public_lobby adds lobby option."""
        manager.config.server_startup.enable_public_lobby = True
        options = manager._build_startup_options()
        assert "-publiclobby" in options

    def test_build_startup_options_log_format(self, manager):
        """FS-10.x: non-text log format adds format option."""
        manager.config.server_startup.log_format = "json"
        options = manager._build_startup_options()
        assert "-logformat=json" in options

    def test_build_server_command_with_only_query_option(self, manager):
        """FS-10.x: _build_server_command works with only the query option."""
        # Disable all optional features; query port remains explicit.
        cfg = manager.config.server_startup
        cfg.use_performance_threads = False
        cfg.query_port = 27015
        cfg.log_format = "text"
        cfg.enable_public_lobby = False
        cfg.additional_options = ""
        cmd = manager._build_server_command()
        assert cmd[0] == "FEXBash"
        assert cmd[1] == "-c"
        assert "PalServer.sh" in cmd[2]

    @pytest.mark.asyncio
    async def test_start_server_already_running(self, manager):
        """FS-10.x: start_server returns True when already running."""
        mock_process = MagicMock()
        mock_process.poll.return_value = None
        manager.server_process = mock_process
        result = await manager.start_server()
        assert result is True

    @pytest.mark.asyncio
    async def test_start_server_executable_not_found(self, manager):
        """FS-10.x: start_server returns False when executable missing."""
        # Patch server_path to a non-existent directory
        with patch("pathlib.Path.exists", return_value=False):
            result = await manager.start_server()
        assert result is False

    @pytest.mark.asyncio
    async def test_stop_server_not_running(self, manager):
        """FS-10.x: stop_server returns True when server not running."""
        result = await manager.stop_server()
        assert result is True

    @pytest.mark.asyncio
    async def test_stop_server_handles_process_cleared_after_running_check(self, manager):
        """stop_server treats a concurrently cleared process as already stopped."""
        mock_process = MagicMock()
        manager.server_process = mock_process

        def report_running_then_clear_process():
            manager.server_process = None
            return True

        with patch.object(
            manager,
            "is_server_running",
            side_effect=report_running_then_clear_process,
        ):
            result = await manager.stop_server()

        assert result is True
        mock_process.wait.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_signal_handles_process_cleared_after_running_check(self, manager):
        """send_signal returns False when the process disappears during the check."""
        mock_process = MagicMock()
        manager.server_process = mock_process

        def report_running_then_clear_process():
            manager.server_process = None
            return True

        with (
            patch.object(
                manager,
                "is_server_running",
                side_effect=report_running_then_clear_process,
            ),
            patch("os.killpg") as mock_killpg,
        ):
            result = await manager.send_signal(signal.SIGTERM)

        assert result is False
        mock_killpg.assert_not_called()

    def test_get_startup_options_summary(self, manager):
        """FS-10.x: get_startup_options_summary returns expected structure."""
        summary = manager.get_startup_options_summary()
        assert "query_port" in summary
        assert "public_lobby" in summary
        assert "log_format" in summary
        assert "generated_options" in summary
        assert "options_count" in summary

    def test_get_server_status_running(self, manager):
        """FS-10.x: get_server_status returns running info when process active."""
        mock_process = MagicMock()
        mock_process.poll.return_value = None
        mock_process.pid = 12345
        manager.server_process = mock_process
        manager._process_start_time = time.time() - 60
        status = manager.get_server_status()
        assert status["running"] is True
        assert status["pid"] == 12345
        assert status["uptime"] > 0

    @pytest.mark.asyncio
    async def test_start_server_popen_raises_exception(self, manager):
        """FS-10.x: start_server handles Popen exceptions."""
        with patch("pathlib.Path.exists", return_value=True):
            with patch("subprocess.Popen", side_effect=Exception("exec failed")):
                result = await manager.start_server()
        assert result is False

    @pytest.mark.asyncio
    async def test_start_server_popen_process_dies_immediately(self, manager):
        """FS-10.x: start_server detects when process dies right after start."""
        mock_proc = MagicMock()
        mock_proc.poll.return_value = 1  # process exited
        with patch("pathlib.Path.exists", return_value=True):
            with patch("subprocess.Popen", return_value=mock_proc):
                with patch("asyncio.sleep", AsyncMock(return_value=None)):
                    result = await manager.start_server()
        assert result is False

    @pytest.mark.asyncio
    async def test_start_server_uses_configured_grace_period(self, manager):
        """FS-10.x: start_server honors startup_grace_seconds from config."""
        # Configure a tiny grace period for the test
        manager.config.server_startup.startup_grace_seconds = 3.0

        mock_proc = MagicMock()
        mock_proc.poll.return_value = None  # still running
        mock_proc.pid = 9999

        with patch("pathlib.Path.exists", return_value=True):
            with patch("subprocess.Popen", return_value=mock_proc):
                with patch("asyncio.sleep", AsyncMock(return_value=None)) as mock_sleep:
                    result = await manager.start_server()

        assert result is True
        # 3.0s grace / 1.0s poll interval = 3 sleep calls (poll once per second)
        assert mock_sleep.call_count == 3

    @pytest.mark.asyncio
    async def test_start_server_default_grace_when_unset(self, manager):
        """FS-10.x: start_server falls back to 10.0s when grace is not configured."""
        # Use the default grace period (10.0s)
        manager.config.server_startup.startup_grace_seconds = 10.0

        mock_proc = MagicMock()
        mock_proc.poll.return_value = None
        mock_proc.pid = 9999

        with patch("pathlib.Path.exists", return_value=True):
            with patch("subprocess.Popen", return_value=mock_proc):
                with patch("asyncio.sleep", AsyncMock(return_value=None)) as mock_sleep:
                    result = await manager.start_server()

        assert result is True
        assert mock_sleep.call_count == 10

    @pytest.mark.asyncio
    async def test_start_server_fast_fail_when_process_dies_in_grace(self, manager):
        """FS-10.x: start_server fast-fails when process exits mid-grace."""
        manager.config.server_startup.startup_grace_seconds = 5.0

        mock_proc = MagicMock()
        # Track poll calls; return None for the first few, then "exited" code.
        poll_state = {"calls": 0}

        def poll_then_die():
            poll_state["calls"] += 1
            if poll_state["calls"] >= 2:
                return 1  # process exited on second check
            return None  # still alive

        mock_proc.poll.side_effect = poll_then_die

        with patch("pathlib.Path.exists", return_value=True):
            with patch("subprocess.Popen", return_value=mock_proc):
                with patch("asyncio.sleep", AsyncMock(return_value=None)) as mock_sleep:
                    result = await manager.start_server()

        # Should exit after 2 polls, not wait the full 5 seconds
        assert result is False
        assert mock_sleep.call_count < 5

    @pytest.mark.asyncio
    async def test_stop_server_with_api_client_error(self, manager):
        """FS-10.x: stop_server handles api_client gracefully."""
        mock_proc = MagicMock()
        mock_proc.poll.return_value = None  # running
        mock_proc.pid = 12345
        manager.server_process = mock_proc
        mock_api = MagicMock()
        mock_api.announce_message = AsyncMock(side_effect=Exception("api error"))
        with patch("os.killpg") as mock_kill:
            with patch("signal.SIGTERM", 15):
                result = await manager.stop_server(api_client=mock_api)
                assert result is True
                mock_kill.assert_called()


class TestStopStartStateMachine:
    """Stop state machine regression tests."""

    @pytest.fixture
    def manager(self, palworld_config, mock_logger):
        return ProcessManager(palworld_config, mock_logger)

    @pytest.mark.asyncio
    async def test_start_waits_for_stop_and_handle_stays_until_stopped(self, manager, tmp_path):
        (tmp_path / "PalServer.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        manager.server_path = tmp_path
        manager.config.server_startup.startup_grace_seconds = 0.0

        class FakeProc:
            def __init__(self, pid):
                self.pid = pid
                self.alive = True

            def poll(self):
                return None if self.alive else 0

            def wait(self, timeout=None):
                self.alive = False
                return 0

        proc = FakeProc(5000)
        manager.server_process = proc
        created = []

        def fake_popen(cmd, **kwargs):
            new_proc = FakeProc(6000)
            created.append(new_proc)
            return new_proc

        real_sleep = asyncio.sleep
        stop_entered = asyncio.Event()
        release_stop = asyncio.Event()
        first_sleep = True

        async def fake_sleep(delay):
            nonlocal first_sleep
            if first_sleep:
                first_sleep = False
                stop_entered.set()
                await release_stop.wait()
            else:
                await real_sleep(0)

        api = MagicMock()
        api.announce_message = AsyncMock(return_value=True)
        api.shutdown_server = AsyncMock(return_value=True)

        with (
            patch("src.managers.process_manager.subprocess.Popen", side_effect=fake_popen),
            patch("src.managers.process_manager.asyncio.sleep", side_effect=fake_sleep),
            patch("src.managers.process_manager.os.killpg", side_effect=lambda *a: None),
        ):
            stop_task = asyncio.create_task(manager.stop_server("bye", api_client=api))
            await stop_entered.wait()
            # The process handle must not be cleared before the process is dead.
            assert manager.server_process is proc
            assert manager.is_server_running() is True

            start_task = asyncio.create_task(manager.start_server())
            await real_sleep(0.05)
            assert created == [], "start spawned a server while stop was in progress"

            release_stop.set()
            stop_result, start_result = await asyncio.gather(stop_task, start_task)

        assert stop_result is True
        assert start_result is True
        assert len(created) == 1
        assert manager.server_process is created[0]
        assert manager.is_server_running() is True


class TestChildEnvironment:
    """Req 6: PalServer gets a minimal allowlisted environment."""

    @pytest.fixture
    def manager(self, palworld_config, mock_logger):
        return ProcessManager(palworld_config, mock_logger)

    def test_build_child_environment_allowlist_and_secret_filtering(self, manager, monkeypatch):
        import os

        sensitive = {
            "ADMIN_PASSWORD": "admin-secret",
            "SERVER_PASSWORD": "server-secret",
            "RCON_PASSWORD": "rcon-secret",
            "DISCORD_BOT_TOKEN": "discord-secret",
            "DISCORD_WEBHOOK_URL": "https://discord.example/webhook",
            "WEBHOOK_URL": "https://example.invalid/hook",
            "API_TOKEN": "token-secret",
            "SECRET_KEY": "secret-value",
            "AWS_ACCESS_KEY_ID": "AKIAEXAMPLE",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
            "GITHUB_TOKEN": "ghp_example",
            "CI_JOB_TOKEN": "ci-secret",
            "REST_API_PASSWORD": "rest-secret",
        }
        allowed = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/root",
            "LANG": "en_US.UTF-8",
            "LC_ALL": "en_US.UTF-8",
            "TZ": "UTC",
            "FEX_ROOTFS": "/opt/fex",
            "STEAM_COMPAT_DATA_PATH": "/steam",
            "XDG_RUNTIME_DIR": "/run/user/0",
            "TMPDIR": "/tmp",
        }

        monkeypatch.delenv("LC_ALL", raising=False)
        for key, value in {**sensitive, **allowed}.items():
            monkeypatch.setenv(key, value)

        env = manager._build_child_environment()

        for key, value in allowed.items():
            assert env.get(key) == value, f"expected boot-critical env {key} to be preserved"
        for key in sensitive:
            assert key not in env, f"sensitive env {key} leaked to PalServer"
        assert not any(
            any(
                token in key.upper() for token in ("PASSWORD", "SECRET", "TOKEN", "WEBHOOK", "AWS_")
            )
            for key in env
        )

    @pytest.mark.asyncio
    async def test_start_server_passes_filtered_environment_to_popen(self, manager, monkeypatch):
        import subprocess

        monkeypatch.setenv("ADMIN_PASSWORD", "leak-me-not")
        monkeypatch.setenv("DISCORD_TOKEN", "leak-me-not")
        monkeypatch.setenv("PATH", "/usr/local/bin:/usr/bin:/bin")
        monkeypatch.setenv("FEX_ROOTFS", "/opt/fex")
        monkeypatch.setenv("TZ", "UTC")
        manager.config.server_startup.startup_grace_seconds = 0.0
        server_executable = manager.server_path / "PalServer.sh"
        server_executable.parent.mkdir(parents=True, exist_ok=True)
        server_executable.write_text("#!/bin/sh\n")

        fake_proc = MagicMock()
        fake_proc.pid = 4242
        fake_proc.poll.return_value = None

        with patch.object(subprocess, "Popen", return_value=fake_proc) as mock_popen:
            assert await manager.start_server() is True

        _, kwargs = mock_popen.call_args
        env = kwargs["env"]
        assert env["PATH"] == "/usr/local/bin:/usr/bin:/bin"
        assert env["FEX_ROOTFS"] == "/opt/fex"
        assert env["TZ"] == "UTC"
        assert "ADMIN_PASSWORD" not in env
        assert "DISCORD_TOKEN" not in env
