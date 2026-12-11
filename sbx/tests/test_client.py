"""
The thin chat app end to end: client -> SDK -> API -> runner -> fake agent -> events -> client
only the VM is faked; the chat itself lives in penguinbox.chat, run by the repo's client and by `penguinbox chat` (task 0009)
"""

import contextlib
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import httpx
import pytest
import uvicorn

import host_manager
from api import db
from api.main import app
from api.models import SandboxState
from client import client as chat
from penguinbox import Sandbox, SandboxError, cli, config


AGENT = """
import json, os, sys
message = sys.stdin.read()
turns = len([e for e in json.load(open(os.environ["SANDBOX_HISTORY"])) if e["type"] == "user_message"])
if message == "escape":
    print("hi\x1b]52;c;ZXZpbA==\x07 there\u202e")
elif message == "ask me":
    print(json.dumps({"type": "question", "text": "which port?"}))
elif message == "break":
    print("oops", file=sys.stderr)
    sys.exit(3)
else:
    print(f"[run] {message}")
    print(f"earlier messages: {turns}")
"""


@pytest.fixture
def api(tmp_path, monkeypatch):
    """The real API in-process, with fake VMs and a fake agent; the SDK talks to it."""
    monkeypatch.setenv("SBX_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("SANDBOX_ADMIN_KEY", "test-admin-key")
    monkeypatch.setenv("AGENT_ISOLATION", "none")
    db.create_tables()

    def boot(sandbox_id=None):
        with closing(db.connect()) as conn:
            conn.execute("INSERT INTO slots (n, sandbox_id) VALUES (4, ?)", (sandbox_id,))
        return host_manager.Sandbox(id=sandbox_id, n=4, ip=host_manager.guest_ip_for(4), pid=10, boot_seconds=0.1)

    def destroy(sandbox_id):
        with closing(db.connect()) as conn:
            conn.execute("DELETE FROM slots WHERE sandbox_id = ?", (sandbox_id,))

    monkeypatch.setattr(host_manager, "create_sandbox", boot)
    monkeypatch.setattr(host_manager, "destroy_sandbox", destroy)

    script = tmp_path / "agent.py"
    script.write_text(AGENT)
    monkeypatch.setenv("AGENT_CMD", shlex.join([sys.executable, str(script)]))

    # A real server, so the chat's long-lived event stream and the next message
    # are two connections. The in-process test client cannot hold both at once.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline: float = time.monotonic() + 5
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    if not server.started:
        raise RuntimeError("the test API did not start")

    # the repo's client passes no address (it would resolve to the default), so the test API's address stands in for it
    original_create = Sandbox.create.__func__
    monkeypatch.setattr(
        Sandbox,
        "create",
        classmethod(lambda cls, api=None, token=None: original_create(cls, api=api or f"http://127.0.0.1:{port}", token=token)),
    )
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def chat_with(monkeypatch, capsys, lines: list[str]) -> list[str]:
    """Runs the chat app, typing the given lines, and gives back what it printed."""
    typed = iter(lines)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    chat.main()
    return capsys.readouterr().out.splitlines()


def test_two_tasks_in_a_row_and_the_second_sees_the_first(api, monkeypatch, capsys):
    printed = chat_with(monkeypatch, capsys, ["make hello.py", "run it", "/quit"])

    sandbox_line, *conversation, destroyed_line = printed
    assert sandbox_line.startswith("sandbox sbx_") and sandbox_line.endswith(" ready")
    assert conversation == [
        "[run] make hello.py",
        "earlier messages: 0",
        "done",
        "[run] run it",
        "earlier messages: 1",
        "done",
    ]
    assert destroyed_line.endswith(" destroyed")
    assert db.list_sandboxes()[0].state == SandboxState.DESTROYED


def test_a_question_is_marked_as_waiting_on_you(api, monkeypatch, capsys):
    printed = chat_with(monkeypatch, capsys, ["ask me", "/quit"])

    assert printed[1:3] == ["[waiting on you] which port?", "done"]


def test_a_failed_turn_shows_the_reason_and_stderr(api, monkeypatch, capsys):
    printed = chat_with(monkeypatch, capsys, ["break", "/quit"])

    assert printed[1:3] == ["error: exit", "      oops"]


def test_ctrl_c_still_destroys_the_sandbox(api, monkeypatch, capsys):
    def interrupted(prompt=""):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupted)
    chat.main()

    assert db.list_sandboxes()[0].state == SandboxState.DESTROYED


