"""
`penguinbox install` (task 0005): runs the bundled installer for this version's tag, then saves the host's settings
the real installer runs against the fake gcloud in install_fakes
"""

import stat
import subprocess
import sys
import tomllib
from importlib.metadata import version
from pathlib import Path

import pytest

from install_fakes import fake_host, log, put_env_on_vm

PENGUINBOX = str(Path(sys.executable).parent / "penguinbox")
TAG = f"v{version('penguinbox')}"
EARLIER_CONFIG = 'api = "http://earlier"\nadmin_key = "earlier-key"\n'


def install(env) -> subprocess.CompletedProcess:
    # a blank line answers the example agent's key question (skip)
    return subprocess.run([PENGUINBOX, "install"], env=env, input="\n", capture_output=True, text=True, timeout=60)


def config_path(tmp_path) -> Path:
    return tmp_path / "home" / ".config" / "penguinbox" / "config.toml"


def earlier_config(tmp_path) -> Path:
    path = config_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(EARLIER_CONFIG)
    return path


def vm_admin_key(tmp_path) -> str:
    env_file = tmp_path / "vm" / "home" / "sbx" / "capstone-project-sandboxes" / ".env"
    [line] = [line for line in env_file.read_text().splitlines() if line.startswith("SANDBOX_ADMIN_KEY=")]
    return line.split("=", 1)[1]


## FAILURES LEAVE THE CONFIG ALONE ##

@pytest.mark.parametrize("setup, message", [
    ({"with_gcloud": False}, "install the Google Cloud CLI"),
    ({"logged_out": "1"}, "gcloud auth login"),
    ({"billing": "False"}, "turn on billing"),
    ({"checkout_fails": "1"}, f"couldn't install tag {TAG}"),
])
def test_a_failed_install_shows_why_and_leaves_the_config_alone(tmp_path, setup, message):
    env = fake_host(tmp_path, tags=TAG, **setup)
    path = earlier_config(tmp_path)

    result = install(env)

    assert result.returncode != 0
    assert message in result.stdout + result.stderr
    assert path.read_text() == EARLIER_CONFIG


def test_a_tag_not_in_the_repo_is_named_and_the_config_left_alone(tmp_path):
    env = fake_host(tmp_path, tags="v0.0.1")
    path = earlier_config(tmp_path)

    result = install(env)

    assert result.returncode != 0
    assert TAG in result.stderr
    assert path.read_text() == EARLIER_CONFIG


## SUCCESS ##

def test_a_first_install_saves_the_new_key_and_the_hosts_settings(tmp_path):
    result = install(fake_host(tmp_path, tags=TAG))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "==> install 1. preflight" in result.stdout          # the installer's own output, shown as it runs
    assert any(line.endswith(f"checkout -q {TAG}") for line in log(tmp_path))
    path = config_path(tmp_path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert tomllib.loads(path.read_text()) == {
        "api": "http://localhost:8000", "admin_key": vm_admin_key(tmp_path),
        "vm": "sbx-node-1", "zone": "us-east1-b", "project": "proj",
    }
    assert "penguinbox init my-bot" in result.stdout.splitlines()[-1]


def test_a_rerun_saves_the_key_the_host_already_has(tmp_path):
    env = fake_host(tmp_path, tags=TAG)
    put_env_on_vm(tmp_path, "the-hosts-key")
    earlier_config(tmp_path)

    result = install(env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert tomllib.loads(config_path(tmp_path).read_text())["admin_key"] == "the-hosts-key"


def test_the_vm_and_zone_the_installer_used_are_saved(tmp_path):
    env = fake_host(tmp_path, tags=TAG)
    env.update(VM_NAME="other-vm", ZONE="europe-west1-c")

    result = install(env)

    assert result.returncode == 0, result.stdout + result.stderr
    saved = tomllib.loads(config_path(tmp_path).read_text())
    assert (saved["vm"], saved["zone"]) == ("other-vm", "europe-west1-c")


def test_the_admin_key_never_appears_on_a_command_line(tmp_path):
    env = fake_host(tmp_path, tags=TAG)
    put_env_on_vm(tmp_path, "secret-key-123")

    assert install(env).returncode == 0
    assert "secret-key-123" not in "\n".join(log(tmp_path))


def test_a_config_that_cannot_be_saved_is_reported_without_a_traceback(tmp_path):
    env = fake_host(tmp_path, tags=TAG)
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / ".config").write_text("a file where the folder should be")

    result = install(env)

    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "couldn't be saved" in result.stderr
