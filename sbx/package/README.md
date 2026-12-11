# penguinbox

Persistent sandboxes for AI agents, running in your own Google Cloud project. Each sandbox is a small, isolated VM where an agent can install packages, run commands and edit files. It keeps its files between messages and pauses itself when nobody is using it.

This package is the Python SDK and command line for a penguinbox host. You need a host running in your Google Cloud project; `penguinbox install` sets one up.

## Install

```
pip install penguinbox
```

## Set up your host

```
penguinbox install
```

This sets up the host in the Google Cloud project `gcloud` is set to (log in and pick the project first), then saves the host's address and admin key in `~/.config/penguinbox/config.toml`, readable only by you. Running it again keeps the host's admin key.

## Create an agent

```
penguinbox init my-bot
```

This makes a folder `my-bot` with a working agent: `agent.py` (an OpenAI agent that uses the sandbox's tools), `requirements.txt`, `secrets.env` for your model key, and a `.gitignore` that keeps `secrets.env` out of git. The folder must be new or empty.

## Try it on your machine

```
cd my-bot
penguinbox dev
```

This runs your `@agent` function on your computer against a real sandbox on your host, calling the model with the key in `secrets.env`. Each line you type is one message, and `history` is what it would be once deployed. `/quit` deletes the sandbox. These conversations don't appear in the dashboard, and after editing `agent.py` you need to start `penguinbox dev` again.

## Deploy your agent

```
cd my-bot
penguinbox deploy
```

This sends the folder and its `secrets.env` to your host and makes it the agent that answers messages. The key travels over SSH and is stored on the host so that only root can read it; your agent never sees it. Pass `--cmd "python -m mybot"` if your agent doesn't start with `python agent.py`. Deploying restarts the host's API, which cuts off any turn in progress.

## Talk to your agent

```
penguinbox chat
```

This starts a new sandbox and sends each line you type to your agent, showing its output as it works. `/quit`, Ctrl-D or Ctrl-C deletes the sandbox. If no tunnel to the host is open, it opens one and closes it when you quit.

## See what your agent did

```
penguinbox dashboard
```

This opens the dashboard in your browser: every sandbox, each turn's timeline of messages, model calls and tool steps, and a replay of what the model was sent at each step. It runs on your computer at `http://127.0.0.1:5173`, or the next free port, and prints the address. It adds your admin key to its requests to the host, so the key never reaches the browser. Ctrl-C stops it.

## Use

```python
from penguinbox import Sandbox

sandbox = Sandbox.create()
sandbox.write_file("/root/hello.py", "print('hello')")
print(sandbox.exec("python /root/hello.py")["stdout"])
sandbox.destroy()
```

`Sandbox.create()` finds your host by itself, because `penguinbox install` saved its address and admin key. The address is `http://127.0.0.1:8000`, reached through an SSH tunnel to the host: run `penguinbox tunnel` in another terminal and leave it open while your code runs. To use another host, pass `api=` and `token=`, or set `SANDBOX_API` and `SANDBOX_ADMIN_KEY`. A saved admin key is only sent to the saved address.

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
