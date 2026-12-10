"""@agent runs one turn of the agent contract when its file is run as a script on the host."""

import json
import os
import subprocess
import sys

import pytest

from penguinbox.history import chat_from_events

SANDBOX_ID = "sbx_" + "a" * 32

HISTORY = [
    {"seq": 1, "type": "user_message", "data": {"text": "create hello.py"}, "at": 1794816000},
    {"seq": 2, "type": "turn_started", "data": {}, "at": 1794816000},
    {"seq": 3, "type": "agent_output", "data": {"text": "made it"}, "at": 1794816003},
    {"seq": 4, "type": "turn_finished", "data": {"exit_code": 0}, "at": 1794816009},
]


## HELPERS ##

def agent_file(tmp_path, body: str, name: str = "agent.py"):
    """Writes an agent file whose handle function is `body`, decorated with @agent."""
    path = tmp_path / name
    path.write_text(
        "import json, sys\n"
        "from penguinbox import agent, ask\n"
        "\n"
        "@agent\n"
        "def handle(message, history, sandbox):\n"
        + "".join(f"    {line}\n" for line in body.strip().splitlines())
    )
    return path


def host_env(tmp_path, history: str | None = None, token: bool = True) -> dict[str, str]:
    """The environment the runner gives an agent, with an optional history file."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("SANDBOX_")}
    env["SANDBOX_ID"] = SANDBOX_ID
    env["SANDBOX_API"] = "http://127.0.0.1:1"
    if token:
        env["SANDBOX_TOKEN"] = "turn-token"
    if history is not None:
        history_path = tmp_path / "history.json"
        history_path.write_text(history)
        env["SANDBOX_HISTORY"] = str(history_path)
    return env


def run(path, env, stdin: str = "do the thing") -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(path)], input=stdin, env=env, capture_output=True, text=True, timeout=30
    )


def lines(result) -> list[dict]:
    return [json.loads(line) for line in result.stdout.splitlines()]


## THE DECISION TABLE ##

@pytest.mark.parametrize("stdin", ["", "  \n\t "])
def test_an_empty_message_fails_without_calling_handle(tmp_path, stdin):
    path = agent_file(tmp_path, 'print("called")')

    result = run(path, host_env(tmp_path), stdin=stdin)

    assert result.returncode == 1
    assert "no message on stdin" in result.stderr
    assert result.stdout == ""


def test_the_message_is_stdin_stripped(tmp_path):
    path = agent_file(tmp_path, "return repr(message)")

    result = run(path, host_env(tmp_path), stdin="\n  fix the bug  \n")

    assert result.returncode == 0
    assert lines(result) == [{"type": "agent_output", "text": "'fix the bug'"}]


@pytest.mark.parametrize("history", [None, "", "  \n"])
def test_no_history_file_or_an_empty_one_gives_an_empty_history(tmp_path, history):
    path = agent_file(tmp_path, "return json.dumps(history)")

    result = run(path, host_env(tmp_path, history=history))

    assert result.returncode == 0, result.stderr
    assert lines(result) == [{"type": "agent_output", "text": "[]"}]


def test_a_history_path_to_a_missing_file_gives_an_empty_history(tmp_path):
    path = agent_file(tmp_path, "return json.dumps(history)")
    env = host_env(tmp_path)
    env["SANDBOX_HISTORY"] = str(tmp_path / "gone.json")

    result = run(path, env)

    assert result.returncode == 0, result.stderr
    assert lines(result) == [{"type": "agent_output", "text": "[]"}]


def test_history_is_the_chat_rebuilt_from_the_history_file(tmp_path):
    path = agent_file(tmp_path, "return json.dumps(history)")

    result = run(path, host_env(tmp_path, history=json.dumps(HISTORY)))

    assert result.returncode == 0, result.stderr
    assert json.loads(lines(result)[0]["text"]) == chat_from_events(HISTORY)
    assert chat_from_events(HISTORY) != []


def test_a_history_file_with_invalid_json_fails_without_calling_handle(tmp_path):
    path = agent_file(tmp_path, 'print("called")')

    result = run(path, host_env(tmp_path, history="[{not json"))

    assert result.returncode == 1
    assert "SANDBOX_HISTORY" in result.stderr
    assert result.stdout == ""


def test_the_sandbox_is_the_one_from_the_environment(tmp_path):
    path = agent_file(tmp_path, "return sandbox.id + ' ' + sandbox.api")

    result = run(path, host_env(tmp_path))

    assert lines(result) == [{"type": "agent_output", "text": f"{SANDBOX_ID} http://127.0.0.1:1"}]


def test_a_returned_string_is_one_output_line_with_its_line_breaks(tmp_path):
    path = agent_file(tmp_path, 'return "Fixed it.\\n\\n- changed the port"')

    result = run(path, host_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert result.stdout.count("\n") == 1
    assert lines(result) == [{"type": "agent_output", "text": "Fixed it.\n\n- changed the port"}]


@pytest.mark.parametrize("returned", ["None", '""', '"  \\n "'])
def test_returning_none_or_blank_text_prints_nothing(tmp_path, returned):
    path = agent_file(tmp_path, f"return {returned}")

    result = run(path, host_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_returning_ask_makes_the_turn_a_question(tmp_path):
    path = agent_file(tmp_path, 'return ask("Which port?")')

    result = run(path, host_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert lines(result) == [{"type": "question", "text": "Which port?"}]


@pytest.mark.parametrize("text", ['""', '" \\n "'])
def test_ask_with_blank_text_fails_the_turn(tmp_path, text):
    path = agent_file(tmp_path, f"return ask({text})")

    result = run(path, host_env(tmp_path))

    assert result.returncode == 1
    assert "ValueError" in result.stderr
    assert result.stdout == ""


def test_ask_with_blank_text_raises_value_error():
    from penguinbox import ask

    with pytest.raises(ValueError):
        ask("   ")


def test_returning_another_type_fails_naming_the_type(tmp_path):
    path = agent_file(tmp_path, "return {'text': 'hi'}")

    result = run(path, host_env(tmp_path))

    assert result.returncode == 1
    assert "dict" in result.stderr
    assert result.stdout == ""


def test_a_raise_in_handle_prints_the_full_traceback(tmp_path):
    path = agent_file(tmp_path, 'print("working")\nraise RuntimeError("boom")')

    result = run(path, host_env(tmp_path))

    assert result.returncode == 1
    assert "Traceback" in result.stderr
    assert "RuntimeError: boom" in result.stderr
    assert 'raise RuntimeError("boom")' in result.stderr
    assert result.stdout == "working\n"


@pytest.mark.parametrize("code", ["0", "3"])
def test_sys_exit_in_handle_counts_as_a_raise(tmp_path, code):
    path = agent_file(tmp_path, f"sys.exit({code})")

    result = run(path, host_env(tmp_path))

    assert result.returncode == 1
    assert "Traceback" in result.stderr
    assert "SystemExit" in result.stderr
    assert result.stdout == ""


def test_running_off_the_host_fails_without_calling_handle(tmp_path):
    path = agent_file(tmp_path, 'print("called")')

    result = run(path, host_env(tmp_path, token=False))

    assert result.returncode == 1
    assert "penguinbox dev" in result.stderr
    assert "deploy" in result.stderr
    assert result.stdout == ""


def test_prints_from_handle_reach_stdout_before_the_result(tmp_path):
    path = agent_file(tmp_path, 'print("step one")\nreturn "done"')

    result = run(path, host_env(tmp_path))

    assert result.stdout.splitlines() == ["step one", json.dumps({"type": "agent_output", "text": "done"})]


@pytest.mark.parametrize(
    ("returned", "expected"),
    [
        ('ask("Which env?")', {"type": "question", "text": "Which env?"}),
        ('"done"', {"type": "agent_output", "text": "done"}),
    ],
)
def test_the_result_starts_its_own_line_after_a_partial_print(tmp_path, returned, expected):
    path = agent_file(tmp_path, f'print("thinking", end="", flush=True)\nreturn {returned}')

    result = run(path, host_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["thinking", json.dumps(expected)]


def test_a_turn_runs_when_agent_wraps_a_function_defined_in_another_module(tmp_path):
    (tmp_path / "wrapping.py").write_text(
        "def plain(fn):\n"
        "    def wrapper(message, history, sandbox):\n"
        "        return fn(message, history, sandbox)\n"
        "    return wrapper\n"
    )
    path = tmp_path / "agent.py"
    path.write_text(
        "from penguinbox import agent\n"
        "from wrapping import plain\n"
        "\n"
        "@agent\n"
        "@plain\n"
        "def handle(message, history, sandbox):\n"
        "    return 'ran'\n"
    )

    result = run(path, host_env(tmp_path))

    assert result.returncode == 0, result.stderr
    assert lines(result) == [{"type": "agent_output", "text": "ran"}]


def test_stdout_is_line_buffered_during_the_turn(tmp_path):
    path = agent_file(tmp_path, "return str(sys.stdout.line_buffering)")

    result = run(path, host_env(tmp_path))

    assert lines(result) == [{"type": "agent_output", "text": "True"}]


## IMPORTING ##

def test_importing_a_decorated_file_runs_no_turn_and_handle_stays_callable(tmp_path):
    agent_file(tmp_path, "return f'{message} {history} {sandbox}'", name="my_agent.py")
    script = "import my_agent\nprint(my_agent.handle('hi', [], 'box'))\n"

    result = subprocess.run(
        [sys.executable, "-c", script], input="a message", cwd=tmp_path,
        env=host_env(tmp_path), capture_output=True, text=True, timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "hi [] box\n"
