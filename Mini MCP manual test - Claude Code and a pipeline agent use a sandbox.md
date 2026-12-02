# Mini MCP manual test: Claude Code and a pipeline agent use a sandbox

Branch: `mini-mcp`. Google Cloud project: **`penguinbox-dev-1`**. Takes ~25 minutes, plus ~20 for a first install.

Two realistic clients, one for each persona:
- **Claude Code** (Parts A–C): a solo dev's harness. Nothing to build, you only configure it.
- **A pipeline agent on the OpenAI Agents SDK** (Part D): what a team runs in its own pipeline. It reports its own turns from code instead of through hooks.

**What it tests**
- Claude Code and an OpenAI Agents SDK agent can run commands and read/write files in a sandbox through the stdio MCP server
- Without hooks, the sandbox pauses after ~30 s of no tool calls and a quiet VM
- With hooks, the sandbox pauses when Claude's turn ends, and doesn't pause while Claude is mid-turn
- The next tool call resumes the paused sandbox, and files and background processes are still there
- The agent sees a clear error when the tunnel is down

**What it doesn't test**
- Public access (static IP + Caddy): not built yet
- Codex or other MCP clients
- Runner agents (covered by [acceptance_agent.md](sbx/tests/acceptance_agent.md))

---

## Before you start: right project, current code on the VM

1. Point gcloud at the team project. If gcloud says *"The resource 'projects/…' was not found"*, it's pointed at a deleted project (the Track C test deletes its own):
   ```bash
   gcloud config set project penguinbox-dev-1
   gcloud config list            # check: project = penguinbox-dev-1
   ```
2. Put the `mini-mcp` code on the VM. The installer gives the VM **the commit your laptop is on, and it must be on GitHub**. Uncommitted changes don't reach the VM.
   ```bash
   git switch mini-mcp && git status   # nothing uncommitted
   git push -u origin mini-mcp
   sbx/scripts/install.sh              # first time: ~15–20 min; reruns are quick. OpenAI key prompt: Enter skips it (MCP testing doesn't need it)
   ```
3. Put the `SANDBOX_ADMIN_KEY` it prints into `.env` at the repo root, replacing any old one. A new project means a new key; an old key gets 401.
4. Is the VM stopped? `gcloud compute instances start sbx-node-1 --zone=us-east1-b`

## Setup (from the repo root, on your laptop)

1. Open the tunnel in its own terminal:
   ```bash
   gcloud compute ssh sbx@sbx-node-1 --zone=us-east1-b -- -N -L 8000:localhost:8000
   ```
2. In another terminal, load your admin key and create a sandbox:
   ```bash
   export $(grep SANDBOX_ADMIN_KEY .env)
   curl -s -X POST -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes
   export SANDBOX_ID=<the "id" from the answer>
   ```
3. Add the MCP server to Claude Code:
   ```bash
   claude mcp add sandbox -e SANDBOX_ID=$SANDBOX_ID -- uv run --directory "$PWD/sbx" python -m mcp_server.server
   ```
4. Keep a third terminal for watching the sandbox state:
   ```bash
   watch -n 5 "curl -s -H 'Authorization: Bearer $SANDBOX_ADMIN_KEY' localhost:8000/sandboxes/$SANDBOX_ID | grep -o '\"state\":\"[a-z]*\"'"
   ```
   (No `watch` on macOS? `brew install watch`, or just rerun the curl.)

---

## Part A: without hooks (idle rule)

| # | Do | Expect |
|---|---|---|
| A1 | Start `claude`, run `/mcp` | `sandbox` is connected, with 4 tools |
| A2 | Ask: *"In the sandbox, write /root/hello.py that prints hi, then run it"* | Claude uses `write_file` and `run_command`; output `hi` |
| A3 | Ask: *"Start `python3 -m http.server 8080` in the background in the sandbox"* | Claude uses `start_background_command`; you get a pid and a log path |
| A4 | Wait ~45 s without typing | State goes `running` → `paused` |
| A5 | Ask: *"Run `cat /root/hello.py` and `curl -s localhost:8080` in the sandbox"* | It works (a few seconds slower). State is `running` again. The http server answered, so it survived the pause |
| A6 | Ask Claude to run `sleep 60` in the sandbox | State stays `running` for the whole minute (the open tool call blocks the pause) |

## Part B: with hooks (turn-based)

Add this to `.claude/settings.local.json` in the folder where you run `claude`. Replace both placeholders.

```json
{
  "hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "timeout": 15,
      "command": "SANDBOX_ID=<id> uv run --directory <repo>/sbx python -m mcp_server.hook start"}]}],
    "Notification": [{"hooks": [{"type": "command", "timeout": 15,
      "command": "SANDBOX_ID=<id> uv run --directory <repo>/sbx python -m mcp_server.hook question"}]}],
    "Stop": [{"hooks": [{"type": "command", "timeout": 15,
      "command": "SANDBOX_ID=<id> uv run --directory <repo>/sbx python -m mcp_server.hook stop"}]}]
  }
}
```

