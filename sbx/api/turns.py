"""Agent turns as the API sees them: starting one, and recording events from agents outside the host."""

from __future__ import annotations

import threading

from fastapi import HTTPException

from api import db
from api.guards import HTTP_CONFLICT, conflict, require_sandbox
from api.models import TurnEventRequest, TurnState
from runner import runner

TURN_RUNNING = "A turn is already running"
HOST_TURN_RUNNING = "The agent on the host is in a turn"


def require_turn(sandbox_id: str) -> None:
    """Marks the sandbox as working, or answers 409 if a turn is already running."""
    if not db.claim_turn(sandbox_id):
        raise HTTPException(status_code=HTTP_CONFLICT, detail=TURN_RUNNING)


def refuse_during_host_turn(sandbox_id: str) -> None:
    """Answers 409 while the agent on the host is in a turn (404 if there's no such sandbox)."""
    if require_sandbox(sandbox_id).turn_state == TurnState.WORKING:
        raise conflict(HOST_TURN_RUNNING)


def turn_event_data(request: TurnEventRequest) -> dict:
    """Gives the data saved with a turn event: the text when there is any, otherwise nothing."""
    if request.text:
        return {"text": request.text}
    return {}


def start_turn_in_background(sandbox_id: str) -> None:
    """Runs the agent on the sandbox's new message without making the request wait."""
    # a daemon thread, so a turn in progress doesn't stop the server from shutting down
    thread = threading.Thread(
        target=runner.run_turn,
        args=(sandbox_id,),
        name=f"turn-{sandbox_id}",
        daemon=True,
    )
    thread.start()
