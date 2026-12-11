"""
`@agent`: write one function and penguinbox runs it under the agent contract (docs/agent_contract.md)
run as a script on the host, the decorated file does one turn and exits; imported, it does nothing
"""

## IMPORTS ##

from __future__ import annotations

import json
import os
import sys
import traceback
from typing import Callable

from penguinbox.history import chat_from_events
from penguinbox.recording import recording_model_calls
from penguinbox.sandbox import Sandbox


## CONFIG ##

EXIT_FINISHED = 0
EXIT_FAILED = 1

OFF_HOST = (
    "SANDBOX_TOKEN is not set, so this isn't a turn started by penguinbox. "
    "Use `penguinbox dev` to try your agent, or deploy it and send it a message."
)

Handler = Callable[[str, list, Sandbox], object]

# every function @agent marked in an imported file, with the module that applied it, oldest first; `penguinbox dev` finds the agent here
registered: list[tuple[str, Handler]] = []


## ASK ##

class Question:
    """What `ask` returns: returned from the handler, it makes the turn a question."""

    def __init__(self, text: str):
        self.text = text

    def __repr__(self) -> str:
        return f"Question({self.text!r})"


def ask(text: str) -> Question:
    """Return this from your `@agent` function to ask the user a question; the answer is the next message."""
    if not text or not text.strip():
        raise ValueError("ask() needs the question's text")
    return Question(text)


## THE DECORATOR ##

def agent(handle: Handler) -> Handler:
    """
    Marks `handle(message, history, sandbox)` as the agent
    in a file run as a script, it runs one turn right here and exits, so put it last in the file
    imported, it returns `handle` unchanged and notes it in `registered`
    """
    # the module that applies @agent, not handle.__module__: a decorator underneath may wrap handle elsewhere
    applied_in = sys._getframe(1).f_globals.get("__name__")
    if applied_in == "__main__":
        sys.exit(run_turn(handle))
    registered.append((applied_in, handle))
    return handle


## ONE TURN ##

class LineTracker:
    """Stdout that remembers whether the last write ended a line, so the result line never joins a partial one."""

    def __init__(self, stream):
        self._stream = stream
        self.at_line_start = True

    def write(self, text: str) -> int:
        """Writes to the real stdout and notes whether the text ended a line."""
        if text:
            self.at_line_start = text.endswith("\n")
        return self._stream.write(text)

    def __getattr__(self, name: str):
        """Everything else (flush, line_buffering, ...) is the real stdout's."""
        return getattr(self._stream, name)


def run_turn(handle: Handler) -> int:
    """One turn under the agent contract; returns the exit code."""
    sys.stdout.reconfigure(line_buffering=True)
    sys.stdout = LineTracker(sys.stdout)

    if not os.environ.get("SANDBOX_TOKEN"):
        print(OFF_HOST, file=sys.stderr)
        return EXIT_FAILED

    message = sys.stdin.read().strip()
    if not message:
        print("no message on stdin", file=sys.stderr)
        return EXIT_FAILED

    try:
        history = chat_from_events(load_history(os.environ.get("SANDBOX_HISTORY")))
    except json.JSONDecodeError as error:
        print(f"SANDBOX_HISTORY is not valid JSON: {error}", file=sys.stderr)
        return EXIT_FAILED

    try:
        with recording_model_calls():
            result = handle(message, history, Sandbox.from_env())
    except (Exception, SystemExit):   # KeyboardInterrupt still stops the process as usual
        traceback.print_exc()
        return EXIT_FAILED

    return report(result)


def load_history(path: str | None) -> list[dict]:
    """The earlier events from SANDBOX_HISTORY; no path, a missing file or an empty one is no history."""
    if not path or not os.path.exists(path):
        return []

    with open(path, encoding="utf-8") as file:
        text = file.read()

    return json.loads(text) if text.strip() else []


def report(result: object) -> int:
    """Prints what the handler returned as the contract's JSON line; returns the exit code."""
    if not getattr(sys.stdout, "at_line_start", True):
        print()
    if isinstance(result, Question):
        print(json.dumps({"type": "question", "text": result.text}))
    elif isinstance(result, str):
        if result.strip():
            print(json.dumps({"type": "agent_output", "text": result}))
    elif result is not None:
        print(
            f"@agent function returned {type(result).__name__}; return text, ask(...), or None",
            file=sys.stderr,
        )
        return EXIT_FAILED

    sys.stdout.flush()
    return EXIT_FINISHED
