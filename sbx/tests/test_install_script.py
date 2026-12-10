"""
The host installer's --tag option (task 0005), run for real against a fake gcloud
without --tag it installs this clone's commit, as before; with it, the tag, after checking GitHub has it
"""

import subprocess
from pathlib import Path

from install_fakes import fake_host, log, put_env_on_vm

SBX = Path(__file__).resolve().parent.parent
INSTALLER = SBX / "package" / "src" / "penguinbox" / "install.sh"
OLD_PATH = SBX / "scripts" / "install.sh"


def install(env, *args: str, script: Path = INSTALLER) -> subprocess.CompletedProcess:
    # a blank line answers the example agent's key question (skip)
    return subprocess.run(["bash", str(script), *args], env=env, input="\n", capture_output=True, text=True, timeout=60)


def checkouts(tmp_path) -> list[str]:
    return [line for line in log(tmp_path) if line.startswith("ssh:") and "checkout -q" in line]


def this_clones_commit() -> str:
    return subprocess.run(["git", "-C", str(SBX), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()


def test_without_a_tag_the_vm_gets_this_clones_commit(tmp_path):
    result = install(fake_host(tmp_path))

    assert result.returncode == 0, result.stdout + result.stderr
    [checkout] = checkouts(tmp_path)
    assert checkout.endswith(f"checkout -q {this_clones_commit()}")
    assert "--tags" not in checkout
    assert not any(line.startswith("git ls-remote") for line in log(tmp_path))
    assert "Done." in result.stdout and "Open a tunnel" in result.stdout     # the clone's closing instructions, as before


def test_the_old_path_runs_the_same_installer(tmp_path):
    result = install(fake_host(tmp_path), script=OLD_PATH)

    assert result.returncode == 0, result.stdout + result.stderr
    [checkout] = checkouts(tmp_path)
    assert checkout.endswith(f"checkout -q {this_clones_commit()}")


def test_with_a_tag_the_vm_gets_the_tag(tmp_path):
    result = install(fake_host(tmp_path, tags="v0.1.0"), "--tag", "v0.1.0")

    assert result.returncode == 0, result.stdout + result.stderr
    [checkout] = checkouts(tmp_path)
    assert "fetch -q --force origin refs/tags/v0.1.0:refs/tags/v0.1.0" in checkout and checkout.endswith("checkout -q v0.1.0")
    assert "repo at tag v0.1.0" in result.stdout


def test_a_tag_github_does_not_have_stops_before_anything_is_created(tmp_path):
    result = install(fake_host(tmp_path, tags="v0.0.9"), "--tag", "v0.1.0")

    assert result.returncode != 0
    assert "v0.1.0" in result.stderr
    assert not any(line.startswith(("services", "compute", "storage", "iam")) for line in log(tmp_path))


def test_a_rerun_of_the_same_tag_leaves_the_running_api_alone(tmp_path):
    env = fake_host(tmp_path, tags="v0.1.0")
    put_env_on_vm(tmp_path, "old-key")
    (tmp_path / "vm" / "checked-out").touch()       # the VM is already on the tag's commit

    result = install(env, "--tag", "v0.1.0")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "nothing changed, so the running API was left alone" in result.stdout


def test_a_tag_that_moved_on_github_is_fetched_again_on_a_rerun(tmp_path):
    env = fake_host(tmp_path, tags="v0.1.0", tag_moved="1")
    put_env_on_vm(tmp_path, "old-key")

    result = install(env, "--tag", "v0.1.0")

    assert result.returncode == 0, result.stdout + result.stderr
    [checkout] = checkouts(tmp_path)
    assert "fetch -q --force origin refs/tags/v0.1.0:refs/tags/v0.1.0" in checkout


def test_a_tag_that_fails_to_check_out_is_named_without_push_advice(tmp_path):
    result = install(fake_host(tmp_path, tags="v0.1.0", checkout_fails="1"), "--tag", "v0.1.0")

    assert result.returncode != 0
    assert "tag v0.1.0" in result.stderr and "Push" not in result.stderr


def test_with_a_tag_and_no_git_the_vm_checks_the_tag(tmp_path):
    result = install(fake_host(tmp_path, with_git=False), "--tag", "v0.1.0")

    assert result.returncode == 0, result.stdout + result.stderr
    [checkout] = checkouts(tmp_path)
    assert checkout.endswith("checkout -q v0.1.0")


def test_with_a_tag_the_ending_leaves_next_steps_to_penguinbox(tmp_path):
    result = install(fake_host(tmp_path, tags="v0.1.0"), "--tag", "v0.1.0")

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.rstrip().endswith("Done.")
    assert "export SANDBOX_ADMIN_KEY" not in result.stdout and "Open a tunnel" not in result.stdout


def test_with_a_tag_the_key_hints_name_the_bundled_installer(tmp_path):
    result = install(fake_host(tmp_path, tags="v0.1.0"), "--tag", "v0.1.0")

    assert f"bash {INSTALLER} --update-secrets" in result.stdout
