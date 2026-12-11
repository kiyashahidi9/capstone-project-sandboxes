"""
The `penguinbox` command
`penguinbox install` sets up the host in your gcloud project; `penguinbox init <name>` makes a folder holding a working agent;
`penguinbox tunnel` keeps a tunnel to the host open; `penguinbox deploy [folder]` makes an agent folder the host's agent;
`penguinbox chat` talks to that agent from the terminal; `penguinbox dev [folder]` runs a folder's agent here against a real sandbox;
`penguinbox dashboard` serves the dashboard from this package
"""

## IMPORTS ##

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import traceback
from importlib import resources
from importlib.metadata import version
from pathlib import Path

import httpx

from penguinbox import chat, config, dashboard, dev
from penguinbox.connect import HostConnectionError, host_connection, stopping_on_termination
from penguinbox.sandbox import SandboxError
from penguinbox.tools import terminal_safe


## CONFIG ##

EXIT_OK = 0
EXIT_FAILED = 1

# file written into the new folder -> template it comes from; a template named .gitignore would hide files from the build
TEMPLATE_FILES = {
    "agent.py": "agent.py",
    "requirements.txt": "requirements.txt",
    "secrets.env": "secrets.env",
    ".gitignore": "gitignore",
}

# install.sh's defaults and where it keeps the host's .env; the installer reads VM_NAME and ZONE the same way
DEFAULT_VM = "sbx-node-1"
DEFAULT_ZONE = "us-east1-b"
VM_USER = "sbx"
HOST_ENV_FILE = "/home/sbx/capstone-project-sandboxes/.env"
DEFAULT_AGENT_COMMAND = "python agent.py"
NO_HOST = "No host is set up on this computer: run `penguinbox install` first."
# setup_agents.sh's rules for an agent, checked here too so a bad folder or command fails before the install, not after;
# the folder name also goes unquoted into a remote sudo command, so this rule keeps it from running anything
AGENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
AGENT_PYTHON = ("python", "python3")


## THE COMMAND ##

def main(argv: list[str] | None = None) -> int:
    """Runs one `penguinbox` subcommand and returns its exit code."""
    args = build_parser().parse_args(argv)
    return args.run(args)


def build_parser() -> argparse.ArgumentParser:
    """The `penguinbox` command line and its subcommands."""
    parser = argparse.ArgumentParser(prog="penguinbox", description="Persistent sandboxes for AI agents, in your own Google Cloud project.")
    commands = parser.add_subparsers(title="commands", metavar="<command>", required=True)

    install = commands.add_parser("install", help="set up the host in your current gcloud project")
    install.set_defaults(run=run_install)

    dashboard_command = commands.add_parser("dashboard", help="open the dashboard: sandboxes, turns, timelines and replays")
    dashboard_command.set_defaults(run=run_dashboard)

    dev_command = commands.add_parser("dev", help="run a folder's agent on this computer against a real sandbox")
    dev_command.add_argument("folder", nargs="?", default=".", help="the agent's folder (default: this one)")
    dev_command.set_defaults(run=run_dev)

    chat_command = commands.add_parser("chat", help="talk to the host's agent from this terminal")
    chat_command.set_defaults(run=run_chat)

    tunnel = commands.add_parser("tunnel", help="keep a tunnel to the host open until Ctrl-C")
    tunnel.set_defaults(run=run_tunnel)

    deploy = commands.add_parser("deploy", help="make an agent folder (and its secrets.env) the host's agent")
    deploy.add_argument("folder", nargs="?", default=".", help="the agent's folder (default: this one)")
    deploy.add_argument("--cmd", help='how to start it from inside its folder (default: "python agent.py")')
    deploy.set_defaults(run=run_deploy)

    init = commands.add_parser("init", help="create a folder holding a working agent")
    init.add_argument("name", type=folder_name, help="the folder to create")
    init.set_defaults(run=run_init)

    return parser


## INSTALL ##

