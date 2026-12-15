import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.integration


ROOT = Path(__file__).parents[1]
COMPOSE_FILE = ROOT / "docker-compose.yml"
VALIDATOR = ROOT / "scripts" / "validate_env_files.sh"
ORPHANED_MONITORING_PATHS = (
    ROOT / "docker" / "prometheus",
    ROOT / "docker" / "grafana",
    ROOT / ".env.grafana.example",
)


def tracked_paths() -> list[str]:
    output = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True)
    # Ignore entries deleted in the working tree until the deletion is committed.
    return [path for path in output.splitlines() if (ROOT / path).exists()]


def write_env_files(tmp_path: Path, *, admin_password: str = "ci-admin-secret") -> None:
    (tmp_path / ".env.palworld").write_text(
        "\n".join(
            [
                "SERVER_NAME=ci-test",
                f"ADMIN_PASSWORD={admin_password}",
                "MAX_PLAYERS=16",
                "SERVER_PORT=8211",
                "REST_API_PORT=8212",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def run_validator(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(VALIDATOR), ".env.palworld"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
    )


def run_compose_config(
    tmp_path: Path, *, image: str | None = None
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("PALWORLD_IMAGE", None)
    if image is not None:
        env["PALWORLD_IMAGE"] = image
    return subprocess.run(
        ["docker", "compose", "-f", "docker-compose.yml", "config", "--format", "json"],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def require_docker_compose() -> None:
    if shutil.which("docker") is None:
        pytest.skip("docker CLI is not available")
    result = subprocess.run(
        ["docker", "compose", "version"],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip("docker compose is not available")


def test_tracked_hidden_entries_are_repository_files_only() -> None:
    hidden_entries = {path.split("/", 1)[0] for path in tracked_paths() if path.startswith(".")}

    assert hidden_entries == {
        ".dockerignore",
        ".env.palworld.example",
        ".github",
        ".gitignore",
        ".pre-commit-config.yaml",
    }
    tracked_docs = {path for path in tracked_paths() if path == "docs" or path.startswith("docs/")}
    assert tracked_docs <= {"docs/verification-1.1.0.md", "docs/deployment.md"}
    assert "docs/verification-1.1.0.md" in tracked_docs
    assert (ROOT / "docs" / "deployment.md").is_file()


def test_deployment_runbook_exists_and_covers_deploy_rollback_and_backup_create() -> None:
    deployment_doc = ROOT / "docs" / "deployment.md"

    assert deployment_doc.is_file()
    content = deployment_doc.read_text(encoding="utf-8")
    assert "deploy.sh" in content
    assert "rollback.sh" in content
    assert "palworld-backup create" in content


def test_compose_has_no_top_level_version() -> None:
    compose = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))

    assert "version" not in compose


def test_compose_image_defaults_to_1_1_10_and_is_overridable() -> None:
    compose = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))

    palworld = compose["services"]["palworld-server"]

    assert palworld["image"] == "${PALWORLD_IMAGE:-supersunho/palworld-server:1.1.10}"


def test_compose_sets_60s_stop_grace_period() -> None:
    compose = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))

    palworld = compose["services"]["palworld-server"]

    assert palworld["stop_grace_period"] == "60s"


def test_compose_config_resolves_default_and_overridden_image(tmp_path: Path) -> None:
    require_docker_compose()
    (tmp_path / "docker-compose.yml").write_text(
        COMPOSE_FILE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    write_env_files(tmp_path)

    default_result = run_compose_config(tmp_path)
    assert default_result.returncode == 0, default_result.stderr
    default_service = json.loads(default_result.stdout)["services"]["palworld-server"]
    assert default_service["image"] == "supersunho/palworld-server:1.1.10"
    assert default_service["stop_grace_period"] in {"60s", "1m0s"}

    override_result = run_compose_config(tmp_path, image="supersunho/palworld-server:1.1.9")
    assert override_result.returncode == 0, override_result.stderr
    override_service = json.loads(override_result.stdout)["services"]["palworld-server"]
    assert override_service["image"] == "supersunho/palworld-server:1.1.9"


def test_compose_uses_isolated_env_files_without_inline_environment() -> None:
    compose = yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))

    palworld = compose["services"]["palworld-server"]

    assert palworld["env_file"] == [".env.palworld"]
    assert "environment" not in palworld


def test_orphaned_monitoring_files_are_absent() -> None:
    for path in ORPHANED_MONITORING_PATHS:
        assert not path.exists(), f"{path} should have been removed"


def test_palworld_template_does_not_contain_grafana_credentials() -> None:
    lines = ROOT.joinpath(".env.palworld.example").read_text(encoding="utf-8").splitlines()

    assert not any(line.startswith(("GRAFANA_", "GF_")) for line in lines)


def test_env_validator_accepts_complete_isolated_files(tmp_path: Path) -> None:
    write_env_files(tmp_path)

    result = run_validator(tmp_path)

    assert result.returncode == 0, result.stderr


def test_env_validator_rejects_missing_required_value_without_secret_output(
    tmp_path: Path,
) -> None:
    write_env_files(tmp_path)
    (tmp_path / ".env.palworld").write_text(
        "SERVER_NAME=ci-test\nMAX_PLAYERS=16\nSERVER_PORT=8211\nREST_API_PORT=8212\n",
        encoding="utf-8",
    )

    result = run_validator(tmp_path)

    assert result.returncode != 0
    assert "ADMIN_PASSWORD" in result.stderr
    assert "ci-admin-secret" not in result.stderr


def test_env_validator_rejects_missing_env_file(tmp_path: Path) -> None:
    result = run_validator(tmp_path)

    assert result.returncode != 0
    assert ".env.palworld" in result.stderr


def test_env_validator_accepts_extra_keys_in_palworld_file(tmp_path: Path) -> None:
    write_env_files(tmp_path)
    with (tmp_path / ".env.palworld").open("a", encoding="utf-8") as file:
        file.write("EXTRA_SETTING=value\n")

    result = run_validator(tmp_path)

    assert result.returncode == 0
