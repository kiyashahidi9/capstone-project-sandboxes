"""
`penguinbox dev [folder]` (task 0010): runs a folder's @agent function here, against a sandbox on the host
the host connection and the sandbox are stand-ins, except in the history test, which also runs the agent through the real runner
"""

import contextlib
import json
import os
import shlex
import sys

import pytest

from api import db
from api.models import EventType, SandboxState
from penguinbox import Sandbox, cli, config
from penguinbox.connect import Connection
from runner import runner

SANDBOX_ID = "sbx_" + "d" * 32

OUTCOMES_AGENT = r'''
import json, os
from penguinbox import agent, ask

KEY_AT_IMPORT = os.environ.get("OPENAI_API_KEY")


@agent
def handle(message, history, sandbox):
    if message == "text":
        return "hello"
    if message == "none":
        return None
    if message == "blank":
        return "  "
    if message == "ask":
        return ask("which?")
    if message == "boom":
        raise ValueError("boom")
    if message == "key":
        return KEY_AT_IMPORT
    if message == "exit":
        import sys
        sys.exit("bad config")
    if message == "escape":
        print("x\x1b[2Jy")
        return None
    if message == "escape-raise":
        raise ValueError("bad \x1b]52;c;ZXZpbA==\x07 reply")
    if message == "print":
        print("working on it")              # on the host, printed lines are agent_output, so part of the reply
        return "hi"
    if message == "history":
        return json.dumps(history)
    return "?"
'''

# the quickstart template's loop with a scripted model; it logs the history it gets, so dev and the host can be compared
TOOLS_AGENT = r'''
import json
from penguinbox import agent

LOG = {log!r}


def reply(messages):
    """Step 1 of a turn calls a tool (write for 'write ...', run otherwise); step 2 answers in text."""
    last_user = max(i for i, m in enumerate(messages) if (m["role"] if isinstance(m, dict) else m.role) == "user")
    if any((m["role"] if isinstance(m, dict) else m.role) == "assistant" for m in messages[last_user:]):
        return {{"role": "assistant", "content": "done"}}
    if "write" in messages[last_user]["content"]:
        name, arguments = "write_file", {{"path": "hello.py", "content": "print('hi')"}}
    else:
        name, arguments = "run_command", {{"cmd": "python hello.py"}}
    call = {{"id": "call_" + str(len(messages)), "type": "function", "function": {{"name": name, "arguments": json.dumps(arguments)}}}}
    return {{"role": "assistant", "content": None, "tool_calls": [call]}}


@agent
def handle(message, history, sandbox):
    with open(LOG, "a", encoding="utf-8") as file:
        file.write(json.dumps(history) + "\n")
    print("thinking about it")
    messages = [{{"role": "system", "content": "be brief"}}, *history, {{"role": "user", "content": message}}]
    tools = sandbox.tools()
    while True:
        reply_message = reply(messages)
        messages.append(reply_message)
        results = tools.run(reply_message)
        if not results:
            return reply_message["content"]
        messages += results
'''

# what the fake sandbox answers, in the agent file for the host run and patched in for dev
SANDBOX_PATCH = r'''
from penguinbox import Sandbox
Sandbox.exec = lambda self, cmd, cwd=None, background=False: {"exit_code": 0, "stdout": "hi\n", "stderr": "", "timed_out": False}
Sandbox.write_file = lambda self, path, content: None
'''


## SETUP ##

class FakeSandbox:
    def __init__(self):
        self.id = "sbx_fake"
        self.destroyed = False

    def destroy(self):
        self.destroyed = True


@pytest.fixture
def host(monkeypatch):
    """A saved host, a stand-in connection that records being closed, and a stand-in sandbox."""
    config.save({"api": "http://127.0.0.1:8000", "admin_key": "admin-key", "vm": "v", "zone": "z", "project": "p"})
    state = type("State", (), {"closed": False, "sandbox": FakeSandbox(), "created_with": None})()

    @contextlib.contextmanager
    def connection(tunnel_env=None):
        state.tunnel_env = tunnel_env
        yield Connection("http://127.0.0.1:8000", started=True)
        state.closed = True

    def create(cls, api=None, token=None):
        state.created_with = (api, token)
        return state.sandbox

    monkeypatch.setattr(cli, "host_connection", connection)
    monkeypatch.setattr(Sandbox, "create", classmethod(create))
    return state


