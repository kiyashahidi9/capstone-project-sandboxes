"""`penguinbox init <name>` creates a folder holding a working agent (task 0007)."""

import importlib.util
import json
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest
from openai.types.chat import ChatCompletionMessage

from penguinbox.tools import SandboxTools

PENGUINBOX = str(Path(sys.executable).parent / "penguinbox")
QUICKSTART = Path(__file__).resolve().parent.parent / "docs" / "quickstart_draft.md"
FILES = {"agent.py", "requirements.txt", "secrets.env", ".gitignore"}


def init(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PENGUINBOX, "init", *args], cwd=cwd, capture_output=True, text=True, timeout=30)


## THE TABLE ##

def test_a_new_name_creates_the_folder_with_the_four_files_and_prints_the_next_steps(tmp_path):
    result = init(tmp_path, "my-bot")

    assert result.returncode == 0, result.stderr
    folder = tmp_path / "my-bot"
    assert {path.name for path in folder.iterdir()} == FILES
    assert "secrets.env" in result.stdout and "penguinbox dev" in result.stdout


def test_an_existing_empty_folder_gets_the_four_files(tmp_path):
    (tmp_path / "my-bot").mkdir()

    result = init(tmp_path, "my-bot")

    assert result.returncode == 0, result.stderr
    assert {path.name for path in (tmp_path / "my-bot").iterdir()} == FILES


def test_a_folder_that_is_not_empty_is_left_alone(tmp_path):
    folder = tmp_path / "my-bot"
    folder.mkdir()
    (folder / "notes.txt").write_text("mine")

    result = init(tmp_path, "my-bot")

    assert result.returncode != 0
    assert [path.name for path in folder.iterdir()] == ["notes.txt"]
    assert "my-bot" in result.stderr


def test_a_file_with_that_name_is_left_alone(tmp_path):
    (tmp_path / "my-bot").write_text("mine")

    result = init(tmp_path, "my-bot")

    assert result.returncode != 0
    assert (tmp_path / "my-bot").read_text() == "mine"
    assert "my-bot" in result.stderr


def test_a_dangling_symlink_with_that_name_is_refused_without_a_traceback(tmp_path):
    (tmp_path / "my-bot").symlink_to(tmp_path / "nowhere")

    result = init(tmp_path, "my-bot")

    assert result.returncode != 0
    assert "Traceback" not in result.stderr and "my-bot" in result.stderr
    assert not (tmp_path / "nowhere").exists()


def test_a_folder_that_cannot_be_created_is_reported_without_a_traceback(tmp_path):
    (tmp_path / "f").write_text("a file, not a folder")

    result = init(tmp_path, "f/my-bot")

    assert result.returncode != 0
    assert "Traceback" not in result.stderr and "Nothing was written" in result.stderr


def test_a_trailing_slash_is_printed_once(tmp_path):
    result = init(tmp_path, "my-bot/")

    assert result.returncode == 0, result.stderr
    assert "my-bot//" not in result.stdout
    assert "Add your OpenAI key to my-bot/secrets.env" in result.stdout
    assert "cd my-bot && penguinbox dev" in result.stdout


@pytest.mark.parametrize("name", ["", "  "])
def test_a_blank_name_prints_usage(tmp_path, name):
    result = init(tmp_path, name)

    assert result.returncode != 0
    assert "usage" in result.stderr.lower()
    assert list(tmp_path.iterdir()) == []


def test_no_name_prints_usage(tmp_path):
    result = init(tmp_path)

    assert result.returncode != 0
    assert "usage" in result.stderr.lower()
    assert list(tmp_path.iterdir()) == []


## THE FILES ##

@pytest.fixture
def folder(tmp_path) -> Path:
    assert init(tmp_path, "my-bot").returncode == 0
    return tmp_path / "my-bot"


def test_agent_py_is_the_quickstarts_template(folder):
    blocks = re.findall(r"```python\n(.*?)```", QUICKSTART.read_text(), re.DOTALL)
    [template] = [block for block in blocks if "@agent" in block and "tools.run(reply)" in block]

    assert (folder / "agent.py").read_text() == template


def test_requirements_secrets_and_gitignore(folder):
    assert (folder / "requirements.txt").read_text().split() == ["openai"]
    assert (folder / ".gitignore").read_text().split() == ["secrets.env"]

    secrets = (folder / "secrets.env").read_text().splitlines()
    assert "# OPENAI_API_KEY=sk-..." in secrets
    assert all(line.startswith("#") or not line.strip() for line in secrets)   # no live key line
    assert any("only" in line for line in secrets)


## THE GENERATED AGENT ##

def load(folder: Path, monkeypatch) -> types.ModuleType:
    """Imports the generated agent.py as a module, off the host, with a key so OpenAI() can be made."""
    monkeypatch.delenv("SANDBOX_TOKEN", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    spec = importlib.util.spec_from_file_location("generated_agent", folder / "agent.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_importing_agent_py_runs_no_turn_and_exposes_handle(folder, monkeypatch, capsys):
    module = load(folder, monkeypatch)

    assert callable(module.handle)
    assert capsys.readouterr().out == ""


class FakeSandbox:
    def __init__(self):
        self.commands = []

    def exec(self, cmd, cwd=None, background=False):
        self.commands.append(cmd)
        return {"exit_code": 0, "stdout": "hi\n", "stderr": "", "timed_out": False}

    def tools(self):
        return SandboxTools(self)


def test_the_agent_runs_a_tool_call_then_returns_the_final_text(folder, monkeypatch):
    module = load(folder, monkeypatch)
    call = {"id": "call_1", "type": "function", "function": {"name": "run_command", "arguments": json.dumps({"cmd": "python hello.py"})}}
    replies = [
        ChatCompletionMessage(role="assistant", content=None, tool_calls=[call]),
        ChatCompletionMessage(role="assistant", content="It printed hi."),
    ]
    sent = []

    def create(model, messages, tools):
        sent.append(list(messages))
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=replies[len(sent) - 1])])

    module.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=create)))
    sandbox = FakeSandbox()

    answer = module.handle("run hello.py", [], sandbox)

    assert answer == "It printed hi."
    assert sandbox.commands == ["python hello.py"]
    assert sent[1][-1]["role"] == "tool" and sent[1][-1]["tool_call_id"] == "call_1"
