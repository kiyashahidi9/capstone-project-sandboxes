"""Creating, destroying, pausing and resuming sandboxes, keeping the database in step with the host.

Also settles a pause or resume that failed or was cut off by a crash, by checking where
the sandbox really ended up.
"""

from __future__ import annotations

import logging
from typing import Callable

from fastapi import HTTPException

import host_manager
import locks
import downloads
import uploads
from api import db
from api.guards import (
    HTTP_SERVER_ERROR,
    HTTP_SERVICE_UNAVAILABLE,
    NOT_PAUSED,
    NOT_RUNNING,
    PAUSABLE_STATES,
    WAIT_FOR_LOCK_STATES,
    conflict,
    lock_taken_from_agent,
    require_sandbox,
    require_state_in,
)
from api.models import CreateSandboxResponse, EventType, SandboxInfo, SandboxRow, SandboxState

logger = logging.getLogger(__name__)

NO_SLOTS = "No sandbox slots available"
START_FAILED = "Sandbox failed to start"
PAUSE_FAILED = "Sandbox failed to pause"
RESUME_FAILED = "Sandbox failed to resume"


def run_logging_failure(step: Callable[[str], object], sandbox_id: str) -> None:
    """Runs one step on a sandbox, logging a failure instead of stopping the steps for the other sandboxes."""
    try:
        step(sandbox_id)
    except Exception:
        logger.exception("%s failed for %s; leaving it as it is", step.__name__, sandbox_id)


# ---------------------------------------------------------------------------
# Creating
# ---------------------------------------------------------------------------

def failed_start(sandbox_id: str, status_code: int, detail: str) -> HTTPException:
    """Records a sandbox whose VM never started as destroyed, and builds the error for the client."""
    db.set_state(sandbox_id, SandboxState.DESTROYED)
    return HTTPException(status_code=status_code, detail=detail)


def boot_sandbox(sandbox_id: str) -> host_manager.Sandbox:
    """Starts the VM for a recorded sandbox, or marks it destroyed and answers 503 (host full) or 500."""
    try:
        return host_manager.create_sandbox(sandbox_id)
    except host_manager.NoFreeSlotsError as error:
        raise failed_start(sandbox_id, HTTP_SERVICE_UNAVAILABLE, NO_SLOTS) from error
    except Exception as error:
        raise failed_start(sandbox_id, HTTP_SERVER_ERROR, START_FAILED) from error


def build_create_response(sandbox_id: str, boot_seconds: float) -> CreateSandboxResponse:
    """Describes a freshly booted sandbox to the client, including its boot time."""
    row = db.get_sandbox(sandbox_id)
    if row is None:
        raise RuntimeError(f"sandbox {sandbox_id} disappeared after boot")
    info = SandboxInfo.from_row(row)
    return CreateSandboxResponse(**info.model_dump(), boot_seconds=boot_seconds)


# ---------------------------------------------------------------------------
# Destroying
# ---------------------------------------------------------------------------

def is_destroyed(row: SandboxRow) -> bool:
    """Checks whether a sandbox has already been torn down."""
    return row.state == SandboxState.DESTROYED


def tear_down(sandbox_id: str) -> None:
    """Removes a sandbox from the host, then records it as destroyed."""
    uploads.stop_upload(sandbox_id)   # its snapshot files are about to be deleted
    host_manager.destroy_sandbox(sandbox_id)
    db.set_state(sandbox_id, SandboxState.DESTROYED)
    run_logging_failure(uploads.delete_bucket_copies, sandbox_id)   # last: an unreachable bucket can't block a delete


def destroy(sandbox_id: str) -> None:
    """Shuts a sandbox down for good from any state, waiting for a pause or resume to finish first."""
    if is_destroyed(require_sandbox(sandbox_id)):
        return
    with lock_taken_from_agent(sandbox_id):
        if not is_destroyed(require_sandbox(sandbox_id)):
            tear_down(sandbox_id)


# ---------------------------------------------------------------------------
# Pausing
# ---------------------------------------------------------------------------

def pause(sandbox_id: str) -> SandboxRow:
    """Saves a running sandbox to a snapshot, cutting off the agent's turn; answers 409 unless it's running."""
    require_state_in(require_sandbox(sandbox_id), PAUSABLE_STATES, NOT_RUNNING)
    with lock_taken_from_agent(sandbox_id):
        if not db.transition(sandbox_id, [SandboxState.RUNNING], SandboxState.PAUSING):
            raise conflict(NOT_RUNNING)
        save_snapshot(sandbox_id)
        uploads.start_upload(sandbox_id)   # still under the lock, so no resume can start the VM before the upload is known
    return require_sandbox(sandbox_id)


def save_snapshot(sandbox_id: str) -> None:
    """Writes the VM to snapshot files; if that fails, records where it really ended up and answers 500."""
    try:
        host_manager.pause_sandbox(sandbox_id)
    except Exception as error:
        settle_pausing(sandbox_id)
        raise HTTPException(status_code=HTTP_SERVER_ERROR, detail=PAUSE_FAILED) from error
    mark_paused(sandbox_id)


