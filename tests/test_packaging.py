"""Packaging checks for dependency metadata and wheel contents."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import sysconfig
import tomllib
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

RUNTIME_DEPS = {
    "aiohttp>=3.14.5,<4",
    "structlog>=26.1,<27",
    "PyYAML>=6.0.4,<7",
    "psutil>=7.2.2,<8",
    "prometheus-client>=0.26,<1",
    "colorama>=0.4.6,<1",
}
DEV_DEPS = {
    "pytest>=9.2,<10",
    "pytest-asyncio>=1.5,<2",
    "pytest-cov>=7.1,<8",
    "black>=26.12,<27",
    "flake8>=7.5,<8",
    "mypy>=2.4,<3",
    "pre-commit>=4.7,<5",
}


def _pyproject() -> dict:
    with (REPO_ROOT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)


def _requirements() -> set[str]:
    requirements = set()
    for raw in (REPO_ROOT / "requirements.txt").read_text().splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            requirements.add(line)
    return requirements


def test_runtime_dependencies_match_requirements_txt():
    pyproject = _pyproject()
    runtime = set(pyproject["project"]["dependencies"])

    assert runtime == RUNTIME_DEPS
    assert _requirements() == runtime


def test_unused_dependencies_removed():
    pyproject = _pyproject()
    all_deps = set(pyproject["project"]["dependencies"])
    all_deps.update(pyproject["project"]["optional-dependencies"]["dev"])

    for name in ("aiohttp-prometheus-exporter", "discord-webhook"):
        assert not any(dep.startswith(name) for dep in all_deps), f"{name} must be removed"

    overrides = pyproject["tool"]["mypy"]["overrides"]
    modules = {module for override in overrides for module in override["module"]}
    assert "aiohttp_prometheus_exporter.*" not in modules


def test_dev_dependencies_bounds():
    pyproject = _pyproject()
    assert set(pyproject["project"]["optional-dependencies"]["dev"]) == DEV_DEPS


def test_uv_lock_removed():
    assert not (REPO_ROOT / "uv.lock").exists()


def test_pyproject_packages_default_config():
    pyproject = _pyproject()
    setuptools_cfg = pyproject["tool"]["setuptools"]

    include = setuptools_cfg["packages"]["find"]["include"]
    assert any(pattern.startswith("config") for pattern in include)

    package_data = setuptools_cfg["package-data"]
    assert "default.yaml" in package_data.get("config", [])


def _copy_build_context(dest: Path) -> None:
    dest.mkdir(parents=True)
    for name in ("pyproject.toml", "README.md", "LICENSE", "requirements.txt"):
        shutil.copy2(REPO_ROOT / name, dest / name)
    for name in ("src", "config", "scripts"):
        shutil.copytree(
            REPO_ROOT / name,
            dest / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info"),
        )


def _build_wheel(out_dir: Path) -> Path:
    build_dir = out_dir / "build-context"
    _copy_build_context(build_dir)
    wheel_dir = out_dir / "dist"
    wheel_dir.mkdir(parents=True)

    uv = shutil.which("uv")
    if uv:
        cmd = [uv, "build", "--wheel", "--out-dir", str(wheel_dir), str(build_dir)]
    elif (
        subprocess.run(
            [sys.executable, "-m", "pip", "--version"],
            capture_output=True,
            text=True,
        ).returncode
        == 0
    ):
        cmd = [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--wheel-dir",
            str(wheel_dir),
            str(build_dir),
        ]
    else:
        pytest.skip("neither uv nor pip is available to build a wheel")

    result = subprocess.run(
        cmd,
        cwd=build_dir,
        capture_output=True,
        text=True,
        timeout=600,
    )
    wheels = sorted(wheel_dir.glob("*.whl"))
    if result.returncode != 0 or not wheels:
        output = (result.stdout + "\n" + result.stderr).strip()
        lowered = output.lower()
        if any(
            marker in lowered
            for marker in (
                "failed to fetch",
                "network",
                "connection",
                "offline",
                "temporary failure",
                "timed out",
            )
        ):
            pytest.skip(f"wheel build unavailable (network): {output[-1000:]}")
        pytest.fail(f"wheel build failed (exit {result.returncode}):\n{output[-4000:]}")
    return wheels[0]


@pytest.fixture(scope="module")
def built_wheel(tmp_path_factory) -> Path:
    out_dir = tmp_path_factory.mktemp("wheel-build")
    return _build_wheel(out_dir)


def test_wheel_contains_config_default_yaml(built_wheel: Path):
    with zipfile.ZipFile(built_wheel) as zf:
        names = set(zf.namelist())
        entry_points_name = next(
            (name for name in names if name.endswith(".dist-info/entry_points.txt")),
            None,
        )
        assert entry_points_name is not None
        entry_points = zf.read(entry_points_name).decode()

    assert "config/default.yaml" in names or "src/config/default.yaml" in names
    assert "src/config/base.py" in names
    for script in ("palworld-server", "palworld-backup", "palworld-health"):
        assert script in entry_points


def test_installed_wheel_resolves_config_from_isolated_site_packages(
    built_wheel: Path, tmp_path: Path
):
    site_packages = tmp_path / "site-packages"
    site_packages.mkdir()
    with zipfile.ZipFile(built_wheel) as zf:
        zf.extractall(site_packages)

    isolated_cwd = tmp_path / "cwd"
    isolated_cwd.mkdir()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": os.pathsep.join([str(site_packages), sysconfig.get_path("purelib")]),
    }
    script = (
        "import sys\n"
        "from src.config.base import _resolve_default_config_path\n"
        "p = _resolve_default_config_path()\n"
        "print('CONFIG_PATH=' + str(p))\n"
        "assert p.is_file(), p\n"
        "assert str(p).startswith(sys.argv[1]), (p, sys.argv[1])\n"
        "from src.config_loader import get_config\n"
        "cfg = get_config()\n"
        "print('CONFIG_OK', cfg.server.port, cfg.server.max_players)\n"
        "from src.backup.backup_manager import main as backup_main\n"
        "assert callable(backup_main)\n"
    )
    result = subprocess.run(
        [sys.executable, "-S", "-c", script, str(site_packages)],
        cwd=isolated_cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "CONFIG_PATH=" in result.stdout
    assert "CONFIG_OK" in result.stdout
