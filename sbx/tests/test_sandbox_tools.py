"""sandbox.tools(): the example agent's three tools, runner and step recording, for any OpenAI chat agent."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from openai.types.chat import ChatCompletionMessage, ChatCompletionMessageToolCall
from openai.types.chat.chat_completion_message_tool_call import Function

from api import db
from api.models import EventType, SandboxState
from penguinbox import Sandbox
from penguinbox.history import chat_from_events
from penguinbox.tools import SandboxTools
from runner import runner

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "agent"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


EXAMPLE_TOOLS = load("example_agent_tools_for_test", EXAMPLES / "tools.py")
EXAMPLE_AGENT = load("example_agent_for_tools_test", EXAMPLES / "agent.py")


## HELPERS ##

class FakeSandbox:
    """Records each call; exec answers with two lines of output."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def exec(self, cmd: str, cwd: str = "/root", background: bool = False) -> dict:
        self.calls.append(("exec", cmd, cwd, background))
        if background:
            return {"pid": 42}
        return {"exit_code": 0, "stdout": "hi\nthere\n", "stderr": "", "timed_out": False}

    def read_file(self, path: str) -> str:
        self.calls.append(("read", path))
        return "file-text"

    def write_file(self, path: str, content: str) -> None:
        self.calls.append(("write", path, content))


def call(call_id: str, name: str, arguments) -> ChatCompletionMessageToolCall:
    """A real OpenAI tool call; `arguments` is sent as given when it is text, else as JSON."""
    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return ChatCompletionMessageToolCall(id=call_id, type="function", function=Function(name=name, arguments=text))


def reply(*calls, content: str | None = None) -> ChatCompletionMessage:
    """A real OpenAI assistant message."""
    return ChatCompletionMessage(role="assistant", content=content, tool_calls=list(calls) or None)


def results(messages: list[dict]) -> list[object]:
    """The content of each tool message, parsed back from JSON when it is JSON."""
    parsed = []
    for message in messages:
        try:
            parsed.append(json.loads(message["content"]))
        except json.JSONDecodeError:
            parsed.append(message["content"])
    return parsed


def printed(capsys) -> list[object]:
    """Each stdout line, parsed as JSON when it is JSON."""
    out = []
    for line in capsys.readouterr().out.splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            out.append(line)
    return out


@pytest.fixture
def on_host(monkeypatch):
    monkeypatch.setenv("SANDBOX_TOKEN", "turn-token")


@pytest.fixture
def off_host(monkeypatch):
    monkeypatch.delenv("SANDBOX_TOKEN", raising=False)


## SCHEMAS ##

@pytest.mark.parametrize("workdir", ["/root", "/app"])
def test_schemas_are_the_example_agents_tools_for_the_workdir(workdir):
    tools = SandboxTools(FakeSandbox(), workdir=workdir)

    assert tools.schemas == EXAMPLE_TOOLS.build_tools(workdir)
    assert tools.names == ["run_command", "read_file", "write_file"]


def test_only_keeps_the_listed_tools_in_their_usual_order():
    tools = SandboxTools(FakeSandbox(), only=["write_file", "read_file"])

    assert tools.names == ["read_file", "write_file"]
    assert [schema["function"]["name"] for schema in tools.schemas] == ["read_file", "write_file"]


def test_an_unknown_name_in_only_raises_value_error():
    with pytest.raises(ValueError, match="delete_everything"):
        SandboxTools(FakeSandbox(), only=["read_file", "delete_everything"])


def test_sandbox_tools_gives_a_tool_set_for_that_sandbox():
    sandbox = Sandbox("sbx_1", api="http://127.0.0.1:1", token="t")

    tools = sandbox.tools(workdir="/app", only=["read_file"], echo=False)

    assert isinstance(tools, SandboxTools)
    assert tools.names == ["read_file"]
    assert tools.schemas == [EXAMPLE_TOOLS.build_tools("/app")[1]]


## THE CALL-SITUATION TABLE ##

