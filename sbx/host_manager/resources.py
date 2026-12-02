"""What a sandbox owns on the host besides its VM: its folder, disk, network and cgroup.

Every removal checks whether its thing exists first, so tearing down a half-created
sandbox, or one that's already gone, is safe.
"""

from __future__ import annotations

import os
import shutil
import subprocess

from host_manager import common, config, paths


# --- folder and disk ---------------------------------------------------------

def make_sandbox_dir(sandbox_id: str) -> None:
    """Creates the sandbox's folder; refuses with FileExistsError if this ID is already on the host."""
    os.makedirs(paths.sandbox_dir(sandbox_id))


def remove_sandbox_dir(sandbox_id: str) -> None:
    """Deletes the sandbox's folder and everything in it."""
    if os.path.exists(paths.sandbox_dir(sandbox_id)):
        shutil.rmtree(paths.sandbox_dir(sandbox_id))


def copy_base_image(sandbox_id: str) -> None:
    """Copies the base disk image into the sandbox's folder (sparse: empty space uses no disk)."""
    subprocess.run(
        ["cp", "--sparse=always", config.BASE_IMAGE_PATH, paths.disk_path(sandbox_id)],
        check=True,
    )


# --- network ---------------------------------------------------------------------

def create_network(n: int) -> None:
    """Creates slot n's network namespace, tap0, veth pair, NAT rules and host route."""
    common.run_script("netns_create.sh", str(n))


def ensure_network(n: int) -> None:
    """Creates slot n's network again if a host reboot wiped it; the slot itself survives in the database."""
    if not os.path.exists(paths.namespace_path(n)):
        create_network(n)


def delete_network(n: int) -> None:
    """Deletes slot n's namespace, veth pair, host route and connection-tracking entries."""
    # Always runs the script (it skips anything already gone), so a half-built network,
    # e.g. a host route left without its namespace, is cleaned up before the slot is reused.
    common.run_script("netns_delete.sh", str(n))


# --- cgroup -------------------------------------------------------------------

def ensure_cgroup_parent() -> None:
    """Creates the parent cgroup folder for all sandboxes, if it doesn't exist yet."""
    os.makedirs(config.CGROUP_ROOT, exist_ok=True)


def create_cgroup(sandbox_id: str) -> None:
    """Creates the sandbox's own cgroup folder."""
    os.mkdir(paths.cgroup_dir(sandbox_id))


def ensure_cgroup(sandbox_id: str) -> None:
    """Creates the sandbox's cgroup folder, and its parent, again if a host reboot wiped them."""
    os.makedirs(paths.cgroup_dir(sandbox_id), exist_ok=True)


def move_into_cgroup(sandbox_id: str, pid: int) -> None:
    """Puts a process into the sandbox's cgroup, so its CPU and memory are counted there."""
    common.write_text_file(f"{paths.cgroup_dir(sandbox_id)}/cgroup.procs", str(pid))


def remove_cgroup(sandbox_id: str) -> None:
    """Removes the sandbox's cgroup folder (only works once Firecracker is gone)."""
    if os.path.exists(paths.cgroup_dir(sandbox_id)):
        os.rmdir(paths.cgroup_dir(sandbox_id))
