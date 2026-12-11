# Agent contract

An **agent** is a Python program that penguinbox runs on your host once for each message a user sends. It gets the message, the conversation so far, and a **sandbox** (a small VM that keeps its files between messages) to work in. What it returns is the reply.

## 1. Create it

```bash
penguinbox init my-bot
```

`my-bot/agent.py` is a working agent:

```python
from openai import OpenAI
from penguinbox import agent

client = OpenAI()   # no key in code: it comes from secrets.env (see the agent contract)

SYSTEM = "You are a coding agent. Use the tools to do the work in the sandbox."

@agent
def handle(message, history, sandbox):
    messages = [{"role": "system", "content": SYSTEM}, *history, {"role": "user", "content": message}]
    tools = sandbox.tools()
    while True:
        response = client.chat.completions.create(model="gpt-4.1", messages=messages, tools=tools.schemas)
        reply = response.choices[0].message
        messages.append(reply)
        results = tools.run(reply)   # records the reply and runs its tool calls in the sandbox
        if not results:
            return reply.content
        messages += results
```

`@agent` marks the function penguinbox calls. It gets:

- `message`: what the user just sent.
- `history`: the earlier conversation, as OpenAI chat messages, tool calls and results included.
- `sandbox`: this conversation's sandbox. Use `sandbox.exec(cmd)`, `read_file(path)` and `write_file(path, text)`, or `sandbox.tools()` for ready-made `run_command`, `read_file` and `write_file` tools for the model.

It returns text to reply, `ask("...")` to ask a question (the answer arrives as the next message), or `None` to say nothing. A raise, `sys.exit()` included, fails the turn. Anything it prints shows up for the user as it happens. Keep the `@agent` function last in the file, because the turn starts when Python reaches it.

## 2. Add your key

Put your model keys in `my-bot/secrets.env`, and nowhere else:

```
OPENAI_API_KEY=sk-...
```

Your code never names a key, because penguinbox puts it in the environment, where `OpenAI()` and `Anthropic()` read it:

- In `penguinbox dev`, your real key, read from `secrets.env`.
- Deployed, a token that works only for the current turn, plus `OPENAI_BASE_URL` and `ANTHROPIC_BASE_URL` pointing at the host's **key proxy**. The proxy swaps the token for your real key, which stays in a file only root can read, so the agent never sees it.

Use a key made for this project, with a spend limit.

## 3. Try it on your computer

```bash
cd my-bot
penguinbox dev
```

Each line you type is one message. It runs against a real sandbox, with the same `history` your agent will get once deployed. `/quit` deletes the sandbox.

## 4. Deploy it

```bash
penguinbox deploy
```

This sends the folder and its `secrets.env` to your host and makes it the agent that answers messages. If it doesn't start with `python agent.py`, pass `--cmd "python -m mybot"`. Deploying restarts the host's API, which cuts off a turn in progress. To change a key later, edit `secrets.env` and deploy again.

## 5. Talk to it and see what it did

```bash
penguinbox chat        # talk to it from the terminal
penguinbox dashboard   # every sandbox, turn and step, and a replay of what the model was sent
```

## Rules

- **Recording.** With the OpenAI Python client under `@agent`, each model call and each `tools.run(reply)` is recorded for the dashboard and replay. Don't also print step lines yourself, or each call is recorded twice. Put your instructions in a `system` message, not a `developer` one, so replay matches what was sent.
- **Limits.** Each turn gets 30 minutes by default, 2 GB of memory and one CPU, without root. The agent can't read the host's files or its own `secrets.env`, so it does its real work in the sandbox.
- **Model calls only.** The key proxy allows OpenAI chat completions, responses, completions and embeddings, and Anthropic messages and token counting. Anything else gets 403. A missing key gets 401, naming the key to add to `secrets.env`.

## Without `@agent`

You can write the turn yourself. For each message, penguinbox runs your command and:

- passes the message on stdin, and the earlier events in the JSON file at `SANDBOX_HISTORY`, oldest first (`chat_from_events` from `penguinbox.history` turns them into chat messages);
- sets `SANDBOX_ID`, `SANDBOX_API` and `SANDBOX_TOKEN`, a token for this sandbox's exec and file calls during this turn (`Sandbox.from_env()` reads all three);
- shows each line on stdout to the user. Print `{"type": "agent_output", "text": "..."}` for a message with several lines, or `{"type": "question", "text": "..."}` and exit to ask a question. stderr isn't shown; if the turn fails, its last 50 lines are kept;
- ends the turn when your command exits: `0` means it finished, anything else means it failed.

To record a model call made any other way (the Anthropic client, raw HTTP), print one JSON line per step, before the next action:

```json
{"type": "llm_request", "model": "gpt-4.1", "system": "...", "tools": [], "messages": []}
{"type": "llm_response", "tool_calls": [{"tool_call_id": "call_1", "name": "run_command", "arguments": {"cmd": "ls"}}]}
{"type": "tool_started", "tool_call_id": "call_1", "name": "run_command", "arguments": {"cmd": "ls"}}
{"type": "tool_completed", "tool_call_id": "call_1", "result": {"exit_code": 0, "stdout": "hello.py\n"}}
```

A text reply is `{"type": "llm_response", "text": "..."}`. Text longer than 64,000 characters is cut when stored.