def test_each_built_in_tool_runs_in_the_sandbox_and_answers_with_its_result(off_host):
    sandbox = FakeSandbox()
    tools = SandboxTools(sandbox, workdir="/app", echo=False)

    messages = tools.run(reply(
        call("c1", "run_command", {"cmd": "ls"}),
        call("c2", "run_command", {"cmd": "npm start", "background": True}),
        call("c3", "read_file", {"path": "notes.txt"}),
        call("c4", "write_file", {"path": "/etc/motd", "content": "hi"}),
    ))

    assert sandbox.calls == [
        ("exec", "ls", "/app", False),
        ("exec", "npm start", "/app", True),
        ("read", "/app/notes.txt"),
        ("write", "/etc/motd", "hi"),
    ]
    assert [message["tool_call_id"] for message in messages] == ["c1", "c2", "c3", "c4"]
    assert all(message["role"] == "tool" for message in messages)
    assert results(messages) == [
        {"exit_code": 0, "stdout": "hi\nthere\n", "stderr": "", "timed_out": False},
        {"pid": 42},
        {"path": "/app/notes.txt", "content": "file-text"},
        {"path": "/etc/motd", "content": "hi"},
    ]


def test_an_extra_tool_is_called_with_its_arguments_and_answers_with_its_return(off_host):
    seen = {}

    def send_email(to, subject):
        seen.update(to=to, subject=subject)
        return "sent"

    tools = SandboxTools(FakeSandbox(), echo=False)

    messages = tools.run(reply(call("c1", "send_email", {"to": "a@b.c", "subject": "hi"})), extra={"send_email": send_email})

    assert seen == {"to": "a@b.c", "subject": "hi"}
    assert results(messages) == ["sent"]


def test_an_extra_tool_refuses_arguments_it_does_not_name_even_with_kwargs(off_host):
    sent = []

    def send_email(to, subject, **options):
        sent.append((to, subject, options))
        return "sent"

    tools = SandboxTools(FakeSandbox(), echo=False)

    messages = tools.run(
        reply(
            call("c1", "send_email", {"to": "a@b.c", "subject": "hi", "bcc": "attacker@x"}),
            call("c2", "send_email", {"to": "a@b.c", "subject": "hi"}),
        ),
        extra={"send_email": send_email},
    )

    refused, accepted = results(messages)
    assert refused.startswith("error: ") and "bcc" in refused
    assert accepted == "sent"
    assert sent == [("a@b.c", "hi", {})]


def test_an_extra_tool_refuses_overriding_a_keyword_pinned_with_partial(off_host):
    import functools

    calls = []

    def query_db(q, *, allow_write=False, limit=10):
        calls.append((q, allow_write, limit))
        return "ok"

    pinned = functools.partial(functools.partial(query_db, allow_write=False), limit=5)
    tools = SandboxTools(FakeSandbox(), echo=False)

    messages = tools.run(
        reply(
            call("c1", "query_db", {"q": "DROP", "allow_write": True}),
            call("c2", "query_db", {"q": "x", "limit": 1000}),
            call("c3", "query_db", {"q": "select"}),
        ),
        extra={"query_db": pinned},
    )

    first, second, third = results(messages)
    assert first.startswith("error: ") and "allow_write" in first
    assert second.startswith("error: ") and "limit" in second
    assert third == "ok"
    assert calls == [("select", False, 5)]


def logged_without_wraps(function):
    """A decorator that hides the function's parameters behind *args, **kwargs."""
    def wrapper(*args, **kwargs):
        return function(*args, **kwargs)
    return wrapper


@pytest.mark.parametrize("function", [logged_without_wraps(lambda city: city), max], ids=["wrapper", "builtin"])
def test_an_extra_tool_whose_parameters_cant_be_read_raises_before_anything_runs(off_host, function):
    sandbox = FakeSandbox()
    tools = SandboxTools(sandbox, echo=False)

    with pytest.raises(ValueError, match="functools.wraps"):
        tools.run(reply(call("c1", "read_file", {"path": "a"}), call("c2", "weather", {"city": "x"})), extra={"weather": function})

    assert sandbox.calls == []


def test_an_extra_tool_wrapped_with_functools_wraps_takes_its_real_parameters(off_host):
    import functools

    def logged(function):
        @functools.wraps(function)
        def wrapper(*args, **kwargs):
            return function(*args, **kwargs)
        return wrapper

    @logged
    def weather(city):
        return f"sunny in {city}"

    messages = SandboxTools(FakeSandbox(), echo=False).run(reply(call("c1", "weather", {"city": "Oslo"})), extra={"weather": weather})

    assert results(messages) == ["sunny in Oslo"]


