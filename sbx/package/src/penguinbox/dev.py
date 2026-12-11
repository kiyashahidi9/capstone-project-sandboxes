"""
`penguinbox dev`: run a folder's @agent function on this computer, against a real sandbox on the host
the model is called directly with the keys in secrets.env; history is built from the same events a host would record
(penguinbox.events, the runner's own rules), so what works here works deployed
"""

## IMPORTS ##

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Iterator

from penguinbox import handler, tools
from penguinbox.chat import destroy, start_sandbox
from penguinbox.events import line_event
from penguinbox.history import chat_from_events
from penguinbox.sandbox import Sandbox
from penguinbox.tools import terminal_safe


## CONFIG ##

SECRETS_FILE = "secrets.env"
AGENT_FILE = "agent.py"
AGENT_MODULE = "agent"       # the name agent.py is imported under, so @agent knows the function was decorated there


class SetupError(Exception):
    """The folder can't be run with `penguinbox dev`; the message says why."""


## LOADING THE FOLDER ##

def load_secrets(folder: Path) -> bool:
    """Puts secrets.env's keys into this process's environment only, read as python-dotenv reads it on the host; gives whether the file exists."""
    path = folder / SECRETS_FILE
    if not path.is_file():
        return False
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        setting = secret_setting(line)
        if setting:
            os.environ[setting[0]] = setting[1]
    return True


def secret_setting(line: str) -> tuple[str, str] | None:
    """One `[export ]KEY=value` line as (key, value): quotes removed, a trailing `# comment` after an unquoted value dropped; None for anything else."""
    line = line.strip()
    if line.startswith("export "):
        line = line[len("export "):].lstrip()
    name, separator, value = line.partition("=")
    name, value = name.strip(), value.strip()
    if not separator or not name or name.startswith("#"):
        return None
    if value[:1] in ("'", '"'):
        closing = value.find(value[0], 1)
        return name, value[1:closing] if closing > 0 else value[1:]
    return name, value.split(" #", 1)[0].split("\t#", 1)[0].strip()


def load_agent(folder: Path) -> handler.Handler:
    """Imports the folder's agent.py as a module (so no turn runs) and gives its one @agent function; raises SetupError otherwise."""
    path = folder / AGENT_FILE
    if not path.is_file():
        raise SetupError(f"{folder} has no {AGENT_FILE}: run `penguinbox dev` in a folder from `penguinbox init`, or pass the folder.")

    before = len(handler.registered)
    sys.path.insert(0, str(folder))          # so agent.py can import its neighbours
    spec = importlib.util.spec_from_file_location(AGENT_MODULE, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[AGENT_MODULE] = module
    spec.loader.exec_module(module)          # an import error propagates with its traceback

    marked = handler.registered[before:]
    found = [handle for module_name, handle in marked if module_name == AGENT_MODULE]
    if not found and marked:
        raise SetupError(
            f"{path} gets its @agent function from {marked[0][0]}; put @agent on a function in {AGENT_FILE} itself, "
            "because that file is what runs when deployed."
        )
    if not found:
        raise SetupError(f"{path} has no function marked with @agent.")
    if len(found) > 1:
        raise SetupError(f"{path} has {len(found)} functions marked with @agent; keep one.")
    return found[0]


## ONE TURN ##

class Turn:
    """One message's run of `handle`, as the events the host would store for it."""

    def __init__(self, message: str):
        self.events: list[dict] = [event("user_message", text=message)]
        self.partial = ""

    def write(self, text: str) -> None:
        """Takes printed text; each finished line is stored as the runner would (\\r and \\r\\n end lines too, as in its text-mode pipe)."""
        self.partial += text.replace("\r\n", "\n").replace("\r", "\n")
        *lines, self.partial = self.partial.split("\n")
        for line in lines:
            self.add_line(line)

    def add_line(self, line: str) -> None:
        """Stores one line of the agent's output under the contract's rules."""
        stored = line_event(line)
        if stored is not None:
            kind, data = stored
            self.events.append(event(kind, **data))

    def finish(self) -> None:
        """Stores a last line that wasn't ended with a newline."""
        if self.partial:
            self.add_line(self.partial)
        self.partial = ""


def event(kind: str, **data) -> dict:
    """An event in the shape chat_from_events reads."""
    return {"type": kind, "data": data}


def step_line(step: dict) -> str:
    """A step from sandbox.tools() as the JSON line it prints on the host."""
    return json.dumps(step, default=str)


class Tee:
    """Stdout that hands everything written to a Turn and shows it without terminal control codes."""

    def __init__(self, stream, turn: Turn):
        self._stream = stream
        self._turn = turn

    def write(self, text: str) -> int:
        """Gives the raw text to the turn and writes the terminal-safe text to the real stdout."""
        self._turn.write(text)
        self._stream.write(terminal_safe(text))
        return len(text)

    def __getattr__(self, name: str):
        """Everything else (flush, isatty, ...) is the real stdout's."""
        return getattr(self._stream, name)


@contextlib.contextmanager
def recording(turn: Turn) -> Iterator[None]:
    """While inside, prints and sandbox.tools() steps go into `turn` as well as where they normally go."""
    real_stdout = sys.stdout
    sys.stdout = Tee(real_stdout, turn)
    tools.step_sink = lambda step: turn.add_line(step_line(step))
    try:
        yield
    finally:
        sys.stdout = real_stdout
        tools.step_sink = None
        turn.finish()


def run_turn(handle: handler.Handler, message: str, history: list[dict], sandbox: Sandbox) -> list[dict]:
    """Calls `handle` once and shows its outcome; gives the events a host would have recorded for the turn."""
    turn = Turn(message)
    try:
        with recording(turn):
            result = handle(message, history, sandbox)
    except (Exception, SystemExit):          # as on the host, sys.exit() in handle fails the turn, not the session
        print(terminal_safe(traceback.format_exc()), file=sys.stderr, end="")
        return turn.events

    show_outcome(result, turn)
    return turn.events


def show_outcome(result: object, turn: Turn) -> None:
    """Shows what `handle` returned and stores it as the line the host's @agent would print for it."""
    if isinstance(result, handler.Question):
        print(f"[waiting on you] {terminal_safe(result.text)}")
        turn.add_line(json.dumps({"type": "question", "text": result.text}))
    elif isinstance(result, str) and result.strip():
        print(terminal_safe(result))
        turn.add_line(json.dumps({"type": "agent_output", "text": result}))
    elif result is not None and not isinstance(result, str):
        print(f"@agent function returned {type(result).__name__}; return text, ask(...), or None", file=sys.stderr)


## THE LOOP ##

def run(handle: handler.Handler, token: str, api: str) -> bool:
    """Starts a sandbox on the host at `api`, runs `handle` for each typed line, then destroys it; gives whether it was destroyed."""
    sandbox = start_sandbox(token, api)
    if sandbox is None:
        return False
    try:
        chat(handle, sandbox)
    finally:
        destroyed = destroy(sandbox)
    return destroyed


def chat(handle: handler.Handler, sandbox: Sandbox) -> None:
    """Runs `handle` for each typed line, with the history a deployed agent would get, until /quit, Ctrl-D or Ctrl-C."""
    events: list[dict] = []
    try:
        while (text := input("> ").strip()) != "/quit":
            if text:
                events += run_turn(handle, text, chat_from_events(events), sandbox)
    except (KeyboardInterrupt, EOFError):
        print()
