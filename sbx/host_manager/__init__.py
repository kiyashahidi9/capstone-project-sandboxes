"""Host manager: runs on the host and creates, pauses, resumes and deletes the sandboxes.

Code outside this package calls the names below, e.g. host_manager.create_sandbox(...).
Inside the package, each module calls the others through their module name
(slots.find_slot, process.kill_firecracker), so a test patches a function in the one
module that owns it. Settings live in host_manager.config, read at call time.

Modules, each using only the ones above it:
    config           paths, sizes and timeouts
    paths            sandbox IDs, and the names, paths and IPs built from them
    common           waiting, timing, running scripts
    slots            which sandbox holds which network slot (SQLite)
    cpu              CPU use from the sandbox's cgroup
    resources        the sandbox's folder, disk, network and cgroup
    process          the Firecracker process
    firecracker_api  calls to Firecracker's HTTP API
    guest            calls to the sandbox manager inside the VM
    lifecycle        create, destroy, list
    snapshots        pause, resume
"""

from host_manager import config
from host_manager.cpu import cpu_percent, read_cpu_usage_usec
from host_manager.firecracker_api import firecracker_client, unfreeze_vm
from host_manager.guest import exec, read_file, sandbox_manager_is_healthy, write_file
from host_manager.lifecycle import Sandbox, create_sandbox, destroy_sandbox, list_host_sandboxes
from host_manager.paths import (
    db_path,
    disk_path,
    guest_ip_for,
    mem_path,
    new_sandbox_id,
    sandbox_dir,
    snapshot_dir,
    vmstate_path,
)
from host_manager.process import is_sandbox_running, kill_firecracker
from host_manager.slots import NoFreeSlotsError
from host_manager.snapshots import (
    check_snapshot_files,
    pause_sandbox,
    require_resumable_files,
    resume_sandbox,
)

__all__ = [
    "config",
    "Sandbox", "NoFreeSlotsError",
    "create_sandbox", "destroy_sandbox", "list_host_sandboxes",
    "pause_sandbox", "resume_sandbox", "check_snapshot_files", "require_resumable_files",
    "is_sandbox_running", "kill_firecracker",
    "firecracker_client", "unfreeze_vm",
    "exec", "read_file", "write_file", "sandbox_manager_is_healthy",
    "read_cpu_usage_usec", "cpu_percent",
    "new_sandbox_id", "guest_ip_for", "db_path",
    "sandbox_dir", "disk_path", "snapshot_dir", "vmstate_path", "mem_path",
]