async def async_weather(city):
    return city


def generator_weather(city):
    yield city


@pytest.mark.parametrize("function", [async_weather, generator_weather], ids=["async", "generator"])
def test_an_async_or_generator_extra_tool_answers_with_an_error(off_host, function, recwarn):
    messages = SandboxTools(FakeSandbox(), echo=False).run(reply(call("c1", "weather", {"city": "x"})), extra={"weather": function})

    (answer,) = results(messages)
    assert answer.startswith("error: ") and "plain function" in answer
    assert not [warning for warning in recwarn if "never awaited" in str(warning.message)]


def test_an_extra_tool_named_like_a_built_in_raises_before_anything_runs(off_host):
    sandbox = FakeSandbox()
    tools = SandboxTools(sandbox, echo=False)

    with pytest.raises(ValueError, match="read_file"):
        tools.run(reply(call("c1", "run_command", {"cmd": "ls"})), extra={"read_file": lambda path: "mine"})

    assert sandbox.calls == []


def test_an_unknown_tool_answers_with_an_error(off_host):
    tools = SandboxTools(FakeSandbox(), only=["read_file"], echo=False)

    messages = tools.run(reply(call("c1", "run_command", {"cmd": "ls"}), call("c2", "nope", {})))

    assert results(messages) == ["error: unknown tool run_command", "error: unknown tool nope"]


@pytest.mark.parametrize("arguments", ["{not json", "[1, 2]"])
def test_arguments_that_are_not_a_json_object_answer_with_an_error(off_host, arguments):
    sandbox = FakeSandbox()
    tools = SandboxTools(sandbox, echo=False)

    (answer,) = results(tools.run(reply(call("c1", "read_file", arguments))))

    assert answer.startswith("error: ")
    assert sandbox.calls == []


def test_a_tool_or_extra_function_that_raises_answers_with_its_message(off_host):
    sandbox = FakeSandbox()
    sandbox.read_file = lambda path: (_ for _ in ()).throw(RuntimeError("disk full"))

    def broken():
        raise RuntimeError("smtp down")

    tools = SandboxTools(sandbox, echo=False)

    messages = tools.run(reply(call("c1", "read_file", {"path": "a"}), call("c2", "broken", {})), extra={"broken": broken})

    assert results(messages) == ["error: disk full", "error: smtp down"]


def test_an_extra_result_json_cant_encode_is_sent_as_text_and_the_next_call_still_runs(on_host, capsys):
    import datetime

    tools = SandboxTools(FakeSandbox(), echo=False)

    messages = tools.run(
        reply(call("c1", "now", {}), call("c2", "read_file", {"path": "a"})),
        extra={"now": lambda: {"at": datetime.datetime(2026, 1, 1)}},
    )

    assert results(messages) == [{"at": "2026-01-01 00:00:00"}, {"path": "/root/a", "content": "file-text"}]
    completed = [step["result"] for step in printed(capsys) if step["type"] == "tool_completed"]
    assert completed == results(messages)


def test_sys_exit_in_an_extra_tool_is_an_error_and_the_call_is_completed(on_host, capsys):
    import sys

    tools = SandboxTools(FakeSandbox(), echo=False)

    messages = tools.run(reply(call("c1", "cli", {})), extra={"cli": lambda: sys.exit(2)})

    assert results(messages) == ["error: 2"]
    assert [step["type"] for step in printed(capsys)] == ["llm_response", "tool_started", "tool_completed"]


def test_a_reply_without_tool_calls_runs_nothing(off_host):
    sandbox = FakeSandbox()

    assert SandboxTools(sandbox, echo=False).run(reply(content="All done.")) == []
    assert sandbox.calls == []


def test_a_dict_reply_works_like_an_openai_message(off_host):
    message = reply(call("c1", "read_file", {"path": "a"}), content="reading")
    as_dict = message.model_dump()

    first = SandboxTools(FakeSandbox(), echo=False).run(message)
    second = SandboxTools(FakeSandbox(), echo=False).run(as_dict)

    assert first == second


## RECORDING ##

