"""Agent turns as the API sees them: claiming one and starting it."""

from __future__ import annotations

import threading

from fastapi import HTTPException

from api import db
from api.guards import HTTP_CONFLICT
from runner import runner

TURN_RUNNING = "A turn is already running"


def require_turn(sandbox_id: str) -> None:
    """Marks the sandbox as working, or answers 409 if a turn is already running."""
    if not db.claim_turn(sandbox_id):
        raise HTTPException(status_code=HTTP_CONFLICT, detail=TURN_RUNNING)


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
