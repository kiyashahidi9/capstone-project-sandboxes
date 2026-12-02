# MCP and public access: decisions, tradeoffs and plan

**Why:** most devs can't hand us their agent loop. Their agent lives in their own pipeline or in a harness like Claude Code. They need a way to connect to PenguinBox where their agent already is.

**Order:** (1) mini MCP server first, (2) static IP + Caddy later.

---

## Decisions

| Decision | Why |
|---|---|
| The SDK is the product; MCP is a thin wrapper over it | [sdk/sandbox.py](sbx/sdk/sandbox.py) already does create / exec / files. MCP lets harnesses use it without importing it |
| Mini MCP = **local stdio** server on the dev's machine | No hosted endpoint, no OAuth, works with Claude Code and Codex today |
| Keep the runner + agent contract | Already built, and it's our best demo of exact pausing. Not extending it further |
| Stay on **GCP only** | Team feedback. Keeps BYOC: everything runs in the client's own GCP project |
| Go public later with **static IP + Caddy on the VM** | Simplest GCP-only HTTPS. The load balancer + managed cert + Cloud Armor is the "production" next step |

---

## Part 1: mini MCP server

### What changes
| Part | Change |
|---|---|
| `sbx/mcp_server/server.py` + `connection.py` (new) | stdio MCP server. Tools: `run_command`, `start_background_command` (dev servers), `read_file`, `write_file`. You create the sandbox once and put its `SANDBOX_ID` in the config. Goes through the existing SSH tunnel with the admin key from `.env`. Errors reach the agent in plain words (e.g. "is the SSH tunnel open?") |
| [control/live.py](sbx/control/live.py) | When the classifier says `UNKNOWN` **and** no runner turn is running (`turn_state` is `idle`), treat the sandbox as `IDLE`. Otherwise MCP sandboxes never pause. The classifier itself doesn't change: it only sees the last 10 minutes of events, so "no events means idle" there would pause long runner turns |
| `exec_command` in [api/main.py](sbx/api/main.py) | Record `tool_started` / `tool_completed` around the command, so a quiet command like `sleep 60` isn't paused mid-call |
| **1b.** `POST /sandboxes/{id}/events` (new route) | Accepts turn started / question / turn finished (admin key, through the tunnel). The classifier and decider already understand these events |
| **1b.** `sbx/mcp_server/hook.py` (new) + `Sandbox.record_turn_event()` in the SDK | Small command that Claude Code hooks call to post those events: `UserPromptSubmit` → turn started, `Notification` → question (waiting on you), `Stop` → turn finished. Never blocks Claude Code if it fails |

**Not architectural:** the MCP server and hooks are just more clients of the same API. The sandbox manager, Firecracker, runner, auth and the key proxy don't change. Runner sandboxes behave exactly as before. The idle rule only applies to sandboxes with no turn events.

### Tradeoffs
- ➕ **Claude Code gets turn-based pauses (1b).** With hooks, we know when a turn starts, when it waits on you and when it ends, like with the runner.
- ➖ **Other MCP clients have no turn visibility.** Without hooks we only see tool calls, so pauses fall back to idle time (no open tool call + quiet VM). That's less deterministic: a model thinking for a while can get paused.
- ➕ **A wrong pause costs speed, not correctness.** Exec and file calls already resume a paused sandbox, so an early pause only makes the next call slower. Background processes are frozen and restored intact. Only outside network connections (long downloads, websockets) may drop.
- ➖ **A crash leaves a turn open.** If Claude Code is killed mid-turn, `Stop` never fires. We'll need a stale-turn timeout (see Later).
- ➖ **The stdio server runs where the agent runs.** Laptop off means that agent stops (the sandbox persists on the VM). Phones can't use stdio MCP.
- ➖ **Tunnel only.** Still needs the SSH tunnel and admin key, so it's fine for our demo but not for outside pipelines.

---

## Part 2: static IP + Caddy (later)

