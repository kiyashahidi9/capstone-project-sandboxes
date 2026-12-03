"""Work the server does on its own, outside any request: at startup, every hour, and at shutdown."""

from __future__ import annotations

import logging
import os
import threading

import host_manager
import locks
import downloads
import uploads
from api import db, lifecycle
from api.models import SandboxRow, SandboxState, UploadStatus

logger = logging.getLogger(__name__)

DELETE_AFTER_ENV = "DELETE_PAUSED_AFTER_DAYS"   # in .env; blank (the default) never deletes anything
SECONDS_PER_DAY = 24 * 60 * 60
CLEANUP_INTERVAL_SECONDS = 60 * 60               # how often to look for forgotten sandboxes


# ---------------------------------------------------------------------------
# Startup, step 1: a pause or resume a crash cut off
# ---------------------------------------------------------------------------

def recover_interrupted_changes() -> None:
    """On startup, settles every sandbox a crash left in the middle of a pause or resume."""
    for row in db.list_live_sandboxes():
        if row.state == SandboxState.PAUSING:
            lifecycle.settle_pausing(row.id)
        elif row.state == SandboxState.RESUMING:
            lifecycle.settle_resuming(row.id)


# ---------------------------------------------------------------------------
# Startup, step 2: sandboxes a crash or a dead VM left behind (2a)
#
# Runs after recover_interrupted_changes(), so every live row is starting,
# running or paused, never half-way through a pause or resume.
# ---------------------------------------------------------------------------

def bucket_can_restore(sandbox_id: str) -> bool:
    """Checks whether the bucket can still restore the sandbox; an unreachable bucket counts as yes."""
    try:
        return downloads.has_complete_copy(sandbox_id)
    except Exception:
        logger.exception("couldn't check the bucket for %s; keeping it", sandbox_id)
        return True


def is_gone(row: SandboxRow) -> bool:
    """Checks whether a live sandbox can no longer be used, so it should be destroyed."""
    if row.state == SandboxState.STARTING:
        return True   # a crash cut off the create, so nobody was ever given this ID
    if row.state == SandboxState.PAUSED:
        # no VM on purpose: it's lost only if neither the host nor the bucket has a whole snapshot
        return not lifecycle.snapshot_is_complete(row.id) and not bucket_can_restore(row.id)
    return not host_manager.is_sandbox_running(row.id)


def destroy_gone_sandboxes() -> None:
    """Destroys every sandbox the database calls live but that can no longer be used."""
    for row in db.list_live_sandboxes():
        if is_gone(row):
            logger.warning("lost sandbox %s: it was %s, but its VM or snapshot is gone", row.id, row.state.value)
            lifecycle.run_logging_failure(lifecycle.tear_down, row.id)


def destroy_untracked_sandboxes() -> None:
    """Removes every sandbox left on the host that no live row keeps track of."""
    live_ids = {row.id for row in db.list_live_sandboxes()}
    for sandbox_id in host_manager.list_host_sandboxes():
        if sandbox_id not in live_ids:
            lifecycle.run_logging_failure(host_manager.destroy_sandbox, sandbox_id)


def clean_up_after_restart() -> None:
    """On startup, destroys sandboxes whose VM or snapshot is gone, then leftovers nothing tracks."""
    destroy_gone_sandboxes()
    destroy_untracked_sandboxes()


# ---------------------------------------------------------------------------
# Startup, step 3: bucket copies a shutdown or failure left incomplete
# ---------------------------------------------------------------------------

def needs_upload(row: SandboxRow) -> bool:
    """Checks whether a sandbox is paused but its bucket copy isn't complete (cut off, failed, or never made)."""
    return row.state == SandboxState.PAUSED and row.upload_status != UploadStatus.DONE


def restart_unfinished_uploads() -> None:
    """On startup, copies again every paused sandbox whose bucket copy isn't complete."""
    for row in db.list_live_sandboxes():
        if needs_upload(row):
            with locks.lock_for(row.id):   # start_upload expects the lock held, as in pause()
                uploads.start_upload(row.id)


# ---------------------------------------------------------------------------
# Every hour: deleting forgotten sandboxes (6b), off unless DELETE_PAUSED_AFTER_DAYS is set
# ---------------------------------------------------------------------------

def delete_after_days() -> int | None:
    """Gives how many days a sandbox may stay paused before it's deleted, or None when that's turned off."""
    setting = os.environ.get(DELETE_AFTER_ENV, "").strip()
    if not setting:
        return None
    if not setting.isdigit() or int(setting) < 1:
        logger.warning("%s=%r isn't a whole number of days (1 or more); deleting nothing", DELETE_AFTER_ENV, setting)
        return None
    return int(setting)


def is_forgotten(row: SandboxRow, cutoff: int) -> bool:
    """Checks whether a sandbox has stayed paused since before the cutoff time."""
    return row.state == SandboxState.PAUSED and row.paused_at is not None and row.paused_at < cutoff


def delete_forgotten_sandboxes() -> None:
    """Deletes every sandbox paused for longer than the setting allows, with its bucket copies; off by default."""
    days = delete_after_days()
    if days is None:
        return
    cutoff = db.now() - days * SECONDS_PER_DAY
    for row in db.list_live_sandboxes():
        if is_forgotten(row, cutoff):
            logger.warning("deleting %s: paused for more than %d days", row.id, days)
            lifecycle.run_logging_failure(lifecycle.destroy, row.id)


def run_cleanup_until_stopped(stop: threading.Event) -> None:
    """Looks for forgotten sandboxes now, then once an hour, until the server shuts down."""
    while not stop.is_set():
        delete_forgotten_sandboxes()
        stop.wait(CLEANUP_INTERVAL_SECONDS)


# ---------------------------------------------------------------------------
# Shutdown (6c): pause every running sandbox, so it survives the VM stopping.
# Runs inside the server because the locks and running turns only exist here.
# ---------------------------------------------------------------------------

def pause_running_sandboxes() -> None:
    """Saves every running sandbox to a snapshot, logging any that fail and carrying on with the rest."""
    for row in db.list_live_sandboxes():
        if row.state == SandboxState.RUNNING:
            lifecycle.run_logging_failure(lifecycle.pause, row.id)
