"""Static and behavioral tests for host-side deploy/rollback scripts."""

import json
import os
import re
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "scripts" / "deploy.sh"
ROLLBACK = ROOT / "scripts" / "rollback.sh"
IMAGE = "supersunho/palworld-server:1.1.10"
DIGEST = "sha256:6d7a93b33d1ba7579093c6e10d37dc2cb977b270fe0c258eec71375b3c1ae280"
FAKE_SECRET = "fake-admin-password-value"

FAKE_DOCKER = """#!{python}
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log_path = os.environ.get("FAKE_DOCKER_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {{"argv": args, "palworld_image": os.environ.get("PALWORLD_IMAGE")}}
            )
            + "\\n"
        )

state_path = Path(os.environ["FAKE_DOCKER_STATE"])
state_exists = state_path.exists()
state = {{}}
if state_exists:
    for line in state_path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            state[key] = value


def save():
    state_path.write_text(
        "".join(f"{{key}}={{value}}\\n" for key, value in state.items()),
        encoding="utf-8",
    )


def arg_value(flag):
    if flag in args:
        index = args.index(flag)
        if index + 1 < len(args):
            return args[index + 1]
    return None


if args and args[0] == "pull":
    print(f"Pulled {{args[1]}}")
    sys.exit(0)

if args and args[0] == "image" and len(args) > 1 and args[1] == "inspect":
    print(os.environ.get("FAKE_REPO_DIGEST", ""))
    sys.exit(0)

if args and args[0] == "inspect":
    if not state_exists:
        sys.exit(1)
    fmt = arg_value("--format")
    if fmt is None:
        print("{{}}")
        sys.exit(0)
    if fmt == "{{{{.Config.Image}}}}":
        print(state.get("image", ""))
    elif fmt == "{{{{.State.Running}}}}":
        print(state.get("running", "true"))
    elif fmt == "{{{{.State.Health.Status}}}}":
        print(state.get("health", "healthy"))
    else:
        print(
            f"status={{state.get('status', 'running')}} "
            f"exit={{state.get('exit_code', '0')}} "
            f"health={{state.get('health', 'healthy')}}"
        )
    sys.exit(0)

if args and args[0] == "compose":
    if "version" in args:
        print("Docker Compose version fake")
        sys.exit(0)
    if "stop" in args:
        state["running"] = "false"
        save()
        sys.exit(0)
    if "up" in args:
        state["exists"] = "yes"
        state["image"] = os.environ.get("PALWORLD_IMAGE", "")
        state["running"] = "true"
        state["health"] = os.environ.get("FAKE_DOCKER_HEALTH", "healthy")
        save()
        sys.exit(0)
    sys.exit(0)

if args and args[0] == "stop":
    state["running"] = "false"
    save()
    sys.exit(0)

print(f"unhandled fake docker args: {{args}}", file=sys.stderr)
sys.exit(1)
"""

FAKE_CURL = """#!{python}
import json
import os
import sys

args = sys.argv[1:]
stdin_data = sys.stdin.read() if "--config" in args else ""
argv_log = os.environ.get("FAKE_CURL_ARGV_LOG")
if argv_log:
    with open(argv_log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(args) + "\\n")
stdin_log = os.environ.get("FAKE_CURL_STDIN_LOG")
if stdin_log:
    with open(stdin_log, "a", encoding="utf-8") as handle:
        handle.write(stdin_data)
code = os.environ.get("FAKE_CURL_HTTP_CODE", "200")
if code == "000":
    sys.exit(7)
sys.stdout.write(code)
sys.exit(0)
"""


def write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def make_fake_bin(tmp_path: Path) -> Path:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    write_executable(fake_bin / "docker", FAKE_DOCKER.format(python=sys.executable))
    write_executable(fake_bin / "curl", FAKE_CURL.format(python=sys.executable))
    return fake_bin


