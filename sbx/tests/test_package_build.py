"""The penguinbox package builds on its own, installs into an empty venv, and is what the host's agent venv gets."""

import os
import shutil
import subprocess
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

import pytest

SBX_DIR = Path(__file__).resolve().parents[1]
PACKAGE_DIR = SBX_DIR / "package"
SETUP_AGENTS = SBX_DIR / "scripts" / "setup_agents.sh"

pytestmark = pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv to build and install")


DASHBOARD_FILES = {"index.html": "<!doctype html><title>penguinbox</title>", "assets/app.js": "console.log('hi')"}


def package_copy(root: Path, dashboard: bool = True) -> Path:
    """The package next to a stand-in dashboard build (or none), laid out as in the repo, so a build doesn't depend on npm."""
    package = root / "sbx" / "package"
    shutil.copytree(PACKAGE_DIR, package, ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", "dist"))
    if dashboard:
        for name, text in DASHBOARD_FILES.items():
            path = root / "sbx" / "dashboard" / "dist" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    return package


@pytest.fixture(scope="module")
def dist(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("dist")
    package = package_copy(tmp_path_factory.mktemp("repo"))
    subprocess.run(["uv", "build", "--quiet", "--out-dir", str(out), str(package)], check=True)
    return out


@pytest.fixture(scope="module")
def wheel(dist) -> Path:
    (path,) = dist.glob("penguinbox-0.1.0-*.whl")
    return path


def metadata(wheel: Path):
    with zipfile.ZipFile(wheel) as archive:
        name = next(entry for entry in archive.namelist() if entry.endswith(".dist-info/METADATA"))
        return Parser().parsestr(archive.read(name).decode())


def test_the_build_makes_a_penguinbox_wheel_and_sdist(dist, wheel):
    assert (dist / "penguinbox-0.1.0.tar.gz").exists()
    meta = metadata(wheel)
    assert meta["Name"] == "penguinbox"
    assert meta["Version"] == "0.1.0"


def test_httpx_is_the_only_requirement(wheel):
    requirements = metadata(wheel).get_all("Requires-Dist") or []
    assert [requirement.split()[0].split(">")[0].split("=")[0] for requirement in requirements] == ["httpx"]


def test_the_wheel_carries_a_readme_an_mit_license_and_type_hints(wheel):
    meta = metadata(wheel)
    assert meta["License-Expression"] == "MIT"
    assert meta["Description-Content-Type"] == "text/markdown"
    assert "penguinbox" in meta.get_payload()
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
    assert "penguinbox/py.typed" in names
    assert "penguinbox/install.sh" in names
    assert any(name.endswith("licenses/LICENSE") for name in names)


def test_it_installs_and_imports_in_a_venv_with_nothing_else(wheel, tmp_path):
    venv = tmp_path / "venv"
    subprocess.run(["uv", "venv", "--quiet", "--python", sys.executable, str(venv)], check=True)
    python = venv / "bin" / "python"
    subprocess.run(["uv", "pip", "install", "--quiet", "--python", str(python), str(wheel)], check=True)

    script = (
        "from penguinbox import Sandbox, SandboxError\n"
        "from penguinbox.history import chat_from_events, assistant_message, tool_message\n"
        "import importlib.util\n"
        "assert importlib.util.find_spec('sdk') is None\n"
        "assert importlib.util.find_spec('fastapi') is None\n"
        "print(Sandbox.__name__, SandboxError.__name__)\n"
    )
    result = subprocess.run([str(python), "-I", "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["Sandbox", "SandboxError"]


def test_the_installed_penguinbox_command_runs_init_from_the_wheel(wheel, tmp_path):
    venv = tmp_path / "venv"
    subprocess.run(["uv", "venv", "--quiet", "--python", sys.executable, str(venv)], check=True)
    subprocess.run(["uv", "pip", "install", "--quiet", "--python", str(venv / "bin" / "python"), str(wheel)], check=True)

    result = subprocess.run([str(venv / "bin" / "penguinbox"), "init", "my-bot"], cwd=tmp_path, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert {path.name for path in (tmp_path / "my-bot").iterdir()} == {"agent.py", "requirements.txt", "secrets.env", ".gitignore"}


def test_the_hosts_agent_venv_gets_penguinbox_and_openai():
    script = SETUP_AGENTS.read_text()
    assert '"$SBX_DIR/package"' in script
    assert "import openai, penguinbox" in script
    assert "sdk.sandbox" not in script


def test_rerunning_setup_on_an_older_host_removes_the_old_sdk_wheel_before_installing():
    lines = SETUP_AGENTS.read_text().splitlines()
    uninstall = next(i for i, line in enumerate(lines) if "pip uninstall" in line and "persistent-sandboxes" in line)
    install = next(i for i, line in enumerate(lines) if "pip install" in line and '"$SBX_DIR/package"' in line)
    assert uninstall < install
    assert not any("pip install" in line and "persistent-sandboxes" in line for line in lines)


## THE DASHBOARD IN THE PACKAGE ##

def test_the_wheel_and_the_sdist_carry_the_dashboards_build(dist, wheel):
    import tarfile

    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
    with tarfile.open(next(dist.glob("penguinbox-0.1.0.tar.gz"))) as archive:
        in_sdist = {name.split("/", 1)[1] for name in archive.getnames()}

    for name in DASHBOARD_FILES:
        assert f"penguinbox/dashboard_build/{name}" in names
        assert f"src/penguinbox/dashboard_build/{name}" in in_sdist


def test_the_installed_package_finds_its_dashboard(wheel, tmp_path):
    venv = tmp_path / "venv"
    subprocess.run(["uv", "venv", "--quiet", "--python", sys.executable, str(venv)], check=True)
    subprocess.run(["uv", "pip", "install", "--quiet", "--python", str(venv / "bin" / "python"), str(wheel)], check=True)

    script = "from penguinbox import dashboard; print((dashboard.built_files() / 'index.html').read_text())"
    result = subprocess.run([str(venv / "bin" / "python"), "-I", "-c", script], cwd=tmp_path, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == DASHBOARD_FILES["index.html"]


def test_building_without_the_dashboards_build_fails_saying_how_to_build_it(tmp_path):
    package = package_copy(tmp_path, dashboard=False)

    result = subprocess.run(["uv", "build", "--out-dir", str(tmp_path / "out"), str(package)],
                            capture_output=True, text=True)

    assert result.returncode != 0
    assert "npm run build" in result.stdout + result.stderr


def test_the_hosts_install_of_the_package_works_without_a_dashboard_build(tmp_path):
    # the VM installs penguinbox from a fresh clone, where the dashboard was never built and Node isn't installed
    [line] = [line for line in SETUP_AGENTS.read_text().splitlines() if "pip install" in line and '"$SBX_DIR/package"' in line]
    package = package_copy(tmp_path / "repo", dashboard=False)
    venv = tmp_path / "venv"
    subprocess.run(["uv", "venv", "--quiet", "--python", sys.executable, str(venv)], check=True)
    command = line.replace(" openai", "")              # the host also installs openai; not needed to test the build
    env = {**os.environ, "UV": "uv", "VENV_PYTHON": str(venv / "bin" / "python"), "SBX_DIR": str(package.parent)}

    result = subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
    check = subprocess.run([str(venv / "bin" / "python"), "-I", "-c", "from penguinbox import dashboard; print(dashboard.built_files())"],
                           cwd=tmp_path, capture_output=True, text=True)
    assert check.stdout.strip() == "None"
