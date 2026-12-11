# penguinbox

Persistent sandboxes for AI agents, on a VM in your own Google Cloud project. Each sandbox is a small, isolated VM where your agent can install packages, run commands and edit files. It keeps its files between messages and pauses itself when nobody is using it.

## 1. Install

```
pip install penguinbox
```

You also need the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install), logged in (`gcloud auth login`) with a project picked (`gcloud config set project <project-id>`, billing on).

## 2. Set up your host

```
penguinbox install
```

This sets up the host VM in that project, which takes about 15–20 minutes and is safe to rerun. It saves the host's address and admin key in `~/.config/penguinbox/config.toml`, readable only by you.

## 3. Create an agent

```
penguinbox init my-bot
```

`my-bot/agent.py` is a working OpenAI agent: an `@agent` function that gets the user's message, the conversation so far and a sandbox, and returns its reply. Put your key in `my-bot/secrets.env`:

```
OPENAI_API_KEY=sk-...
```

Your code never names the key. penguinbox puts it in the environment, where `OpenAI()` reads it: your real key in `penguinbox dev`, and once deployed, a token for the current turn that the host's key proxy swaps for your real key, so the agent never sees it.

## 4. Try it on your computer

```
cd my-bot
penguinbox dev
```

Each line you type is one message, run against a real sandbox with the same `history` your agent gets once deployed. `/quit` deletes the sandbox.

## 5. Deploy it

```
penguinbox deploy
```

This sends the folder and its `secrets.env` to your host and makes it the agent that answers messages. Pass `--cmd "python -m mybot"` if it doesn't start with `python agent.py`. Deploying restarts the host's API, which cuts off a turn in progress. To change a key, edit `secrets.env` and deploy again.

## 6. Talk to it and see what it did

```
penguinbox chat
penguinbox dashboard
```

`chat` starts a sandbox and sends each line you type to your agent; `/quit` deletes the sandbox. `dashboard` shows every sandbox, turn and step in your browser, with a replay of what the model was sent at each step. It adds your admin key on your computer, so the key never reaches the browser. Both open an SSH tunnel to the host when none is open, and close it when they stop.

The agent contract (`sbx/docs/agent_contract.md` in the repository) has the details: what `@agent` gets and returns, the limits, and how to write an agent without it.

## Use sandboxes from your own code

```python
from penguinbox import Sandbox

sandbox = Sandbox.create()
sandbox.write_file("/root/hello.py", "print('hello')")
print(sandbox.exec("python /root/hello.py")["stdout"])
sandbox.destroy()
```

`Sandbox.create()` finds your host by itself, using the address and admin key `penguinbox install` saved. Keep `penguinbox tunnel` running in another terminal while your code runs. To use another host, pass `api=` and `token=`, or set `SANDBOX_API` and `SANDBOX_ADMIN_KEY`; the saved admin key is only sent to the saved address.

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

## License

MIT
