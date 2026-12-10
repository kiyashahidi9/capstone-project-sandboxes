# Agent contract

How to hand us your agent. Your agent is a **command**. We run it once for each message the user sends.

| | |
|---|---|
| **How we start it** | The command in `AGENT_CMD` (e.g. `python /opt/agents/agent.py`), once per message, as a fresh process |
| **What it gets** | The new message on **stdin**, plus the environment variables below |
| **How it works on the sandbox** | Our SDK (`penguinbox`, installed in the agent's venv) or plain HTTP to `SANDBOX_API` with `Authorization: Bearer $SANDBOX_TOKEN`. Only the exec and files routes, and only for its own sandbox |
| **How it reports progress** | Every line it prints on **stdout** becomes an event the user sees |
| **How it ends a turn** | It exits. Exit code `0` = finished; anything else = failed (we save the last 50 lines of stderr) |
| **Limits** | 30 min per turn, 2 GB memory, one CPU, no root, no access to the host's files. It runs as `sbx-agent` with a read-only filesystem and its own private `/tmp`. Do real work in the sandbox, not on the host |

## Environment

| Variable | Value |
|----------|-------|
| `SANDBOX_ID` | The sandbox to work in, e.g. `sbx_58e4...` |
| `SANDBOX_API` | `http://127.0.0.1:8000` |
| `SANDBOX_TOKEN` | A token that only works for exec and files on this sandbox, and only during this turn. Anything else gets 403 |
| `SANDBOX_HISTORY` | Path to a JSON file of earlier events (below) |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | Your turn token, **not** a real key (see Your keys) |
| `OPENAI_BASE_URL`, `ANTHROPIC_BASE_URL` | The key proxy: `http://127.0.0.1:8000/llm/openai/v1` and `http://127.0.0.1:8000/llm/anthropic` |

## Your keys

Your agent never holds a provider key. Model calls go through the API's **key proxy**, which adds your real key on the way out. So a prompt-injected or buggy agent can't print, send or write your key into the sandbox: the most it has is a turn token that only works from this host, only for model calls, and only until the turn ends.

1. **Put your keys in `secrets.env` at the top of your agent folder**, one per line:
   ```
   OPENAI_API_KEY=sk-...
   ANTHROPIC_API_KEY=sk-ant-...
   ```
   Only the providers you use. `install.sh --agent` copies it to the VM as a root-only file; your agent can't read it.
2. **Use the official SDK with no key or address in your code.** `OpenAI()` and `Anthropic()` read the two variables above, so they already talk to the proxy with the turn token. If you build the client yourself, pass `base_url` and `api_key` from those variables.
3. **Keep keys out of everywhere else:** not in `--cmd`, not in other files in the folder, and not in a `.env` (files named `.env*` aren't uploaded). Add `secrets.env` to your `.gitignore`.
4. **Use a key made for this project, with a spend limit** set at your provider.
5. **To replace a key**, edit `secrets.env` and run `sbx/scripts/install.sh --update-secrets ~/my-bot`. Nothing restarts; the next model call uses it. For the example agent, run `install.sh --update-secrets` with no folder and it asks for the OpenAI key again.

What the proxy lets through:

| Provider | Model calls allowed | Your key goes in |
|---|---|---|
| OpenAI | `v1/chat/completions`, `v1/responses`, `v1/completions`, `v1/embeddings` | `Authorization: Bearer` |
| Anthropic | `v1/messages`, `v1/messages/count_tokens` | `x-api-key` |

Anything else (files, models, account calls) gets 403. A missing key gets 401 saying which key to add to `secrets.env`. Your provider's own errors, such as a rejected key or no credit left, reach your agent unchanged, so print them to stderr before you exit and they show up in the failed turn. Other providers aren't supported yet; each one is an entry in `llm_providers.py`.

## History

`SANDBOX_HISTORY` is a JSON list of every earlier event, oldest first, in the same shape `GET /sandboxes/{id}/events` returns. It doesn't include the current message, which is on stdin:

```json
[
  {"seq": 1, "type": "user_message", "data": {"text": "create hello.py"}, "at": 1794816000},
  {"seq": 2, "type": "turn_started", "data": {}, "at": 1794816000},
  {"seq": 3, "type": "agent_output", "data": {"text": "[write] /root/hello.py"}, "at": 1794816003},
  {"seq": 4, "type": "turn_finished", "data": {"exit_code": 0}, "at": 1794816009}
]
```

To rebuild the conversation, use `chat_from_events(history)` from `penguinbox.history`. It gives OpenAI chat messages from `user_message`, `llm_response`, `tool_completed` and `question`, or from `agent_output` for turns with no steps. Replay uses the same function, so building your chat with it (and adding each reply with `assistant_message` and each result with `tool_message`) makes replay show exactly what your model was sent.

## Output

- **stdout:** each line becomes an `agent_output` event, `{"text": "<the line>"}`. Blank lines are skipped.
- **A message with several lines:** print one JSON line `{"type": "agent_output", "text": "..."}`. It becomes one `agent_output` event, line breaks included. Blank text is skipped.
- **A question:** print one JSON line `{"type": "question", "text": "..."}`, then exit 0. The user's answer comes back as the next message, with this turn in the history. Only a valid JSON object with `"type": "question"` counts. Any other line is plain output.
- **stderr:** never shown to the user. Use it for debug logs. If the turn fails, its last 50 lines are saved in the `turn_failed` event, along with a `cause` (`agent` or `sandbox`, see [observability.md](observability.md)).
- **Long text:** any string over 64,000 characters in a line or step is cut when stored.

## Steps

Print one JSON line per step, before the next side effect. Each line is stored as its own event. The `type` field selects the event. The other fields are the event data. A tool is one action the agent can take, whether that action is a sandbox file or an external call such as mail.

Order for one model round:

```json
{"type": "llm_request", "model": "gpt-4.1", "system": "...", "tools": [], "messages": []}
{"type": "llm_response", "tool_calls": [{"tool_call_id": "call_1", "name": "run_command", "arguments": {"cmd": "echo hi"}}]}
{"type": "tool_started", "tool_call_id": "call_1", "name": "run_command", "arguments": {"cmd": "echo hi"}}
{"type": "tool_completed", "tool_call_id": "call_1", "result": {"exit_code": 0, "stdout": "hi\n", "stderr": ""}}
```

A text answer is `{"type": "llm_response", "text": "..."}`. A `result` is exactly what the model was given: text as is, anything else as data that is sent as JSON (the example agent's reads and writes give `{"path": ..., "content": ...}`). `llm_request` carries the model, the system prompt, the tool schemas, and the messages without the system prompt. It does not carry an API key.

The steps are stored so a run can be inspected. Replay walks these rows in order and rebuilds the chat from `user_message`, `llm_response`, and `tool_completed` (see [observability.md](observability.md)). It uses the stored return. It does not call the model again, and it does not run the tool again. The sleep judge uses `tool_started` and `tool_completed`: a tool call with no completion counts as working, so the sandbox isn't paused mid-tool. Plain text stays `agent_output`.

## Using `@agent`

In Python, `@agent` handles the turn for you: reading stdin and `SANDBOX_HISTORY`, attaching the sandbox, printing your result line, and the exit code. Write one function and run the file as your agent command:

```python
from penguinbox import agent, ask

@agent
def handle(message, history, sandbox):
    if "deploy" in message and not history:
        return ask("Which environment: staging or production?")
    print("working on it")
    return "Done."
```

- `message` is stdin with surrounding whitespace stripped. An empty message fails the turn before `handle` runs.
- `history` is `chat_from_events` of `SANDBOX_HISTORY`, or `[]` when there is none.
- `sandbox` is `Sandbox.from_env()`.
- Return text to send one `agent_output` (line breaks kept), `ask(text)` to ask a question, or `None` to send nothing. Anything else, or a raise (including `sys.exit()`), fails the turn with the error or traceback on stderr.
- `print()` works as above, and stdout is line-buffered, so each line shows up as it happens.

The turn runs when Python applies the decorator, so put the `@agent` function last in the file: anything defined below it doesn't exist yet. Importing the file runs no turn, and `handle` stays a plain function. Run outside a turn the runner started (no `SANDBOX_TOKEN`), the file exits with an error telling you to use `penguinbox dev` or deploy.

Steps are recorded for you when you use the OpenAI Python client:

- During the turn, every `client.chat.completions.create` call, sync or async, prints its `llm_request` before the request is sent. The first `system` message is recorded as `system` and the others in the shape `history` uses, so replay can check the record against its rebuild. Put your instructions in a `system` message, not a `developer` one: replay can't rebuild a `developer` message, so every step would show the record as not matching. The call, its arguments and its response are left untouched, streaming included. If the record can't be built, the reason goes to stderr and the call still goes ahead.
- `sandbox.tools().run(reply)` prints the reply's `llm_response` and each tool's `tool_started` and `tool_completed`.

So an `@agent` function must not print its own `llm_request` lines: each model call would be recorded twice and replay would show an extra step. Calls made another way (the Anthropic client, raw HTTP, another language) are not recorded; print their steps yourself as described above. A file without `@agent`, like the example agent, records nothing automatically.

## Example

```python
import sys
from penguinbox import Sandbox

message = sys.stdin.read()
sandbox = Sandbox.from_env()

print("[run] echo hello", flush=True)
result = sandbox.exec("echo hello")
print(result["stdout"].strip(), flush=True)
```

Print with `flush=True` (or run Python with `-u`) so the user sees each line as it happens.

## Why a command, not a Python import

The agent can be written in any language, a crash can't take the API server down, and the process exiting tells us exactly when the turn ended.