Restart `claude`, then:

| # | Do | Expect |
|---|---|---|
| B1 | Ask for a task that makes Claude think between commands (e.g. *"In the sandbox, write a small Flask app with tests, run them, and fix any failures"*) | State stays `running` for the whole turn, even during long thinking gaps |
| B2 | Check the events: `curl -s -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes/$SANDBOX_ID/events` | You see `turn_started`, then `tool_started`/`tool_completed` pairs, then `turn_finished` |
| B3 | Wait ~45 s after Claude finishes | State goes `paused` |
| B4 | Ask for something that needs permission (a tool you haven't allowed) and don't answer | A `question` event appears with Claude's permission message |
| B5 | Ask a follow-up that uses the sandbox | It resumes and works |

## Part C: errors

| # | Do | Expect |
|---|---|---|
| C1 | Stop the tunnel (Ctrl+C), ask Claude to run a command | Claude reports *"can't reach the sandbox API; is the SSH tunnel to the VM open?"* |
| C2 | With hooks on and the tunnel still down, send a prompt | The prompt still goes through. Claude Code shows a hook error but isn't blocked |

## Part D: pipeline agent (OpenAI Agents SDK)

Reopen the tunnel. Uses the OpenAI key already in your `.env`. Save this as `~/pipeline_agent.py`, **outside the repo**:

```python
"""A team-style pipeline agent: runs one task in the sandbox through the MCP server, and reports its own turn."""

import asyncio
import os
import sys

from agents import Agent, Runner
from agents.mcp import MCPServerStdio

from mcp_server.connection import open_sandbox   # also loads .env: admin key and OpenAI key

SBX_DIR = os.environ["SBX_DIR"]
MODEL = "gpt-4.1"
MAX_MODEL_ROUNDS = 30
TOOL_CALL_TIMEOUT_SECONDS = 700   # a command can run 600 s, plus time to resume a paused sandbox
INSTRUCTIONS = "You work inside a Linux sandbox through your tools. Use absolute paths. Finish with a short summary."
DEFAULT_TASK = "Create /root/demo, write a Python function with a pytest test there, install pytest, run the test, and report the result."


def sandbox_tools() -> MCPServerStdio:
    """Starts our MCP server as a child process, the same way Claude Code does."""
    params = {
        "command": "uv",
        "args": ["run", "--directory", SBX_DIR, "python", "-m", "mcp_server.server"],
        "env": {"SANDBOX_ID": os.environ["SANDBOX_ID"]},
    }
    return MCPServerStdio(params=params, client_session_timeout_seconds=TOOL_CALL_TIMEOUT_SECONDS)


async def run_task(task: str) -> str:
    """Lets the agent work on the task with the sandbox tools, and gives back its final answer."""
    async with sandbox_tools() as tools:
        agent = Agent(name="pipeline", instructions=INSTRUCTIONS, model=MODEL, mcp_servers=[tools])
        result = await Runner.run(agent, task, max_turns=MAX_MODEL_ROUNDS)
        return result.final_output


def main() -> None:
    """Reports the turn around one run, so the sandbox doesn't pause mid-task and does pause after."""
    task = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_TASK
    sandbox = open_sandbox()
    sandbox.record_turn_event("turn_started")
    try:
        print(asyncio.run(run_task(task)))
    finally:
        sandbox.record_turn_event("turn_finished")


if __name__ == "__main__":
    main()
```

Run it from `sbx/` (`--with` installs the Agents SDK just for this run; `PYTHONPATH` lets it import our SDK):

```bash
cd sbx
SBX_DIR="$PWD" PYTHONPATH="$PWD" SANDBOX_ID=$SANDBOX_ID uv run --with openai-agents python ~/pipeline_agent.py
```

| # | Do | Expect |
|---|---|---|
| D1 | Run the command above | The agent writes files, installs pytest, runs the test and prints a summary. State stays `running` throughout |
| D2 | Check the events (same curl as B2) | `turn_started`, `tool_started`/`tool_completed` pairs, then `turn_finished` |
| D3 | Wait ~45 s | State goes `paused` |
| D4 | Run it again with a follow-up: `... python ~/pipeline_agent.py "Run the tests in /root/demo again"` | It resumes, finds the files from D1, and the tests pass |
| D5 | Press Ctrl+C in the middle of a run | `turn_finished` is still recorded (the `finally`), so the sandbox pauses afterwards |

Without the two `record_turn_event` lines, the agent still works, but pausing falls back to the idle rule (like Part A).

---

## Clean up

```bash
claude mcp remove sandbox
curl -s -X DELETE -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes/$SANDBOX_ID
```
Remove the hooks from `.claude/settings.local.json`.