def test_a_message_the_host_refuses_shows_the_error_and_the_chat_goes_on(api, monkeypatch, capsys):
    original_send = Sandbox.send_message
    refusals = iter([SandboxError(409, "a turn is already running")])

    def send_once_refused(self, text):
        refusal = next(refusals, None)
        if refusal:
            raise refusal
        return original_send(self, text)

    monkeypatch.setattr(Sandbox, "send_message", send_once_refused)
    printed = chat_with(monkeypatch, capsys, ["first", "second", "/quit"])

    assert printed[1:5] == ["error: a turn is already running", "[run] second", "earlier messages: 0", "done"]


def test_ctrl_d_destroys_the_sandbox(api, monkeypatch, capsys):
    def end_of_input(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", end_of_input)
    chat.main()

    assert db.list_sandboxes()[0].state == SandboxState.DESTROYED


## PENGUINBOX CHAT ##

@pytest.fixture
def saved_host(api, monkeypatch, tmp_path):
    """A saved config pointing at the test API, as `penguinbox install` would leave it."""
    config.save({"api": f"http://127.0.0.1:{api}", "admin_key": "test-admin-key", "vm": "v", "zone": "z", "project": "p"})
    return api


def penguinbox_chat(monkeypatch, capsys, lines: list[str]) -> tuple[int, list[str]]:
    """Runs `penguinbox chat`, typing the given lines; gives its exit code and what it printed."""
    typed = iter(lines)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    code = cli.main(["chat"])
    return code, capsys.readouterr().out.splitlines()


def test_penguinbox_chat_talks_to_the_saved_host_with_the_saved_key(saved_host, monkeypatch, capsys):
    addresses = []
    original_create = Sandbox.create.__func__
    monkeypatch.setattr(Sandbox, "create", classmethod(lambda cls, api=None, token=None: addresses.append(api) or original_create(cls, api=api, token=token)))

    code, printed = penguinbox_chat(monkeypatch, capsys, ["make hello.py", "/quit"])

    assert code == 0
    assert printed[0].startswith("sandbox sbx_") and printed[-1].endswith(" destroyed")
    assert printed[1:4] == ["[run] make hello.py", "earlier messages: 0", "done"]
    assert db.list_sandboxes()[0].state == SandboxState.DESTROYED
    assert addresses == [f"http://127.0.0.1:{saved_host}"]         # the address host_connection checked


def test_penguinbox_chat_closes_the_connection_it_opened_when_the_user_quits(saved_host, monkeypatch, capsys):
    real_connection = cli.host_connection
    exits = []

    @contextlib.contextmanager
    def watched(tunnel_env=None):
        with real_connection(tunnel_env) as connection:
            yield connection
        exits.append(db.list_sandboxes()[0].state)

    monkeypatch.setattr(cli, "host_connection", watched)
    code, _ = penguinbox_chat(monkeypatch, capsys, ["/quit"])

    assert code == 0
    assert exits == [SandboxState.DESTROYED]          # the sandbox is gone before the connection closes


def test_penguinbox_chat_without_a_saved_host_says_to_install_first(tmp_path):
    env = {key: value for key, value in os.environ.items() if not key.startswith("SANDBOX_")}
    env["HOME"] = str(tmp_path)

    result = subprocess.run([str(Path(sys.executable).parent / "penguinbox"), "chat"], env=env, input="",
                            capture_output=True, text=True, timeout=30)

    assert result.returncode != 0
    assert "penguinbox install" in result.stderr


def test_penguinbox_chat_shows_why_the_host_cannot_be_reached(tmp_path, monkeypatch, capsys):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    config.save({"api": f"http://127.0.0.1:{free}", "admin_key": "k", "vm": "v", "zone": "z", "project": "p"})
    monkeypatch.setenv("PATH", str(tmp_path))         # no gcloud, so no tunnel can be opened

    code = cli.main(["chat"])

    assert code != 0
    assert "gcloud isn't installed" in capsys.readouterr().err


## REVIEW FIXES ##

def test_terminal_control_codes_from_the_host_are_not_printed(api, monkeypatch, capsys):
    printed = chat_with(monkeypatch, capsys, ["escape", "/quit"])

    assert printed[1] == "hi]52;c;ZXZpbA== there"
    assert not any("\x1b" in line or "\x07" in line or "\u202e" in line for line in printed)


def test_the_chat_never_sends_the_key_through_a_proxy(api, monkeypatch, capsys):
    proxy = socket.socket()
    proxy.bind(("127.0.0.1", 0))
    proxy.listen()
    proxy.settimeout(0.1)
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy.getsockname()[1]}")
    monkeypatch.setenv("ALL_PROXY", f"http://127.0.0.1:{proxy.getsockname()[1]}")
    try:
        printed = chat_with(monkeypatch, capsys, ["make hello.py", "/quit"])
        with pytest.raises(socket.timeout):
            proxy.accept()                       # nothing ever connected to the proxy
    finally:
        proxy.close()

    assert printed[1:4] == ["[run] make hello.py", "earlier messages: 0", "done"]