@pytest.fixture(autouse=True)
def restore_environment():
    """penguinbox dev puts secrets.env into os.environ; undo it after each test."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


def agent_folder(tmp_path, source: str = OUTCOMES_AGENT, secrets: str | None = "OPENAI_API_KEY=sk-from-secrets\n"):
    folder = tmp_path / "my-bot"
    folder.mkdir()
    (folder / "agent.py").write_text(source)
    if secrets is not None:
        (folder / "secrets.env").write_text(secrets)
    return folder


def dev(monkeypatch, folder, lines: list[str]) -> int:
    typed = iter(lines)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    return cli.main(["dev", str(folder)])


## SETUP PROBLEMS ##

def test_without_a_saved_host_it_says_to_install_first(tmp_path, monkeypatch, capsys):
    code = dev(monkeypatch, agent_folder(tmp_path), ["/quit"])

    assert code != 0
    assert "penguinbox install" in capsys.readouterr().err


@pytest.mark.parametrize("source, message", [
    (None, "has no agent.py"),
    ("def handle(message, history, sandbox):\n    return 'x'\n", "no function marked with @agent"),
    ("from penguinbox import agent\n@agent\ndef one(m, h, s):\n    pass\n@agent\ndef two(m, h, s):\n    pass\n", "2 functions marked with @agent"),
])
def test_a_folder_without_exactly_one_agent_function_is_refused(host, tmp_path, monkeypatch, capsys, source, message):
    folder = agent_folder(tmp_path)
    if source is None:
        (folder / "agent.py").unlink()
    else:
        (folder / "agent.py").write_text(source)

    code = dev(monkeypatch, folder, ["/quit"])

    assert code != 0
    assert message in capsys.readouterr().err
    assert host.created_with is None


def test_an_agent_py_that_fails_to_import_shows_the_traceback(host, tmp_path, monkeypatch, capsys):
    folder = agent_folder(tmp_path, source="import json\nraise RuntimeError('bad import')\n")

    code = dev(monkeypatch, folder, ["/quit"])

    assert code != 0
    err = capsys.readouterr().err
    assert "Traceback" in err and "RuntimeError: bad import" in err


def test_no_secrets_env_warns_and_goes_on(host, tmp_path, monkeypatch, capsys):
    code = dev(monkeypatch, agent_folder(tmp_path, secrets=None), ["text", "/quit"])

    out, err = capsys.readouterr()
    assert code == 0
    assert "secrets.env" in err and "hello" in out


def test_secrets_env_is_loaded_before_agent_py_is_imported(host, tmp_path, monkeypatch, capsys):
    folder = agent_folder(tmp_path, secrets='# keys\nOPENAI_API_KEY="sk-from-secrets"\n\n')

    dev(monkeypatch, folder, ["key", "/quit"])

    assert "sk-from-secrets" in capsys.readouterr().out.splitlines()


def test_the_sandbox_is_made_on_the_connected_host_with_the_saved_key(host, tmp_path, monkeypatch, capsys):
    dev(monkeypatch, agent_folder(tmp_path), ["/quit"])

    assert host.created_with == ("http://127.0.0.1:8000", "admin-key")


## OUTCOMES ##

def test_each_outcome_is_shown_and_added_to_history_as_the_host_would(host, tmp_path, monkeypatch, capsys):
    code = dev(monkeypatch, agent_folder(tmp_path), ["text", "none", "blank", "ask", "boom", "print", "history", "/quit"])

    out, err = capsys.readouterr()
    assert code == 0
    shown = out.splitlines()
    assert shown[1:3] == ["hello", "[waiting on you] which?"]           # none and blank show nothing
    assert "ValueError: boom" in err                                     # the traceback; the loop went on
    assert shown[3:5] == ["working on it", "hi"]
    assert json.loads(shown[5]) == [
        {"role": "user", "content": "text"}, {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "none"},
        {"role": "user", "content": "blank"},
        {"role": "user", "content": "ask"}, {"role": "assistant", "content": "which?"},
        {"role": "user", "content": "boom"},
        {"role": "user", "content": "print"}, {"role": "assistant", "content": "working on it\nhi"},
    ]


## QUITTING ##

@pytest.mark.parametrize("ending", ["/quit", EOFError, KeyboardInterrupt])
def test_quitting_destroys_the_sandbox_and_closes_the_connection(host, tmp_path, monkeypatch, capsys, ending):
    def typed(prompt=""):
        if isinstance(ending, str):
            return ending
        raise ending

    monkeypatch.setattr("builtins.input", typed)
    code = cli.main(["dev", str(agent_folder(tmp_path))])

    assert code == 0
    assert host.sandbox.destroyed and host.closed


## THE SAME HISTORY AS ON THE HOST ##

def run_on_host(tmp_path, monkeypatch, messages: list[str], source: str = TOOLS_AGENT) -> list[list[dict]]:
    """Runs an agent through the real runner for each message; gives the history it got on each turn."""
    log = tmp_path / "host_history.jsonl"
    script = tmp_path / "host-agent" / "agent.py"
    script.parent.mkdir()
    script.write_text(SANDBOX_PATCH + source.format(log=str(log)))
    monkeypatch.setenv("SBX_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("AGENT_ISOLATION", "none")
    monkeypatch.setenv("AGENT_CMD", shlex.join([sys.executable, str(script)]))
    db.create_tables()
    db.insert_sandbox(SANDBOX_ID)
    db.set_state(SANDBOX_ID, SandboxState.RUNNING)
    for message in messages:
        assert db.claim_turn(SANDBOX_ID)
        db.append_event(SANDBOX_ID, EventType.USER_MESSAGE, {"text": message})
        runner.run_turn(SANDBOX_ID)
    return [json.loads(line) for line in log.read_text().splitlines()]


def test_history_after_tool_calls_is_what_the_host_would_give(host, tmp_path, monkeypatch, capsys):
    messages = ["write hello.py", "now run it"]
    on_host = run_on_host(tmp_path, monkeypatch, messages)

    dev_log = tmp_path / "dev_history.jsonl"
    folder = agent_folder(tmp_path, source=TOOLS_AGENT.format(log=str(dev_log)))
    real = Sandbox("sbx_dev", api="http://127.0.0.1:1", token="t")
    host.sandbox = real
    monkeypatch.setattr(Sandbox, "exec", lambda self, cmd, cwd=None, background=False: {"exit_code": 0, "stdout": "hi\n", "stderr": "", "timed_out": False})
    monkeypatch.setattr(Sandbox, "write_file", lambda self, path, content: None)
    monkeypatch.setattr(Sandbox, "destroy", lambda self: None)

    code = dev(monkeypatch, folder, [*messages, "/quit"])

    in_dev = [json.loads(line) for line in dev_log.read_text().splitlines()]
    assert code == 0
    assert in_dev == on_host
    assert [message["role"] for message in in_dev[1]] == ["user", "assistant", "tool", "assistant"]
    out = capsys.readouterr().out
    assert "[write] /root/hello.py" in out and "thinking about it" in out          # echo lines still print
    assert '"type"' not in out                                                      # no JSON step lines


## REVIEW FIXES ##

# an agent that prints its own contract lines, as agent_contract.md tells non-OpenAI agents to; a huge tool result and \r line ends
PRINTING_AGENT = r"""
import json
from penguinbox import agent

