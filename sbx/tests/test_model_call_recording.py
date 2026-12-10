"""
Under an @agent turn on the host, each OpenAI chat.completions.create call prints its llm_request first
each test runs an agent file as a script, with a real OpenAI client whose HTTP goes to a fake model in the same process
"""

import json
import os
import subprocess
import sys

import pytest

from penguinbox.history import assistant_message, tool_message

SANDBOX_ID = "sbx_" + "a" * 32

# the agent file's top: a fake model that logs each request body and prints a marker line when it is reached
PRELUDE = r'''
import asyncio, json, sys
import httpx
from openai import OpenAI, AsyncOpenAI
from openai.types.chat import ChatCompletionMessage
from penguinbox import agent

SENT = {sent!r}
COMPLETION = {{
    "id": "c1", "object": "chat.completion", "created": 1, "model": "gpt-4.1",
    "choices": [{{"index": 0, "finish_reason": "stop", "message": {{"role": "assistant", "content": "hi"}}}}],
}}


def chunk(content, finish=None):
    delta = {{"content": content}} if content else {{}}
    body = {{"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "gpt-4.1",
            "choices": [{{"index": 0, "delta": delta, "finish_reason": finish}}]}}
    return "data: " + json.dumps(body) + "\n\n"


def answer(request):
    print(json.dumps({{"marker": "model reached"}}), flush=True)
    with open(SENT, "a", encoding="utf-8") as file:
        file.write(request.content.decode() + "\n")
    if json.loads(request.content).get("stream"):
        stream = chunk("hel") + chunk("lo") + chunk(None, "stop") + "data: [DONE]\n\n"
        return httpx.Response(200, content=stream.encode(), headers={{"content-type": "text/event-stream"}})
    return httpx.Response(200, json=COMPLETION)


client = OpenAI(api_key="k", base_url="http://model.test/v1", max_retries=0,
                http_client=httpx.Client(transport=httpx.MockTransport(answer)))
aclient = AsyncOpenAI(api_key="k", base_url="http://model.test/v1", max_retries=0,
                      http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
TOOLS = [{{"type": "function", "function": {{"name": "f", "parameters": {{"type": "object", "properties": {{}}}}}}}}]
'''


## HELPERS ##

def agent_file(tmp_path, body: str, decorated: bool = True):
    """An agent file: the prelude, then handle(message, history, sandbox) with `body`, under @agent unless told not to."""
    path = tmp_path / "agent.py"
    head = PRELUDE.format(sent=str(tmp_path / "sent.jsonl"))
    handle = "def handle(message, history, sandbox):\n" + "".join(f"    {line}\n" for line in body.strip().splitlines())
    path.write_text(head + ("\n@agent\n" if decorated else "\n") + handle)
    return path


def host_env(token: bool = True) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("SANDBOX_")}
    env.update(SANDBOX_ID=SANDBOX_ID, SANDBOX_API="http://127.0.0.1:1")
    if token:
        env["SANDBOX_TOKEN"] = "turn-token"
    return env


def run(path, env=None, script: list[str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        script or [sys.executable, str(path)], input="do the thing", env=env or host_env(),
        capture_output=True, text=True, timeout=60,
    )


def lines(result) -> list[dict]:
    return [json.loads(line) for line in result.stdout.splitlines()]


def requests(result) -> list[dict]:
    return [line for line in lines(result) if line.get("type") == "llm_request"]


def sent(tmp_path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "sent.jsonl").read_text().splitlines()]


## RECORDING ##

def test_a_sync_call_prints_its_request_before_sending(tmp_path):
    path = agent_file(tmp_path, """
messages = [{"role": "system", "content": "be brief"}, {"role": "user", "content": message}]
client.chat.completions.create(model="gpt-4.1", messages=messages, tools=TOOLS)
""")
    result = run(path)

    assert result.returncode == 0, result.stderr
    request, marker = lines(result)
    assert request == {
        "type": "llm_request", "model": "gpt-4.1", "system": "be brief", "tools": [
            {"type": "function", "function": {"name": "f", "parameters": {"type": "object", "properties": {}}}}
        ],
        "messages": [{"role": "user", "content": "do the thing"}],
    }
    assert marker == {"marker": "model reached"}


