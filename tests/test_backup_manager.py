"""Tests for the backup manager."""

import pytest
from pathlib import Path
from unittest.mock import MagicMock, AsyncMock, patch, PropertyMock

from src.backup.backup_manager import EnhancedBackupManager, BackupInfo

pytestmark = pytest.mark.unit


class TestEnhancedBackupManager:
    """FS-14.x: Backup manager behavior."""

    @pytest.fixture
    def manager(self, palworld_config):
        return EnhancedBackupManager(palworld_config)

    def test_init_creates_backup_dir(self, tmp_path):
        """FS-14.1: Creates backup directory."""
        config = MagicMock()
        config.paths = MagicMock()
        config.paths.backup_dir = tmp_path / "backups"
        config.paths.server_dir = tmp_path / "server"

        manager = EnhancedBackupManager(config)
        assert (tmp_path / "backups").exists()

    def test_backup_info_dataclass(self):
        """FS-14.4: BackupInfo fields."""
        import datetime

        info = BackupInfo(
            filename="test.tar.gz",
            filepath=Path("/backups/test.tar.gz"),
            size_bytes=1024,
            created_time=datetime.datetime.now(),
            backup_type="daily",
        )
        assert info.filename == "test.tar.gz"
        assert info.backup_type == "daily"

    def test_determine_backup_type_daily(self, manager):
        """FS-14.2: Default is daily."""
        import datetime

        dt = datetime.datetime(2024, 6, 15, 10, 0)
        assert manager._determine_backup_type(dt) == "daily"

    def test_determine_backup_type_weekly(self, manager):
        """FS-14.2: Sunday at schedule_time is weekly."""
        import datetime

        manager.config.backup.schedule_time = "03:00"
        # Sunday = weekday 6
        dt = datetime.datetime(2024, 6, 16, 3, 0)
        assert manager._determine_backup_type(dt) == "weekly"

    def test_determine_backup_type_monthly(self, manager):
        """FS-14.2: 1st at schedule_time is monthly."""
        import datetime

        manager.config.backup.schedule_time = "02:00"
        dt = datetime.datetime(2024, 7, 1, 2, 0)
        assert manager._determine_backup_type(dt) == "monthly"

    def test_backup_disabled_skips_scheduler(self, palworld_config):
        """FS-14.1: Scheduler won't start when disabled."""
        palworld_config.backup.enabled = False
        manager = EnhancedBackupManager(palworld_config)
        import asyncio

        asyncio.run(manager.start_backup_scheduler())
        assert manager._running is False

    @pytest.mark.asyncio
    async def test_create_backup_source_missing(self, manager, tmp_path):
        """FS-14.3: Returns error when source missing."""
        manager.source_dir = tmp_path / "nonexistent" / "source"
        manager.backup_dir = tmp_path / "backups"
        manager.backup_dir.mkdir(parents=True, exist_ok=True)
        result = await manager.create_backup()
        assert result["success"] is False
        assert "Source directory does not exist" in result["error"]

    def test_list_backups_empty(self, manager, tmp_path):
        """FS-14: Empty directory returns empty list."""
        manager.backup_dir = tmp_path
        assert manager.list_backups() == []

    def test_list_backups_with_files(self, manager, tmp_path):
        """FS-14.4: Lists backup files with metadata."""
        (tmp_path / "daily_auto_20240101_120000.tar.gz").write_text("data")
        (tmp_path / "manual_backup.tar.gz").write_text("data")
        manager.backup_dir = tmp_path

        backups = manager.list_backups()
        assert len(backups) == 2

    def test_cleanup_old_backups(self, manager, tmp_path):
        """FS-14.4: Retention cleanup."""
        manager.backup_dir = tmp_path
        manager.retention_days = 0
        manager.retention_weeks = 0
        manager.retention_months = 0
        manager.max_backups = 0

        (tmp_path / "daily_auto_old.tar.gz").write_text("data")
        import datetime

        old_time = datetime.datetime.now() - datetime.timedelta(days=10)
        mock_info = BackupInfo(
            filename="daily_auto_old.tar.gz",
            filepath=tmp_path / "daily_auto_old.tar.gz",
            size_bytes=100,
            created_time=old_time,
            backup_type="daily",
        )
        with patch.object(manager, "list_backups", return_value=[mock_info]):
            count = manager.cleanup_old_backups()
            assert count == 1
            assert not (tmp_path / "daily_auto_old.tar.gz").exists()

    def test_get_backup_statistics(self, manager, tmp_path):
        """FS-14.8: Statistics summary."""
        manager.backup_dir = tmp_path
        stats = manager.get_backup_statistics()
        assert "total_backups" in stats
        assert "total_size_bytes" in stats
        assert "retention_policy" in stats

    @pytest.mark.asyncio
    async def test_restore_backup_nonexistent(self, manager):
        """FS-14.x: Restore with nonexistent file returns error."""
        result = await manager.restore_backup(Path("/nonexistent/backup.tar.gz"))
        assert result["success"] is False
        assert "does not exist" in result["error"]

    @pytest.mark.asyncio
    async def test_restore_backup_validates_archive(self, manager, tmp_path):
        """FS-14.x: Invalid archive returns error."""
        fake_backup = tmp_path / "bad_backup.tar.gz"
        fake_backup.write_text("not a tar archive")
        result = await manager.restore_backup(fake_backup)
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_restore_backup_success(self, tmp_path):
        """FS-14.x: Valid backup restores SaveGames and Config."""
        import datetime
        import tarfile

        server_dir = tmp_path / "server" / "Pal" / "Saved"
        backup_dir = tmp_path / "backups"
        config_dir = server_dir / "Config" / "LinuxServer"
        save_dir = server_dir / "SaveGames" / "world"

        config_dir.mkdir(parents=True)
        save_dir.mkdir(parents=True)

        (save_dir / "level.sav").write_text("world_data")
        (config_dir / "PalWorldSettings.ini").write_text("config_data")

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = backup_dir
        manager = EnhancedBackupManager(config)

        # Create a backup first
        result = await manager.create_backup("test_restore", "manual")
        assert result["success"]
        backup_path = Path(result["filepath"])

        # Modify source data to ensure restore actually replaces it
        (save_dir / "level.sav").write_text("corrupted")
        assert (save_dir / "level.sav").read_text() == "corrupted"

        # Restore
        restore_result = await manager.restore_backup(backup_path)
        assert restore_result["success"], f"Restore failed: {restore_result.get('error')}"

        # Verify restored content
        assert (save_dir / "level.sav").exists()
        assert (save_dir / "level.sav").read_text() == "world_data"

    @pytest.mark.asyncio
    async def test_restore_backup_preserves_recovery_on_rollback_failure(self, tmp_path):
        """F-03: Failed rollback keeps recovery artifacts for manual recovery."""
        import shutil

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = tmp_path / "backups"
        save_dir = config.paths.server_dir / "Pal" / "Saved" / "SaveGames" / "world"
        save_dir.mkdir(parents=True)
        (save_dir / "first.sav").write_text("first")
        (save_dir / "second.sav").write_text("second")

        manager = EnhancedBackupManager(config)
        backup_result = await manager.create_backup("rollback_failure", "manual")
        assert backup_result["success"]

        real_move = shutil.move
        move_count = 0

        def move_with_failures(source, destination):
            nonlocal move_count
            move_count += 1
            if move_count == 2:
                raise OSError("original move failed")
            if move_count == 3:
                raise OSError("rollback move failed")
            return real_move(source, destination)

        with patch("shutil.move", side_effect=move_with_failures):
            result = await manager.restore_backup(Path(backup_result["filepath"]))

        assert result["success"] is False
        assert "rollback failed" in result["error"].lower()
        assert "recovery directory preserved" in result["error"].lower()

        recovery_dir = Path(result["recovery_dir"])
        assert recovery_dir.exists()
        assert (recovery_dir / "_manifest.json").exists()
        assert any(path.name != "_manifest.json" for path in recovery_dir.iterdir())

    @pytest.mark.asyncio
    async def test_restore_backup_rejects_path_traversal(self, tmp_path):
        """R2-P1-01: Archive with .. traversal is rejected."""
        import tarfile

        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        malicious = tmp_path / "escape.tar.gz"
        with tarfile.open(malicious, "w:gz") as tar:
            info = tarfile.TarInfo(name="SaveGames/../../etc/passwd")
            info.type = tarfile.REGTYPE
            tar.addfile(info, b"hacked")

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = backup_dir
        manager = EnhancedBackupManager(config)

        result = await manager.restore_backup(malicious)
        assert result["success"] is False
        assert "traversal" in result["error"]

    @pytest.mark.asyncio
    async def test_restore_backup_rejects_absolute_path(self, tmp_path):
        """R2-P1-01: Archive with absolute path is rejected."""
        import tarfile

        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        malicious = tmp_path / "absolute.tar.gz"
        with tarfile.open(malicious, "w:gz") as tar:
            info = tarfile.TarInfo(name="/etc/passwd")
            info.type = tarfile.REGTYPE
            tar.addfile(info, b"hacked")

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = backup_dir
        manager = EnhancedBackupManager(config)

        result = await manager.restore_backup(malicious)
        assert result["success"] is False
        assert "absolute" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_restore_backup_rejects_symlink(self, tmp_path):
        """R2-P1-01: Archive with symlink is rejected."""
        import tarfile

        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        malicious = tmp_path / "symlink.tar.gz"
        with tarfile.open(malicious, "w:gz") as tar:
            info = tarfile.TarInfo(name="SaveGames/link")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tar.addfile(info)

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = backup_dir
        manager = EnhancedBackupManager(config)

        result = await manager.restore_backup(malicious)
        assert result["success"] is False
        assert "symbolic" in result["error"].lower() or "link" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_restore_backup_rejects_hardlink(self, tmp_path):
        """R2-P1-01: Archive with hardlink is rejected."""
        import tarfile

        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        malicious = tmp_path / "hardlink.tar.gz"
        with tarfile.open(malicious, "w:gz") as tar:
            # Create a regular file then a hardlink to it
            content = tarfile.TarInfo(name="SaveGames/target")
            content.type = tarfile.REGTYPE
            tar.addfile(content, b"data")
            link = tarfile.TarInfo(name="SaveGames/link")
            link.type = tarfile.LNKTYPE
            link.linkname = "SaveGames/target"
            tar.addfile(link)

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = backup_dir
        manager = EnhancedBackupManager(config)

        result = await manager.restore_backup(malicious)
        assert result["success"] is False
        assert "hard link" in result["error"].lower() or "link" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_restore_backup_rejects_special_entry(self, tmp_path):
        """R2-P1-01: Archive with device/FIFO entry is rejected."""
        import tarfile

        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        malicious = tmp_path / "fifo.tar.gz"
        with tarfile.open(malicious, "w:gz") as tar:
            info = tarfile.TarInfo(name="SaveGames/fifo")
            info.type = tarfile.FIFOTYPE
            tar.addfile(info)

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = backup_dir
        manager = EnhancedBackupManager(config)

        result = await manager.restore_backup(malicious)
        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_create_backup_aborts_on_save_world_false(self, tmp_path):
        """R2-P2-06: Backup aborts when save_world returns False."""
        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = tmp_path / "backups"
        (tmp_path / "server" / "Pal" / "Saved").mkdir(parents=True)
        manager = EnhancedBackupManager(config, save_world_callback=AsyncMock(return_value=False))

        result = await manager.create_backup("test", "manual")
        assert result["success"] is False
        assert "Save-world returned False" in result["error"]

    @pytest.mark.asyncio
    async def test_create_backup_aborts_on_save_world_exception(self, tmp_path):
        """R2-P2-06: Backup aborts when save_world raises."""

        async def failing_save():
            raise RuntimeError("save failed")

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = tmp_path / "backups"
        (tmp_path / "server" / "Pal" / "Saved").mkdir(parents=True)
        manager = EnhancedBackupManager(config, save_world_callback=failing_save)

        result = await manager.create_backup("test", "manual")
        assert result["success"] is False
        assert "Save-world exception" in result["error"]

    @pytest.mark.asyncio
    async def test_create_backup_snapshot_not_live(self, tmp_path):
        """R2-P2-06: Archive is built from a snapshot copy, not live dir."""
        import tarfile

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = tmp_path / "backups"
        (tmp_path / "server" / "Pal" / "Saved" / "SaveGames" / "world").mkdir(parents=True)
        (tmp_path / "server" / "Pal" / "Saved" / "SaveGames" / "world" / "level.sav").write_text(
            "data"
        )
        manager = EnhancedBackupManager(config)

        result = await manager.create_backup("snapshot_test", "manual")
        assert result["success"]

        # Verify the archive contains a SaveGames entry (snapshot structure)
        with tarfile.open(result["filepath"]) as tar:
            names = tar.getnames()
            assert any("SaveGames" in n for n in names)

    def test_make_snapshot_dir_prefers_backup_dir(self, tmp_path):
        """L-4: snapshot dir is created inside backup_dir when possible."""
        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = tmp_path / "backups"
        manager = EnhancedBackupManager(config)

        snap = manager._make_snapshot_dir()
        try:
            # Resolved location must live under backup_dir, not under /tmp.
            assert str(snap).startswith(str(tmp_path / "backups"))
            assert snap.exists()
        finally:
            snap.rmdir()

    def test_make_snapshot_dir_falls_back_on_oserror(self, tmp_path):
        """L-4: when backup_dir cannot host the snapshot, /tmp is used."""
        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = tmp_path / "backups"
        manager = EnhancedBackupManager(config)

        # Force mkdtemp to fail for the preferred dir.
        with patch("tempfile.mkdtemp") as mock_mkdtemp:
            mock_mkdtemp.side_effect = [
                OSError("read-only fs"),
                "/tmp/palworld_backup_fallback",  # successful fallback
            ]
            snap = manager._make_snapshot_dir()
            assert snap == Path("/tmp/palworld_backup_fallback")
            assert mock_mkdtemp.call_count == 2

    @pytest.mark.asyncio
    async def test_get_backup_manager_singleton(self, tmp_path):
        """get_backup_manager returns singleton."""
        from src.backup.backup_manager import get_backup_manager

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = tmp_path / "backups"
        (tmp_path / "server" / "Pal" / "Saved").mkdir(parents=True)

        mgr1 = get_backup_manager(config)
        mgr2 = get_backup_manager(config)
        assert mgr1 is mgr2

    @pytest.mark.asyncio
    async def test_restore_backup_rejects_non_savegames(self, tmp_path):
        """Archive entries outside SaveGames/Config are rejected."""
        import tarfile

        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        bad_archive = tmp_path / "bad_archive.tar.gz"
        with tarfile.open(bad_archive, "w:gz") as tar:
            info = tarfile.TarInfo(name="OtherDir/file.txt")
            info.type = tarfile.REGTYPE
            info.size = 0
            tar.addfile(info)

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = backup_dir
        (tmp_path / "server" / "Pal" / "Saved").mkdir(parents=True)
        manager = EnhancedBackupManager(config)

        result = await manager.restore_backup(bad_archive)
        assert result["success"] is False

    def test_init_chmods_existing_backup_dir(self, tmp_path):
        """R11: an existing backup directory is tightened to 0700."""
        import os

        backup_dir = tmp_path / "backups"
        backup_dir.mkdir()
        os.chmod(backup_dir, 0o755)

        config = MagicMock()
        config.paths.server_dir = tmp_path / "server"
        config.paths.backup_dir = backup_dir

        manager = EnhancedBackupManager(config)
        assert (manager.backup_dir.stat().st_mode & 0o777) == 0o700

    @pytest.mark.asyncio
    async def test_init_handles_mkdir_failure_gracefully(self, tmp_path, monkeypatch):
        """Unwritable backup dir must not crash startup; create_backup fails cleanly."""
        from pathlib import Path as PathCls
        from src.config.monitoring.backup import BackupConfig

        server_dir = tmp_path / "server"
        (server_dir / "Pal" / "Saved").mkdir(parents=True)
        config = MagicMock()
        config.paths.server_dir = server_dir
        config.paths.backup_dir = tmp_path / "unwritable" / "backups"
        config.backup = BackupConfig(enabled=True)

        real_mkdir = PathCls.mkdir

        def failing_mkdir(self, *args, **kwargs):
            if str(self).startswith(str(tmp_path / "unwritable")):
                raise PermissionError("read-only filesystem")
            return real_mkdir(self, *args, **kwargs)

        monkeypatch.setattr(PathCls, "mkdir", failing_mkdir)

        manager = EnhancedBackupManager(config)
        assert manager.enabled is False
        assert manager._backup_dir_available is False

        result = await manager.create_backup(name="unavailable", backup_type="manual")
        assert result["success"] is False
        assert "unavailable" in result["error"].lower()

        await manager.start_backup_scheduler()
        assert manager._running is False

    def test_backup_module_main(self):
        """backup_manager.main() entry point runs."""
        import asyncio
        from unittest.mock import patch
        from src.backup.backup_manager import main as backup_main

        # Patch asyncio.sleep to raise CancelledError after first iteration
        async def cancelled_sleep(*_a, **_kw):
            raise asyncio.CancelledError()

        with patch("asyncio.sleep", cancelled_sleep):
            # Should terminate cleanly via CancelledError from start_backup_scheduler
            try:
                backup_main()
            except (RuntimeError, SystemExit):
                pass
