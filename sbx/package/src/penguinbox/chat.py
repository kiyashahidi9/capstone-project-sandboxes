"""
The terminal chat: create a sandbox, send each typed line to the host's agent, show its events, destroy the sandbox on exit
`penguinbox chat` and the repo's client/client.py both run this, so there is one copy of the chat behavior
"""

## IMPORTS ##

from __future__ import annotations

import queue
import sys
import threading
import time

import httpx

from penguinbox.sandbox import Sandbox, SandboxError
from penguinbox.tools import terminal_safe


## CONFIG ##

STDERR_LINES_SHOWN = 5    # how much of a failed agent's stderr to show
RECONNECT_SECONDS = 1     # pause before following the events again after a dropped connection
RECONNECT_FOR = 30        # seconds of failed reconnects before the chat says the host is gone
LOST = {"type": "lost", "data": {}}   # put on the queue when the host can't be reached any more


## SHOWING EVENTS ##

def show_event(event: dict) -> bool:
    """
    Prints one event for the user
    returns True when the event ends the turn
    """
    kind = event["type"]
    data = event["data"]

    if kind == "agent_output":
        show(data["text"])

    elif kind == "question":
        show(f"[waiting on you] {data['text']}")

    elif kind == "turn_finished":
        print("done")
        return True

    elif kind == "turn_failed":
        show(f"error: {data.get('reason', 'unknown')}")

        stderr_lines = data.get("stderr_tail", "").splitlines()
        for line in stderr_lines[-STDERR_LINES_SHOWN:]:
            show(f"      {line}")
        return True

    elif kind in ("paused", "resumed"):
        print(f"[{kind}]")

    elif kind == LOST["type"]:
        print("error: lost the connection to the host")
        return True

    return False


def show(text: str) -> None:
    """Prints text that came from the host, without what could make the terminal do something (escape sequences, hidden characters)."""
    print(terminal_safe(text))


def follow(sandbox: Sandbox, events: queue.Queue[dict | None]) -> None:
    """
    Holds one subscription for the life of the sandbox
    a dropped connection subscribes again from the last seq, pausing between tries; after RECONNECT_FOR seconds
    of failures it puts LOST, so the turn ends instead of hanging; the server ending the stream stops it
    """
    last_seq = 0
    failing_since: float | None = None
    while True:
        try:
            for event in sandbox.subscribe(after=last_seq):
                failing_since = None
                last_seq = event["seq"]
                events.put(event)
        except httpx.TransportError:
            failing_since = failing_since or time.monotonic()
            if time.monotonic() - failing_since >= RECONNECT_FOR:
                events.put(LOST)
                return
            time.sleep(RECONNECT_SECONDS)
            continue
        except SandboxError:
            events.put(None)
            return
        else:
            events.put(None)
            return


def wait_for_turn(events: queue.Queue[dict | None]) -> None:
    """Shows events from the open subscription until the turn finishes or fails."""
    while True:
        event = events.get()
        if event is None or show_event(event):
            return


## CHAT LOOP ##

def run(token: str, api: str | None = None) -> bool:
    """
    Starts a sandbox on the host at `api` (resolved as Sandbox does when None), chats until /quit, Ctrl-D or Ctrl-C,
    then destroys it; gives whether the sandbox was destroyed
    """
    sandbox = start_sandbox(token, api)
    if sandbox is None:
        return False

    events: queue.Queue[dict | None] = queue.Queue()
    reader = threading.Thread(target=follow, args=(sandbox, events), name="sandbox-events", daemon=True)
    reader.start()

    try:
        chat_until_quit(sandbox, events)
    finally:
        destroyed = destroy(sandbox)
        reader.join(timeout=5)
    return destroyed


def start_sandbox(token: str, api: str | None) -> Sandbox | None:
    """Creates a sandbox and says it's ready; None if Ctrl-C stopped it starting, after saying one may be left running."""
    try:
        sandbox = Sandbox.create(api=api, token=token)
    except KeyboardInterrupt:
        print("\nstopped while the sandbox was starting; it may still be running on the host", file=sys.stderr)
        return None
    print(f"sandbox {sandbox.id} ready")
    return sandbox


def chat_until_quit(sandbox: Sandbox, events: queue.Queue[dict | None]) -> None:
    """Sends each typed line and shows the turn it starts, until /quit, Ctrl-D or Ctrl-C; a message the host refuses is shown and the chat goes on."""
    try:
        while (text := input("> ").strip()) != "/quit":
            if not text:
                continue

            try:
                sandbox.send_message(text)
            except SandboxError as error:
                show(f"error: {error.detail}")
                continue
            except httpx.HTTPError as error:
                print(f"error: couldn't reach the host ({type(error).__name__})")
                continue

            wait_for_turn(events)

    except (KeyboardInterrupt, EOFError):
        print()


def destroy(sandbox: Sandbox) -> bool:
    """Destroys the sandbox and says so; if the host can't do it, says that instead of raising."""
    try:
        sandbox.destroy()
    except (SandboxError, httpx.HTTPError) as error:
        print(f"couldn't destroy sandbox {sandbox.id}: {terminal_safe(str(error)) or type(error).__name__}", file=sys.stderr)
        return False
    print(f"sandbox {sandbox.id} destroyed")
    return True