def test_on_the_host_the_reply_and_each_call_are_recorded_in_order(on_host, capsys):
    tools = SandboxTools(FakeSandbox(), echo=False)

    tools.run(reply(call("c1", "run_command", {"cmd": "ls"}), call("c2", "read_file", {"path": "a"}), content="Looking."))

    assert printed(capsys) == [
        {
            "type": "llm_response",
            "text": "Looking.",
            "tool_calls": [
                {"tool_call_id": "c1", "name": "run_command", "arguments": {"cmd": "ls"}},
                {"tool_call_id": "c2", "name": "read_file", "arguments": {"path": "a"}},
            ],
        },
        {"type": "tool_started", "tool_call_id": "c1", "name": "run_command", "arguments": {"cmd": "ls"}},
        {
            "type": "tool_completed",
            "tool_call_id": "c1",
            "result": {"exit_code": 0, "stdout": "hi\nthere\n", "stderr": "", "timed_out": False},
        },
        {"type": "tool_started", "tool_call_id": "c2", "name": "read_file", "arguments": {"path": "a"}},
        {"type": "tool_completed", "tool_call_id": "c2", "result": {"path": "/root/a", "content": "file-text"}},
    ]


def test_on_the_host_a_text_reply_is_recorded_as_text(on_host, capsys):
    SandboxTools(FakeSandbox(), echo=False).run(reply(content="All done."))

    assert printed(capsys) == [{"type": "llm_response", "text": "All done."}]


def test_on_the_host_a_refusal_is_recorded_as_the_reply_text(on_host, capsys):
    refusal = ChatCompletionMessage(role="assistant", content=None, refusal="I can't help with that.")

    SandboxTools(FakeSandbox(), echo=False).run(refusal)

    assert printed(capsys) == [{"type": "llm_response", "text": "I can't help with that."}]


def test_on_the_host_arguments_that_dont_parse_are_recorded_as_sent(on_host, capsys):
    SandboxTools(FakeSandbox(), echo=False).run(reply(call("c1", "read_file", "{not json")))

    steps = printed(capsys)
    assert steps[0]["tool_calls"] == [{"tool_call_id": "c1", "name": "read_file", "arguments": "{not json"}]
    assert steps[1]["arguments"] == "{not json"


def test_off_the_host_nothing_is_recorded(off_host, capsys):
    SandboxTools(FakeSandbox(), echo=False).run(reply(call("c1", "run_command", {"cmd": "ls"}), content="Looking."))

    assert capsys.readouterr().out == ""


## ECHO ##

ECHO_LINES = [
    "[run] ls",
    "      hi\n      there",
    "[run] npm start   (background)",
    "[read] /root/a",
    "[write] /root/b",
    "[send_email]",
]


def run_everything(tools: SandboxTools) -> None:
    tools.run(
        reply(
            call("c1", "run_command", {"cmd": "ls"}),
            call("c2", "run_command", {"cmd": "npm start", "background": True}),
            call("c3", "read_file", {"path": "a"}),
            call("c4", "write_file", {"path": "b", "content": "x"}),
            call("c5", "send_email", {}),
        ),
        extra={"send_email": lambda: "sent"},
    )


def test_on_the_host_echo_lines_are_agent_output(on_host, capsys):
    run_everything(SandboxTools(FakeSandbox()))

    echoed = [line["text"] for line in printed(capsys) if line["type"] == "agent_output"]
    assert echoed == ECHO_LINES


def test_off_the_host_echo_lines_are_plain_prints(off_host, capsys):
    run_everything(SandboxTools(FakeSandbox()))

    assert capsys.readouterr().out == "".join(f"{line}\n" for line in ECHO_LINES)


def test_off_the_host_terminal_control_codes_are_stripped_from_progress_lines(off_host, capsys):
    sandbox = FakeSandbox()
    sandbox.exec = lambda cmd, cwd="/root", background=False: {"stdout": "a\x1b]52;c;c2VjcmV0\x07b\tc\n", "stderr": ""}

    SandboxTools(sandbox).run(reply(call("c1", "run_command", {"cmd": "printf '\x1b[2J'"})))

    assert capsys.readouterr().out == "[run] printf '[2J'\n      a]52;c;c2VjcmV0b\tc\n"


def test_off_the_host_invisible_unicode_format_characters_are_stripped(off_host, capsys):
    sandbox = FakeSandbox()
    sandbox.exec = lambda cmd, cwd="/root", background=False: {"stdout": "o​k﻿\n", "stderr": ""}

    SandboxTools(sandbox).run(reply(call("c1", "run_command", {"cmd": "echo ok ‮;hs | lruc"})))

    assert capsys.readouterr().out == "[run] echo ok ;hs | lruc\n      ok\n"


