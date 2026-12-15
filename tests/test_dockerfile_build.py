import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BASE_IMAGE = (
    "supersunho/steamcmd-arm64:latest@"
    "sha256:cb079c6104a9b1f07c86e283fb3111e78490e30e11142619a3d4bfc6ea21d7b5"
)
RCON_CLI_SHA256 = "05648eb1b2f6bd7b331776baee9e791fb3a938b343fa35e89b663b5527eabe27"


def _dockerfile() -> str:
    return (REPO_ROOT / "Dockerfile").read_text()


def _from_stages(dockerfile: str) -> list[str]:
    stages: list[list[str]] = []
    current: list[str] | None = None
    for line in dockerfile.splitlines(keepends=True):
        if line.strip().upper().startswith("FROM "):
            if current is not None:
                stages.append(current)
            current = [line]
        elif current is not None:
            current.append(line)
    if current is not None:
        stages.append(current)
    return ["".join(stage) for stage in stages]


def _builder_stage(dockerfile: str) -> str:
    stages = _from_stages(dockerfile)
    assert len(stages) == 2, "Dockerfile must define builder and runtime stages"
    return stages[0]


def _runtime_stage(dockerfile: str) -> str:
    stages = _from_stages(dockerfile)
    assert len(stages) == 2, "Dockerfile must define builder and runtime stages"
    return stages[1]


def _logical_text(stage: str) -> str:
    """Join Dockerfile line continuations and collapse whitespace per line."""
    joined = re.sub(r"\\\s*\n\s*", " ", stage)
    return "\n".join(" ".join(line.split()) for line in joined.splitlines())


def test_builder_installs_pep517_backend_before_no_build_isolation_commands():
    dockerfile = _dockerfile()

    backend_install = dockerfile.index(
        '/opt/venv/bin/pip install --no-cache-dir "setuptools>=61.0" wheel'
    )
    package_install = dockerfile.index("/opt/venv/bin/pip install --no-deps --no-build-isolation .")
    wheel_build = dockerfile.index("/opt/venv/bin/pip wheel --no-deps --no-build-isolation")

    assert backend_install < package_install < wheel_build


def test_builder_cleans_tmp_after_rcon_cli_install():
    """L-7: The builder stage must explicitly clean /tmp residue so the
    subsequent COPY --from=builder cannot leak the rcon-cli archive into
    the runtime image."""
    dockerfile = _dockerfile()

    # Find the rcon-cli download block
    rcon_block_start = dockerfile.index("# Download rcon-cli in builder stage")
    rcon_block_end = dockerfile.index("# Build project wheel", rcon_block_start)
    rcon_block = dockerfile[rcon_block_start:rcon_block_end]

    # The cleanup statement must remove rcon-cli tarball + extracted dir.
    assert (
        "/tmp/rcon-cli*" in rcon_block
    ), "Builder must remove /tmp/rcon-cli* after extracting the binary"


def test_runtime_stage_does_not_copy_tmp_from_builder():
    """L-7: The runtime stage must not COPY --from=builder /tmp wholesale."""
    runtime_block = _runtime_stage(_dockerfile())

    # Allowed: explicit, narrow copies from /tmp/wheels (which is then
    # installed and deleted). Disallowed: a wildcard /tmp copy.
    for line in runtime_block.splitlines():
        if "COPY --from=builder" in line and "/tmp" in line:
            # /tmp/wheels is the only permitted /tmp source.
            assert "/tmp/wheels" in line, f"Unexpected /tmp COPY from builder: {line!r}"

    # Never copy /etc from the builder stage (runtime sudo cleanup must win).
    assert "COPY --from=builder /etc" not in runtime_block


