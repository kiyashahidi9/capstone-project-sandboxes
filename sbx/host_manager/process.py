"""The Firecracker process behind each sandbox: starting it, finding it again, and killing it."""

from __future__ import annotations

import os
import signal
import subprocess

from host_manager import common, config, paths, resources


# --- starting --------------------------------------------------------------------

def start_firecracker(sandbox_id: str, n: int) -> int:
    """Starts Firecracker in the background inside the sandbox's namespace and gives back its PID."""
    command = [
        "ip", "netns", "exec", paths.namespace_for(n),
        "firecracker", "--api-sock", paths.socket_path(sandbox_id),
    ]
    with open(paths.console_log_path(sandbox_id), "a") as console_log:
        process = subprocess.Popen(
            command, stdout=console_log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    return process.pid


def save_pid(sandbox_id: str, pid: int) -> None:
    """Saves Firecracker's PID to a file so it can be found and stopped later."""
    common.write_text_file(paths.pid_file_path(sandbox_id), str(pid))


def wait_for_socket(sandbox_id: str) -> None:
    """Waits (up to 5 s) until Firecracker's API socket file exists."""
    common.wait_until(
        lambda: os.path.exists(paths.socket_path(sandbox_id)),
        timeout=config.SOCKET_WAIT_TIMEOUT,
        interval=config.SOCKET_POLL_INTERVAL,
        waiting_for=f"Firecracker socket for {sandbox_id}",
    )


def start_vm_process(sandbox_id: str, n: int) -> int:
    """Starts an empty Firecracker for the sandbox, ready to take API calls, and gives back its PID."""
    pid = start_firecracker(sandbox_id, n)
    save_pid(sandbox_id, pid)
    resources.move_into_cgroup(sandbox_id, pid)
    wait_for_socket(sandbox_id)
    return pid


# --- finding --------------------------------------------------------------------

def load_pid(sandbox_id: str) -> int | None:
    """Gives the saved Firecracker PID, or None if there isn't one."""
    try:
        with open(paths.pid_file_path(sandbox_id)) as f:
            return int(f.read().strip())
    except (FileNotFoundError, ValueError):
        return None


def pid_still_belongs_to_sandbox(pid: int, sandbox_id: str) -> bool:
    """Checks the saved PID is still this sandbox's Firecracker, not a process that reused the number."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmdline = f.read()
    except FileNotFoundError:
        return False
    return paths.socket_path(sandbox_id).encode() in cmdline


def is_sandbox_running(sandbox_id: str) -> bool:
    """Checks whether the sandbox's Firecracker process is still alive."""
    paths.validate_sandbox_id(sandbox_id)
    pid = load_pid(sandbox_id)
    return pid is not None and pid_still_belongs_to_sandbox(pid, sandbox_id)


# --- stopping --------------------------------------------------------------------

def wait_for_exit(pid: int) -> None:
    """Waits until a process has fully exited (and collects it if we started it)."""
    try:
        os.waitpid(pid, 0)
    except ChildProcessError:
        common.wait_until(
            lambda: not os.path.exists(f"/proc/{pid}"),
            timeout=config.PROCESS_EXIT_TIMEOUT,
            interval=config.PROCESS_EXIT_POLL_INTERVAL,
            waiting_for=f"process {pid} to exit",
        )


def kill_firecracker(sandbox_id: str) -> None:
    """Kills the sandbox's Firecracker process (stopping the VM) and waits for it to exit."""
    pid = load_pid(sandbox_id)
    if pid is None or not pid_still_belongs_to_sandbox(pid, sandbox_id):
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    wait_for_exit(pid)


def remove_socket(sandbox_id: str) -> None:
    """Deletes fc.sock so a new Firecracker can create it again."""
    if os.path.exists(paths.socket_path(sandbox_id)):
        os.remove(paths.socket_path(sandbox_id))
