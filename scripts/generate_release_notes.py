#!/usr/bin/env python3
"""Generate Palworld Server ARM64 release notes from git history.

The output follows the Palworld release-note style (adapted from
supersunho/docker-adguardvpn-cli):

- ``# 🚀 Palworld Server ARM64 Release <version>`` (no leading ``v``)
- five metadata lines in a fixed order
- ``## 📋 Changelog`` followed by only the non-empty sections, in a fixed
  order, with ``- <subject> (<short-hash>)`` bullets
- LF line endings, one blank line between blocks, no trailing whitespace

Previous-tag selection is delegated to ``scripts/find_previous_release_tag.sh``
(single source of truth for the tiered semver rules), falling back to the root
commit when no previous release tag exists. Commit extraction runs the exact
pipeline required by the spec:

    git log --right-only --cherry-pick --no-merges \\
      --pretty=format:"%h|%s" "<PREV_TAG>...<TAG>" | sort -k2

Only the Python 3.11 standard library is used.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PALWORLD_SOURCE_VERSION = "SteamCMD app 2394010 (updated at runtime; not pinned)"
PLATFORM = "linux/arm64 (x86_64 server via FEX)"

SECTION_ORDER: tuple[tuple[str, str], ...] = (
    ("features", "✨ Features"),
    ("bug_fixes", "🐛 Bug Fixes"),
    ("refactoring", "🔧 Refactoring"),
    ("tests", "🧪 Tests"),
    ("documentation", "📚 Documentation"),
    ("chores", "📦 Chores"),
    ("other", "🔩 Other Changes"),
)

TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
BUILD_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC$")
LEGACY_BUILD_SUFFIX_RE = re.compile(r"-build-\d+$")

# Categorization order is significant and mirrors the reference elif chain.
FEATURE_RE = re.compile(r"^(feat|feature|enhance|add)(\(.+\))?:\s*")
FIX_RE = re.compile(r"^(fix|bug|patch)(\(.+\))?:\s*")
DOCS_RE = re.compile(r"^(docs|doc)(\(.+\))?:\s*")
CHORE_GROUP_RE = re.compile(r"^(chore|build|ci|perf|style|test|refactor)(\(.+\))?:\s*")

# Redaction hook: replace literal secret values while leaving ordinary
# subjects such as "preserve admin password on upgrade" untouched.
_SECRET_KEY = (
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|webhook(?:_url)?)"
)
_ASSIGNMENT_SECRET_RE = re.compile(
    rf"(?i)(?P<prefix>\b[A-Za-z0-9_.-]*{_SECRET_KEY}[A-Za-z0-9_.-]*"
    r"\s*(?:=|:)\s*)(?P<value>\"[^\"]*\"|'[^']*'|[^\s\"']+)"
)
_FLAG_SECRET_RE = re.compile(
    r"(?i)(?P<flag>--(?:password|passwd|token|secret|api-key)(?:\s+|=))"
    r"(?P<value>\"[^\"]*\"|'[^']*'|[^\s\"']+)"
)
_TOKEN_PATTERNS = (
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(
        r"https?://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/" r"\d+/[A-Za-z0-9._-]+"
    ),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
)
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/-]{8,}=*")
_HARDCODED_PASSWORD_RE = re.compile(
    r"(?i)(hardcoded\s+)(['\"])([^'\"]+)(['\"])(\s+default\s+admin\s+password)"
)


class ReleaseNotesError(Exception):
    """Raised when release notes cannot be generated safely."""


def strip_v(tag: str) -> str:
    """Return the tag without a single leading lowercase ``v``."""
    return tag[1:] if tag.startswith("v") else tag


def is_prerelease(version: str) -> bool:
    """Return the Pre-release metadata value for a version.

    Semver prereleases contain ``-``. The legacy ``<base>-build-<run>`` tags
    were published with ``prerelease: false`` (see the authoritative metadata
    table in STYLE.md), so that suffix is treated as a build identifier
    rather than a prerelease marker.
    """
    if LEGACY_BUILD_SUFFIX_RE.search(version):
        return False
    return "-" in version


def validate_tag(tag: str) -> str:
    if not TAG_RE.match(tag):
        raise ReleaseNotesError(
            f"invalid release tag {tag!r}; expected [v]MAJOR.MINOR.PATCH[-suffix]"
        )
    return tag


def validate_build_date(value: str) -> str:
    if not BUILD_DATE_RE.match(value):
        raise ReleaseNotesError(f"invalid build date {value!r}; expected 'YYYY-MM-DD HH:MM:SS UTC'")
    try:
        datetime.strptime(value, "%Y-%m-%d %H:%M:%S UTC")
    except ValueError as exc:
        raise ReleaseNotesError(f"invalid build date {value!r}: {exc}") from exc
    return value


def validate_revision(value: str) -> str:
    if not value or any(ch.isspace() for ch in value) or value.startswith("-"):
        raise ReleaseNotesError(f"invalid previous tag/revision {value!r}")
    return value


def run_git(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip()
        raise ReleaseNotesError(f"git {' '.join(args)} failed: {detail}")
    return proc.stdout


def find_repo_root(start: Path) -> Path:
    root = run_git(start, "rev-parse", "--show-toplevel").strip()
    if not root:
        raise ReleaseNotesError("not inside a git repository")
    return Path(root)


def resolve_prev_tag_script(repo_root: Path, explicit: Path | None) -> Path:
    if explicit is not None:
        if not explicit.is_file():
            raise ReleaseNotesError(f"previous-tag script not found: {explicit}")
        return explicit.resolve()

    env_script = os.environ.get("PREV_TAG_SCRIPT")
    candidates: list[Path] = []
    if env_script:
        candidates.append(Path(env_script))
    # When installed as scripts/generate_release_notes.py this is a sibling.
    candidates.append(Path(__file__).resolve().parent / "find_previous_release_tag.sh")
    # When run from another directory against this repo.
    candidates.append(repo_root / "scripts" / "find_previous_release_tag.sh")
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise ReleaseNotesError(
        "scripts/find_previous_release_tag.sh not found; "
        "pass --prev-tag-script or use --prev-tag"
    )


def select_previous_tag(
    repo_root: Path,
    tag: str,
    prerelease: bool,
    prev_tag_script: Path | None = None,
) -> str:
    """Resolve the previous tag, or the root commit when none exists."""
    script = resolve_prev_tag_script(repo_root, prev_tag_script)
    proc = subprocess.run(
        ["bash", str(script), tag, "true" if prerelease else "false"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip()
        raise ReleaseNotesError(f"previous-tag selection failed: {detail}")
    previous = proc.stdout.strip()
    if previous:
        return previous

    # Tier 3: no matching semantic release tag -> root commit of the release.
    roots = [
        line.strip()
        for line in run_git(repo_root, "rev-list", "--max-parents=0", tag).splitlines()
        if line.strip()
    ]
    if not roots:
        raise ReleaseNotesError(f"could not resolve a root commit for {tag!r}")
    if len(roots) > 1:
        print(
            f"warning: multiple root commits reachable from {tag}; using {roots[0]}",
            file=sys.stderr,
        )
    return roots[0]


def extract_commits(repo_root: Path, prev_tag: str, tag: str) -> list[tuple[str, str]]:
    """Run the spec's git log pipeline and return (short_hash, subject) pairs."""
    git_proc = subprocess.run(
        [
            "git",
            "log",
            "--right-only",
            "--cherry-pick",
            "--no-merges",
            "--pretty=format:%h|%s",
            f"{prev_tag}...{tag}",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if git_proc.returncode != 0:
        detail = git_proc.stderr.strip() or git_proc.stdout.strip()
        raise ReleaseNotesError(f"git log failed for {prev_tag}...{tag}: {detail}")

    # Pin collation so sort -k2 behaves identically on every runner.
    sort_env = {**os.environ, "LC_ALL": "C"}
    sort_proc = subprocess.run(
        ["sort", "-k2"],
        input=git_proc.stdout,
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=sort_env,
    )
    if sort_proc.returncode != 0:
        detail = sort_proc.stderr.strip()
        raise ReleaseNotesError(f"sort -k2 failed: {detail}")

    commits: list[tuple[str, str]] = []
    for line in sort_proc.stdout.splitlines():
        if not line:
            continue
        if "|" not in line:
            raise ReleaseNotesError(f"unexpected git log line: {line!r}")
        short_hash, subject = line.split("|", 1)
        commits.append((short_hash, subject))
    return commits


def _redact_value(value: str) -> str:
    if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
        return f"{value[0]}[redacted]{value[0]}"
    return "[redacted]"


def redact_subject(subject: str) -> str:
    """Redact literal secrets from a commit subject."""
    text = _ASSIGNMENT_SECRET_RE.sub(
        lambda match: match.group("prefix") + _redact_value(match.group("value")),
        subject,
    )
    text = _FLAG_SECRET_RE.sub(
        lambda match: match.group("flag") + _redact_value(match.group("value")),
        text,
    )
    for pattern in _TOKEN_PATTERNS:
        text = pattern.sub("[redacted]", text)
    text = _BEARER_RE.sub(r"\1[redacted]", text)
    text = _HARDCODED_PASSWORD_RE.sub(
        lambda match: (
            match.group(1) + match.group(2) + "[redacted]" + match.group(2) + match.group(5)
        ),
        text,
    )
    return text


def categorize(subject: str) -> str:
    """Return the section key for a commit subject using the spec's elif order."""
    if FEATURE_RE.match(subject):
        return "features"
    if FIX_RE.match(subject):
        return "bug_fixes"
    if DOCS_RE.match(subject):
        return "documentation"
    if CHORE_GROUP_RE.match(subject):
        if subject.startswith("refactor"):
            return "refactoring"
        if subject.startswith("test"):
            return "tests"
        return "chores"
    return "other"


def build_release_body(
    tag: str,
    build_date: str,
    commits: list[tuple[str, str]],
) -> str:
    """Build the complete release body in STYLE.md format."""
    version = strip_v(tag)
    prerelease = "true" if is_prerelease(version) else "false"

    sections: dict[str, list[tuple[str, str]]] = {key: [] for key, _heading in SECTION_ORDER}
    for short_hash, subject in commits:
        section = categorize(subject)
        # Categorize the original subject, but never emit literal secrets and
        # never emit trailing whitespace.
        display_subject = redact_subject(subject).rstrip()
        sections[section].append((short_hash, display_subject))

    lines = [
        f"# 🚀 Palworld Server ARM64 Release {version}",
        "",
        f"**Build Date**: {build_date}",
        f"**Palworld Server Source Version**: {PALWORLD_SOURCE_VERSION}",
        f"**Build/Release Version**: {version}",
        f"**Pre-release**: {prerelease}",
        f"**Platform**: {PLATFORM}",
        "",
        "## 📋 Changelog",
    ]
    for key, heading in SECTION_ORDER:
        entries = sections[key]
        if not entries:
            continue
        lines.append("")
        lines.append(f"### {heading}")
        lines.append("")
        for short_hash, subject in entries:
            lines.append(f"- {subject} ({short_hash})")
    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate Palworld Server ARM64 release notes from git history."
    )
    parser.add_argument(
        "--tag",
        required=True,
        help="Release tag, with or without a leading 'v' (e.g. v1.1.11).",
    )
    parser.add_argument(
        "--build-date",
        required=True,
        help="Build date in UTC, formatted 'YYYY-MM-DD HH:MM:SS UTC'.",
    )
    parser.add_argument(
        "--prev-tag",
        help="Override previous-tag selection with an explicit tag or commit.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the release body to this file instead of stdout.",
    )
    parser.add_argument(
        "--prev-tag-script",
        type=Path,
        help="Path to find_previous_release_tag.sh (default: repo scripts/).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        tag = validate_tag(args.tag)
        build_date = validate_build_date(args.build_date)
        repo_root = find_repo_root(Path.cwd())
        version = strip_v(tag)
        prerelease = is_prerelease(version)

        if args.prev_tag:
            prev_tag = validate_revision(args.prev_tag)
        else:
            prev_tag = select_previous_tag(repo_root, tag, prerelease, args.prev_tag_script)
        commits = extract_commits(repo_root, prev_tag, tag)
        body = build_release_body(tag, build_date, commits)

        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_bytes(body.encode("utf-8"))
        else:
            sys.stdout.write(body)
    except ReleaseNotesError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