def mark_paused(sandbox_id: str) -> None:
    """Records a pausing sandbox as paused, with where its snapshot is and when it paused."""
    paused_at: int = db.now()
    moved: bool = db.transition(
        sandbox_id, [SandboxState.PAUSING], SandboxState.PAUSED,
        snapshot_dir=host_manager.snapshot_dir(sandbox_id), paused_at=paused_at,
    )
    if moved:
        db.append_event(sandbox_id, EventType.PAUSED, {"paused_at": paused_at})


# ---------------------------------------------------------------------------
# Resuming
# ---------------------------------------------------------------------------

def resume(sandbox_id: str) -> SandboxRow:
    """Brings a paused sandbox back, waiting for a pause still under way; answers 409 unless it's paused."""
    require_state_in(require_sandbox(sandbox_id), WAIT_FOR_LOCK_STATES, NOT_PAUSED)
    with locks.lock_for(sandbox_id):
        resume_locked(sandbox_id)
    return require_sandbox(sandbox_id)


def ensure_running(sandbox_id: str) -> None:
    """Gets a sandbox ready for a command, resuming it first if it's paused; answers 404 or 409 if it can't."""
    row = require_sandbox(sandbox_id)
    if row.state == SandboxState.RUNNING:
        return
    require_state_in(row, WAIT_FOR_LOCK_STATES, NOT_RUNNING)
    with locks.lock_for(sandbox_id):
        resume_if_paused(sandbox_id)


def resume_if_paused(sandbox_id: str) -> None:
    """Brings a paused sandbox back if needed, or answers 409 if it can't take commands; caller holds the lock."""
    state = require_sandbox(sandbox_id).state
    if state == SandboxState.PAUSED:
        resume_locked(sandbox_id)
    elif state != SandboxState.RUNNING:
        raise conflict(NOT_RUNNING)


def resume_locked(sandbox_id: str) -> None:
    """Restarts a paused sandbox from its snapshot, answering 409 or 500 if it can't; caller holds the lock."""
    if not db.transition(sandbox_id, [SandboxState.PAUSED], SandboxState.RESUMING):
        raise conflict(NOT_PAUSED)
    uploads.stop_upload(sandbox_id)   # the resumed VM writes to rootfs.ext4, so no upload may still be reading it
    try:
        restore_if_missing(sandbox_id)
        host_manager.resume_sandbox(sandbox_id)
    except Exception as error:
        settle_resuming(sandbox_id)
        raise HTTPException(status_code=HTTP_SERVER_ERROR, detail=RESUME_FAILED) from error
    mark_resumed(sandbox_id)


def restore_if_missing(sandbox_id: str) -> None:
    """Fetches the snapshot from the bucket when the local copy is gone or broken, so resume can still go on."""
    if not snapshot_is_complete(sandbox_id):
        downloads.restore_from_bucket(sandbox_id)


def mark_resumed(sandbox_id: str) -> None:
    """Records a resuming sandbox as running again, clearing its snapshot details."""
    moved: bool = db.transition(
        sandbox_id, [SandboxState.RESUMING], SandboxState.RUNNING,
        snapshot_dir=None, paused_at=None,
    )
    if moved:
        db.append_event(sandbox_id, EventType.RESUMED, {})


# ---------------------------------------------------------------------------
# Settling a pause or resume that failed or was cut off by a crash
# ---------------------------------------------------------------------------

def vm_answers(sandbox_id: str) -> bool:
    """Checks the VM's process is alive and the program inside it replies."""
    return host_manager.is_sandbox_running(sandbox_id) and host_manager.sandbox_manager_is_healthy(sandbox_id)


def snapshot_is_complete(sandbox_id: str) -> bool:
    """Checks every file needed to resume is there, with the memory file at full size."""
    try:
        host_manager.require_resumable_files(sandbox_id)
        host_manager.check_snapshot_files(sandbox_id)
    except (FileNotFoundError, RuntimeError):
        return False
    return True


def try_unfreeze(sandbox_id: str) -> None:
    """Restarts a frozen VM's CPUs if its Firecracker is still there; does nothing otherwise."""
    try:
        with host_manager.firecracker_client(sandbox_id) as client:
            host_manager.unfreeze_vm(client)
    except Exception:
        pass


def settle_pausing(sandbox_id: str) -> None:
    """Records where an unfinished pause really left a sandbox: running, paused, or gone."""
    if host_manager.is_sandbox_running(sandbox_id):
        try_unfreeze(sandbox_id)       # a pause can stop between freezing the VM and saving it
        if vm_answers(sandbox_id):
            db.transition(sandbox_id, [SandboxState.PAUSING], SandboxState.RUNNING)
            return
        host_manager.kill_firecracker(sandbox_id)   # alive but stuck: let the snapshot decide
    if snapshot_is_complete(sandbox_id):
        mark_paused(sandbox_id)
        return
    tear_down(sandbox_id)


def settle_resuming(sandbox_id: str) -> None:
    """Records where an unfinished resume really left a sandbox: running, or still paused."""
    if vm_answers(sandbox_id):
        mark_resumed(sandbox_id)
        return
    host_manager.kill_firecracker(sandbox_id)   # half-loaded VM; snap/ stays, so a later resume can retry
    db.transition(sandbox_id, [SandboxState.RESUMING], SandboxState.PAUSED)
