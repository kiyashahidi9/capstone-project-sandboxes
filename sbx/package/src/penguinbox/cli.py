"""
The `penguinbox` command
`penguinbox init <name>` makes a folder holding a working agent
"""

## IMPORTS ##

from __future__ import annotations

import argparse
import sys
from importlib import resources
from pathlib import Path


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


## THE COMMAND ##

def main(argv: list[str] | None = None) -> int:
    """Runs one `penguinbox` subcommand and returns its exit code."""
    args = build_parser().parse_args(argv)
    return args.run(args)


def build_parser() -> argparse.ArgumentParser:
    """The `penguinbox` command line and its subcommands."""
    parser = argparse.ArgumentParser(prog="penguinbox", description="Persistent sandboxes for AI agents, in your own Google Cloud project.")
    commands = parser.add_subparsers(title="commands", metavar="<command>", required=True)

    init = commands.add_parser("init", help="create a folder holding a working agent")
    init.add_argument("name", help="the folder to create")
    init.set_defaults(run=run_init)

    return parser


## INIT ##

def run_init(args: argparse.Namespace) -> int:
    """`penguinbox init <name>`: writes the agent template into a new or empty folder, then prints the next steps."""
    folder = Path(args.name)
    problem = unusable_folder(folder)
    if problem:
        print(problem, file=sys.stderr)
        return EXIT_FAILED

    folder.mkdir(parents=True, exist_ok=True)
    templates = resources.files("penguinbox") / "templates"
    for written, template in TEMPLATE_FILES.items():
        (folder / written).write_text((templates / template).read_text(encoding="utf-8"), encoding="utf-8")

    print(next_steps(args.name))
    return EXIT_OK


def unusable_folder(folder: Path) -> str | None:
    """Why the agent can't be written into `folder` (a file, or a folder with something in it), or None if it can."""
    if folder.is_dir():
        if any(folder.iterdir()):
            return f"{folder} already exists and isn't empty; pick another name, or empty it first. Nothing was written."
        return None
    if folder.exists():
        return f"{folder} is a file; pick another name. Nothing was written."
    return None


def next_steps(name: str) -> str:
    """What to do after `init`: add the key, then try the agent."""
    return (
        f"Created {name}/ with agent.py, requirements.txt, secrets.env and .gitignore.\n"
        "\n"
        "Next:\n"
        f"  1. Add your OpenAI key to {name}/secrets.env\n"
        f"  2. cd {name} && penguinbox dev"
    )