def test_a_lost_connection_ends_the_turn_instead_of_hanging(monkeypatch, capsys):
    from penguinbox import chat as package_chat
    monkeypatch.setattr(package_chat, "RECONNECT_SECONDS", 0.01)
    monkeypatch.setattr(package_chat, "RECONNECT_FOR", 0.1)
    tries = []

    class Unreachable:
        def subscribe(self, after):
            tries.append(after)
            raise httpx.ConnectError("connection refused")

    events = __import__("queue").Queue()
    package_chat.follow(Unreachable(), events)
    package_chat.wait_for_turn(events)

    assert "error: lost the connection to the host" in capsys.readouterr().out
    assert 2 <= len(tries) <= 20                # it paused between tries rather than spinning


def test_a_message_the_host_cannot_be_reached_for_is_shown_and_the_chat_goes_on(api, monkeypatch, capsys):
    original_send = Sandbox.send_message
    failures = iter([httpx.ConnectError("connection refused")])

    def send_once_unreachable(self, text):
        failure = next(failures, None)
        if failure:
            raise failure
        return original_send(self, text)

    monkeypatch.setattr(Sandbox, "send_message", send_once_unreachable)
    printed = chat_with(monkeypatch, capsys, ["first", "second", "/quit"])

    assert printed[1] == "error: couldn't reach the host (ConnectError)"
    assert printed[2:5] == ["[run] second", "earlier messages: 0", "done"]


def test_a_destroy_that_fails_is_reported_and_penguinbox_chat_exits_non_zero(saved_host, monkeypatch, capsys):
    def refuse(self):
        raise SandboxError(502, "the sandbox manager is unreachable")

    monkeypatch.setattr(Sandbox, "destroy", refuse)
    monkeypatch.setattr("builtins.input", lambda prompt="": "/quit")
    code = cli.main(["chat"])

    assert code != 0
    assert "couldn't destroy sandbox" in capsys.readouterr().err


@pytest.mark.parametrize("failure, message", [
    (SandboxError(503, "no sandboxes available"), "error: no sandboxes available"),
    (httpx.ConnectError("refused"), "couldn't reach the host"),
])
def test_a_sandbox_that_cannot_be_created_is_one_line_not_a_traceback(saved_host, monkeypatch, capsys, failure, message):
    def fail(cls, api=None, token=None):
        raise failure

    monkeypatch.setattr(Sandbox, "create", classmethod(fail))
    code = cli.main(["chat"])

    assert code != 0
    assert message in capsys.readouterr().err


def test_ctrl_c_while_the_sandbox_starts_exits_cleanly_and_says_one_may_be_left(saved_host, monkeypatch, capsys):
    def interrupted(cls, api=None, token=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(Sandbox, "create", classmethod(interrupted))
    code = cli.main(["chat"])

    assert "may still be running" in capsys.readouterr().err
    assert code != 0                             # the sandbox may be left, so not a clean quit


@pytest.mark.parametrize("ending", [__import__("signal").SIGHUP, __import__("signal").SIGTERM])
def test_closing_the_terminal_destroys_the_sandbox_even_through_an_existing_tunnel(api, tmp_path, ending):
    home = tmp_path / "home"
    path = home / ".config" / "penguinbox" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(f'api = "http://127.0.0.1:{api}"\nadmin_key = "test-admin-key"\nvm = "v"\nzone = "z"\nproject = "p"\n')
    env = {key: value for key, value in os.environ.items() if not key.startswith("SANDBOX_")}
    env["HOME"] = str(home)
    process = subprocess.Popen([str(Path(sys.executable).parent / "penguinbox"), "chat"], env=env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().endswith(" ready\n")
    finally:
        process.send_signal(ending)
        process.wait(timeout=15)

    assert process.returncode == 128 + ending
    assert db.list_sandboxes()[0].state == SandboxState.DESTROYED