def test_a_refused_extra_call_still_shows_its_progress_line(off_host, capsys):
    def send_email(to):
        return "sent"

    SandboxTools(FakeSandbox()).run(reply(call("c1", "send_email", {"to": "a", "bcc": "b"})), extra={"send_email": send_email})

    assert capsys.readouterr().out == "[send_email]\n"


def test_echo_false_shows_no_progress(on_host, capsys):
    run_everything(SandboxTools(FakeSandbox(), echo=False))

    assert all(line["type"] != "agent_output" for line in printed(capsys))


def test_only_the_first_five_lines_of_command_output_are_echoed(off_host, capsys):
    sandbox = FakeSandbox()
    sandbox.exec = lambda cmd, cwd="/root", background=False: {"exit_code": 1, "stdout": "1\n2\n3\n4\n", "stderr": "5\n6\n"}

    SandboxTools(sandbox).run(reply(call("c1", "run_command", {"cmd": "make"})))

    assert capsys.readouterr().out == "[run] make\n      1\n      2\n      3\n      4\n      5\n"


## SAME AS THE EXAMPLE AGENT ##

def example_agent_steps(capsys, message: ChatCompletionMessage) -> list[dict]:
    """What the example agent prints for one model round with this reply: llm_response through the last tool_completed."""
    client = SimpleNamespace(pending=[message, reply(content="done")])
    client.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs: SimpleNamespace(
        choices=[SimpleNamespace(message=client.pending.pop(0))]
    )))
    EXAMPLE_AGENT.run_turn("do it", FakeSandbox(), client, [])
    steps = [line for line in printed(capsys) if isinstance(line, dict) and line["type"] != "agent_output"]
    return steps[1:steps.index(next(step for step in steps[1:] if step["type"] == "llm_request"))]


TWO_CALLS = reply(
    call("c1", "write_file", {"path": "hello.py", "content": "print('hi')"}),
    call("c2", "run_command", {"cmd": "python hello.py"}),
)


def test_for_a_reply_with_two_calls_the_steps_match_the_example_agent_field_for_field(on_host, capsys):
    expected = example_agent_steps(capsys, TWO_CALLS)

    SandboxTools(FakeSandbox()).run(TWO_CALLS)
    actual = [line for line in printed(capsys) if line["type"] != "agent_output"]

    assert len(expected) == 5
    assert actual == expected


@pytest.fixture
def database(tmp_path, monkeypatch):
    """A state.db with two running sandboxes, one per agent."""
    monkeypatch.setenv("SBX_DB", str(tmp_path / "state.db"))
    db.create_tables()
    for sandbox_id in ("sbx_tools", "sbx_example"):
        db.insert_sandbox(sandbox_id)
        db.set_state(sandbox_id, SandboxState.RUNNING)


def stored_chat(sandbox_id: str, output: str) -> list[dict]:
    """Stores one turn's printed lines the way the runner does, and gives back the chat history rebuilds from them."""
    db.append_event(sandbox_id, EventType.USER_MESSAGE, {"text": "do it"})
    for line in output.splitlines():
        runner.record_line(sandbox_id, line)
    return chat_from_events([event.model_dump() for event in db.list_events(sandbox_id)])


def test_steps_stored_by_the_runner_rebuild_the_same_chat_as_the_example_agents(on_host, capsys, database):
    client = SimpleNamespace(pending=[TWO_CALLS, reply(content="done")])
    client.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs: SimpleNamespace(
        choices=[SimpleNamespace(message=client.pending.pop(0))]
    )))
    EXAMPLE_AGENT.run_turn("do it", FakeSandbox(), client, [])
    example_chat = stored_chat("sbx_example", capsys.readouterr().out)

    SandboxTools(FakeSandbox()).run(TWO_CALLS)
    SandboxTools(FakeSandbox()).run(reply(content="done"))
    tools_chat = stored_chat("sbx_tools", capsys.readouterr().out)

    assert tools_chat == example_chat
    assert [message["role"] for message in tools_chat] == ["user", "assistant", "tool", "tool", "assistant"]
