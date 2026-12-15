#!/usr/bin/env python3
"""Check that every declared project version agrees.

Sources checked (relative to the repository root):
- pyproject.toml [project].version
- Dockerfile LABEL version
- charts/palworld-server/Chart.yaml version and appVersion
- charts/palworld-server/values.yaml image.tag
- src/__init__.py __version__
- src/monitoring/__init__.py __version__
- CHANGELOG.md latest ``## [<version>]`` heading

Exits 0 when every source reports the same version, 1 otherwise.
"""

from __future__ import annotations

import re
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class VersionReadError(Exception):
    """Raised when a version value cannot be found in a source file."""


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise VersionReadError(f"cannot read {path}: {exc}") from exc


def _pyproject_version(root: Path) -> str:
    path = root / "pyproject.toml"
    try:
        data = tomllib.loads(_read_text(path))
    except tomllib.TOMLDecodeError as exc:
        raise VersionReadError(f"invalid TOML in {path}: {exc}") from exc
    project = data.get("project")
    version = project.get("version") if isinstance(project, dict) else None
    if not isinstance(version, str) or not version:
        raise VersionReadError(f"missing [project].version in {path}")
    return version


def _dockerfile_version(root: Path) -> str:
    path = root / "Dockerfile"
    label_lines: list[str] = []
    collecting = False
    for raw_line in _read_text(path).splitlines():
        line = raw_line.strip()
        if collecting:
            label_lines.append(line)
            collecting = line.endswith("\\")
        elif re.match(r"(?i)^LABEL\b", line):
            label_lines.append(line)
            collecting = line.endswith("\\")
    label_text = " ".join(label_lines).replace("\\", " ")
    match = re.search(
        r'(?:^|\s)(?:org\.opencontainers\.image\.)?version\s*=\s*"([^"]+)"',
        label_text,
    )
    if match is None:
        match = re.search(
            r"(?:^|\s)(?:org\.opencontainers\.image\.)?version\s*=\s*([^\s]+)",
            label_text,
        )
    if match is None:
        raise VersionReadError(f'no LABEL version="..." in {path}')
    return match.group(1)


def _chart_version(root: Path, key: str) -> str:
    path = root / "charts/palworld-server/Chart.yaml"
    text = _read_text(path)
    match = re.search(rf"(?m)^{re.escape(key)}:\s*([^\s#]+)", text)
    if match is None:
        raise VersionReadError(f"missing {key} in {path}")
    return match.group(1).strip().strip("\"'")


def _values_image_tag(root: Path) -> str:
    path = root / "charts/palworld-server/values.yaml"
    image_indent: int | None = None
    for raw_line in _read_text(path).splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip())
        if image_indent is None:
            if indent == 0 and re.match(r"^image:\s*(#.*)?$", stripped):
                image_indent = indent
            continue
        if indent <= image_indent:
            break
        match = re.match(r"^tag:\s*([^\s#]+)", stripped)
        if match is not None:
            return match.group(1).strip().strip("\"'")
    raise VersionReadError(f"no image.tag in {path}")


def _module_version(root: Path, relative_path: str) -> str:
    path = root / relative_path
    match = re.search(r'(?m)^__version__\s*=\s*["\']([^"\']+)["\']', _read_text(path))
    if match is None:
        raise VersionReadError(f"missing __version__ in {path}")
    return match.group(1)


def _changelog_version(root: Path) -> str:
    path = root / "CHANGELOG.md"
    match = re.search(r"(?m)^##\s+\[([^\]]+)\]", _read_text(path))
    if match is None:
        raise VersionReadError(f"missing '## [<version>]' heading in {path}")
    return match.group(1).strip()


def collect_versions(root: Path = REPO_ROOT) -> tuple[dict[str, str], list[str]]:
    """Collect versions from all sources and any read errors."""
    versions: dict[str, str] = {}
    errors: list[str] = []

    def record(label: str, getter: Callable[[], str]) -> None:
        try:
            versions[label] = getter()
        except VersionReadError as exc:
            errors.append(str(exc))

    record("pyproject.toml [project].version", lambda: _pyproject_version(root))
    record("Dockerfile LABEL version", lambda: _dockerfile_version(root))
    record(
        "charts/palworld-server/Chart.yaml version",
        lambda: _chart_version(root, "version"),
    )
    record(
        "charts/palworld-server/Chart.yaml appVersion",
        lambda: _chart_version(root, "appVersion"),
    )
    record(
        "charts/palworld-server/values.yaml image.tag",
        lambda: _values_image_tag(root),
    )
    record("src/__init__.py __version__", lambda: _module_version(root, "src/__init__.py"))
    record(
        "src/monitoring/__init__.py __version__",
        lambda: _module_version(root, "src/monitoring/__init__.py"),
    )
    record("CHANGELOG.md latest heading", lambda: _changelog_version(root))
    return versions, errors


def check_versions(root: Path = REPO_ROOT) -> list[str]:
    """Return a list of consistency problems (empty when all versions agree)."""
    versions, errors = collect_versions(root)
    problems = list(errors)
    distinct = sorted(set(versions.values()))
    if len(distinct) > 1:
        detail = ", ".join(f"{label}={value}" for label, value in versions.items())
        problems.append(f"version mismatch across sources: {detail}")
    return problems


def main(root: Path = REPO_ROOT) -> int:
    versions, errors = collect_versions(root)
    problems = list(errors)
    distinct = sorted(set(versions.values()))
    if len(distinct) > 1:
        detail = ", ".join(f"{label}={value}" for label, value in versions.items())
        problems.append(f"version mismatch across sources: {detail}")

    if problems:
        print("Version consistency check failed:", file=sys.stderr)
        for label, value in versions.items():
            print(f"  {label}: {value}", file=sys.stderr)
        for problem in problems:
            print(f"  error: {problem}", file=sys.stderr)
        return 1

    print(f"Version consistency check passed: {distinct[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
