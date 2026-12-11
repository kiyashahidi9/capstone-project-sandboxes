"""
The terminal chat: create a sandbox, send each typed line to the host's agent, show its events, destroy the sandbox on exit
`penguinbox chat` and the repo's client/client.py both run this, so there is one copy of the chat behavior
"""

## IMPORTS ##

from __future__ import annotations

import queue
import threading

import httpx

from penguinbox.sandbox import Sandbox, SandboxError


## CONFIG ##

STDERR_LINES_SHOWN = 5    # how much of a failed agent's stderr to show


## SHOWING EVENTS ##

def show_event(event: dict) -> bool:
    """
    Prints one event for the user
    returns True when the event ends the turn
    """
    kind = event["type"]
    data = event["data"]

    if kind == "agent_output":
        print(data["text"])

    elif kind == "question":
        print(f"[waiting on you] {data['text']}")

    elif kind == "turn_finished":
        print("done")
        return True

    elif kind == "turn_failed":
        print(f"error: {data.get('reason', 'unknown')}")

        stderr_lines = data.get("stderr_tail", "").splitlines()
        for line in stderr_lines[-STDERR_LINES_SHOWN:]:
            print(f"      {line}")
        return True

    elif kind in ("paused", "resumed"):
        print(f"[{kind}]")

    return False


def follow(sandbox: Sandbox, events: queue.Queue[dict | None]) -> None:
    """
    Holds one subscription for the life of the sandbox
    a dropped connection subscribes again from the last seq; the server ending the stream stops it
    """
    last_seq = 0
    while True:
        try:
            for event in sandbox.subscribe(after=last_seq):
                last_seq = event["seq"]
                events.put(event)
        except httpx.TransportError:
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

def run(token: str, api: str | None = None) -> None:
    """
    Starts a sandbox on the host at `api` (resolved as Sandbox does when None)
    sends each message to the agent on the host and shows its progress, until /quit, Ctrl-D or Ctrl-C
    destroys the sandbox on exit
    """
    sandbox = Sandbox.create(api=api, token=token)
    print(f"sandbox {sandbox.id} ready")

    events: queue.Queue[dict | None] = queue.Queue()
    reader = threading.Thread(target=follow, args=(sandbox, events), name="sandbox-events", daemon=True)
    reader.start()

    try:
        while (text := input("> ").strip()) != "/quit":
            if not text:
                continue

            try:
                sandbox.send_message(text)
            except SandboxError as error:
                print(f"error: {error.detail}")
                continue

            wait_for_turn(events)

    except (KeyboardInterrupt, EOFError):
        print()

    finally:
        sandbox.destroy()
        reader.join(timeout=5)
        print(f"sandbox {sandbox.id} destroyed")