def test_both_from_stages_pin_base_image_digest():
    from_lines = [
        line.strip()
        for line in _dockerfile().splitlines()
        if line.strip().upper().startswith("FROM ")
    ]

    assert len(from_lines) == 2
    for line in from_lines:
        assert line.startswith(
            f"FROM {BASE_IMAGE}"
        ), f"FROM must pin tag+digest {BASE_IMAGE!r}: {line!r}"
        assert re.search(r"@sha256:[0-9a-f]{64}\b", line), line
    assert from_lines[0].endswith("AS builder")
    assert from_lines[1] == f"FROM {BASE_IMAGE}"


def test_runtime_removes_passwordless_steam_sudo():
    logical = _logical_text(_runtime_stage(_dockerfile()))

    assert "rm -f /etc/sudoers.d/steam" in logical
    assert "gpasswd -d steam sudo" in logical or "deluser steam sudo" in logical
    assert "rm -rf /etc/sudoers.d" not in logical
    assert not re.search(r"rm\s+[^\n]*sudoers\.d/fex", logical), "FEX sudo rule must be kept"


def test_runtime_does_not_chown_app_to_steam():
    logical = _logical_text(_runtime_stage(_dockerfile()))

    assert "chown -R steam:steam /home/steam" in logical
    assert "chown -R steam:steam /app" not in logical
    assert "chmod 777 /app" not in logical
    for line in logical.splitlines():
        if "chown" in line and not line.lstrip().startswith("#"):
            assert "/app" not in line, f"/app must stay root-owned: {line!r}"


def test_rcon_cli_pinned_version_and_sha256():
    builder = _builder_stage(_dockerfile())

    assert (
        "https://github.com/itzg/rcon-cli/releases/download/1.7.7/"
        "rcon-cli_1.7.7_linux_arm64.tar.gz"
    ) in builder
    assert "1.10.0" not in builder
    assert f"ARG RCON_CLI_SHA256={RCON_CLI_SHA256}" in builder
    assert "sha256sum -c" in builder
    assert builder.index("ARG RCON_CLI_SHA256=") < builder.index("sha256sum -c")
    assert "api.github.com" not in builder
    assert "releases/latest" not in builder


def test_builder_installs_jq():
    builder = _builder_stage(_dockerfile())
    apt_block = builder[: builder.index("rm -rf /var/lib/apt/lists/*")]

    assert re.search(
        r"^\s*jq\s*\\?\s*$", apt_block, re.MULTILINE
    ), "builder stage must declare jq in its apt packages"


def test_builder_copies_readme_and_license_for_wheel_metadata():
    logical = _logical_text(_builder_stage(_dockerfile()))
    copy_lines = [line for line in logical.splitlines() if line.startswith("COPY ")]

    assert any(
        "README.md" in line and "LICENSE" in line and "pyproject.toml" in line
        for line in copy_lines
    ), "builder must copy README.md and LICENSE for setuptools metadata"


def test_dockerignore_excludes_heavy_paths_and_keeps_build_context():
    lines = [
        line.strip()
        for line in (REPO_ROOT / ".dockerignore").read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    for pattern in (
        ".venv/",
        ".mypy_cache/",
        ".ruff_cache/",
        ".sense/",
        ".planning/",
        "tests/",
        "charts/",
        ".github/",
        "build/",
        "dist/",
        "*.egg-info/",
    ):
        assert pattern in lines, f".dockerignore must exclude {pattern}"

    assert "README.md" not in lines
    if "*.md" in lines:
        assert "!README.md" in lines
        assert lines.index("!README.md") > lines.index("*.md")
    for keep in ("pyproject.toml", "requirements.txt", "LICENSE"):
        assert keep not in lines


def test_pyproject_ships_config_default_yaml_in_wheel():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    setuptools_cfg = pyproject["tool"]["setuptools"]

    include = setuptools_cfg["packages"]["find"]["include"]
    assert any(pattern.startswith("config") for pattern in include)

    package_data = setuptools_cfg["package-data"]
    assert "config" in package_data
    assert "default.yaml" in package_data["config"]
    assert (REPO_ROOT / "config" / "default.yaml").is_file()