def write_env_file(path: Path, *, password: str = FAKE_SECRET, port: str = "8212") -> None:
    path.write_text(
        "\n".join(
            [
                "SERVER_NAME=test-server",
                f"ADMIN_PASSWORD={password}",
                "MAX_PLAYERS=16",
                "SERVER_PORT=8211",
                f"REST_API_PORT={port}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    path.chmod(0o600)


def write_docker_state(
    tmp_path: Path,
    *,
    image: str = "supersunho/palworld-server:1.1.9",
    exists: str = "yes",
    running: str = "true",
    health: str = "healthy",
) -> None:
    (tmp_path / "docker-state").write_text(
        "\n".join(
            [
                f"exists={exists}",
                f"image={image}",
                f"running={running}",
                f"health={health}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def run_script(
    script: Path,
    args: list[str],
    tmp_path: Path,
    fake_bin: Path,
    extra_env: dict[str, str] | None = None,
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for key in ("PALWORLD_IMAGE", "EXPECTED_DIGEST", "ASSUME_YES"):
        env.pop(key, None)
    env["PATH"] = f"{fake_bin}{os.pathsep}{env.get('PATH', '')}"
    env["HOME"] = str(tmp_path / "home")
    (tmp_path / "home").mkdir(exist_ok=True)
    env["FAKE_DOCKER_STATE"] = str(tmp_path / "docker-state")
    env["FAKE_DOCKER_LOG"] = str(tmp_path / "docker.log")
    env["FAKE_CURL_ARGV_LOG"] = str(tmp_path / "curl-argv.log")
    env["FAKE_CURL_STDIN_LOG"] = str(tmp_path / "curl-stdin.log")
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(script), *args],
        cwd=ROOT,
        env=env,
        input=input_text,
        text=True,
        capture_output=True,
        check=False,
    )


def setup_deploy_inputs(tmp_path: Path) -> dict[str, Path]:
    env_file = tmp_path / ".env.palworld"
    write_env_file(env_file)
    compose_file = tmp_path / "docker-compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    data_dir = tmp_path / "palworld_data"
    (data_dir / "SaveGames").mkdir(parents=True)
    (data_dir / "SaveGames" / "world.sav").write_text("original-save", encoding="utf-8")
    backup_root = tmp_path / "backups"
    write_docker_state(tmp_path)
    return {
        "env_file": env_file,
        "compose_file": compose_file,
        "data_dir": data_dir,
        "backup_root": backup_root,
    }


def deploy_env(paths: dict[str, Path], repo_digest: str | None = None) -> dict[str, str]:
    env = {
        "ENV_FILE": str(paths["env_file"]),
        "COMPOSE_FILE": str(paths["compose_file"]),
        "DATA_DIR": str(paths["data_dir"]),
        "BACKUP_ROOT": str(paths["backup_root"]),
        "EXPECTED_DIGEST": DIGEST,
        "FAKE_REPO_DIGEST": repo_digest or f"supersunho/palworld-server@{DIGEST}",
    }
    return env


def read_json_lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


@pytest.mark.parametrize("script", [DEPLOY, ROLLBACK])
def test_scripts_exist_executable_and_use_bash_shebang(script: Path) -> None:
    assert script.is_file()
    assert os.access(script, os.X_OK)
    first_line = script.read_text(encoding="utf-8").splitlines()[0]
    assert first_line.startswith("#!")
    assert "bash" in first_line


@pytest.mark.parametrize("script", [DEPLOY, ROLLBACK])
def test_scripts_pass_bash_syntax_check(script: Path) -> None:
    result = subprocess.run(
        ["bash", "-n", str(script)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("script", [DEPLOY, ROLLBACK])
def test_scripts_have_strict_mode_and_no_debug_or_bash4_features(script: Path) -> None:
    text = script.read_text(encoding="utf-8")
    assert "set -euo pipefail" in text
    assert "set -x" not in text
    assert not re.search(r"(?m)^\s*set\s+-[a-zA-Z]*x", text)
    assert not re.search(r"\beval\b", text)
    assert "mapfile" not in text
    assert "declare -A" not in text
    assert "date -Iseconds" not in text
    assert "realpath" not in text


def test_deploy_static_safety_properties() -> None:
    text = DEPLOY.read_text(encoding="utf-8")
    assert IMAGE in text
    assert DIGEST in text
    assert "stop -t 60" in text
    assert "tar -czf" in text
    assert "env.palworld" in text
    assert "last-deploy.env" in text
    assert "chmod 700" in text
    assert "chmod 600" in text
    assert 'PALWORLD_IMAGE="$PALWORLD_IMAGE"' in text
    assert "curl --config -" in text
    assert "--user" not in text
    assert not re.search(r"curl[^\n]*\$\{?ADMIN_PASSWORD", text)
    for key in (
        "DEPLOY_ID",
        "PREVIOUS_IMAGE",
        "PREVIOUS_CONTAINER_EXISTED",
        "SNAPSHOT_DIR",
        "DATA_PRESENT",
        "TARGET_IMAGE",
        "TARGET_DIGEST",
        "ENV_FILE",
        "DATA_DIR",
    ):
        assert f"{key}=" in text


def test_rollback_static_safety_properties() -> None:
    text = ROLLBACK.read_text(encoding="utf-8")
    assert "stop -t 60" in text
    assert "tar -xpzf" in text
    assert "rollback-backup" in text
    assert "last-deploy.env" in text
    assert "last-rollback.env" in text
    assert "--yes" in text
    assert "ASSUME_YES" in text
    assert "Rollback? [y/N]" in text
    assert "chmod 600" in text
    assert 'PALWORLD_IMAGE="$PREVIOUS_IMAGE"' in text
    assert "curl --config -" in text
    assert "--user" not in text
    assert not re.search(r"curl[^\n]*\$\{?ADMIN_PASSWORD", text)


@pytest.mark.parametrize("script", [DEPLOY, ROLLBACK])
def test_help_prints_usage(script: Path, tmp_path: Path) -> None:
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    result = subprocess.run(
        ["bash", str(script), "--help"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Usage:" in result.stdout


def test_deploy_digest_mismatch_fails_cleanly(tmp_path: Path) -> None:
    fake_bin = make_fake_bin(tmp_path)
    paths = setup_deploy_inputs(tmp_path)
    wrong_digest = "sha256:" + "0" * 64

    result = run_script(
        DEPLOY,
        [],
        tmp_path,
        fake_bin,
        deploy_env(paths, repo_digest=f"supersunho/palworld-server@{wrong_digest}"),
    )

    assert result.returncode != 0
    assert "digest mismatch" in result.stderr.lower()
    assert DIGEST in result.stderr
    assert FAKE_SECRET not in result.stdout
    assert FAKE_SECRET not in result.stderr
    assert not (paths["backup_root"] / "state" / "last-deploy.env").exists()
    assert list((paths["backup_root"] / "snapshots").iterdir()) == []
    assert "running=true" in (tmp_path / "docker-state").read_text(encoding="utf-8")
    entries = read_json_lines(tmp_path / "docker.log")
    assert not any("stop" in entry["argv"] or "up" in entry["argv"] for entry in entries)


def test_deploy_missing_required_env_value_fails_without_secret_output(tmp_path: Path) -> None:
    fake_bin = make_fake_bin(tmp_path)
    paths = setup_deploy_inputs(tmp_path)
    paths["env_file"].write_text(
        "\n".join(
            [
                "SERVER_NAME=test-server",
                "SERVER_PASSWORD=other-secret-value",
                "MAX_PLAYERS=16",
                "SERVER_PORT=8211",
                "REST_API_PORT=8212",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = run_script(DEPLOY, [], tmp_path, fake_bin, deploy_env(paths))

    assert result.returncode != 0
    assert "ADMIN_PASSWORD" in result.stderr
    assert "other-secret-value" not in result.stdout
    assert "other-secret-value" not in result.stderr
    entries = read_json_lines(tmp_path / "docker.log")
    assert not any("pull" in entry["argv"] for entry in entries)


def test_deploy_end_to_end_with_fake_docker_and_curl(tmp_path: Path) -> None:
    fake_bin = make_fake_bin(tmp_path)
    paths = setup_deploy_inputs(tmp_path)

    result = run_script(DEPLOY, [], tmp_path, fake_bin, deploy_env(paths))

    assert result.returncode == 0, result.stderr
    assert FAKE_SECRET not in result.stdout
    assert FAKE_SECRET not in result.stderr
    assert "Deploy succeeded." in result.stdout
    assert "supersunho/palworld-server:1.1.9" in result.stdout
    assert IMAGE in result.stdout

    snapshot_dirs = list((paths["backup_root"] / "snapshots").iterdir())
    assert len(snapshot_dirs) == 1
    snapshot = snapshot_dirs[0]
    assert stat.S_IMODE(snapshot.stat().st_mode) == 0o700
    assert str(snapshot) in result.stdout

    tar_path = snapshot / "palworld_data.tar.gz"
    assert stat.S_IMODE(tar_path.stat().st_mode) == 0o600
    with tarfile.open(tar_path, "r:gz") as archive:
        names = archive.getnames()
    assert any(name.endswith("SaveGames/world.sav") for name in names)

    env_copy = snapshot / "env.palworld"
    assert stat.S_IMODE(env_copy.stat().st_mode) == 0o600
    assert env_copy.read_text(encoding="utf-8") == paths["env_file"].read_text(encoding="utf-8")

    state_file = paths["backup_root"] / "state" / "last-deploy.env"
    assert stat.S_IMODE(state_file.stat().st_mode) == 0o600
    state_text = state_file.read_text(encoding="utf-8")
    for fragment in (
        "DEPLOY_ID='",
        "PREVIOUS_IMAGE='supersunho/palworld-server:1.1.9'",
        "PREVIOUS_CONTAINER_EXISTED='yes'",
        f"SNAPSHOT_DIR='{snapshot}'",
        "DATA_PRESENT='yes'",
        f"TARGET_IMAGE='{IMAGE}'",
        f"TARGET_DIGEST='{DIGEST}'",
        f"ENV_FILE='{paths['env_file']}'",
        f"DATA_DIR='{paths['data_dir']}'",
    ):
        assert fragment in state_text
    assert FAKE_SECRET not in state_text

    entries = read_json_lines(tmp_path / "docker.log")
    assert not any(FAKE_SECRET in json.dumps(entry) for entry in entries)
    stop_entries = [entry for entry in entries if "stop" in entry["argv"]]
    assert any("-t" in entry["argv"] and "60" in entry["argv"] for entry in stop_entries)
    up_entries = [entry for entry in entries if "up" in entry["argv"]]
    assert len(up_entries) == 1
    assert up_entries[0]["palworld_image"] == IMAGE
    assert "image=supersunho/palworld-server:1.1.10" in (tmp_path / "docker-state").read_text(
        encoding="utf-8"
    )

    curl_argv = (tmp_path / "curl-argv.log").read_text(encoding="utf-8")
    assert FAKE_SECRET not in curl_argv
    assert "--config" in curl_argv
    curl_stdin = (tmp_path / "curl-stdin.log").read_text(encoding="utf-8")
    assert f'user = "admin:{FAKE_SECRET}"' in curl_stdin
    assert "http://127.0.0.1:8212/v1/api/info" in curl_stdin


def test_deploy_then_rollback_restores_image_data_and_env(tmp_path: Path) -> None:
    fake_bin = make_fake_bin(tmp_path)
    paths = setup_deploy_inputs(tmp_path)
    deploy_result = run_script(DEPLOY, [], tmp_path, fake_bin, deploy_env(paths))
    assert deploy_result.returncode == 0, deploy_result.stderr

    snapshot = next((paths["backup_root"] / "snapshots").iterdir())
    (paths["data_dir"] / "SaveGames" / "world.sav").write_text("new-version-save", encoding="utf-8")
    (paths["data_dir"] / "new-file.txt").write_text("new-data", encoding="utf-8")
    paths["env_file"].write_text(
        paths["env_file"].read_text(encoding="utf-8") + "NEW_VERSION_FLAG=true\n",
        encoding="utf-8",
    )
    paths["env_file"].chmod(0o600)
    for log_name in ("docker.log", "curl-argv.log", "curl-stdin.log"):
        (tmp_path / log_name).unlink(missing_ok=True)

    rollback_result = run_script(
        ROLLBACK,
        ["--yes"],
        tmp_path,
        fake_bin,
        {
            "BACKUP_ROOT": str(paths["backup_root"]),
            "COMPOSE_FILE": str(paths["compose_file"]),
        },
    )

    assert rollback_result.returncode == 0, rollback_result.stderr
    assert FAKE_SECRET not in rollback_result.stdout
    assert FAKE_SECRET not in rollback_result.stderr
    assert "Rollback succeeded." in rollback_result.stdout
    assert "supersunho/palworld-server:1.1.9" in rollback_result.stdout

    assert (paths["data_dir"] / "SaveGames" / "world.sav").read_text(encoding="utf-8") == (
        "original-save"
    )
    assert not (paths["data_dir"] / "new-file.txt").exists()
    data_backups = sorted(tmp_path.glob("palworld_data.rollback-backup.*"))
    assert len(data_backups) == 1
    assert (data_backups[0] / "new-file.txt").read_text(encoding="utf-8") == "new-data"

    restored_env = paths["env_file"].read_text(encoding="utf-8")
    assert restored_env == (snapshot / "env.palworld").read_text(encoding="utf-8")
    assert "NEW_VERSION_FLAG" not in restored_env
    assert stat.S_IMODE(paths["env_file"].stat().st_mode) == 0o600
    env_backups = sorted(tmp_path.glob(".env.palworld.rollback-backup.*"))
    assert len(env_backups) == 1
    assert "NEW_VERSION_FLAG=true" in env_backups[0].read_text(encoding="utf-8")
    assert stat.S_IMODE(env_backups[0].stat().st_mode) == 0o600

    entries = read_json_lines(tmp_path / "docker.log")
    assert not any(FAKE_SECRET in json.dumps(entry) for entry in entries)
    up_entries = [entry for entry in entries if "up" in entry["argv"]]
    assert len(up_entries) == 1
    assert up_entries[0]["palworld_image"] == "supersunho/palworld-server:1.1.9"
    stop_entries = [entry for entry in entries if "stop" in entry["argv"]]
    assert any("-t" in entry["argv"] and "60" in entry["argv"] for entry in stop_entries)

    rollback_state = paths["backup_root"] / "state" / "last-rollback.env"
    assert stat.S_IMODE(rollback_state.stat().st_mode) == 0o600
    rollback_state_text = rollback_state.read_text(encoding="utf-8")
    assert "RESTORED_IMAGE='supersunho/palworld-server:1.1.9'" in rollback_state_text
    assert f"SNAPSHOT_DIR='{snapshot}'" in rollback_state_text
    assert "ROLLED_BACK_FROM_IMAGE='supersunho/palworld-server:1.1.10'" in rollback_state_text
    assert "DATA_PRESENT='yes'" in rollback_state_text
    assert f"DATA_BACKUP_PATH='{data_backups[0]}'" in rollback_state_text
    assert f"ENV_BACKUP_PATH='{env_backups[0]}'" in rollback_state_text

    curl_argv = (tmp_path / "curl-argv.log").read_text(encoding="utf-8")
    assert FAKE_SECRET not in curl_argv
    curl_stdin = (tmp_path / "curl-stdin.log").read_text(encoding="utf-8")
    assert f'user = "admin:{FAKE_SECRET}"' in curl_stdin


def test_rollback_without_yes_aborts_on_no_confirmation(tmp_path: Path) -> None:
    fake_bin = make_fake_bin(tmp_path)
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "env.palworld").write_text("ADMIN_PASSWORD=test\n", encoding="utf-8")
    state_file = tmp_path / "last-deploy.env"
    state_file.write_text(
        "\n".join(
            [
                "DEPLOY_ID='20260101T000000Z'",
                "PREVIOUS_IMAGE='supersunho/palworld-server:1.1.9'",
                f"SNAPSHOT_DIR='{snapshot}'",
                "DATA_PRESENT='no'",
                f"ENV_FILE='{tmp_path / '.env.palworld'}'",
                f"DATA_DIR='{tmp_path / 'palworld_data'}'",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    write_docker_state(tmp_path, image=IMAGE)

    result = run_script(
        ROLLBACK,
        ["--state", str(state_file)],
        tmp_path,
        fake_bin,
        input_text="n\n",
    )

    assert result.returncode != 0
    assert "Rollback? [y/N]" in result.stdout
    assert "aborted" in result.stderr.lower()
    entries = read_json_lines(tmp_path / "docker.log")
    assert not any("stop" in entry["argv"] or "up" in entry["argv"] for entry in entries)
    assert not (tmp_path / "palworld_data").exists()
    assert not (tmp_path / ".env.palworld").exists()


def test_rollback_rejects_state_without_previous_image(tmp_path: Path) -> None:
    fake_bin = make_fake_bin(tmp_path)
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "env.palworld").write_text("ADMIN_PASSWORD=test\n", encoding="utf-8")
    state_file = tmp_path / "last-deploy.env"
    state_file.write_text(
        "\n".join(
            [
                "DEPLOY_ID='20260101T000000Z'",
                "PREVIOUS_IMAGE=''",
                f"SNAPSHOT_DIR='{snapshot}'",
                "DATA_PRESENT='no'",
                f"ENV_FILE='{tmp_path / '.env.palworld'}'",
                f"DATA_DIR='{tmp_path / 'palworld_data'}'",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    write_docker_state(tmp_path, image=IMAGE)

    result = run_script(
        ROLLBACK,
        ["--yes", "--state", str(state_file)],
        tmp_path,
        fake_bin,
    )

    assert result.returncode != 0
    assert "PREVIOUS_IMAGE" in result.stderr
    entries = read_json_lines(tmp_path / "docker.log")
    assert not any("stop" in entry["argv"] or "up" in entry["argv"] for entry in entries)


def test_rollback_assume_yes_with_absent_data_leaves_data_untouched(tmp_path: Path) -> None:
    fake_bin = make_fake_bin(tmp_path)
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    snapshot_env = snapshot / "env.palworld"
    write_env_file(snapshot_env, password=FAKE_SECRET)
    env_file = tmp_path / ".env.palworld"
    env_file.write_text("SERVER_NAME=changed\nADMIN_PASSWORD=other\n", encoding="utf-8")
    env_file.chmod(0o600)
    data_dir = tmp_path / "palworld_data"
    data_dir.mkdir()
    (data_dir / "keep.sav").write_text("keep-me", encoding="utf-8")
    state_file = tmp_path / "state" / "last-deploy.env"
    state_file.parent.mkdir()
    state_file.write_text(
        "\n".join(
            [
                "DEPLOY_ID='20260101T000000Z'",
                "PREVIOUS_IMAGE='supersunho/palworld-server:1.1.9'",
                f"SNAPSHOT_DIR='{snapshot}'",
                "DATA_PRESENT='no'",
                f"ENV_FILE='{env_file}'",
                f"DATA_DIR='{data_dir}'",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    compose_file = tmp_path / "docker-compose.yml"
    compose_file.write_text("services: {}\n", encoding="utf-8")
    backup_root = tmp_path / "backups"
    write_docker_state(tmp_path, image=IMAGE)

    result = run_script(
        ROLLBACK,
        ["--state", str(state_file)],
        tmp_path,
        fake_bin,
        {
            "ASSUME_YES": "1",
            "BACKUP_ROOT": str(backup_root),
            "COMPOSE_FILE": str(compose_file),
        },
    )

    assert result.returncode == 0, result.stderr
    assert "Rollback? [y/N]" not in result.stdout
    assert FAKE_SECRET not in result.stdout
    assert FAKE_SECRET not in result.stderr
    assert (data_dir / "keep.sav").read_text(encoding="utf-8") == "keep-me"
    assert not list(tmp_path.glob("palworld_data.rollback-backup.*"))
    assert env_file.read_text(encoding="utf-8") == snapshot_env.read_text(encoding="utf-8")
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600

    rollback_state = backup_root / "state" / "last-rollback.env"
    assert stat.S_IMODE(rollback_state.stat().st_mode) == 0o600
    state_text = rollback_state.read_text(encoding="utf-8")
    assert "RESTORED_IMAGE='supersunho/palworld-server:1.1.9'" in state_text
    assert "DATA_PRESENT='no'" in state_text
    assert "DATA_BACKUP_PATH=''" in state_text

    entries = read_json_lines(tmp_path / "docker.log")
    up_entries = [entry for entry in entries if "up" in entry["argv"]]
    assert len(up_entries) == 1
    assert up_entries[0]["palworld_image"] == "supersunho/palworld-server:1.1.9"
