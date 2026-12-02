"""Sandbox IDs, and the names, paths and IPs built from a sandbox's ID or slot number.

Keeping them in one place means the naming scheme is written down only once.
"""

from __future__ import annotations

import os
import re
import uuid

from host_manager import config

SANDBOX_ID_PATTERN = re.compile(r"sbx_[0-9a-f]{32}")


def new_sandbox_id() -> str:
    """Makes a new random sandbox ID, e.g. "sbx_3f9c1a7e..."; never reused."""
    return f"sbx_{uuid.uuid4().hex}"


def is_sandbox_id(name: str) -> bool:
    """Checks whether a name has the shape of one of our sandbox IDs."""
    return SANDBOX_ID_PATTERN.fullmatch(name) is not None


def validate_sandbox_id(sandbox_id: str) -> None:
    """Refuses anything that isn't one of our IDs, so input like "../etc" never reaches a path we delete."""
    if not is_sandbox_id(sandbox_id):
        raise ValueError(f"not a sandbox ID: {sandbox_id!r}")


def namespace_for(n: int) -> str:
    """Gives the network namespace name for slot n, e.g. 3 -> "sbx3" (netns_create.sh uses the same name)."""
    return f"sbx{n}"


def namespace_path(n: int) -> str:
    """Gives the file that exists while slot n's network namespace exists."""
    return f"{config.NETNS_DIR}/{namespace_for(n)}"


def guest_ip_for(n: int) -> str:
    """Gives the address the host uses to reach the sandbox in slot n, e.g. 10.201.0.3."""
    return f"10.201.0.{n}"


def db_path() -> str:
    """Gives the SQLite file that records slots (a function, so tests can move SANDBOXES_ROOT)."""
    return os.environ.get("SBX_DB", f"{config.SANDBOXES_ROOT}/state.db")


def sandbox_dir(sandbox_id: str) -> str:
    """Gives the sandbox's folder, e.g. /var/sbx/sbx_3f9c..."""
    return f"{config.SANDBOXES_ROOT}/{sandbox_id}"


def disk_path(sandbox_id: str) -> str:
    """Gives the path of the sandbox's own disk image."""
    return f"{sandbox_dir(sandbox_id)}/rootfs.ext4"


def socket_path(sandbox_id: str) -> str:
    """Gives the path of the sandbox's Firecracker API socket."""
    return f"{sandbox_dir(sandbox_id)}/fc.sock"


def pid_file_path(sandbox_id: str) -> str:
    """Gives the path of the file that stores the sandbox's Firecracker PID."""
    return f"{sandbox_dir(sandbox_id)}/firecracker.pid"


def console_log_path(sandbox_id: str) -> str:
    """Gives the path of the file that captures the VM's console output."""
    return f"{sandbox_dir(sandbox_id)}/console.log"


def snapshot_dir(sandbox_id: str) -> str:
    """Gives the folder that holds the sandbox's snapshot while it's paused."""
    return f"{sandbox_dir(sandbox_id)}/snap"


def vmstate_path(sandbox_id: str) -> str:
    """Gives the snapshot file with the VM's CPU and device state (small)."""
    return f"{snapshot_dir(sandbox_id)}/vmstate"


def mem_path(sandbox_id: str) -> str:
    """Gives the snapshot file with the VM's whole memory (as big as its RAM)."""
    return f"{snapshot_dir(sandbox_id)}/mem"


def cgroup_dir(sandbox_id: str) -> str:
    """Gives the sandbox's cgroup folder, e.g. /sys/fs/cgroup/sandboxes/sbx_3f9c..."""
    return f"{config.CGROUP_ROOT}/{sandbox_id}"
