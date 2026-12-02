# Mini MCP manual test: Claude Code uses a sandbox

Branch: `mini-mcp`. Google Cloud project: **`penguinbox-dev-1`**. Takes ~20 minutes, plus ~20 for a first install.

The client is **Claude Code**, a real harness developers use. Nothing to build; you only configure it.

**What it tests**
- Claude Code can run commands and read/write files in a sandbox through the stdio MCP server
- Without hooks, the sandbox pauses after ~30 s of no tool calls and a quiet VM
- With hooks, the sandbox pauses when Claude's turn ends, and doesn't pause while Claude is mid-turn
- The next tool call resumes the paused sandbox, and files and background processes are still there
- The agent sees a clear error when the tunnel is down

**What it doesn't test**
- Public access (static IP + Caddy): not built yet
- Codex or other MCP clients
- A team's pipeline agent (OpenAI Agents SDK, Claude Agent SDK, …)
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
3. Put the admin key in `.env` at the repo root, replacing any old `SANDBOX_ADMIN_KEY=` line. A new project means a new key; an old key gets 401. The installer prints the key only on the run that creates it, so if you missed it, read it from the VM:
   ```bash
   gcloud compute ssh sbx@sbx-node-1 --zone=us-east1-b -- sudo grep SANDBOX_ADMIN_KEY /home/sbx/capstone-project-sandboxes/.env
   ```
4. Is the VM stopped? `gcloud compute instances start sbx-node-1 --zone=us-east1-b`

## Setup (from the repo root, on your laptop)

You'll use **three terminals**. Run every command from the repo root.

| Terminal | What runs there |
|---|---|
| 1 | The tunnel (leave it alone) |
| 2 | Claude Code |
| 3 | The sandbox state, refreshing every 5 s |

**Each new terminal starts empty.** In terminals 2 and 3, run these two lines first (step 2 tells you the ID), or commands send a blank key and fail:
```bash
export $(grep SANDBOX_ADMIN_KEY .env)
export SANDBOX_ID=sbx_...
```

1. **Terminal 1: open the tunnel.** It prints nothing and looks stuck; that's normal. It's working as long as it stays open.
   ```bash
   gcloud compute ssh sbx@sbx-node-1 --zone=us-east1-b -- -N -L 8000:localhost:8000
   ```
2. **Terminal 2: create a sandbox.**
   ```bash
   export $(grep SANDBOX_ADMIN_KEY .env)
   curl -s -X POST -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes
   ```
   The answer looks like `{"id":"sbx_2d9b…","state":"running",…}`. Copy the `id`; it **always starts with `sbx_`**. Don't use the admin key (64 letters and numbers, no `sbx_`): the server would answer *404: Sandbox not found*. The `%` zsh prints at the end isn't part of the ID.
   ```bash
   export SANDBOX_ID=sbx_...      # your id
   ```
   Lost the ID? List your sandboxes: `curl -s -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes`
3. **Terminal 2: add the MCP server to Claude Code.**
   ```bash
   claude mcp add sandbox -e SANDBOX_ID=$SANDBOX_ID -- uv run --directory "$PWD/sbx" python -m mcp_server.server
   ```
   Wrong ID? Remove it and add it again: `claude mcp remove sandbox -s local`
4. **Terminal 3: watch the state.** Install `watch` once with `brew install watch`, run the two `export` lines above, then:
   ```bash
   watch -n 5 "curl -s -H 'Authorization: Bearer $SANDBOX_ADMIN_KEY' localhost:8000/sandboxes/$SANDBOX_ID | grep -o '\"state\":\"[a-z]*\"'"
   ```
   You should see `"state":"running"`. Blank, with `Bearer ''` in the header? You skipped the `export` lines in this terminal: Ctrl+C, run them, try again.

**Claude Code basics:** start it with `claude` from the repo root. Leave it with `/exit` (or Ctrl+C twice). Run a shell command without leaving: start the line with `!`.

---

## Part A: without hooks (idle rule)

