"""Verification tests for the Palworld release-note generator.

These tests are read-only against the git repository and check the generator
output against the reference-style metadata table and formatting rules.
"""

from __future__ import annotations

import importlib.util
import os
import re
import subprocess
from pathlib import Path

import pytest

SECTION_ORDER = [
    ("features", "✨ Features"),
    ("bug_fixes", "🐛 Bug Fixes"),
    ("refactoring", "🔧 Refactoring"),
    ("tests", "🧪 Tests"),
    ("documentation", "📚 Documentation"),
    ("chores", "📦 Chores"),
    ("other", "🔩 Other Changes"),
]

# Authoritative metadata from STYLE.md plus independently counted sections
# from the exact git log pipeline.
EXPECTED = {
    "1.1.1-build-41": {
        "version": "1.1.1-build-41",
        "prerelease": False,
        "build_date": "2025-12-31 09:14:33 UTC",
        "prev": "v1.1.0",
        "total": 9,
        "sections": [("✨ Features", 1), ("📦 Chores", 8)],
    },
    "1.1.2": {
        "version": "1.1.2",
        "prerelease": False,
        "build_date": "2026-07-11 02:37:37 UTC",
        "prev": "v1.1.0",
        "total": 40,
        "sections": [
            ("✨ Features", 8),
            ("🐛 Bug Fixes", 8),
            ("🔧 Refactoring", 5),
            ("📦 Chores", 14),
            ("🔩 Other Changes", 5),
        ],
    },
    "v1.1.9-beta.1": {
        "version": "1.1.9-beta.1",
        "prerelease": True,
        "build_date": "2026-09-08 00:07:42 UTC",
        "prev": "1.1.8",
        "total": 96,
        "sections": [
            ("✨ Features", 15),
            ("🐛 Bug Fixes", 70),
            ("🔧 Refactoring", 2),
            ("🧪 Tests", 5),
            ("📦 Chores", 3),
            ("🔩 Other Changes", 1),
        ],
    },
    "v1.1.9-beta.2": {
        "version": "1.1.9-beta.2",
        "prerelease": True,
        "build_date": "2026-09-08 01:00:50 UTC",
        "prev": "v1.1.9-beta.1",
        "total": 6,
        "sections": [("🐛 Bug Fixes", 2), ("🧪 Tests", 4)],
    },
    "1.1.9": {
        "version": "1.1.9",
        "prerelease": False,
        "build_date": "2026-09-08 05:52:36 UTC",
        "prev": "1.1.8",
        "total": 103,
        "sections": [
            ("✨ Features", 15),
            ("🐛 Bug Fixes", 72),
            ("🔧 Refactoring", 2),
            ("🧪 Tests", 9),
            ("📦 Chores", 3),
            ("🔩 Other Changes", 2),
        ],
    },
    "v1.1.10": {
        "version": "1.1.10",
        "prerelease": False,
        "build_date": "2026-12-15 05:31:47 UTC",
        "prev": "1.1.9",
        "total": 14,
        "sections": [
            ("🐛 Bug Fixes", 6),
            ("🧪 Tests", 1),
            ("📚 Documentation", 2),
            ("📦 Chores", 5),
        ],
    },
    "v1.1.11": {
        "version": "1.1.11",
        "prerelease": False,
        "build_date": "2026-12-15 07:44:04 UTC",
        "prev": "v1.1.10",
        "total": 6,
        "sections": [
            ("✨ Features", 3),
            ("📚 Documentation", 2),
            ("📦 Chores", 1),
        ],
    },
}


def _find_repo() -> Path:
    candidates = []
    env_repo = os.environ.get("PALWORLD_REPO")
    if env_repo:
        candidates.append(Path(env_repo))
    candidates.extend(
        [
            Path.cwd(),
            Path(__file__).resolve().parent.parent,
        ]
    )
    for candidate in candidates:
        if (candidate / ".git").exists():
            return candidate.resolve()
    pytest.skip("docker-palworld-server git repository not found")