def test_an_async_call_prints_its_request_before_sending(tmp_path):
    path = agent_file(tmp_path, """
async def ask_model():
    return await aclient.chat.completions.create(model="gpt-4.1-mini", messages=[{"role": "user", "content": message}])
return asyncio.run(ask_model()).choices[0].message.content
""")
    result = run(path)

    assert result.returncode == 0, result.stderr
    request, marker, output = lines(result)
    assert request == {
        "type": "llm_request", "model": "gpt-4.1-mini", "system": None, "tools": [],
        "messages": [{"role": "user", "content": "do the thing"}],
    }
    assert marker == {"marker": "model reached"}
    assert output == {"type": "agent_output", "text": "hi"}


def test_every_call_is_recorded_once(tmp_path):
    path = agent_file(tmp_path, """
for model in ("a", "b"):
    client.chat.completions.create(model=model, messages=[{"role": "user", "content": message}])
""")
    result = run(path)

    assert [request["model"] for request in requests(result)] == ["a", "b"]


## NORMALIZING MESSAGES ##

def test_sdk_objects_and_dicts_become_the_history_shape(tmp_path):
    # the chat a template agent sends after one tool step: the reply as an SDK object, compact arguments as OpenAI writes them
    path = agent_file(tmp_path, """
reply = ChatCompletionMessage(role="assistant", content=None, refusal=None, tool_calls=[
    {"id": "call_1", "type": "function", "function": {"name": "run_command", "arguments": '{"cmd":"ls"}'}}])
messages = [
    {"role": "system", "content": "s"},
    {"role": "user", "content": message, "name": "lily"},
    reply,
    {"role": "tool", "tool_call_id": "call_1", "content": '{"exit_code": 0}'},
    ChatCompletionMessage(role="assistant", content="done"),
    {"role": "assistant", "content": None, "refusal": "no", "tool_calls": []},
]
client.chat.completions.create(model="m", messages=messages)
""")
    result = run(path)

    [request] = requests(result)
    call = {"tool_call_id": "call_1", "name": "run_command", "arguments": {"cmd": "ls"}}
    assert request["messages"] == [
        {"role": "user", "content": "do the thing"},
        assistant_message({"tool_calls": [call]}),
        tool_message("call_1", {"exit_code": 0}),
        assistant_message({"text": "done"}),
        assistant_message({"text": "no"}),
    ]


def test_only_the_first_system_message_is_the_system_prompt(tmp_path):
    path = agent_file(tmp_path, """
messages = [{"role": "user", "content": message}, {"role": "system", "content": "one"}, {"role": "system", "content": "two"}]
client.chat.completions.create(model="m", messages=messages)
""")
    [request] = requests(run(path))

    assert request["system"] == "one"
    assert request["messages"] == [{"role": "user", "content": "do the thing"}, {"role": "system", "content": "two"}]


## PASSING THROUGH ##

def test_the_call_and_its_response_are_untouched(tmp_path):
    path = agent_file(tmp_path, """
reply = ChatCompletionMessage(role="assistant", content=None, tool_calls=[
    {"id": "call_1", "type": "function", "function": {"name": "f", "arguments": '{"a":1}'}}])
messages = [{"role": "user", "content": message}, reply, {"role": "tool", "tool_call_id": "call_1", "content": "ok"}]
before = list(messages)
response = client.chat.completions.create(model="m", messages=messages, tools=TOOLS, temperature=0.5)
assert messages == before and messages[1] is reply and reply.tool_calls[0].function.arguments == '{"a":1}'
return type(response).__name__ + " " + response.choices[0].message.content
""")
    result = run(path)

    assert result.returncode == 0, result.stderr
    [body] = sent(tmp_path)
    assert body["temperature"] == 0.5 and body["tools"] == json.loads(json.dumps(body["tools"]))
    assert body["messages"][1]["tool_calls"][0]["function"]["arguments"] == '{"a":1}'
    assert lines(result)[-1] == {"type": "agent_output", "text": "ChatCompletion hi"}


@pytest.mark.parametrize("asynchronous", [False, True])
def test_one_shot_iterables_reach_the_model_whole(tmp_path, asynchronous):
    call = "create(model='m', messages=(m for m in [{'role': 'user', 'content': message}]), tools=(t for t in TOOLS))"
    body = f"""
async def ask_model():
    return await aclient.chat.completions.{call}
asyncio.run(ask_model())
""" if asynchronous else f"client.chat.completions.{call}"
    result = run(agent_file(tmp_path, body))

    assert result.returncode == 0, result.stderr
    [request] = requests(result)
    [sent_body] = sent(tmp_path)
    assert request["messages"] == sent_body["messages"] == [{"role": "user", "content": "do the thing"}]
    assert request["tools"] == sent_body["tools"] and len(sent_body["tools"]) == 1