| # | Do | Expect |
|---|---|---|
| A1 | Start `claude`, run `/mcp` | `sandbox` is connected, with 4 tools |
| A2 | Ask: *"In the sandbox, write /root/hello.py that prints hi, then run it"* | Claude uses `write_file` and `run_command`; output `hi` |
| A3 | Ask: *"Start `python3 -m http.server 8080` in the background in the sandbox"* | Claude uses `start_background_command`; you get a pid and a log path |
| A4 | Wait ~45 s without typing, watching terminal 3 | State goes `running` → `paused` |
| A5 | Ask: *"Run `cat /root/hello.py` and `curl -s localhost:8080` in the sandbox"* | It works (a few seconds slower). State is `running` again. The http server answered, so it survived the pause |
| A6 | Ask Claude to run `sleep 60` in the sandbox | State stays `running` for the whole minute (the open tool call blocks the pause) |

## Part B: with hooks (turn-based)

**1.** In Claude Code, type `/exit`.

**2.** In terminal 2, go to the repo root and set your sandbox ID:
```bash
cd <path to>/capstone-project-sandboxes
export SANDBOX_ID=sbx_...
```

**3.** In terminal 2, run this block to create `.claude/settings.local.json` (the hooks file):
```bash
python3 - <<'EOF'
import json, os
from pathlib import Path
sbx = Path.cwd() / "sbx"
def hook(arg):
    command = f"SANDBOX_ID={os.environ['SANDBOX_ID']} uv run --directory '{sbx}' python -m mcp_server.hook {arg}"
    return [{"hooks": [{"type": "command", "timeout": 15, "command": command}]}]
settings = {"hooks": {"UserPromptSubmit": hook("start"), "Notification": hook("question"), "Stop": hook("stop")}}
Path(".claude").mkdir(exist_ok=True)
Path(".claude/settings.local.json").write_text(json.dumps(settings, indent=2) + "\n")
print("hooks written for", os.environ["SANDBOX_ID"])
EOF
```
Expect: `hooks written for sbx_...`

**4.** In terminal 2, run `claude`. If it asks you to review the hooks, accept.

**5.** In Claude Code, run `/hooks`. Expect: `UserPromptSubmit`, `Notification` and `Stop` are listed.

**6.** In Claude Code, run `/mcp`. Expect: `sandbox` is connected.

**7.** In Claude Code, type `say hi`. Then in terminal 3, press Ctrl+C and run:
```bash
curl -s -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes/$SANDBOX_ID/events | grep -o '"type":"[a-z_]*"' | tail -3
```
Expect: `"type":"turn_started"` and `"type":"turn_finished"`. Then restart the `watch` command from Setup step 4.

**8.** In Claude Code, ask: *"In the sandbox, write a small Flask app with tests, run them, and fix any failures"*. Expect: terminal 3 shows `running` the whole time Claude works.

**9.** When Claude finishes, in terminal 3 press Ctrl+C and run:
```bash
curl -s -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes/$SANDBOX_ID/events | grep -o '"type":"[a-z_]*"'
```
Expect: `turn_started`, then `tool_started`/`tool_completed` pairs, then `turn_finished`. Restart the `watch` command.

**10.** Wait ~45 s. Expect: terminal 3 shows `paused`.

**11.** Don't type anything in Claude Code for another ~30 s (about 75 s since Claude finished). Claude Code sends *"Claude is waiting for your input"*, which runs the `Notification` hook. In terminal 3, run the step 9 command. Expect: a `"type":"question"` at the end.

**12.** In Claude Code, ask: *"Run the Flask app's tests again in the sandbox"*. Expect: it resumes (terminal 3 shows `running`) and the tests run.

## Part C: errors

| # | Do | Expect |
|---|---|---|
| C1 | Stop the tunnel (Ctrl+C), ask Claude to run a command | Claude reports *"can't reach the sandbox API; is the SSH tunnel to the VM open?"* |
| C2 | With hooks on and the tunnel still down, send a prompt | The prompt still goes through. Claude Code shows a hook error but isn't blocked |

---

## Clean up

```bash
claude mcp remove sandbox
curl -s -X DELETE -H "Authorization: Bearer $SANDBOX_ADMIN_KEY" localhost:8000/sandboxes/$SANDBOX_ID
```
Remove the hooks from `.claude/settings.local.json`.