def _find_generator() -> Path:
    candidates = []
    env_generator = os.environ.get("GENERATOR_PATH")
    if env_generator:
        candidates.append(Path(env_generator))
    candidates.extend(
        [
            Path(__file__).with_name("generate_release_notes.py"),
            REPO / "scripts" / "generate_release_notes.py",
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    pytest.skip("generate_release_notes.py not found")


REPO = _find_repo()
GENERATOR = _find_generator()


def _load_generator():
    spec = importlib.util.spec_from_file_location("generate_release_notes_under_test", GENERATOR)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _extract_commits(prev_tag: str, tag: str) -> list[tuple[str, str]]:
    """Run the exact STYLE.md commit extraction pipeline."""
    pipeline = (
        "git log --right-only --cherry-pick --no-merges "
        f'--pretty=format:"%h|%s" "{prev_tag}...{tag}" | sort -k2'
    )
    env = {**os.environ, "LC_ALL": "C"}
    proc = subprocess.run(
        ["bash", "-c", pipeline],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    commits: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        if line:
            short_hash, subject = line.split("|", 1)
            commits.append((short_hash, subject))
    return commits


def _run_generator(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", str(GENERATOR), *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _parse_body(body: str):
    assert "\r" not in body, "body must use LF line endings"
    assert body.endswith("\n"), "body must end with a newline"
    assert not body.endswith("\n\n"), "body must not end with a blank line"

    lines = body.split("\n")[:-1]
    for line in lines:
        assert line == line.rstrip(), f"trailing whitespace: {line!r}"

    headings: list[tuple[str, list[str]]] = []
    for line in lines[9:]:
        if line == "":
            continue
        if line.startswith("### "):
            headings.append((line[4:], []))
        elif line.startswith("- "):
            assert headings, f"bullet outside a section: {line!r}"
            headings[-1][1].append(line)
        else:
            raise AssertionError(f"unexpected body line: {line!r}")
    for heading, bullets in headings:
        assert bullets, f"empty section heading: {heading}"
    return lines, headings


@pytest.mark.parametrize("tag", list(EXPECTED))
def test_body_matches_style_rules(tag: str):
    expected = EXPECTED[tag]
    proc = _run_generator("--tag", tag, "--build-date", expected["build_date"])
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == "", f"unexpected stderr: {proc.stderr}"

    body = proc.stdout
    lines, headings = _parse_body(body)

    assert lines[0] == (f"# 🚀 Palworld Server ARM64 Release {expected['version']}")
    assert lines[1] == ""
    assert lines[2] == f"**Build Date**: {expected['build_date']}"
    assert lines[3] == (
        "**Palworld Server Source Version**: SteamCMD app 2394010 "
        "(updated at runtime; not pinned)"
    )
    assert lines[4] == f"**Build/Release Version**: {expected['version']}"
    assert lines[5] == (f"**Pre-release**: {'true' if expected['prerelease'] else 'false'}")
    assert lines[6] == "**Platform**: linux/arm64 (x86_64 server via FEX)"
    assert lines[7] == ""
    assert lines[8] == "## 📋 Changelog"

    # Exact section set, order and counts (no empty sections).
    assert [(heading, len(bullets)) for heading, bullets in headings] == expected["sections"]
    expected_order = [heading for _key, heading in SECTION_ORDER]
    actual_order = [heading for heading, _bullets in headings]
    assert actual_order == [h for h in expected_order if h in actual_order]

    # Every extracted commit appears exactly once, verbatim, in sorted order.
    commits = _extract_commits(expected["prev"], tag)
    assert len(commits) == expected["total"]
    expected_bullets = [f"- {subject} ({short_hash})" for short_hash, subject in commits]
    actual_bullets = [bullet for _heading, bullets in headings for bullet in bullets]
    assert len(actual_bullets) == len(expected_bullets)
    assert sorted(actual_bullets) == sorted(expected_bullets)
    assert len(set(actual_bullets)) == len(actual_bullets)
    assert "[redacted]" not in body

    # Within each section, preserve the sort -k2 order.
    order_index = {bullet: index for index, bullet in enumerate(expected_bullets)}
    for _heading, bullets in headings:
        indices = [order_index[bullet] for bullet in bullets]
        assert indices == sorted(indices)


@pytest.mark.parametrize("tag", list(EXPECTED))
def test_previous_tag_selection(tag: str):
    module = _load_generator()
    expected = EXPECTED[tag]
    prerelease = module.is_prerelease(module.strip_v(tag))
    assert prerelease is expected["prerelease"]
    assert module.select_previous_tag(REPO, tag, prerelease) == expected["prev"]


def test_root_commit_fallback_for_initial_tag():
    module = _load_generator()
    roots = subprocess.run(
        ["git", "rev-list", "--max-parents=0", "v1.1.0"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert module.select_previous_tag(REPO, "v1.1.0", False) == roots[0]

    proc = _run_generator("--tag", "v1.1.0", "--build-date", "2025-12-31 09:14:33 UTC")
    assert proc.returncode == 0, proc.stderr
    _lines, headings = _parse_body(proc.stdout)
    assert headings, "root-fallback release should still list commits"


def test_prev_tag_override_and_output_file(tmp_path: Path):
    expected = EXPECTED["v1.1.11"]
    base = _run_generator("--tag", "v1.1.11", "--build-date", expected["build_date"])
    override = _run_generator(
        "--tag",
        "v1.1.11",
        "--build-date",
        expected["build_date"],
        "--prev-tag",
        "v1.1.10",
    )
    assert base.returncode == 0 and override.returncode == 0
    assert override.stdout == base.stdout

    older = _run_generator(
        "--tag",
        "v1.1.11",
        "--build-date",
        expected["build_date"],
        "--prev-tag",
        "1.1.9",
    )
    assert older.returncode == 0, older.stderr
    assert older.stdout != base.stdout
    assert len([line for line in older.stdout.splitlines() if line.startswith("- ")]) > 6

    output = tmp_path / "release-notes.md"
    written = _run_generator(
        "--tag",
        "v1.1.11",
        "--build-date",
        expected["build_date"],
        "--output",
        str(output),
    )
    assert written.returncode == 0, written.stderr
    assert written.stdout == ""
    assert output.read_bytes() == base.stdout.encode("utf-8")


def test_prerelease_policy_matches_style_table():
    module = _load_generator()
    assert module.is_prerelease("1.1.1-build-41") is False
    assert module.is_prerelease("1.1.2") is False
    assert module.is_prerelease("1.1.9-beta.1") is True
    assert module.is_prerelease("1.1.9-rc.1") is True
    assert module.is_prerelease("1.1.10") is False


def test_redaction_hook_redacts_secrets_only():
    module = _load_generator()
    cases = [
        (
            "feat(security): add password=hunter2 support",
            "feat(security): add password=[redacted] support",
        ),
        (
            'fix: rotate RCON_PASSWORD="s3cr3t value"',
            'fix: rotate RCON_PASSWORD="[redacted]"',
        ),
        ("fix: pass --password hunter2", "fix: pass --password [redacted]"),
        ("chore: leak ghp_" + "a" * 36, "chore: leak [redacted]"),
        (
            "fix: remove hardcoded 's3cr3t' default admin password",
            "fix: remove hardcoded '[redacted]' default admin password",
        ),
        (
            "fix(helm): preserve admin password on upgrade via lookup",
            "fix(helm): preserve admin password on upgrade via lookup",
        ),
        (
            "Pass GH_TOKEN env to gh CLI for tag creation",
            "Pass GH_TOKEN env to gh CLI for tag creation",
        ),
        (
            "fix(discord): redact webhook tokens in error logs",
            "fix(discord): redact webhook tokens in error logs",
        ),
        (
            "fix(health): pass RCON password via env in healthcheck probe",
            "fix(health): pass RCON password via env in healthcheck probe",
        ),
    ]
    for subject, expected in cases:
        assert module.redact_subject(subject) == expected


def test_rejects_invalid_build_date_and_tag():
    bad_date = _run_generator("--tag", "v1.1.11", "--build-date", "2026-12-15 07:44:04")
    assert bad_date.returncode != 0
    assert "invalid build date" in bad_date.stderr

    bad_tag = _run_generator("--tag", "not-a-tag", "--build-date", "2026-12-15 07:44:04 UTC")
    assert bad_tag.returncode != 0
    assert "invalid release tag" in bad_tag.stderr


def test_workflow_uses_full_history_and_generator():
    workflow = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "fetch-depth: 0" in workflow
    assert "fetch-tags: true" in workflow
    assert "scripts/generate_release_notes.py" in workflow
    assert "gh release upload" in workflow and "digest.txt" in workflow
    assert "make_latest" in workflow
    # verify/build jobs stay intact.
    assert "  verify:\n" in workflow and "  build:\n" in workflow
