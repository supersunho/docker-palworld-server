"""Tests for scripts/check_versions.py."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.check_versions import REPO_ROOT, check_versions, collect_versions

SCRIPT = REPO_ROOT / "scripts" / "check_versions.py"


def _write_minimal_repo(root: Path, version: str = "1.2.3") -> None:
    (root / "charts" / "palworld-server").mkdir(parents=True)
    (root / "src" / "monitoring").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "demo"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    (root / "Dockerfile").write_text(
        "FROM scratch\n"
        'LABEL maintainer="demo" \\\n'
        f'      version="{version}" \\\n'
        '      description="demo"\n',
        encoding="utf-8",
    )
    (root / "charts" / "palworld-server" / "Chart.yaml").write_text(
        "apiVersion: v2\n"
        "name: palworld-server\n"
        f"version: {version}\n"
        f'appVersion: "{version}"\n',
        encoding="utf-8",
    )
    (root / "charts" / "palworld-server" / "values.yaml").write_text(
        "replicaCount: 1\n\n"
        "image:\n"
        "  repository: demo/palworld-server\n"
        f"  tag: {version}\n",
        encoding="utf-8",
    )
    (root / "src" / "__init__.py").write_text(
        f'__version__ = "{version}"\n',
        encoding="utf-8",
    )
    (root / "src" / "monitoring" / "__init__.py").write_text(
        f'__version__ = "{version}"\n',
        encoding="utf-8",
    )
    (root / "CHANGELOG.md").write_text(
        "# Changelog\n\n"
        f"## [{version}] - 2026-01-01\n\n"
        "### Added\n- initial\n\n"
        "## [0.9.0] - 2025-01-01\n",
        encoding="utf-8",
    )


def test_current_repository_is_consistent() -> None:
    assert check_versions(REPO_ROOT) == []
    versions, errors = collect_versions(REPO_ROOT)
    assert errors == []
    assert set(versions.values()) == {"1.1.11"}


def test_current_repository_script_exits_zero() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "1.1.11" in result.stdout


def test_minimal_fixture_is_consistent(tmp_path: Path) -> None:
    _write_minimal_repo(tmp_path)
    assert check_versions(tmp_path) == []


MUTATIONS = [
    ("pyproject.toml", 'version = "1.2.3"', 'version = "9.9.9"'),
    ("Dockerfile", 'version="1.2.3"', 'version="9.9.9"'),
    ("charts/palworld-server/Chart.yaml", "version: 1.2.3", "version: 9.9.9"),
    ("charts/palworld-server/Chart.yaml", 'appVersion: "1.2.3"', 'appVersion: "9.9.9"'),
    ("charts/palworld-server/values.yaml", "tag: 1.2.3", "tag: 9.9.9"),
    ("src/__init__.py", '__version__ = "1.2.3"', '__version__ = "9.9.9"'),
    ("src/monitoring/__init__.py", '__version__ = "1.2.3"', '__version__ = "9.9.9"'),
    ("CHANGELOG.md", "## [1.2.3]", "## [9.9.9]"),
]


@pytest.mark.parametrize(("relative_path", "old", "new"), MUTATIONS)
def test_mismatch_is_detected(tmp_path: Path, relative_path: str, old: str, new: str) -> None:
    _write_minimal_repo(tmp_path)
    target = tmp_path / relative_path
    text = target.read_text(encoding="utf-8")
    assert old in text
    target.write_text(text.replace(old, new, 1), encoding="utf-8")
    problems = check_versions(tmp_path)
    assert problems
    assert "9.9.9" in " ".join(problems)


def test_missing_source_is_reported(tmp_path: Path) -> None:
    _write_minimal_repo(tmp_path)
    (tmp_path / "Dockerfile").unlink()
    problems = check_versions(tmp_path)
    assert any("Dockerfile" in problem for problem in problems)
