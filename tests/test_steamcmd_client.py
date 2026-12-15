"""Tests for SteamCMD client."""

import asyncio
import os
import signal
import sys
import pytest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch, PropertyMock

from src.clients.steamcmd_client import (
    SteamCMDManager,
    is_state_0x6_failure,
    parse_app_info_build_id,
    parse_appmanifest_build_id,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def steamcmd_path(tmp_path):
    """Create a steamcmd directory with steamcmd.sh."""
    d = tmp_path / "steamcmd"
    d.mkdir()
    script = d / "steamcmd.sh"
    script.write_text("#!/bin/bash\necho 'steamcmd'")
    script.chmod(0o755)
    return d


@pytest.fixture
def steamcmd_manager(steamcmd_path):
    """SteamCMDManager fixture with existing steamcmd.sh."""
    logger = MagicMock()
    return SteamCMDManager(steamcmd_path, logger)


class TestSteamCMDManager:
    """Tests for SteamCMDManager."""

    def test_init(self, steamcmd_manager, steamcmd_path):
        assert steamcmd_manager.steamcmd_path == steamcmd_path
        assert steamcmd_manager.steamcmd_script == steamcmd_path / "steamcmd.sh"

    def test_validate_steamcmd_success(self, steamcmd_manager):
        assert steamcmd_manager.validate_steamcmd() is True

    def test_validate_steamcmd_not_exists(self, steamcmd_manager):
        with patch.object(Path, "exists", return_value=False):
            assert steamcmd_manager.validate_steamcmd() is False

    def test_validate_steamcmd_not_file(self, steamcmd_manager):
        with patch.object(Path, "is_file", return_value=False):
            assert steamcmd_manager.validate_steamcmd() is False

    async def test_run_and_stream_timeout(self, steamcmd_manager):
        """_run_and_stream raises on timeout."""
        with patch("asyncio.create_subprocess_exec") as mock_create:
            process = AsyncMock()
            process.kill = MagicMock()
            process.wait.side_effect = asyncio.TimeoutError("timed out")
            process.stdout.readline = AsyncMock(return_value=b"")
            process.stderr.readline = AsyncMock(return_value=b"")
            mock_create.return_value = process
            with pytest.raises(asyncio.TimeoutError):
                await steamcmd_manager._run_and_stream(
                    ["test"], {}, str(steamcmd_manager.steamcmd_path), 1
                )

    async def test_ensure_updated_no_steamcmd(self, steamcmd_manager):
        with patch.object(steamcmd_manager, "validate_steamcmd", return_value=False):
            assert await steamcmd_manager._ensure_updated() is False

    async def test_ensure_updated_timeout(self, steamcmd_manager):
        with (
            patch.object(steamcmd_manager, "validate_steamcmd", return_value=True),
            patch.object(steamcmd_manager, "_run_and_stream") as mock_ras,
        ):
            mock_ras.side_effect = asyncio.TimeoutError("timed out")
            assert await steamcmd_manager._ensure_updated() is True

    async def test_run_command_no_steamcmd(self, steamcmd_manager):
        with patch.object(steamcmd_manager, "validate_steamcmd", return_value=False):
            assert await steamcmd_manager.run_command(["+quit"]) == (False, [])

    async def test_run_command_success(self, steamcmd_manager):
        with (
            patch.object(steamcmd_manager, "validate_steamcmd", return_value=True),
            patch.object(steamcmd_manager, "_ensure_updated", AsyncMock(return_value=True)),
            patch.object(steamcmd_manager, "_run_and_stream", AsyncMock(return_value=(0, []))),
        ):
            assert await steamcmd_manager.run_command(["+quit"]) == (True, [])

    async def test_run_command_failure(self, steamcmd_manager):
        with (
            patch.object(steamcmd_manager, "validate_steamcmd", return_value=True),
            patch.object(steamcmd_manager, "_ensure_updated", AsyncMock(return_value=True)),
            patch.object(
                steamcmd_manager, "_run_and_stream", AsyncMock(return_value=(1, ["error"]))
            ),
        ):
            assert await steamcmd_manager.run_command(["+quit"]) == (False, ["error"])

    async def test_run_command_timeout(self, steamcmd_manager):
        with (
            patch.object(steamcmd_manager, "validate_steamcmd", return_value=True),
            patch.object(steamcmd_manager, "_ensure_updated", AsyncMock(return_value=True)),
            patch.object(steamcmd_manager, "_run_and_stream") as mock_ras,
        ):
            mock_ras.side_effect = asyncio.TimeoutError("timed out")
            assert await steamcmd_manager.run_command(["+quit"]) == (False, [])

    async def test_run_command_exception(self, steamcmd_manager):
        with (
            patch.object(steamcmd_manager, "validate_steamcmd", return_value=True),
            patch.object(steamcmd_manager, "_ensure_updated", AsyncMock(return_value=True)),
            patch.object(steamcmd_manager, "_run_and_stream") as mock_ras,
        ):
            mock_ras.side_effect = Exception("Unexpected error")
            assert await steamcmd_manager.run_command(["+quit"]) == (False, [])


def test_is_state_0x6_failure_exact_marker():
    """Exact configured app id + state 0x6 marker classifies as recoverable."""
    lines = [
        "Update state (0x5) verifying, progress: 0.99 (238 / 240)",
        "App '2394010' state is 0x6 after update job.",
        "Success! App '2394010' already up to date.",
    ]
    assert is_state_0x6_failure(lines, 2394010) is True


def test_is_state_0x6_failure_missing_period():
    """The exact marker without its trailing period does not classify."""
    lines = ["App '2394010' state is 0x6 after update job"]
    assert is_state_0x6_failure(lines, 2394010) is False


def test_is_state_0x6_failure_different_app_id():
    """A 0x6 marker for another app id does not classify."""
    lines = ["App '2394020' state is 0x6 after update job."]
    assert is_state_0x6_failure(lines, 2394010) is False


def test_is_state_0x6_failure_different_state():
    """The same app id with a different state does not classify."""
    lines = ["App '2394010' state is 0x4 after update job."]
    assert is_state_0x6_failure(lines, 2394010) is False


def test_is_state_0x6_failure_unrelated_nonzero_output():
    """Unrelated lines containing 0x6 but no app state marker do not classify."""
    lines = [
        "Error code 0x6 while reading manifest",
        "Downloaded 100 MB, checksum 0x6a3f",
        "update job failed",
    ]
    assert is_state_0x6_failure(lines, 2394010) is False


def test_is_state_0x6_failure_appended_text_after_marker():
    """Marker anchored end-of-line: a true marker with trailing text after
    the period is not classified as the exact 0x6 failure (TEST-01)."""
    lines = ["App '2394010' state is 0x6 after update job. extra output"]
    assert is_state_0x6_failure(lines, 2394010) is False


class TestSteamCMDProcessGroupAndUpdateCheck:
    """U03: process group lifecycle and read-only build id checks."""

    async def test_run_and_stream_starts_new_session(self, steamcmd_manager, tmp_path):
        class QuickProcess:
            pid = 4343

            def __init__(self):
                self.stdout = asyncio.StreamReader()
                self.stderr = asyncio.StreamReader()
                self.stdout.feed_eof()
                self.stderr.feed_eof()

            async def wait(self):
                return 0

        exec_mock = AsyncMock(return_value=QuickProcess())
        with patch(
            "src.clients.steamcmd_client.asyncio.create_subprocess_exec",
            new=exec_mock,
        ):
            result = await steamcmd_manager._run_and_stream(
                ["steamcmd"], {}, str(tmp_path), timeout=5
            )
        assert result == (0, [])
        assert exec_mock.await_args.kwargs.get("start_new_session") is True

    async def test_run_and_stream_timeout_fake_process_kills_without_killpg(
        self, steamcmd_manager, tmp_path, monkeypatch
    ):
        """R4 safety: fake process has no real process group; only kill()."""

        class FakeProcess:
            pid = 4242

            def __init__(self):
                self.stdout = asyncio.StreamReader()
                self.stderr = asyncio.StreamReader()
                self.stdout.feed_eof()
                self.stderr.feed_eof()
                self.killed = False

            async def wait(self):
                await asyncio.sleep(5)
                return 0

            def kill(self):
                self.killed = True

        proc = FakeProcess()
        killpg = MagicMock()
        monkeypatch.setattr(os, "killpg", killpg)
        monkeypatch.setattr(
            "src.clients.steamcmd_client.asyncio.create_subprocess_exec",
            AsyncMock(return_value=proc),
        )
        with pytest.raises(asyncio.TimeoutError):
            await steamcmd_manager._run_and_stream(
                ["steamcmd"], {}, str(tmp_path), timeout=0.05
            )
        assert proc.killed is True
        killpg.assert_not_called()

    async def test_run_and_stream_timeout_kills_real_process_group(
        self, steamcmd_manager, tmp_path, monkeypatch
    ):
        real_exec = asyncio.create_subprocess_exec
        spawned = {}

        async def capturing_exec(*args, **kwargs):
            proc = await real_exec(*args, **kwargs)
            spawned["proc"] = proc
            spawned["kwargs"] = kwargs
            return proc

        real_killpg = os.killpg
        killpg_calls = []

        def spy_killpg(pgid, sig):
            killpg_calls.append((pgid, sig))
            return real_killpg(pgid, sig)

        monkeypatch.setattr(os, "killpg", spy_killpg)
        monkeypatch.setattr(
            "src.clients.steamcmd_client.asyncio.create_subprocess_exec",
            capturing_exec,
        )
        with pytest.raises(asyncio.TimeoutError):
            await steamcmd_manager._run_and_stream(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                dict(os.environ),
                str(tmp_path),
                timeout=0.1,
            )
        proc = spawned["proc"]
        assert spawned["kwargs"].get("start_new_session") is True
        assert killpg_calls
        assert killpg_calls[0] == (proc.pid, signal.SIGKILL)
        assert proc.returncode is not None

    async def test_run_and_stream_cancel_kills_real_process_group(
        self, steamcmd_manager, tmp_path, monkeypatch
    ):
        real_exec = asyncio.create_subprocess_exec
        spawned = {}

        async def capturing_exec(*args, **kwargs):
            proc = await real_exec(*args, **kwargs)
            spawned["proc"] = proc
            return proc

        real_killpg = os.killpg
        killpg_calls = []

        def spy_killpg(pgid, sig):
            killpg_calls.append((pgid, sig))
            return real_killpg(pgid, sig)

        monkeypatch.setattr(os, "killpg", spy_killpg)
        monkeypatch.setattr(
            "src.clients.steamcmd_client.asyncio.create_subprocess_exec",
            capturing_exec,
        )
        task = asyncio.create_task(
            steamcmd_manager._run_and_stream(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                dict(os.environ),
                str(tmp_path),
                timeout=30,
            )
        )
        for _ in range(200):
            if "proc" in spawned:
                break
            await asyncio.sleep(0.01)
        assert "proc" in spawned
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert killpg_calls
        assert killpg_calls[0] == (spawned["proc"].pid, signal.SIGKILL)
        assert spawned["proc"].returncode is not None

    async def test_ensure_updated_tolerates_timeout_error(self, steamcmd_manager):
        """Warm-up timeout raises plain TimeoutError and is tolerated."""
        with (
            patch.object(steamcmd_manager, "validate_steamcmd", return_value=True),
            patch.object(
                steamcmd_manager,
                "_run_and_stream",
                AsyncMock(side_effect=asyncio.TimeoutError()),
            ),
        ):
            assert await steamcmd_manager._ensure_updated() is True

    def test_parse_appmanifest_build_id(self):
        text = '"AppState"\n{\n\t"appid"\t\t"2394010"\n\t"buildid"\t\t"23956071"\n}\n'
        assert parse_appmanifest_build_id(text) == "23956071"
        assert parse_appmanifest_build_id('"AppState"\n{\n}\n') is None

    def test_read_installed_build_id_is_read_only(self, steamcmd_manager, tmp_path):
        manifest = tmp_path / "steamapps" / "appmanifest_2394010.acf"
        manifest.parent.mkdir(parents=True)
        content = '"AppState"\n{\n\t"buildid"\t\t"23956071"\n}\n'
        manifest.write_text(content, encoding="utf-8")
        before = manifest.stat()

        assert steamcmd_manager.read_installed_build_id(manifest) == "23956071"
        assert manifest.read_text(encoding="utf-8") == content
        assert manifest.stat().st_mtime_ns == before.st_mtime_ns
        assert steamcmd_manager.read_installed_build_id(tmp_path / "missing.acf") is None

    def test_parse_app_info_build_id_public_branch_for_app(self):
        lines = [
            "Loading Steam API...OK",
            '"2394010"',
            "{",
            '\t"depots"',
            "\t{",
            '\t\t"branches"',
            "\t\t{",
            '\t\t\t"beta"',
            "\t\t\t{",
            '\t\t\t\t"buildid"\t\t"99999999"',
            "\t\t\t}",
            '\t\t\t"public"',
            "\t\t\t{",
            '\t\t\t\t"buildid"\t\t"23956072"',
            "\t\t\t}",
            "\t\t}",
            "\t}",
            "}",
        ]
        assert parse_app_info_build_id(lines, 2394010) == "23956072"
        assert parse_app_info_build_id(lines, 9999999) is None
        assert parse_app_info_build_id(["no build info"]) is None

    async def test_fetch_latest_build_id_uses_read_only_app_info_print(
        self, steamcmd_manager
    ):
        output = [
            '"2394010"',
            "{",
            '\t"depots"',
            "\t{",
            '\t\t"branches"',
            "\t\t{",
            '\t\t\t"public"',
            "\t\t\t{",
            '\t\t\t\t"buildid"\t\t"23956072"',
            "\t\t\t}",
            "\t\t}",
            "\t}",
            "}",
        ]
        run_mock = AsyncMock(return_value=(True, output))
        with patch.object(steamcmd_manager, "run_command", run_mock):
            assert await steamcmd_manager.fetch_latest_build_id(2394010) == "23956072"

        commands = run_mock.await_args.args[0]
        assert "+app_info_print" in commands
        assert "2394010" in commands
        assert "+app_update" not in commands

        with patch.object(
            steamcmd_manager, "run_command", AsyncMock(return_value=(False, []))
        ):
            assert await steamcmd_manager.fetch_latest_build_id(2394010) is None
