<!-- DRAFT: describes the planned `penguinbox` package and CLI. None of these commands exist yet. -->

# penguinbox quickstart

penguinbox runs your AI agent in your own Google Cloud project. Every agent conversation gets its own sandbox: a small, isolated VM where the agent can install packages, run commands and edit files without touching your machine. The sandbox keeps its files between messages, and it pauses itself when nobody is using it.

You write one Python function. penguinbox handles the rest.

## What you need

- Python 3.11 or newer
- A Google Cloud project with billing turned on
- The [Google Cloud CLI](https://cloud.google.com/sdk/docs/install), logged in (`gcloud auth login`) with your project selected (`gcloud config set project <your-project>`)
- An OpenAI API key

## 1. Install penguinbox

```
pip install penguinbox
```

## 2. Set up your host

```
penguinbox install
```

This creates one VM in your Google Cloud project. Your agent and its sandboxes run on it. It takes several minutes. When it finishes, penguinbox saves the host's address and an admin key on your machine, so later commands find the host on their own.

Nothing runs outside your project. Your code, your keys and your agent's conversations stay there.

## 3. Create an agent

```
penguinbox init my-bot
cd my-bot
```

This creates a working coding agent:

```
my-bot/
  agent.py           # your agent
  requirements.txt   # libraries your agent uses
  secrets.env        # your model API key
  .gitignore         # already ignores secrets.env
```

`agent.py` is one function:

```python
from openai import OpenAI
from penguinbox import agent

client = OpenAI()   # no key in code: it comes from secrets.env (see the agent contract)

SYSTEM = "You are a coding agent. Use the tools to do the work in the sandbox."


@agent
def handle(message, history, sandbox):
    messages = [{"role": "system", "content": SYSTEM}, *history, {"role": "user", "content": message}]
    tools = sandbox.tools()

    while True:
        response = client.chat.completions.create(model="gpt-4.1", messages=messages, tools=tools.schemas)
        reply = response.choices[0].message
        messages.append(reply)
        results = tools.run(reply)   # records the reply and runs its tool calls in the sandbox
        if not results:
            return reply.content
        messages += results
```

Your function gets three things:

| | What it is |
|---|---|
| `message` | What the user just sent, as text |
| `history` | Everything said before, as chat messages, oldest first |
| `sandbox` | The sandbox for this conversation (see [Working in the sandbox](#working-in-the-sandbox)) |

Whatever you return is sent to the user. Anything you `print()` along the way shows up for them too, as it happens.

## 4. Add your API key

Open `secrets.env`, remove the `#` from the `OPENAI_API_KEY` line, and put in your key:

```
OPENAI_API_KEY=sk-...
```

Don't put keys anywhere else in the folder.

## 5. Try it on your machine

```
penguinbox dev
```

```
> make a flask app that says hello, and run it
[run] pip install flask
[write] /root/app.py
[run] python app.py &
Done. The app is running on port 5000 in the sandbox.
>
```

Your agent runs on your machine, so you can add prints and breakpoints as usual. Its commands and files go to a real sandbox on your host. Edit `agent.py` and run `penguinbox dev` again to pick up the change.

`dev` is for trying your code, so these conversations don't appear in the dashboard.

## 6. Deploy it

```
penguinbox deploy
```

This sends your agent folder and `secrets.env` to your host, and the same `agent.py` now runs there instead of on your machine. Close your laptop and it keeps going. When it's deployed:

- **Your API key is never given to the agent.** Model calls go through a proxy on the host that adds the key on the way out, so a buggy or prompt-injected agent can't leak it.
- **The agent is locked down.** It can only reach its own sandbox, and only while it's answering a message.
- **Every step is recorded.** penguinbox records what each model call sent, and `tools.run` records each reply and each command and file change. You can see them in the dashboard and replay a conversation step by step.

Run `penguinbox deploy` again whenever you change your agent or your key.

## 7. Talk to it

From the terminal:

```
penguinbox chat
```

From the dashboard, which also shows each conversation's steps, sandbox state and errors, and replays any turn step by step:

```
penguinbox dashboard
```

It opens in your browser and runs until you press Ctrl-C. It runs on your machine only, and your admin key never reaches the browser.

From your own code. First open a connection to your host in another terminal, and leave it running:

```
penguinbox tunnel
```

Then:

```python
from penguinbox import Sandbox

sandbox = Sandbox.create()
sandbox.send_message("add a /health route to the flask app")
for event in sandbox.subscribe():
    if event["type"] == "agent_output":
        print(event["data"]["text"])
    if event["type"] in ("turn_finished", "turn_failed"):
        break
```

Each `Sandbox` is one conversation. Send it more messages later and the agent picks up where it left off, with the same files.

## Bringing your own agent

If you already have an agent, call it from inside `handle`. You need to change two things, and add one line for recording.

**1. Run commands and files in the sandbox, not on your machine.**

| Before | After |
|---|---|
| `subprocess.run(cmd, shell=True)` | `sandbox.exec(cmd)` |
| `open(path).read()` | `sandbox.read_file(path)` |
| `open(path, "w").write(text)` | `sandbox.write_file(path, text)` |

**2. Create your model client with no key in the code.**

```python
client = OpenAI()        # not OpenAI(api_key="sk-...")
```

penguinbox gives the client its key. On your machine it comes from `secrets.env`; once deployed it goes through the proxy.

**3. Pass each model reply to `tools.run`.** This is what records the reply and its tool calls, so the dashboard and replay can show them. Your own tools go in `extra`, and they're recorded too:

```python
tools = sandbox.tools()
...
results = tools.run(reply, extra={"send_email": send_email})
```

Without this line your agent still works, but the dashboard shows only its output, not its steps, and replay has nothing to show.

For example, an agent that used to be a chat loop:

```python
client = OpenAI(api_key="sk-...")
messages = []
while True:
    messages.append({"role": "user", "content": input("> ")})
    print(run_my_agent(client, messages))
```

becomes:

```python
client = OpenAI()

@agent
def handle(message, history, sandbox):
    return run_my_agent(client, history + [{"role": "user", "content": message}], sandbox.tools())
```

where `run_my_agent` uses `tools.schemas` and calls `tools.run(reply)` after each model call, as in the template.

Your function runs once per message, so don't keep the conversation in a global variable. Use `history`, which penguinbox keeps for you.

## Asking the user a question

Return `ask(...)` and penguinbox waits for the answer. It arrives as the next `message`, with your question in `history`.

```python
from penguinbox import agent, ask

@agent
def handle(message, history, sandbox):
    if "deploy" in message and not history:
        return ask("Which environment: staging or production?")
    ...
```

## Working in the sandbox

The sandbox is a Linux VM with root access, its own filesystem and internet access.

| Call | What it does |
|---|---|
| `sandbox.exec(cmd)` | Runs a shell command and gives back `{"exit_code", "stdout", "stderr"}` |
| `sandbox.read_file(path)` | Gives back a file's contents as text |
| `sandbox.write_file(path, text)` | Creates or replaces a file |
| `sandbox.tools()` | Ready-made `run_command`, `read_file` and `write_file` tools for your model: `.schemas` to send it, `.run(reply)` to run what it asks for |

## Only need a sandbox?

You don't have to use an agent at all. If your agent already runs somewhere else and you only want somewhere safe to run its code, keep `penguinbox tunnel` running and:

```python
from penguinbox import Sandbox

sandbox = Sandbox.create()
sandbox.write_file("/root/test.py", "print('hi')")
print(sandbox.exec("python /root/test.py")["stdout"])
sandbox.destroy()
```

## Limits

- **Python agents only**, for now.
- **OpenAI's chat completions format** for `sandbox.tools()`, `history` and replay. Agents can also call Anthropic through the proxy, but their steps aren't recorded yet.
- **One deployed agent per host.** Deploying another replaces it.
- **30 minutes per message.** A longer reply is stopped and marked as failed.

## Commands

| Command | What it does |
|---|---|
| `penguinbox install` | Sets up the host in your Google Cloud project |
| `penguinbox init <name>` | Creates a new agent folder from the template |
| `penguinbox dev` | Runs your agent on your machine against a real sandbox |
| `penguinbox deploy` | Sends your agent and `secrets.env` to the host and runs it there |
| `penguinbox chat` | Talks to your deployed agent from the terminal |
| `penguinbox dashboard` | Opens the dashboard in your browser |
| `penguinbox tunnel` | Keeps a connection to your host open, for using penguinbox from your own code |

`chat`, `dev` and `dashboard` open that connection by themselves when they need it.
