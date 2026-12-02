# Use the penguinbox Python SDK

For agents where you write the tools yourself. Your tool functions call the SDK, so commands and files run in the sandbox instead of on your machine.

**Before you start:** the server is set up and the tunnel is open (README steps 1–2).

## Setup

The SDK is one file, [sdk/sandbox.py](../sdk/sandbox.py). Until it's a pip package, run your code from `sbx/` or point Python at it:

```bash
export PYTHONPATH=/path/to/repo/sbx
```

Importing it loads `.env` from the repo root, so `SANDBOX_ADMIN_KEY` is available. It talks to `localhost:8000` (the tunnel) unless you set `SANDBOX_API`.

## Connect

```python
import os
from sdk.sandbox import Sandbox

key = os.environ["SANDBOX_ADMIN_KEY"]

sandbox = Sandbox.create(token=key)          # a new sandbox; save sandbox.id
sandbox = Sandbox("sbx_3f9a...", token=key)  # or reconnect to one you made earlier
```

## Use it in your agent's tools

```python
def run_command(cmd: str) -> str:
    """The tool your agent calls; it runs in the sandbox."""
    result = sandbox.exec(cmd)
    return f"exit code {result['exit_code']}\n{result['stdout']}{result['stderr']}"
```

| Method | What it does |
|---|---|
| `exec(cmd, cwd="/root")` | Runs a command and waits (max 10 min). Returns `exit_code`, `stdout`, `stderr`, `timed_out` |
| `exec(cmd, background=True)` | Starts a long-running command and returns its `pid`. Output goes to `/tmp/bg-<pid>.log` |
| `read_file(path)` | Returns a text file's contents (absolute path) |
| `write_file(path, content)` | Writes a text file, creating folders as needed |
| `record_turn_event(kind, text="")` | Reports your agent's turn (below) |
| `pause()` / `resume()` | Pauses or resumes now. Usually not needed, it happens automatically |
| `destroy()` | Deletes the sandbox and its files |

## Report turns

So the sandbox never pauses in the middle of a run, and pauses soon after it ends:

```python
sandbox.record_turn_event("turn_started")
try:
    run_my_agent(task)
finally:
    sandbox.record_turn_event("turn_finished")
```

If your agent stops to wait for a person, call `sandbox.record_turn_event("question", "Waiting for approval")`. Without turn events, the sandbox still works: it pauses after ~30 s with no calls.

## Errors

- A command that fails does **not** raise. Check `exit_code`.
- The API saying no raises `SandboxError`, with `.status` and `.detail`. For example `404 Sandbox not found`, or `409` for the wrong state.
- No connection (tunnel closed) raises `httpx.ConnectError`.

A paused sandbox doesn't raise anything: `exec`, `read_file` and `write_file` resume it first, so the call just takes a few seconds longer.