def run_install(args: argparse.Namespace) -> int:
    """`penguinbox install`: runs the bundled installer for this version's tag, then saves the host's settings."""
    code = run_installer(package_tag())
    if code != 0:
        return code

    vm = os.environ.get("VM_NAME") or DEFAULT_VM
    zone = os.environ.get("ZONE") or DEFAULT_ZONE
    try:
        project = gcloud_output(["config", "get-value", "project"])
        admin_key = host_admin_key(vm, zone)
        config.save({"api": config.DEFAULT_API, "admin_key": admin_key, "vm": vm, "zone": zone, "project": project})
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        print(f"The host is set up, but its settings couldn't be saved: {failure_text(error)}", file=sys.stderr)
        return EXIT_FAILED

    print(f"\nSaved the host's address and admin key in {config.config_file()} (only you can read it).")
    print("Next: create an agent with   penguinbox init my-bot")
    return EXIT_OK


def package_tag() -> str:
    """The git tag of this package's version, which the host installs."""
    return f"v{version('penguinbox')}"


def run_installer(tag: str, *options: str, env: dict[str, str] | None = None) -> int:
    """Runs the bundled install.sh for `tag` with this terminal attached, so its questions and progress show; gives its exit code."""
    with resources.as_file(resources.files("penguinbox") / "install.sh") as installer:
        return subprocess.call(["bash", str(installer), "--tag", tag, *options], env=env)


def gcloud_output(arguments: list[str]) -> str:
    """What one gcloud command prints, stripped; raises if it fails."""
    result = subprocess.run(["gcloud", *arguments], capture_output=True, text=True, check=True)
    return result.stdout.strip()


def host_admin_key(vm: str, zone: str) -> str:
    """The admin key in the host's .env, read over SSH so it never appears on a command line or in a log."""
    command = f"sudo grep '^SANDBOX_ADMIN_KEY=' {HOST_ENV_FILE}"
    line = gcloud_output(["compute", "ssh", f"{VM_USER}@{vm}", f"--zone={zone}", "--quiet", f"--command={command}"])
    key = line.partition("=")[2].strip()
    if not key:
        raise ValueError(f"no SANDBOX_ADMIN_KEY in {HOST_ENV_FILE} on {vm}")
    return key


def failure_text(error: Exception) -> str:
    """One line saying why a step failed: gcloud's own error when it has one."""
    if isinstance(error, subprocess.CalledProcessError) and error.stderr:
        return error.stderr.strip().splitlines()[-1]
    if isinstance(error, OSError) and error.strerror:
        return f"{error.strerror}: {error.filename}" if error.filename else error.strerror
    return str(error)


## DEPLOY ##

def run_deploy(args: argparse.Namespace) -> int:
    """`penguinbox deploy [folder] [--cmd ...]`: installs the folder on the saved host, with its secrets.env, as the agent that answers messages."""
    saved = config.load()
    folder = Path(args.folder).resolve()
    problem = deploy_problem(saved, folder, args.cmd)
    if problem:
        print(problem, file=sys.stderr)
        return EXIT_FAILED
    has_secrets = warn_if_no_secrets(folder)

    command = args.cmd or DEFAULT_AGENT_COMMAND
    code = run_installer(package_tag(), "--agent", str(folder), "--cmd", command, env=saved_host_env(saved))
    if code != 0:
        return code

    print(f"\ndeployed {folder.name}: the next message any client sends runs it.")
    print("Try it with   penguinbox chat")
    if not has_secrets:
        print(f"To give it a key, add {folder.name}/secrets.env and run `penguinbox deploy` again "
              "(not the installer's --update-secrets line above).", file=sys.stderr)
    return EXIT_OK


def warn_if_no_secrets(folder: Path) -> bool:
    """Whether the folder has a secrets.env; warns that model calls will be refused when it doesn't."""
    if (folder / "secrets.env").is_file():
        return True
    print(f"warning: {folder.name} has no secrets.env, so its model calls will be refused.", file=sys.stderr)
    return False


