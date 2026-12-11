# penguinbox

Persistent sandboxes for AI agents, on a VM in your own Google Cloud project. Each sandbox is a small Firecracker VM where an agent can install packages, run commands and edit files. It keeps its files between messages and pauses itself when nobody is using it. A dashboard shows every sandbox, each turn's steps, and what the model was sent at each step. All code lives in `sbx/`: the host's server, and the `penguinbox` package and command line in `sbx/package/`.

## Install the command line

Until penguinbox is on PyPI, build it from this repo. Building needs [Node.js](https://nodejs.org/) 18+ for the dashboard; using it doesn't.

```bash
cd sbx/dashboard && npm ci && npm run build && cd ../..
pip install ./sbx/package
```

## Set up your host

Install the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install), then:

```bash
gcloud auth login
gcloud config set project <your-project-id>   # billing must be on
penguinbox install
```

The VM installs the git tag for the package's version (`v0.1.1`), so that tag must be on GitHub. Setup takes about 15–20 minutes and is safe to rerun. Your admin key is saved in `~/.config/penguinbox/config.toml`, readable only by you.

## Build, try and deploy an agent

```bash
penguinbox init my-bot        # then put your OpenAI key in my-bot/secrets.env
cd my-bot
penguinbox dev                # run it on your computer against a real sandbox
penguinbox deploy             # make it the agent on your host
penguinbox chat               # talk to it
penguinbox dashboard          # see every sandbox, turn and step
```

Model keys stay in `secrets.env`. The agent on the host never sees them, because its model calls go through the host's key proxy. To bring an agent you already have, see [agent_contract.md](sbx/docs/agent_contract.md).

Stop or start the VM with `gcloud compute instances stop|start sbx-node-1 --zone=us-east1-b`; sandboxes come back paused. API logs: `sudo journalctl -u sbx-api -f` on the VM.