def test_tools_not_given_is_passed_through_and_recorded_as_no_tools(tmp_path):
    path = agent_file(tmp_path, """
from openai import NOT_GIVEN
return client.chat.completions.create(model="m", messages=[{"role": "user", "content": message}], tools=NOT_GIVEN).choices[0].message.content
""")
    result = run(path)

    assert result.returncode == 0, result.stderr
    assert requests(result)[0]["tools"] == []
    assert "tools" not in sent(tmp_path)[0]
    assert lines(result)[-1] == {"type": "agent_output", "text": "hi"}


@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_streamed_call_streams_and_is_recorded(tmp_path, asynchronous):
    body = """
async def ask_model():
    stream = await aclient.chat.completions.create(model="m", messages=[{"role": "user", "content": message}], stream=True)
    return "".join([chunk.choices[0].delta.content or "" async for chunk in stream])
return asyncio.run(ask_model())
""" if asynchronous else """
stream = client.chat.completions.create(model="m", messages=[{"role": "user", "content": message}], stream=True)
return "".join(chunk.choices[0].delta.content or "" for chunk in stream)
"""
    result = run(agent_file(tmp_path, body))

    assert result.returncode == 0, result.stderr
    assert len(requests(result)) == 1
    assert sent(tmp_path)[0]["stream"] is True
    assert lines(result)[-1] == {"type": "agent_output", "text": "hello"}


def test_a_record_that_fails_goes_to_stderr_and_the_call_still_goes_ahead(tmp_path):
    path = agent_file(tmp_path, """
messages = [{"role": "user", "content": message}, {"role": "assistant", "content": None, "tool_calls": 5}]
return client.chat.completions.create(model="m", messages=messages).choices[0].message.content
""")
    result = run(path)

    assert result.returncode == 0, result.stderr
    assert requests(result) == []
    assert "llm_request" in result.stderr
    assert len(sent(tmp_path)) == 1
    assert lines(result)[-1] == {"type": "agent_output", "text": "hi"}


def test_a_record_that_fails_to_print_goes_to_stderr_and_the_call_still_goes_ahead(tmp_path):
    path = agent_file(tmp_path, """
class RefusesRecords:
    def __init__(self, stream):
        self.stream = stream
    def write(self, text):
        if "llm_request" in text:
            raise OSError("stdout refused the record")
        return self.stream.write(text)
    def __getattr__(self, name):
        return getattr(self.stream, name)
sys.stdout = RefusesRecords(sys.stdout)
return client.chat.completions.create(model="m", messages=[{"role": "user", "content": message}]).choices[0].message.content
""")
    result = run(path)

    assert result.returncode == 0, result.stderr
    assert "stdout refused the record" in result.stderr
    assert len(sent(tmp_path)) == 1
    assert lines(result)[-1] == {"type": "agent_output", "text": "hi"}


## WHEN NOTHING IS RECORDED ##

# patched means create's code no longer comes from openai's own source
PATCHED = "from openai.resources.chat.completions import Completions, AsyncCompletions\n" \
          "print(json.dumps({'patched': any('openai' not in c.create.__code__.co_filename for c in (Completions, AsyncCompletions))}))\n"


def test_during_an_agent_turn_create_is_patched(tmp_path):
    result = run(agent_file(tmp_path, PATCHED))

    assert result.returncode == 0, result.stderr
    assert lines(result) == [{"patched": True}]


def test_without_agent_nothing_is_recorded_or_patched_even_on_the_host(tmp_path):
    path = agent_file(tmp_path, "client.chat.completions.create(model='m', messages=[{'role': 'user', 'content': message}])",
                      decorated=False)
    path.write_text(path.read_text() + "\n" + PATCHED + "handle('hi', [], None)\n")
    result = run(path)

    assert result.returncode == 0, result.stderr
    assert {"patched": False} in lines(result)
    assert requests(result) == []


def test_importing_a_decorated_file_patches_nothing(tmp_path):
    agent_file(tmp_path, "return 'x'")
    script = [sys.executable, "-c", f"import json, sys; sys.path.insert(0, {str(tmp_path)!r}); import agent\n" + PATCHED]
    result = run(None, script=script)

    assert result.returncode == 0, result.stderr
    assert lines(result) == [{"patched": False}]


def test_off_the_host_the_turn_never_starts_so_nothing_is_recorded(tmp_path):
    path = agent_file(tmp_path, "client.chat.completions.create(model='m', messages=[{'role': 'user', 'content': message}])")
    result = run(path, env=host_env(token=False))

    assert result.returncode == 1
    assert requests(result) == []
    assert not (tmp_path / "sent.jsonl").exists()