LOG = {log!r}


@agent
def handle(message, history, sandbox):
    with open(LOG, "a", encoding="utf-8") as file:
        file.write(json.dumps(history) + "\n")
    if message == "plain":
        print("a\r\nb\rc")
        return None
    call = {{"tool_call_id": "c1", "name": "run_command", "arguments": {{"cmd": "cat big.log"}}}}
    print(json.dumps({{"type": "llm_response", "tool_calls": [call]}}))
    print(json.dumps({{"type": "tool_started", **call}}))
    print(json.dumps({{"type": "tool_completed", "tool_call_id": "c1", "result": "x" * 70000}}))
    print(json.dumps({{"type": "llm_response", "text": "line1\nline2"}}))
    print(json.dumps({{"type": "agent_output", "text": "line1\nline2"}}))
    return None
"""


def test_history_for_an_agent_printing_its_own_steps_is_what_the_host_would_give(host, tmp_path, monkeypatch, capsys):
    messages = ["steps", "plain", "again"]
    on_host = run_on_host(tmp_path, monkeypatch, messages, source=PRINTING_AGENT)
    dev_log = tmp_path / "dev_history.jsonl"

    code = dev(monkeypatch, agent_folder(tmp_path, source=PRINTING_AGENT.format(log=str(dev_log))), [*messages, "/quit"])

    in_dev = [json.loads(line) for line in dev_log.read_text().splitlines()]
    assert code == 0
    assert in_dev == on_host
    tool_message = in_dev[1][2]
    assert tool_message["role"] == "tool" and tool_message["content"].endswith("[truncated 6000 characters]")
    assert in_dev[2][-1] == {"role": "assistant", "content": "a\nb\nc"}


def test_sys_exit_in_handle_fails_the_turn_not_the_session(host, tmp_path, monkeypatch, capsys):
    code = dev(monkeypatch, agent_folder(tmp_path), ["exit", "text", "history", "/quit"])

    out, err = capsys.readouterr()
    assert code == 0
    assert "SystemExit: bad config" in err
    assert json.loads(out.splitlines()[2]) == [
        {"role": "user", "content": "exit"},
        {"role": "user", "content": "text"}, {"role": "assistant", "content": "hello"},
    ]


def test_printed_text_and_tracebacks_are_shown_without_control_codes_but_kept_in_history(host, tmp_path, monkeypatch, capsys):
    code = dev(monkeypatch, agent_folder(tmp_path), ["escape", "escape-raise", "history", "/quit"])

    out, err = capsys.readouterr()
    assert code == 0
    assert "\x1b" not in out and "\x1b" not in err and "\x07" not in err
    assert "x[2Jy" in out.splitlines() and "ValueError: bad ]52;c;ZXZpbA== reply" in err
    assert {"role": "assistant", "content": "x\x1b[2Jy"} in json.loads(out.splitlines()[-2])


def test_secrets_env_values_are_not_given_to_the_tunnel(host, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    dev(monkeypatch, agent_folder(tmp_path), ["/quit"])

    assert host.tunnel_env is not None and "OPENAI_API_KEY" not in host.tunnel_env
    assert os.environ["OPENAI_API_KEY"] == "sk-from-secrets"


SECRETS_ENV = (
    "﻿FIRST=sk-one\n"
    "export SECOND=sk-two\n"
    "THIRD=sk-three  # my key\n"
    'FOURTH="sk four" # quoted, then a comment\n'
    "FIFTH='sk-five'\n"
    "SIXTH = sk-six\n"
    "# OPENAI_API_KEY=commented-out\n"
)


def test_secrets_env_is_read_as_python_dotenv_reads_it_on_the_host(tmp_path):
    from dotenv import dotenv_values
    from penguinbox import dev as dev_module

    folder = tmp_path / "bot"
    folder.mkdir()
    (folder / "secrets.env").write_text(SECRETS_ENV, encoding="utf-8")
    names = ("FIRST", "SECOND", "THIRD", "FOURTH", "FIFTH", "SIXTH", "OPENAI_API_KEY")
    for name in names:
        os.environ.pop(name, None)

    dev_module.load_secrets(folder)

    on_host = dotenv_values(folder / "secrets.env", encoding="utf-8-sig")
    assert {name: os.environ.get(name) for name in names} == {name: on_host.get(name) for name in names}


def test_an_agent_decorated_in_another_module_is_refused(host, tmp_path, monkeypatch, capsys):
    folder = agent_folder(tmp_path, source="from mybot_helper import handle\n")
    (folder / "mybot_helper.py").write_text("from penguinbox import agent\n@agent\ndef handle(m, h, s):\n    return 'x'\n")

    code = dev(monkeypatch, folder, ["/quit"])

    assert code != 0
    assert "mybot_helper" in capsys.readouterr().err


def test_a_folder_without_agent_py_or_secrets_says_only_what_is_missing_first(host, tmp_path, monkeypatch, capsys):
    folder = agent_folder(tmp_path, secrets=None)
    (folder / "agent.py").unlink()

    code = dev(monkeypatch, folder, ["/quit"])

    err = capsys.readouterr().err
    assert code != 0
    assert "has no agent.py" in err and "secrets.env" not in err
