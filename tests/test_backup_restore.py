"""Regression tests for backup password masking and restore round trips."""

import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.backup.backup_manager import EnhancedBackupManager
from src.config.monitoring.backup import BackupConfig
from src.config.palworld.settings import PalworldSettings

pytestmark = pytest.mark.unit


def _make_config(tmp_path, admin_password="current-admin", server_password="current-join"):
    return SimpleNamespace(
        paths=SimpleNamespace(
            server_dir=tmp_path / "server",
            backup_dir=tmp_path / "backups",
        ),
        backup=BackupConfig(enabled=True),
        palworld_settings=PalworldSettings(
            AdminPassword=admin_password,
            ServerPassword=server_password,
        ),
    )


def _write_world_and_ini(tmp_path, admin="old-admin", server="old-join"):
    saved = tmp_path / "server" / "Pal" / "Saved"
    config_dir = saved / "Config" / "LinuxServer"
    save_dir = saved / "SaveGames" / "world"
    config_dir.mkdir(parents=True)
    save_dir.mkdir(parents=True)
    (save_dir / "level.sav").write_text("world-data", encoding="utf-8")
    ini_path = config_dir / "PalWorldSettings.ini"
    ini_path.write_text(
        "[/Script/Pal.PalGameWorldSettings]\n"
        f'OptionSettings=(AdminPassword="{admin}",'
        f'ServerPassword="{server}",ServerName="Test Server")\n',
        encoding="utf-8",
    )
    return saved, save_dir, ini_path


@pytest.mark.asyncio
async def test_backup_masks_passwords_in_every_ini_member_without_touching_live(tmp_path):
    _saved, _save_dir, ini_path = _write_world_and_ini(tmp_path)
    config = _make_config(tmp_path)
    manager = EnhancedBackupManager(config)

    result = await manager.create_backup(name="mask", backup_type="manual")
    assert result.get("success"), result

    import tarfile

    with tarfile.open(result["filepath"], "r:gz") as tar:
        members = [m for m in tar.getmembers() if m.name.endswith("PalWorldSettings.ini")]
        assert members, "PalWorldSettings.ini missing from backup archive"
        for member in members:
            text = tar.extractfile(member).read().decode("utf-8", "replace")
            assert "old-admin" not in text
            assert "old-join" not in text
            assert "AdminPassword=" in text
            assert "ServerPassword=" in text
            assert "OptionSettings=(" in text

    # Masking happens on the snapshot copy, never on the live config.
    live_text = ini_path.read_text(encoding="utf-8")
    assert "old-admin" in live_text
    assert "old-join" in live_text


@pytest.mark.asyncio
async def test_restore_injects_current_passwords_round_trip(tmp_path):
    _saved, save_dir, ini_path = _write_world_and_ini(tmp_path)
    config = _make_config(tmp_path, admin_password="new-admin", server_password="new-join")
    manager = EnhancedBackupManager(config)

    backup_result = await manager.create_backup(name="roundtrip", backup_type="manual")
    assert backup_result.get("success"), backup_result

    # Corrupt live data after the backup to prove restore replaces it.
    (save_dir / "level.sav").write_text("corrupted", encoding="utf-8")
    ini_path.write_text(
        "[/Script/Pal.PalGameWorldSettings]\n"
        'OptionSettings=(AdminPassword="changed",ServerPassword="changed")\n',
        encoding="utf-8",
    )

    restore_result = await manager.restore_backup(Path(backup_result["filepath"]))
    assert restore_result.get("success"), restore_result

    restored = ini_path.read_text(encoding="utf-8")
    assert "new-admin" in restored
    assert "new-join" in restored
    assert "__MASKED_PASSWORD__" not in restored
    assert "old-admin" not in restored
    assert "old-join" not in restored
    assert "AdminPassword=" in restored
    assert "ServerPassword=" in restored
    assert (save_dir / "level.sav").read_text(encoding="utf-8") == "world-data"


@pytest.mark.asyncio
async def test_restore_rolls_back_original_files_when_staging_move_fails(tmp_path):
    _saved, save_dir, ini_path = _write_world_and_ini(tmp_path)
    config = _make_config(tmp_path, admin_password="new-admin", server_password="new-join")
    manager = EnhancedBackupManager(config)

    backup_result = await manager.create_backup(name="rollback", backup_type="manual")
    assert backup_result.get("success"), backup_result

    (save_dir / "level.sav").write_text("pre-restore-world", encoding="utf-8")
    pre_restore_ini = (
        "[/Script/Pal.PalGameWorldSettings]\n"
        'OptionSettings=(AdminPassword="pre-restore",ServerPassword="pre-restore")\n'
    )
    ini_path.write_text(pre_restore_ini, encoding="utf-8")

    real_move = shutil.move
    move_count = 0

    def fail_on_first_staged_move(source, destination):
        nonlocal move_count
        move_count += 1
        if move_count == 3:
            raise OSError("staging move failed")
        return real_move(source, destination)

    with patch("shutil.move", side_effect=fail_on_first_staged_move):
        restore_result = await manager.restore_backup(Path(backup_result["filepath"]))

    assert restore_result["success"] is False
    assert "staging move failed" in restore_result["error"]
    # Both originals were moved to recovery before the failure and rolled back.
    assert (save_dir / "level.sav").read_text(encoding="utf-8") == "pre-restore-world"
    assert ini_path.read_text(encoding="utf-8") == pre_restore_ini
