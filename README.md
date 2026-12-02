# penguinbox

Sandboxes for long-running AI agents, hosted in your own Google Cloud project. While your agent waits (on you, an approval or another system), its sandbox pauses with memory and disk saved, and later picks up exactly where it stopped.

**What you get**
- **An installer** ([install.sh](sbx/scripts/install.sh)) that sets up one server (a VM) in your Google Cloud project. Nothing is sent to us.
- **An API** on that server that creates, pauses and resumes sandboxes. Each sandbox is a small Linux VM.
- **Ways to plug in your agent:** an MCP server, a Python SDK, or our runner for agents you hand over.

**Good fit if your agent:**
1. runs code or tools, not just API calls,
2. works for a long time with waits in between, and
3. has an environment that's slow to rebuild (installed packages, loaded data, running servers).

Coding agents fit best; data analysis agents fit too.

## Plug in your agent

| Your agent | How it connects | Status | Guide |
|---|---|---|---|
| **Claude Code** | MCP server | New, being tested | [docs/mcp.md](sbx/docs/mcp.md) |
| **Codex CLI or another MCP client** | MCP server | Untested | [docs/mcp.md](sbx/docs/mcp.md) |
| **Your own pipeline agent** (OpenAI Agents SDK, LangGraph, Claude Agent SDK, a custom loop) | MCP server, or call our Python SDK from your tools | New, being tested | [docs/mcp.md](sbx/docs/mcp.md), [docs/sdk.md](sbx/docs/sdk.md) |
| **Hand us your agent** to run on the server | Runner + agent contract | Works | [docs/agent_contract.md](sbx/docs/agent_contract.md) |

With MCP or the SDK, your agent keeps running where it is now; only its commands and files go to the sandbox. Full HTTP API reference: `http://localhost:8000/docs` (with the tunnel from step 2 open).

Handing us your agent? Its model keys go in `secrets.env` ([how](sbx/docs/agent_contract.md#your-keys)), and its tools must call our SDK: a plain `subprocess` runs on the server, not in the sandbox.

## 1. Set up the server (on your computer, at the repo root)

Install the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install), push your branch (the VM pulls it), then:

```bash
gcloud auth login
gcloud config set project <your-project-id>   # billing must be on
sbx/scripts/install.sh                        # or: --agent ~/my-bot --cmd "python -m mybot"
```

It takes ~15–20 min. It asks for an OpenAI key for the example agent's chat: press Enter to skip if you only use MCP or the SDK, and add one later with `install.sh --update-secrets`. **Save the `SANDBOX_ADMIN_KEY` it prints**; it's shown once. Safe to rerun.

## 2. Connect (from `sbx/`)

```bash
cp ../.env.example ../.env    # set SANDBOX_ADMIN_KEY
uv sync
gcloud compute ssh sbx@sbx-node-1 --zone=us-east1-b -- -N -L 8000:localhost:8000   # keep this running in its own terminal
```

The tunnel makes the server reachable at `localhost:8000`. Everything below needs it open.

## 3. Try it

- **With Claude Code:** follow [docs/mcp.md](sbx/docs/mcp.md) (about 2 minutes).
- **With our example agent in a terminal chat:** `uv run python -m client.client`, then type a task at `>`. `/quit` deletes the sandbox.

## How pausing works

- A sandbox pauses after ~30 s when its agent is idle or waiting and the VM is quiet.
- It never pauses during a command or while an agent's turn is running (if the agent reports turns, see the guides).
- Any command, file read or message resumes it automatically. The call just takes a few seconds longer.

## Day to day

- **Stop or start the server:** `gcloud compute instances stop|start sbx-node-1 --zone=us-east1-b`. Sandboxes come back paused.
- **Server logs:** `sudo journalctl -u sbx-api -f` on the VM.
- **Run the tests** (from `sbx/`, no VM needed): `uv run pytest`
