"""
`penguinbox dev`: run a folder's @agent function on this computer, against a real sandbox on the host
the model is called directly with the keys in secrets.env; history is built from the same events a host would record,
so what works here works deployed
"""

## IMPORTS ##

from __future__ import annotations

import contextlib
import importlib.util
import os
import sys
import traceback
from pathlib import Path
from typing import Iterator

from penguinbox import handler, tools
from penguinbox.chat import destroy, start_sandbox
from penguinbox.history import chat_from_events
from penguinbox.sandbox import Sandbox
from penguinbox.tools import terminal_safe


## CONFIG ##

SECRETS_FILE = "secrets.env"
AGENT_FILE = "agent.py"


class SetupError(Exception):
    """The folder can't be run with `penguinbox dev`; the message says why."""


## LOADING THE FOLDER ##

def load_secrets(folder: Path) -> bool:
    """Puts secrets.env's KEY=value lines into this process's environment only; gives whether the file exists."""
    path = folder / SECRETS_FILE
    if not path.is_file():
        return False
    for line in path.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and name and not name.startswith("#"):
            os.environ[name.strip()] = unquoted(value.strip())
    return True


def unquoted(value: str) -> str:
    """A value without one pair of surrounding quotes, as .env files often write it."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def load_agent(folder: Path) -> handler.Handler:
    """Imports the folder's agent.py as a module (so no turn runs) and gives its one @agent function; raises SetupError otherwise."""
    path = folder / AGENT_FILE
    if not path.is_file():
        raise SetupError(f"{folder} has no {AGENT_FILE}: run `penguinbox dev` in a folder from `penguinbox init`, or pass the folder.")

    before = len(handler.registered)
    sys.path.insert(0, str(folder))          # so agent.py can import its neighbours
    spec = importlib.util.spec_from_file_location("agent", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["agent"] = module
    spec.loader.exec_module(module)          # an import error propagates with its traceback

    found = handler.registered[before:]
    if not found:
        raise SetupError(f"{path} has no function marked with @agent.")
    if len(found) > 1:
        raise SetupError(f"{path} has {len(found)} functions marked with @agent; keep one.")
    return found[0]


## ONE TURN ##

class Turn:
    """One message's run of `handle`: what it printed and the steps sandbox.tools() recorded, as host events."""

    def __init__(self, message: str):
        self.events: list[dict] = [event("user_message", text=message)]
        self.partial = ""

    def write(self, text: str) -> None:
        """Takes printed text: each finished non-blank line becomes agent_output, as the runner stores it."""
        self.partial += text
        *lines, self.partial = self.partial.split("\n")
        self.events += [event("agent_output", text=line) for line in lines if line.strip()]

    def finish(self) -> None:
        """Keeps a last line that wasn't ended with a newline."""
        if self.partial.strip():
            self.events.append(event("agent_output", text=self.partial))
        self.partial = ""


def event(kind: str, **data) -> dict:
    """An event in the shape chat_from_events reads."""
    return {"type": kind, "data": data}


class Tee:
    """Stdout that also hands everything written to a Turn."""

    def __init__(self, stream, turn: Turn):
        self._stream = stream
        self._turn = turn

    def write(self, text: str) -> int:
        """Writes to the real stdout and gives the text to the turn."""
        self._turn.write(text)
        return self._stream.write(text)

    def __getattr__(self, name: str):
        """Everything else (flush, isatty, ...) is the real stdout's."""
        return getattr(self._stream, name)


@contextlib.contextmanager
def recording(turn: Turn) -> Iterator[None]:
    """While inside, prints and sandbox.tools() steps go into `turn` as well as where they normally go."""
    real_stdout = sys.stdout
    sys.stdout = Tee(real_stdout, turn)
    tools.step_sink = lambda step: turn.events.append(event(step["type"], **{k: v for k, v in step.items() if k != "type"}))
    try:
        yield
    finally:
        sys.stdout = real_stdout
        tools.step_sink = None
        turn.finish()


def run_turn(handle: handler.Handler, message: str, history: list[dict], sandbox: Sandbox) -> list[dict]:
    """Calls `handle` once, shows its outcome, and gives the events a host would have recorded for the turn."""
    turn = Turn(message)
    try:
        with recording(turn):
            result = handle(message, history, sandbox)
    except Exception:
        traceback.print_exc()
        return turn.events

    if isinstance(result, handler.Question):
        print(f"[waiting on you] {terminal_safe(result.text)}")
        turn.events.append(event("question", text=result.text))
    elif isinstance(result, str) and result.strip():
        print(terminal_safe(result))
        turn.events.append(event("agent_output", text=result))
    elif result is not None and not isinstance(result, str):
        print(f"@agent function returned {type(result).__name__}; return text, ask(...), or None", file=sys.stderr)
    return turn.events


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
