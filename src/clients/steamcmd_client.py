#!/usr/bin/env python3
"""
SteamCMD client for Palworld server management
Handles server file downloads and updates via SteamCMD.
"""

import os
import re
import signal
import shlex
import hashlib
import asyncio
from pathlib import Path
from typing import List

from ..logging_setup import log_server_event

_APPMANIFEST_BUILD_ID_RE = re.compile(r'"buildid"\s+"([^"]+)"')
_KEYVALUES_TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"|[{}]')


def parse_appmanifest_build_id(text: str) -> str | None:
    """Extract the installed build id from an appmanifest ACF text."""
    match = _APPMANIFEST_BUILD_ID_RE.search(text)
    return match.group(1) if match else None


def parse_app_info_build_id(lines: List[str], app_id: int | str | None = None) -> str | None:
    """Extract the public branch build id from SteamCMD app_info_print output.

    The output is Valve KeyValues text. We track the nested key path and
    return the ``buildid`` value whose immediate parent is ``public`` (the
    branch installed by ``+app_update``).
    """
    tokens: list[str] = []
    for line in lines:
        tokens.extend(_KEYVALUES_TOKEN_RE.findall(line))

    path: list[str | None] = []
    pending_key: str | None = None
    for token in tokens:
        if token == "{":
            path.append(pending_key)
            pending_key = None
        elif token == "}":
            if path:
                path.pop()
            pending_key = None
        elif token.startswith('"') and token.endswith('"'):
            value = token[1:-1]
            if pending_key is None:
                pending_key = value
            else:
                key, pending_key = pending_key, None
                if key == "buildid" and path and path[-1] == "public":
                    if app_id is None or str(app_id) in path:
                        return value
    return None


def is_state_0x6_failure(output_lines: List[str], app_id: int | str) -> bool:
    """Return True when the SteamCMD output contains the exact state-0x6
    failure marker for the requested app.

    SteamCMD reports a failed/aborted update like::

        App '2394010' state is 0x6 after update job.

    State 0x6 is the Steam "Update Required" failure that leaves the app
    stuck until its appmanifest/+downloading metadata is cleared. We match
    the app id and the state together, anchored to the full marker, so a
    different app id, a different state, or unrelated output containing
    ``0x6`` does not classify as recoverable.
    """
    app = str(app_id)
    # The marker is the complete SteamCMD status line ending in a period:
    # "App '<app_id>' state is 0x6 after update job." Match the app id and
    # state together, anchored to the trailing period / end-of-line, so a
    # different app id, a different state, a missing-period line, or
    # unrelated output containing 0x6 does not classify as recoverable.
    pattern = re.compile(rf"App '{re.escape(app)}' state is 0x6 after update job\.\s*$")
    return any(pattern.search(line) for line in output_lines)


