# penguinbox

Persistent sandboxes for AI agents, running in your own Google Cloud project. Each sandbox is a small, isolated VM where an agent can install packages, run commands and edit files. It keeps its files between messages and pauses itself when nobody is using it.

This package is the Python SDK for a penguinbox host. You need a host running in your Google Cloud project, and its address and admin key.

## Install

```
pip install penguinbox
```

## Create an agent

```
penguinbox init my-bot
```

This makes a folder `my-bot` with a working agent: `agent.py` (an OpenAI agent that uses the sandbox's tools), `requirements.txt`, `secrets.env` for your model key, and a `.gitignore` that keeps `secrets.env` out of git. The folder must be new or empty.

## Use

```python
from penguinbox import Sandbox

sandbox = Sandbox.create(api="http://localhost:8000", token="<admin key>")
sandbox.write_file("/root/hello.py", "print('hello')")
print(sandbox.exec("python /root/hello.py")["stdout"])
sandbox.destroy()
```

`api` defaults to the `SANDBOX_API` environment variable, or `http://localhost:8000`.

| Call | What it does |
|---|---|
| `Sandbox.create()` | Starts a new sandbox |
| `sandbox.exec(cmd)` | Runs a shell command and gives back `exit_code`, `stdout` and `stderr` |
| `sandbox.read_file(path)` | Gives back a file's contents as text |
| `sandbox.write_file(path, text)` | Creates or replaces a file |
| `sandbox.send_message(text)` | Sends a message to the agent running on the host |
| `sandbox.subscribe()` | Yields the conversation's events as they happen |
| `sandbox.pause()` / `sandbox.resume()` | Pauses and resumes the sandbox |
| `sandbox.destroy()` | Deletes the sandbox |

Every call raises `SandboxError` when the host answers with an error; its `status` and `detail` say why.

`penguinbox.history` rebuilds an agent's chat, in OpenAI's chat format, from a sandbox's stored events.

## License

MIT
