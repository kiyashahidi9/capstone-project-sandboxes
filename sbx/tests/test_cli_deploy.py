"""
`penguinbox deploy [folder] [--cmd ...]` (task 0008): runs the bundled installer in agent mode for this version's tag
the real installer runs against the fake gcloud in install_fakes; the VM is a folder, so the upload can be inspected
"""

import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

from install_fakes import fake_host, log

PENGUINBOX = str(Path(sys.executable).parent / "penguinbox")
TAG = f"v{version('penguinbox')}"
UPLOAD = Path("home/sbx/agent-upload")
SAVED = 'api = "http://127.0.0.1:8000"\nadmin_key = "admin-key"\nvm = "saved-vm"\nzone = "europe-west1-b"\nproject = "saved-proj"\n'


def save_config(tmp_path) -> None:
    config = tmp_path / "home" / ".config" / "penguinbox" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(SAVED)


@pytest.fixture
def host(tmp_path):
    """The fake host with a saved config; gives the environment for running penguinbox."""
    env = fake_host(tmp_path, tags=TAG)
    save_config(tmp_path)
    return env


def agent_folder(tmp_path, name: str = "my-bot", secrets: bool = True) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "agent.py").write_text("print('hi')\n")
    (folder / "requirements.txt").write_text("openai\n")
    (folder / ".env").write_text("NOT_FOR_THE_HOST=1\n")
    if secrets:
        (folder / "secrets.env").write_text("OPENAI_API_KEY=sk-very-secret\n")
    return folder


def deploy(env, *args: str, cwd) -> subprocess.CompletedProcess:
    return subprocess.run([PENGUINBOX, "deploy", *args], env=env, cwd=cwd, input="", capture_output=True, text=True, timeout=60)


def setup_agents_call(tmp_path) -> str:
    [line] = [line for line in log(tmp_path) if line.startswith("ssh:") and "setup_agents.sh" in line]
    return line


## STOPS ##

def test_without_a_saved_host_it_says_to_install_first(host, tmp_path):
    (tmp_path / "home" / ".config" / "penguinbox" / "config.toml").unlink()
    agent_folder(tmp_path)

    result = deploy(host, "my-bot", cwd=tmp_path)

    assert result.returncode != 0
    assert "penguinbox install" in result.stderr
    assert log(tmp_path) == []


def test_a_folder_that_does_not_exist_is_named(host, tmp_path):
    result = deploy(host, "no-such-bot", cwd=tmp_path)

    assert result.returncode != 0
    assert "no-such-bot" in result.stderr
    assert log(tmp_path) == []


def test_without_agent_py_or_cmd_it_says_what_to_add(host, tmp_path):
    folder = agent_folder(tmp_path)
    (folder / "agent.py").unlink()

    result = deploy(host, "my-bot", cwd=tmp_path)

    assert result.returncode != 0
    assert "agent.py" in result.stderr and "--cmd" in result.stderr
    assert log(tmp_path) == []


@pytest.mark.parametrize("name", ["My Agent", "bot$(touch pwned)", "x;id", "-bot"])
def test_a_folder_name_the_host_cannot_take_safely_is_refused_before_anything_runs(host, tmp_path, name):
    agent_folder(tmp_path, name=name)

    result = deploy(host, "--", name, cwd=tmp_path)

    assert result.returncode != 0
    assert "letters, digits" in result.stderr
    assert log(tmp_path) == []


@pytest.mark.parametrize("command, message", [
    ("node index.js", "python"),
    ("python missing.py", "missing.py"),
])
def test_a_start_command_the_host_would_reject_is_refused_before_anything_runs(host, tmp_path, command, message):
    agent_folder(tmp_path)

    result = deploy(host, "my-bot", "--cmd", command, cwd=tmp_path)

    assert result.returncode != 0
    assert message in result.stderr
    assert log(tmp_path) == []


def test_a_failing_installer_shows_its_output(tmp_path):
    env = fake_host(tmp_path, tags=TAG, billing="False")
    save_config(tmp_path)
    agent_folder(tmp_path)

    result = deploy(env, "my-bot", cwd=tmp_path)

    assert result.returncode != 0
    assert "turn on billing" in result.stdout + result.stderr


## DEPLOYING ##

def test_a_deploy_installs_the_folder_with_its_command_at_this_versions_tag(host, tmp_path):
    agent_folder(tmp_path)

    result = deploy(host, "my-bot", "--cmd", "python -m mybot", cwd=tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert any(line.endswith(f"checkout -q {TAG}") for line in log(tmp_path))
    assert "AGENT_SRC=/home/sbx/agent-upload/my-bot AGENT_RUN=python\\ -m\\ mybot" in setup_agents_call(tmp_path)
    assert "deployed my-bot" in result.stdout and "penguinbox chat" in result.stdout


def test_the_upload_carries_secrets_env_but_never_env_files_or_the_key_on_a_command_line(host, tmp_path):
    agent_folder(tmp_path)

    assert deploy(host, "my-bot", cwd=tmp_path).returncode == 0

    uploaded = tmp_path / "vm" / UPLOAD / "my-bot"
    assert sorted(path.name for path in uploaded.iterdir()) == ["agent.py", "requirements.txt", "secrets.env"]
    assert "sk-very-secret" not in "\n".join(log(tmp_path))


def test_the_deploy_goes_to_the_saved_vm_zone_and_project(host, tmp_path):
    agent_folder(tmp_path)

    assert deploy(host, "my-bot", cwd=tmp_path).returncode == 0

    ssh_calls = [line for line in log(tmp_path) if line.startswith("compute ssh")]
    assert ssh_calls and all("sbx@saved-vm" in line and "--zone=europe-west1-b" in line for line in ssh_calls)
    assert any("gs://saved-proj-sbx-snapshots" in line for line in log(tmp_path))


def test_a_folder_without_secrets_env_is_deployed_with_a_warning(host, tmp_path):
    agent_folder(tmp_path, secrets=False)

    result = deploy(host, "my-bot", cwd=tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "secrets.env" in result.stderr and "refused" in result.stderr
    assert "deployed my-bot" in result.stdout
    last = result.stderr.strip().splitlines()[-1]       # after the installer's own hint, which names install.sh
    assert "penguinbox deploy" in last and "--update-secrets" in last


def test_the_folder_from_init_deploys_with_no_flags_from_inside_it(host, tmp_path):
    subprocess.run([PENGUINBOX, "init", "my-bot"], cwd=tmp_path, check=True, capture_output=True)

    result = deploy(host, cwd=tmp_path / "my-bot")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "AGENT_SRC=/home/sbx/agent-upload/my-bot AGENT_RUN=python\\ agent.py" in setup_agents_call(tmp_path)
    uploaded = tmp_path / "vm" / UPLOAD / "my-bot"
    assert {"agent.py", "requirements.txt", "secrets.env"} <= {path.name for path in uploaded.iterdir()}
