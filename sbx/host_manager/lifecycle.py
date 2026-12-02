"""Creating and destroying whole sandboxes, and listing the ones on this host."""

from __future__ import annotations

import os

from pydantic import BaseModel

from host_manager import common, config, firecracker_api, guest, paths, process, resources, slots


class Sandbox(BaseModel):
    """What create_sandbox() gives back: everything needed to find and use a sandbox."""

    id: str              # "sbx_3f9c...", permanent and never reused
    n: int               # 3, the network slot (decides its namespace and IP)
    ip: str              # "10.201.0.3", the address the host uses to reach the VM
    pid: int             # Firecracker's process ID on the host
    boot_seconds: float  # from starting Firecracker to the sandbox manager answering /health


# --- create ----------------------------------------------------------------------

def checked_id_or_new(sandbox_id: str | None) -> str:
    """Gives the ID to use for a new sandbox: the one passed in, once it's checked, or a fresh one."""
    if sandbox_id is None:
        return paths.new_sandbox_id()
    paths.validate_sandbox_id(sandbox_id)
    return sandbox_id


def set_up_host_side(sandbox_id: str) -> int:
    """Gives the sandbox a slot, its own disk, a network and a cgroup; gives back the slot number."""
    n = slots.claim_free_slot(sandbox_id)
    resources.copy_base_image(sandbox_id)
    resources.create_network(n)
    resources.create_cgroup(sandbox_id)
    return n


def boot_new_vm(sandbox_id: str, n: int) -> int:
    """Starts Firecracker, boots the VM and waits until it answers; gives back Firecracker's PID."""
    pid = process.start_vm_process(sandbox_id, n)
    firecracker_api.configure_and_boot_vm(sandbox_id)
    guest.wait_for_sandbox_manager(sandbox_id)
    return pid


def create_sandbox(sandbox_id: str | None = None) -> Sandbox:
    """Creates and boots a new sandbox, removing everything it made if any step fails."""
    # The API server (1g) passes in an ID from new_sandbox_id() so it can save the row as 'starting' first.
    sandbox_id = checked_id_or_new(sandbox_id)
    resources.ensure_cgroup_parent()
    resources.make_sandbox_dir(sandbox_id)   # outside the try: an ID already on the host must not be destroyed
    try:
        n = set_up_host_side(sandbox_id)
        pid, boot_seconds = common.timed_result(lambda: boot_new_vm(sandbox_id, n))
    except BaseException:
        destroy_sandbox(sandbox_id)
        raise
    return Sandbox(id=sandbox_id, n=n, ip=paths.guest_ip_for(n), pid=pid, boot_seconds=round(boot_seconds, 3))


# --- destroy ---------------------------------------------------------------------

def free_slot_and_network(sandbox_id: str, n: int) -> None:
    """Deletes slot n's network, then frees the slot, so no new sandbox gets it while the old network exists."""
    resources.delete_network(n)
    slots.release_slot(n, sandbox_id)


def destroy_sandbox(sandbox_id: str) -> None:
    """Stops the sandbox and removes everything it created; safe on a half-created or already-gone sandbox."""
    paths.validate_sandbox_id(sandbox_id)
    n = slots.find_slot(sandbox_id)
    process.kill_firecracker(sandbox_id)
    resources.remove_cgroup(sandbox_id)
    if n is not None:
        free_slot_and_network(sandbox_id, n)
    resources.remove_sandbox_dir(sandbox_id)


# --- what's on the host ------------------------------------------------------------
#
# On startup the API server compares its database with the host:
#   - a DB row whose sandbox is no longer running -> destroy_sandbox, mark destroyed
#   - a sandbox on the host with no live DB row    -> destroy_sandbox (orphan)
# Every namespace holds a slot while it exists (the slot is freed only after the
# network is deleted), so checking slots and folders also finds leftover namespaces.

def sandbox_folder_ids() -> list[str]:
    """Gives the IDs of every sandbox that has a folder on this host."""
    if not os.path.isdir(config.SANDBOXES_ROOT):
        return []
    return [name for name in os.listdir(config.SANDBOXES_ROOT) if paths.is_sandbox_id(name)]


def list_host_sandboxes() -> list[str]:
    """Gives the IDs of every sandbox that has a folder or holds a slot on this host."""
    return sorted(set(slots.slot_holders()) | set(sandbox_folder_ids()))