def deploy_problem(saved: dict[str, str], folder: Path, command: str | None) -> str | None:
    """Why the folder can't be deployed (no saved host, no folder, nothing to start), or None if it can."""
    if not saved.get("api"):
        return NO_HOST
    if not folder.is_dir():
        return f"{folder} isn't a folder, so there's nothing to deploy."
    if not AGENT_NAME.fullmatch(folder.name):
        return f"The folder's name, {folder.name!r}, must be letters, digits, . _ or - (starting with a letter or digit): rename it and deploy again."
    if command is None and not (folder / "agent.py").is_file():
        return f"{folder.name} has no agent.py: add one, or say how to start your agent with --cmd \"python -m mybot\"."
    return command_problem(folder, command or DEFAULT_AGENT_COMMAND)


def command_problem(folder: Path, command: str) -> str | None:
    """Why the host would refuse to start the agent with `command` (not python, or a .py file not in the folder), or None."""
    words = command.split()
    if not words or words[0] not in AGENT_PYTHON:
        return f"--cmd must start with python or python3 (only Python agents for now): {command!r}"
    missing = [word for word in words[1:] if word.endswith(".py") and not (folder / word).is_file()]
    if missing:
        return f"{missing[0]} isn't in {folder.name}, so --cmd {command!r} can't start it."
    return None


def saved_host_env(saved: dict[str, str]) -> dict[str, str]:
    """The environment for the installer, pointed at the saved VM, zone and project rather than gcloud's current ones."""
    env = dict(os.environ)
    names = {"vm": "VM_NAME", "zone": "ZONE", "project": "CLOUDSDK_CORE_PROJECT"}
    env.update({variable: saved[field] for field, variable in names.items() if saved.get(field)})
    return env


## CHAT ##

def run_chat(args: argparse.Namespace) -> int:
    """`penguinbox chat`: connects to the saved host (opening a tunnel if needed) and runs the terminal chat with the saved key."""
    return run_with_host(lambda admin_key, api: chat.run(token=admin_key, api=api))


