"""Tests for the palworld-backup CLI and supervisor configuration."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.backup import backup_manager as backup_module
from src.backup.backup_manager import EnhancedBackupManager
from src.config.monitoring.backup import BackupConfig
from src.config.palworld.settings import PalworldSettings

pytestmark = pytest.mark.unit


def _make_config(tmp_path):
    return SimpleNamespace(
        paths=SimpleNamespace(
            server_dir=tmp_path / "server",
            backup_dir=tmp_path / "backups",
        ),
        backup=BackupConfig(enabled=True),
        palworld_settings=PalworldSettings(
            AdminPassword="cli-admin",
            ServerPassword="cli-join",
        ),
    )


def _write_saved_world(tmp_path):
    saved = tmp_path / "server" / "Pal" / "Saved"
    config_dir = saved / "Config" / "LinuxServer"
    save_dir = saved / "SaveGames" / "world"
    config_dir.mkdir(parents=True)
    save_dir.mkdir(parents=True)
    (save_dir / "level.sav").write_text("world-data", encoding="utf-8")
    (config_dir / "PalWorldSettings.ini").write_text(
        "[/Script/Pal.PalGameWorldSettings]\n"
        'OptionSettings=(AdminPassword="old",ServerPassword="old")\n',
        encoding="utf-8",
    )
    return saved, save_dir, config_dir / "PalWorldSettings.ini"


def test_cli_help_exits_zero_without_starting_scheduler(monkeypatch, capsys):
    scheduled = []

    def fake_run(coro, *args, **kwargs):
        scheduled.append(coro)
        close = getattr(coro, "close", None)
        if close is not None:
            close()

    monkeypatch.setattr(backup_module.asyncio, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["palworld-backup", "--help"])

    exit_code = 0
    try:
        backup_module.main()
    except SystemExit as exc:
        exit_code = exc.code

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "create" in output
    assert "restore" in output
    assert not scheduled


def test_cli_create_success(monkeypatch, capsys, tmp_path):
    _write_saved_world(tmp_path)
    config = _make_config(tmp_path)
    calls = []
    original_create = EnhancedBackupManager.create_backup

    async def recording_create(self, name=None, backup_type="manual"):
        calls.append({"name": name, "backup_type": backup_type})
        return await original_create(self, name=name, backup_type=backup_type)

    async def fail_scheduler(self):
        raise AssertionError("create must not start the backup scheduler")

    monkeypatch.setattr(backup_module, "get_config", lambda: config)
    monkeypatch.setattr(EnhancedBackupManager, "create_backup", recording_create)
    monkeypatch.setattr(EnhancedBackupManager, "start_backup_scheduler", fail_scheduler)

    exit_code = backup_module.main(["create", "--name", "cli"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert calls == [{"name": "cli", "backup_type": "manual"}]
    backups = list((tmp_path / "backups").glob("*.tar.gz"))
    assert len(backups) == 1
    assert backups[0].name in captured.out
    assert str(backups[0]) in captured.out


def test_cli_create_failure_result_returns_nonzero(monkeypatch, capsys, tmp_path):
    config = _make_config(tmp_path)
    monkeypatch.setattr(backup_module, "get_config", lambda: config)

    exit_code = backup_module.main(["create"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "fail" in captured.err.lower()
    assert "Source directory" in captured.err
    assert "Traceback" not in (captured.out + captured.err)
    assert config.palworld_settings.AdminPassword not in (captured.out + captured.err)
    assert config.palworld_settings.ServerPassword not in (captured.out + captured.err)


def test_cli_create_config_error_returns_nonzero(monkeypatch, capsys):
    def broken_get_config():
        raise RuntimeError("config file unreadable")

    monkeypatch.setattr(backup_module, "get_config", broken_get_config)

    exit_code = backup_module.main(["create"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "could not initialize backup manager" in captured.err
    assert "config file unreadable" in captured.err
    assert "Traceback" not in (captured.out + captured.err)


def test_cli_create_manager_init_error_returns_nonzero(monkeypatch, capsys, tmp_path):
    config = _make_config(tmp_path)

    def broken_manager(cfg):
        raise OSError("cannot create backup directory")

    monkeypatch.setattr(backup_module, "get_config", lambda: config)
    monkeypatch.setattr(backup_module, "EnhancedBackupManager", broken_manager)

    exit_code = backup_module.main(["create"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "could not initialize backup manager" in captured.err
    assert "cannot create backup directory" in captured.err
    assert "Traceback" not in (captured.out + captured.err)


def test_cli_create_exception_returns_nonzero(monkeypatch, capsys, tmp_path):
    config = _make_config(tmp_path)

    class FailingManager:
        def __init__(self, cfg):
            self.config = cfg

        async def create_backup(self, name=None, backup_type="manual"):
            raise RuntimeError("disk full")

    monkeypatch.setattr(backup_module, "get_config", lambda: config)
    monkeypatch.setattr(backup_module, "EnhancedBackupManager", FailingManager)

    exit_code = backup_module.main(["create"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "Backup create failed: disk full" in captured.err
    assert "Traceback" not in (captured.out + captured.err)


def test_cli_no_args_runs_scheduler_loop(monkeypatch):
    scheduled = []

    def fake_run(coro, *args, **kwargs):
        scheduled.append(coro)
        close = getattr(coro, "close", None)
        if close is not None:
            close()
        return 0

    monkeypatch.setattr(backup_module.asyncio, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["palworld-backup"])

    assert backup_module.main() == 0
    assert len(scheduled) == 1


def test_cli_restore_success(monkeypatch, capsys, tmp_path):
    _saved, save_dir, ini_path = _write_saved_world(tmp_path)
    config = _make_config(tmp_path)
    manager = EnhancedBackupManager(config)

    import asyncio

    backup_result = asyncio.run(manager.create_backup(name="cli", backup_type="manual"))
    assert backup_result["success"], backup_result

    (save_dir / "level.sav").write_text("corrupted", encoding="utf-8")
    ini_path.write_text("corrupted", encoding="utf-8")

    monkeypatch.setattr(backup_module, "get_config", lambda: config)

    exit_code = backup_module.main(["restore", backup_result["filepath"]])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert (save_dir / "level.sav").read_text(encoding="utf-8") == "world-data"
    restored_ini = ini_path.read_text(encoding="utf-8")
    assert "cli-admin" in restored_ini
    assert "cli-join" in restored_ini
    assert "restor" in captured.out.lower()


def test_cli_restore_missing_file_returns_nonzero(monkeypatch, capsys, tmp_path):
    config = _make_config(tmp_path)
    monkeypatch.setattr(backup_module, "get_config", lambda: config)

    missing = tmp_path / "does-not-exist.tar.gz"
    exit_code = backup_module.main(["restore", str(missing)])
    captured = capsys.readouterr()

    assert exit_code != 0
    assert "exist" in (captured.out + captured.err).lower()


def test_cli_restore_directory_path_returns_nonzero(monkeypatch, capsys, tmp_path):
    config = _make_config(tmp_path)
    monkeypatch.setattr(backup_module, "get_config", lambda: config)

    exit_code = backup_module.main(["restore", str(tmp_path)])
    captured = capsys.readouterr()

    assert exit_code != 0
    assert "file" in (captured.out + captured.err).lower()


def test_cli_restore_invalid_archive_returns_nonzero(monkeypatch, capsys, tmp_path):
    _write_saved_world(tmp_path)
    config = _make_config(tmp_path)
    monkeypatch.setattr(backup_module, "get_config", lambda: config)

    bad_archive = tmp_path / "bad.tar.gz"
    bad_archive.write_text("not a tar archive", encoding="utf-8")

    exit_code = backup_module.main(["restore", str(bad_archive)])
    captured = capsys.readouterr()

    assert exit_code != 0
    assert "fail" in (captured.out + captured.err).lower()


def test_supervisor_has_only_one_backup_scheduler():
    conf = Path(__file__).resolve().parent.parent / "docker" / "supervisor" / "palworld.conf"
    content = conf.read_text(encoding="utf-8")

    assert "[program:backup-scheduler]" not in content
    assert "src.backup.backup_manager" not in content
    assert "[program:python-manager]" in content
    assert "[program:health-monitor]" in content
