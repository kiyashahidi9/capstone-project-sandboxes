# The penguinbox Python SDK (for agents you hand us)

When you hand us your agent (see [agent_contract.md](agent_contract.md)), its tools call this SDK so their commands and files run in the sandbox, not on the server.

The SDK is one file, [sdk/sandbox.py](../sdk/sandbox.py). On the server it's already set up: the runner gives your agent `SANDBOX_ID`, `SANDBOX_API` and a token for this turn.

## Connect

```python
from sdk.sandbox import Sandbox

sandbox = Sandbox.from_env()   # the sandbox this turn is for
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

Your agent's token only allows these calls, and only for its own sandbox. The runner tracks your agent's turns itself, so pausing needs nothing from you.

## Errors

- A command that fails does **not** raise. Check `exit_code`.
- The API saying no raises `SandboxError`, with `.status` and `.detail`. For example `404` for a missing file.
- A paused sandbox doesn't raise anything: these calls resume it first, so they just take a few seconds longer.