### What changes
| Part | Change |
|---|---|
| `install.sh --public <domain>` | Reserve a static IP, attach it to the VM, open port 443, install Caddy (automatic HTTPS) |
| DNS | Point the domain's A record at the static IP |
| [api/auth.py](sbx/api/auth.py) | Add **per-sandbox keys** for outside agents, next to the admin key and turn tokens |
| Caddy config | Forward **only** the external routes (create, exec, files, events). `/llm/*` (key proxy) and turn-token routes stay on `127.0.0.1` |

**A small but real architectural change.** The components stay the same: sandbox manager, Firecracker, runner, pause logic and key proxy. Two boundaries move:
- **Network boundary:** reachable only through the SSH tunnel → reachable on the internet over HTTPS. Caddy forwards only the external routes; `/llm/*` and the turn-token routes stay on `127.0.0.1`.
- **Auth model:** a third kind of credential (per-sandbox keys) joins the admin key and turn tokens.

This changes who can reach PenguinBox and how it's secured, not how it works inside. In the diagram: Caddy + static IP in front of the VM, with public and local-only routes marked.

### Tradeoffs
- ➕ Phones, pipelines and other servers can reach PenguinBox with a key. Your laptop doesn't need to be on, only the VM.
- ➖ **Security work:** TLS, key handling, rate limits. We must re-check that sandboxes still can't reach the API or the key proxy.
- ➖ **Cost:** ~$3.65/month while the VM runs (the same as the ephemeral IP we pay for now), **~$7.30/month while the VM is stopped**. It's billed to the client's GCP project as a separate Compute Engine line, and **keeps billing when the VM is stopped**. Delete unused IPs.
- ➖ Needs a domain name (Cloud Domains keeps it in GCP).

### Working on the same sandbox from another device
- **Your work lives in the sandbox on the VM**, not on your laptop: files, installed packages, running processes. It keeps running (or stays paused) when your laptop is off.
- **Another laptop:** set up Claude Code with the same MCP config and the same `SANDBOX_ID`, and it picks up the same files and processes. This works over the tunnel today if that laptop has `gcloud`. With Part 2 it only needs the URL and a key.
- **Not carried over:** the conversation itself. That lives in Claude Code on the first device, not in PenguinBox.
- **Phones:** not with stdio MCP, because a phone can't start a local server. That needs remote MCP or a small web client calling the API (see Later).

---

## Later (not now)
- `sandbox.turn()` / `sandbox.waiting()` in the SDK, so pipeline agents can post turn events to the 1b route
- Stale-turn timeout (crash safety)
- A small web page for checking a sandbox from a phone (files, events, run a command)
- Remote MCP, for hosted or mobile agents
- Orchestration tools: push events out (webhooks or Pub/Sub)

---

## Checklist

**Part 1: mini MCP**
- [x] Add the `mcp` package to [pyproject.toml](sbx/pyproject.toml) (2.x: `MCPServer`, formerly `FastMCP`)
- [x] Write `sbx/mcp_server/server.py` (4 tools, `SANDBOX_ID` from config)
- [x] `live.py`: `UNKNOWN` + no runner turn → `IDLE` (+ test)
- [x] Exec route: record `tool_started` / `tool_completed` (+ test)
- [x] 1b: `POST /sandboxes/{id}/events` route for turn started / question / turn finished (+ test; refused with 409 while a runner turn runs)
- [x] 1b: `sbx/mcp_server/hook.py` + example Claude Code hooks config (`UserPromptSubmit`, `Notification`, `Stop`)
- [x] Manual test doc: [Mini MCP manual test - Claude Code and a pipeline agent use a sandbox.md](Mini%20MCP%20manual%20test%20-%20Claude%20Code%20and%20a%20pipeline%20agent%20use%20a%20sandbox.md)
- [ ] **Run that manual test on the VM**
- [x] Short "Use with Claude Code" section in the root README

**Part 2: static IP + Caddy**
- [ ] `install.sh --public <domain>`: static IP, firewall 443, Caddy
- [ ] Caddy forwards only the external routes; `/llm/*` stays local
- [ ] Per-sandbox keys in `auth.py`
- [ ] Check that sandboxes still can't reach the API
- [ ] README: cost note and how to delete the IP
