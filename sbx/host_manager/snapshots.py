"""Pausing a sandbox to snapshot files on disk, and resuming it from them exactly where it left off."""

from __future__ import annotations

import os
import shutil

from host_manager import common, config, firecracker_api, guest, paths, process, resources, slots


# --- checks -------------------------------------------------------------------------

def require_running(sandbox_id: str) -> None:
    """Refuses unless the sandbox's VM is running, so a paused sandbox's snapshot is never touched."""
    if not process.is_sandbox_running(sandbox_id):
        raise RuntimeError(f"{sandbox_id} is not running (already paused, or never started)")


def require_stopped(sandbox_id: str) -> None:
    """Refuses if the sandbox's VM is still running (already resumed, or the pause never finished)."""
    if process.is_sandbox_running(sandbox_id):
        raise RuntimeError(f"{sandbox_id} is already running")


def require_snapshot_files_exist(sandbox_id: str) -> None:
    """Raises RuntimeError unless both snapshot files are there."""
    for path in (paths.vmstate_path(sandbox_id), paths.mem_path(sandbox_id)):
        if not os.path.exists(path):
            raise RuntimeError(f"snapshot file missing: {path}")


def require_full_memory_file(sandbox_id: str) -> None:
    """Raises RuntimeError if the memory file is smaller than the VM's RAM, i.e. it was cut short."""
    expected_bytes = config.MEMORY_MIB * config.BYTES_PER_MIB
    actual_bytes = os.path.getsize(paths.mem_path(sandbox_id))
    if actual_bytes < expected_bytes:
        raise RuntimeError(f"mem file is {actual_bytes} bytes, expected {expected_bytes}")


def check_snapshot_files(sandbox_id: str) -> None:
    """Raises RuntimeError unless the snapshot is whole: both files there, and memory at full size."""
    require_snapshot_files_exist(sandbox_id)
    require_full_memory_file(sandbox_id)


def require_resumable_files(sandbox_id: str) -> None:
    """Raises FileNotFoundError unless the snapshot and its matching disk are all there."""
    for path in (paths.vmstate_path(sandbox_id), paths.mem_path(sandbox_id), paths.disk_path(sandbox_id)):
        if not os.path.exists(path):
            raise FileNotFoundError(f"can't resume {sandbox_id}: missing {path}")


# --- pause ---------------------------------------------------------------------------

def reset_snapshot_dir(sandbox_id: str) -> None:
    """Empties snap/, so the check after a pause can only find files from this pause."""
    shutil.rmtree(paths.snapshot_dir(sandbox_id), ignore_errors=True)
    os.makedirs(paths.snapshot_dir(sandbox_id), exist_ok=True)


def save_snapshot_or_unfreeze(client, sandbox_id: str) -> None:
    """Saves a checked snapshot of the frozen VM; if that fails, keeps the VM running instead of losing it."""
    try:
        firecracker_api.create_snapshot(client, sandbox_id)
        check_snapshot_files(sandbox_id)
    except Exception:
        firecracker_api.unfreeze_vm(client)
        raise


def freeze_and_snapshot(sandbox_id: str) -> dict:
    """Freezes the VM and saves it to snap/; gives back how long each of the two took."""
    with firecracker_api.firecracker_client(sandbox_id) as client:
        freeze_s = common.timed(lambda: firecracker_api.freeze_vm(client))
        snapshot_s = common.timed(lambda: save_snapshot_or_unfreeze(client, sandbox_id))
    return {"freeze_s": freeze_s, "snapshot_s": snapshot_s}


def stop_paused_vm(sandbox_id: str) -> None:
    """Ends the snapshotted VM's process, keeping its disk, slot, network and cgroup for resume."""
    process.kill_firecracker(sandbox_id)
    process.remove_socket(sandbox_id)


def pause_sandbox(sandbox_id: str) -> dict:
    """Saves a running sandbox to snapshot files and frees its memory; gives back how long each part took."""
    paths.validate_sandbox_id(sandbox_id)
    require_running(sandbox_id)
    reset_snapshot_dir(sandbox_id)
    timings = {"sync_s": common.timed(lambda: guest.sync_guest_disk(sandbox_id))}
    timings.update(freeze_and_snapshot(sandbox_id))
    timings["kill_s"] = common.timed(lambda: stop_paused_vm(sandbox_id))
    return timings


# --- resume --------------------------------------------------------------------------

def require_resumable(sandbox_id: str) -> int:
    """Refuses unless the sandbox is paused with a whole snapshot; gives back its slot."""
    paths.validate_sandbox_id(sandbox_id)
    require_resumable_files(sandbox_id)
    require_stopped(sandbox_id)
    return slots.require_slot(sandbox_id)


def rebuild_host_side(sandbox_id: str, n: int) -> None:
    """Clears the old socket and makes again the network and cgroup a host reboot may have wiped."""
    process.remove_socket(sandbox_id)
    resources.ensure_network(n)
    resources.ensure_cgroup(sandbox_id)


def restart_from_snapshot(sandbox_id: str, n: int) -> tuple[int, dict]:
    """Starts Firecracker, loads the snapshot and waits for the VM to answer; kills Firecracker if any step fails."""
    try:
        pid, start_s = common.timed_result(lambda: process.start_vm_process(sandbox_id, n))
        load_s = common.timed(lambda: firecracker_api.restore_vm(sandbox_id))
        health_s = common.timed(lambda: guest.wait_for_sandbox_manager(sandbox_id))
    except BaseException:
        process.kill_firecracker(sandbox_id)   # the snapshot stays, so a later resume can retry
        raise
    return pid, {"start_s": start_s, "load_s": load_s, "health_s": health_s}


def resume_sandbox(sandbox_id: str) -> dict:
    """Brings a paused sandbox back exactly where it left off; gives back its new PID and how long each part took."""
    n = require_resumable(sandbox_id)
    rebuild_host_side(sandbox_id, n)
    pid, timings = restart_from_snapshot(sandbox_id, n)
    # after the restart: a wrong clock is no reason to kill the VM
    clock_set, timings["clock_s"] = common.timed_result(lambda: guest.try_set_guest_clock(sandbox_id))
    return {"pid": pid, **timings, "clock_set": clock_set}
