"""Checks that stop a request early, the HTTP answers they give, and the sandbox's lock."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from fastapi import HTTPException

import locks
from api import db
from api.models import SandboxRow, SandboxState
from runner import runner

HTTP_BAD_REQUEST = 400
HTTP_NOT_FOUND = 404
HTTP_CONFLICT = 409
HTTP_SERVER_ERROR = 500
HTTP_BAD_GATEWAY = 502
HTTP_SERVICE_UNAVAILABLE = 503
HTTP_CREATED = 201
HTTP_ACCEPTED = 202

LOCK_RETRY_SECONDS = 1.0          # how often pause and delete cut off a turn that took the lock first

# In these states a pause or resume may be under way, so a request waits for the lock to see how it ends.
# Any other state gets its answer at once, instead of waiting behind a turn that can run for 30 minutes.
WAIT_FOR_LOCK_STATES = (SandboxState.PAUSED, SandboxState.PAUSING, SandboxState.RESUMING)
PAUSABLE_STATES = (SandboxState.RUNNING, SandboxState.PAUSING, SandboxState.RESUMING)

NOT_FOUND = "Sandbox not found"
NOT_RUNNING = "Sandbox is not running"
NOT_PAUSED = "Sandbox is not paused"


def require_sandbox(sandbox_id: str) -> SandboxRow:
    """Finds a sandbox's record, or answers 404 if there is no such sandbox."""
    row = db.get_sandbox(sandbox_id)
    if row is None:
        raise HTTPException(status_code=HTTP_NOT_FOUND, detail=NOT_FOUND)
    return row


def conflict(detail: str) -> HTTPException:
    """Builds the 409 answer for a sandbox in the wrong state for a request."""
    return HTTPException(status_code=HTTP_CONFLICT, detail=detail)


def require_state_in(row: SandboxRow, states: tuple[SandboxState, ...], detail: str) -> None:
    """Answers 409 with the given message unless the sandbox is in one of the given states."""
    if row.state not in states:
        raise conflict(detail)


@contextmanager
def lock_taken_from_agent(sandbox_id: str) -> Iterator[None]:
    """Holds the sandbox's lock (shared with the agent runner, 2e) for a block of code, cutting off the agent's turn to get it."""
    lock = locks.lock_for(sandbox_id)
    runner.stop_turn(sandbox_id)
    while not lock.acquire(timeout=LOCK_RETRY_SECONDS):
        runner.stop_turn(sandbox_id)
    try:
        yield
    finally:
        lock.release()