def run_with_host(session, tunnel_env: dict[str, str] | None = None) -> int:
    """
    Runs session(admin_key, api) connected to the saved host, opening a tunnel if needed; gives the exit code
    a closed terminal or a kill still ends the session's sandbox, even when the tunnel was already open;
    errors are one line, not a traceback
    """
    admin_key = config.load().get("admin_key")
    if not admin_key:
        print(NO_HOST, file=sys.stderr)
        return EXIT_FAILED
    try:
        with stopping_on_termination(), host_connection(tunnel_env) as connection:
            finished = session(admin_key, connection.api)
    except KeyboardInterrupt:
        print()
        return EXIT_OK
    except HostConnectionError as error:
        print(error, file=sys.stderr)
        return EXIT_FAILED
    except SandboxError as error:
        print(f"error: {terminal_safe(error.detail)}", file=sys.stderr)
        return EXIT_FAILED
    except httpx.HTTPError as error:
        print(f"error: couldn't reach the host ({type(error).__name__})", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK if finished else EXIT_FAILED


## DASHBOARD ##

def run_dashboard(args: argparse.Namespace) -> int:
    """`penguinbox dashboard`: serves the packaged dashboard on 127.0.0.1, forwarding /api to the saved host, until Ctrl-C."""
    if not config.load().get("admin_key"):
        print(NO_HOST, file=sys.stderr)
        return EXIT_FAILED
    root = dashboard.built_files()
    if root is None:
        print("This penguinbox build has no dashboard.", file=sys.stderr)
        return EXIT_FAILED
    try:
        server = dashboard.bind(root)
    except dashboard.DashboardError as error:
        print(error, file=sys.stderr)
        return EXIT_FAILED

    try:
        return run_with_host(lambda admin_key, api: dashboard.serve(server, api, admin_key))
    finally:
        server.server_close()           # also when the host couldn't be reached


## DEV ##

def run_dev(args: argparse.Namespace) -> int:
    """`penguinbox dev [folder]`: loads the folder's keys and @agent function, then runs it here against a real sandbox."""
    folder = Path(args.folder).resolve()
    if not config.load().get("admin_key"):
        print(NO_HOST, file=sys.stderr)
        return EXIT_FAILED
    if not (folder / dev.AGENT_FILE).is_file():
        print(f"{folder} has no {dev.AGENT_FILE}: run `penguinbox dev` in a folder from `penguinbox init`, or pass the folder.", file=sys.stderr)
        return EXIT_FAILED

    environment_without_secrets = dict(os.environ)       # for the tunnel: secrets.env values never leave this process
    if not dev.load_secrets(folder):
        print(f"warning: {folder.name} has no secrets.env, so model calls will fail until you add your key there.", file=sys.stderr)

    try:
        handle = dev.load_agent(folder)
    except dev.SetupError as error:
        print(error, file=sys.stderr)
        return EXIT_FAILED
    except Exception:
        print(terminal_safe(traceback.format_exc()), file=sys.stderr, end="")
        return EXIT_FAILED

    return run_with_host(lambda admin_key, api: dev.run(handle, token=admin_key, api=api), tunnel_env=environment_without_secrets)


## TUNNEL ##

def run_tunnel(args: argparse.Namespace) -> int:
    """`penguinbox tunnel`: opens a tunnel to the host and keeps it open until Ctrl-C; does nothing if the API already answers."""
    try:
        with host_connection() as connection:
            if not connection.started:
                print(f"The host's API already answers at {connection.api}, so no second tunnel is needed.")
                return EXIT_OK
            print(f"Tunnel open: the host's API is at {connection.api}", flush=True)
            print("Use it from your own code with   from penguinbox import Sandbox; Sandbox.create()")
            print("Press Ctrl-C to close the tunnel.", flush=True)
            connection.wait()
    except KeyboardInterrupt:
        print("\nTunnel closed.")
        return EXIT_OK
    except HostConnectionError as error:
        print(error, file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


## INIT ##

def run_init(args: argparse.Namespace) -> int:
    """`penguinbox init <name>`: writes the agent template into a new or empty folder, then prints the next steps."""
    folder = args.name
    problem = unusable_folder(folder)
    if problem:
        print(problem, file=sys.stderr)
        return EXIT_FAILED

    try:
        write_templates(folder)
    except OSError as error:
        print(f"can't create {folder}: {error.strerror or error}. Nothing was written.", file=sys.stderr)
        return EXIT_FAILED

    print(next_steps(folder))
    return EXIT_OK


def folder_name(text: str) -> Path:
    """The folder named on the command line; a blank name is a usage error, not the current folder."""
    if not text.strip():
        raise argparse.ArgumentTypeError("the name can't be blank")
    return Path(text)


def unusable_folder(folder: Path) -> str | None:
    """Why the agent can't be written into `folder` (a file, a link to nothing, or a folder with something in it), or None if it can."""
    if folder.is_dir():
        if any(folder.iterdir()):
            return f"{folder} already exists and isn't empty; pick another name, or empty it first. Nothing was written."
        return None
    if folder.exists() or folder.is_symlink():
        return f"{folder} already exists and isn't a folder; pick another name. Nothing was written."
    return None


def write_templates(folder: Path) -> None:
    """Creates `folder` if needed and writes the four template files into it."""
    folder.mkdir(parents=True, exist_ok=True)
    templates = resources.files("penguinbox") / "templates"
    for written, template in TEMPLATE_FILES.items():
        (folder / written).write_text((templates / template).read_text(encoding="utf-8"), encoding="utf-8")


def next_steps(folder: Path) -> str:
    """What to do after `init`: add the key, then try the agent."""
    return (
        f"Created {folder}/ with agent.py, requirements.txt, secrets.env and .gitignore.\n"
        "\n"
        "Next:\n"
        f"  1. Add your OpenAI key to {folder / 'secrets.env'}\n"
        f"  2. cd {folder} && penguinbox dev"
    )