class SteamCMDManager:
    """Manages SteamCMD operations for Palworld server"""

    def __init__(self, steamcmd_path: Path, logger):
        self.steamcmd_path = steamcmd_path
        self.logger = logger
        self.steamcmd_script = steamcmd_path / "steamcmd.sh"

    def _steamcmd_digest(self) -> str | None:
        """Return a hex digest of the steamcmd.sh entry point.

        Used by _ensure_updated to detect whether the SteamCMD
        self-updater actually touched the binary during warm-up.
        Returns None when the file cannot be read (the caller
        treats None as "unchanged").
        """
        try:
            return hashlib.sha256(self.steamcmd_script.read_bytes()).hexdigest()
        except OSError:
            return None

    def validate_steamcmd(self) -> bool:
        """Check if SteamCMD executable exists and is executable"""
        if not self.steamcmd_script.exists():
            self.logger.error(
                "SteamCMD executable not found", script_path=str(self.steamcmd_script)
            )
            return False

        if not self.steamcmd_script.is_file():
            self.logger.error("SteamCMD path is not a file", script_path=str(self.steamcmd_script))
            return False

        import stat

        mode = self.steamcmd_script.stat().st_mode
        if not (mode & stat.S_IEXEC):
            self.logger.warning(
                "SteamCMD executable lacks execute permission, attempting to set it"
            )
            try:
                self.steamcmd_script.chmod(mode | stat.S_IEXEC)
            except PermissionError:
                self.logger.error("Failed to set execute permission for SteamCMD")
                return False

        return True

    def _make_env(self) -> dict:
        """Build environment dict for SteamCMD subprocess."""
        env = {
            **dict(os.environ),
            "STEAM_COMPAT_DATA_PATH": str(self.steamcmd_path / "steam_compat"),
            "STEAM_COMPAT_CLIENT_INSTALL_PATH": str(self.steamcmd_path),
        }
        (self.steamcmd_path / "steam_compat").mkdir(parents=True, exist_ok=True)
        return env

    def read_installed_build_id(self, appmanifest_path: Path) -> str | None:
        """Read the installed build id from appmanifest_<app>.acf.

        Read-only: never creates or modifies the manifest. Returns None when
        the manifest is missing/unreadable or carries no buildid.
        """
        try:
            text = Path(appmanifest_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return parse_appmanifest_build_id(text)

    async def fetch_latest_build_id(
        self, app_id: int | str, timeout: int = 120
    ) -> str | None:
        """Query the latest public build id without mutating the live install.

        Uses SteamCMD's read-only ``+app_info_print`` command. Returns None
        when SteamCMD fails or the output carries no public buildid.
        """
        commands = ["+login", "anonymous", "+app_info_print", str(app_id), "+quit"]
        success, lines = await self.run_command(commands, timeout=timeout)
        if not success:
            return None
        return parse_app_info_build_id(lines, app_id)

    def _kill_process_tree(self, process) -> None:
        """Kill a subprocess and, for a real child, its whole process group.

        ``start_new_session=True`` makes the child a session/process-group
        leader, so killing its group reaps grandchildren (FEX bash wrappers,
        x86 steamcmd). Fake processes used in tests are not real
        ``asyncio.subprocess.Process`` instances and have no real group: only
        ``process.kill()`` is called for them.
        """
        if isinstance(process, asyncio.subprocess.Process):
            try:
                pgid = os.getpgid(process.pid)
            except (ProcessLookupError, OSError):
                pgid = None
            if pgid is not None:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, OSError):
                    pass
        try:
            process.kill()
        except (ProcessLookupError, OSError):
            pass

    async def _terminate_process(self, process, reader_tasks: list) -> None:
        """Kill process tree, stop stream readers, and reap a real child."""
        self._kill_process_tree(process)
        for task in reader_tasks:
            task.cancel()
        if reader_tasks:
            await asyncio.gather(*reader_tasks, return_exceptions=True)
        if isinstance(process, asyncio.subprocess.Process):
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except (asyncio.TimeoutError, ProcessLookupError, OSError):
                pass

    async def _run_and_stream(
        self, cmd: list, env: dict, cwd: str, timeout: int, label: str = "SteamCMD"
    ) -> tuple[int, list[str]]:
        """Run a process and stream stdout/stderr line by line in real-time.

        Returns (returncode, all_output_lines). Raises asyncio.TimeoutError
        on timeout (never an ExceptionGroup) and kills the process group.
        Uses asyncio.create_subprocess_exec for non-blocking execution.
        """
        output_lines: list[str] = []

        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )

        async def _reader(stream, label_prefix: str):
            assert stream is not None
            while True:
                line = await stream.readline()
                if not line:
                    break
                decoded = line.decode("utf-8", errors="replace").rstrip("\n\r")
                if decoded:
                    output_lines.append(decoded)
                    self.logger.info(f"[{label}][{label_prefix}] {decoded}")

        reader_tasks = [
            asyncio.create_task(_reader(process.stdout, "out")),
            asyncio.create_task(_reader(process.stderr, "err")),
        ]

        try:
            returncode = await asyncio.wait_for(process.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            await self._terminate_process(process, reader_tasks)
            raise
        except asyncio.CancelledError:
            await self._terminate_process(process, reader_tasks)
            raise
        except BaseException:
            await self._terminate_process(process, reader_tasks)
            raise

        await asyncio.gather(*reader_tasks)
        return returncode, output_lines

    async def _ensure_updated(self) -> bool:
        """Lightweight warm-up to trigger any pending self-update.

        Returns True if it is safe to proceed with the main command.
        Returns False only when the binary was modified during a
        failed update -- a strong signal that SteamCMD would run a
        partially-overwritten (and likely broken) installation.

        All other outcomes (timeout, transient network error, update
        already applied, no update needed) return True because the
        binary remains in a known-good state.
        """
        if not self.validate_steamcmd():
            return False

        before = self._steamcmd_digest()

        warmup_parts = [str(self.steamcmd_script), "+login", "anonymous", "+quit"]
        full_cmd = ["FEXBash", "-c", shlex.join(warmup_parts)]

        env = self._make_env()

        self.logger.info(
            "Running SteamCMD warm-up to trigger any pending self-update",
            event_type="steamcmd_warmup",
        )
        try:
            rc, lines = await self._run_and_stream(
                full_cmd,
                env,
                str(self.steamcmd_path),
                timeout=120,
                label="warmup",
            )
            if rc == 0:
                self.logger.info("SteamCMD warm-up completed successfully")
                return True

            after = self._steamcmd_digest()
            if after is not None and after != before:
                self.logger.error(
                    "SteamCMD warm-up failed and the binary was "
                    "modified. Refusing to proceed -- the installation "
                    "may be partially overwritten.",
                    event_type="steamcmd_warmup_corrupt",
                    return_code=rc,
                )
                return False

            self.logger.warning(
                "SteamCMD warm-up finished with a non-zero exit, "
                "but the binary is unchanged (may be normal -- "
                "continuing).",
                event_type="steamcmd_warmup",
                return_code=rc,
            )
            return True

        except (asyncio.TimeoutError,):
            self.logger.warning(
                "SteamCMD warm-up timed out (the main command has a "
                "longer timeout, so this may still work -- continuing)."
            )
            return True

    async def run_command(self, commands: List[str], timeout: int = 600) -> tuple[bool, list[str]]:
        """Run SteamCMD commands with timeout.

        Returns (success, output_lines).
        """
        if not self.validate_steamcmd():
            return False, []

        if not await self._ensure_updated():
            return False, []

        steamcmd_command = shlex.join([str(self.steamcmd_script)] + commands)
        full_cmd = ["FEXBash", "-c", steamcmd_command]

        log_server_event(
            self.logger, "steamcmd_start", f"Executing: FEXBash -c '{steamcmd_command}'"
        )

        try:
            env = self._make_env()

            rc, lines = await self._run_and_stream(
                full_cmd, env, str(self.steamcmd_path), timeout=timeout, label="SteamCMD"
            )

            if rc == 0:
                log_server_event(
                    self.logger, "steamcmd_complete", "SteamCMD commands completed successfully"
                )
                return True, lines
            else:
                fex_env_vars = {k: v for k, v in env.items() if "FEX" in k or "STEAM_COMPAT" in k}
                self.logger.error(
                    "SteamCMD commands failed",
                    event_type="steamcmd_fail",
                    return_code=rc,
                    last_lines=lines[-100:],
                    env_vars=fex_env_vars,
                )
                return False, lines

        except (asyncio.TimeoutError,):
            self.logger.error(
                f"SteamCMD timeout after {timeout} seconds", event_type="steamcmd_fail"
            )
            return False, []
        except Exception as e:
            self.logger.error(f"SteamCMD execution error: {e}", event_type="steamcmd_fail")
            return False, []
