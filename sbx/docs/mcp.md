# Use penguinbox over MCP

Give any MCP client (Claude Code, Codex, an Agents SDK script) a sandbox to work in. Your agent keeps running on your machine; its commands and files go to the sandbox.

**Before you start:** the server is set up and the tunnel is open (README steps 1–2), and you have this repo on your machine.

## 1. Create a sandbox (once)

From the repo root:

```bash
export $(grep SANDBOX_ADMIN_KEY .env)
curl -s -X POST -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes
```

Copy the `"id"` from the answer. It always starts with `sbx_` (like `sbx_3f9a…`); the 64-character admin key is not an ID. Reuse it as long as you want the same files and setup.

## 2. Add the MCP server to your client

The server runs from this repo's `sbx/` folder and reads the admin key from `.env`. It only needs `SANDBOX_ID`.

**Claude Code** (from the repo root):
```bash
claude mcp add sandbox -e SANDBOX_ID=<id> -- uv run --directory "$PWD/sbx" python -m mcp_server.server
```
Run `/mcp` in Claude Code to check that `sandbox` is connected.

**Codex CLI** (untested), in `~/.codex/config.toml`:
```toml
[mcp_servers.sandbox]
command = "uv"
args = ["run", "--directory", "/path/to/repo/sbx", "python", "-m", "mcp_server.server"]
env = { SANDBOX_ID = "<id>" }
tool_timeout_sec = 700
```

**Your own agent (OpenAI Agents SDK):**
```python
from agents import Agent, Runner
from agents.mcp import MCPServerStdio

params = {
    "command": "uv",
    "args": ["run", "--directory", "/path/to/repo/sbx", "python", "-m", "mcp_server.server"],
    "env": {"SANDBOX_ID": "<id>"},
}
async with MCPServerStdio(params=params, client_session_timeout_seconds=700) as sandbox:
    agent = Agent(name="worker", instructions="Work in the sandbox.", mcp_servers=[sandbox])
    result = await Runner.run(agent, "Run the tests in /root/app", max_turns=30)
```
Raise the client's tool timeout (here `700`): a command can run up to 10 minutes, and a paused sandbox takes a few seconds to resume. Other clients take the same command, args and env.

## 3. Use it

Ask your agent to do something "in the sandbox". It gets four tools:

| Tool | What it does |
|---|---|
| `run_command` | Runs a shell command and waits for it (max 10 min). Returns the exit code and output |
| `start_background_command` | Starts something long-running, like a dev server, and returns right away. Output goes to `/tmp/bg-<pid>.log` |
| `read_file` | Reads a text file (absolute path) |
| `write_file` | Writes a text file (absolute path), creating folders as needed |

You're root in the sandbox; home is `/root`. Files, packages and background processes stay between calls and across pauses.

## 4. Optional: pause on turns, not idle time

Without extra setup, the sandbox pauses after ~30 s with no tool calls and a quiet VM. That means it can pause while the model is still thinking. Nothing breaks: the next call resumes it, just a few seconds slower.

To pause only when your agent's turn is over, report turns.

**Claude Code:** add hooks to `.claude/settings.local.json` in the folder you run `claude` from:
```json
{
  "hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "timeout": 15,
      "command": "SANDBOX_ID=<id> uv run --directory '/path/to/repo/sbx' python -m mcp_server.hook start"}]}],
    "Notification": [{"hooks": [{"type": "command", "timeout": 15,
      "command": "SANDBOX_ID=<id> uv run --directory '/path/to/repo/sbx' python -m mcp_server.hook question"}]}],
    "Stop": [{"hooks": [{"type": "command", "timeout": 15,
      "command": "SANDBOX_ID=<id> uv run --directory '/path/to/repo/sbx' python -m mcp_server.hook stop"}]}]
  }
}
```
If a hook fails (say, the tunnel is down), Claude Code shows a warning and carries on.

**Your own agent:** call `record_turn_event` before and after each run (see [sdk.md](sdk.md#report-turns)).

## Troubleshooting

| You see | Fix |
|---|---|
| "can't reach the sandbox API; is the SSH tunnel to the VM open?" | Start the tunnel (README step 2) |
| "SANDBOX_ID is not set" | Add `SANDBOX_ID` to the client's MCP config |
| "SANDBOX_ADMIN_KEY is not set" | Put it in `.env` at the repo root |
| "the sandbox API answered 404: Sandbox not found" | The sandbox was deleted; create a new one (step 1) |
| A tool call times out after a few seconds | Raise your client's MCP tool timeout (step 2) |

**Done with it?** `curl -X DELETE -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes/<id>` deletes the sandbox and its files.
