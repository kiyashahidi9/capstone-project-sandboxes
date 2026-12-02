# Use penguinbox with Claude Code (MCP)

Give Claude Code a sandbox to work in. Claude Code keeps running on your machine; its commands and files go to the sandbox.

**Before you start:** the server is set up and the tunnel is open (README steps 1–2), and you have this repo on your machine.

## 1. Create a sandbox (once)

From the repo root:

```bash
export $(grep SANDBOX_ADMIN_KEY .env)
curl -s -X POST -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes
```

Copy the `"id"` from the answer. It always starts with `sbx_` (like `sbx_3f9a…`); the 64-character admin key is not an ID. Reuse it as long as you want the same files and setup.

## 2. Add the MCP server to Claude Code

The server runs from this repo's `sbx/` folder and reads the admin key from `.env`. It only needs `SANDBOX_ID`. From the repo root:

```bash
claude mcp add sandbox -e SANDBOX_ID=<id> -- uv run --directory "$PWD/sbx" python -m mcp_server.server
```

Run `/mcp` in Claude Code to check that `sandbox` is connected. Wrong ID? `claude mcp remove sandbox -s local`, then add it again.

## 3. Use it

Ask Claude to do something "in the sandbox". It gets four tools:

| Tool | What it does |
|---|---|
| `run_command` | Runs a shell command and waits for it (max 10 min). Returns the exit code and output |
| `start_background_command` | Starts something long-running, like a dev server, and returns right away. Output goes to `/tmp/bg-<pid>.log` |
| `read_file` | Reads a text file (absolute path) |
| `write_file` | Writes a text file (absolute path), creating folders as needed |

You're root in the sandbox; home is `/root`. Files, packages and background processes stay between calls and across pauses.

## 4. Optional: pause on turns, not idle time

Without extra setup, the sandbox pauses after ~30 s with no tool calls and a quiet VM. That means it can pause while Claude is still thinking. Nothing breaks: the next call resumes it, just a few seconds slower.

To pause only when Claude's turn is over, add hooks to `.claude/settings.local.json` in the folder you run `claude` from. Replace `<id>` and `/path/to/repo`, and keep the quotes around the path:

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

Restart `claude` and run `/hooks` to check all three are listed. If a hook fails (say, the tunnel is down), Claude Code shows a warning and carries on.

## Troubleshooting

| You see | Fix |
|---|---|
| "can't reach the sandbox API; is the SSH tunnel to the VM open?" | Start the tunnel (README step 2) |
| "SANDBOX_ID is not set" | Add it with `claude mcp add` (step 2) |
| "SANDBOX_ADMIN_KEY is not set" | Put it in `.env` at the repo root |
| "the sandbox API answered 404: Sandbox not found" | Wrong ID, or the sandbox was deleted; create a new one (step 1) |

**Done with it?** `curl -X DELETE -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes/<id>` deletes the sandbox and its files.
