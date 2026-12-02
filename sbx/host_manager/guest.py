"""Calls to the sandbox manager (sandbox_manager/), the small HTTP server inside every VM."""

from __future__ import annotations

import logging
import time

import httpx

from host_manager import common, config, paths, slots

logger = logging.getLogger(__name__)

HTTP_OK = 200
HTTP_NOT_FOUND = 404


def sandbox_manager_url(sandbox_id: str, path: str) -> str:
    """Gives the full URL of a sandbox manager endpoint, e.g. http://10.201.0.3:49983/exec."""
    ip = paths.guest_ip_for(slots.require_slot(sandbox_id))
    return f"http://{ip}:{config.GUEST_AGENT_PORT}{path}"


# --- health -----------------------------------------------------------------------

def sandbox_manager_is_healthy(sandbox_id: str) -> bool:
    """Checks whether the sandbox manager answers /health; a connection error means not yet."""
    try:
        response = httpx.get(sandbox_manager_url(sandbox_id, "/health"), timeout=config.HEALTH_HTTP_TIMEOUT)
        return response.status_code == HTTP_OK and response.json().get("ok") is True
    except (httpx.HTTPError, ValueError):
        return False


def wait_for_sandbox_manager(sandbox_id: str) -> None:
    """Waits (up to 30 s) until the sandbox manager inside the VM answers /health."""
    common.wait_until(
        lambda: sandbox_manager_is_healthy(sandbox_id),
        timeout=config.HEALTH_WAIT_TIMEOUT,
        interval=config.HEALTH_POLL_INTERVAL,
        waiting_for=f"sandbox manager in {sandbox_id} to answer /health",
    )


# --- around a pause and resume ---------------------------------------------------------

def sync_guest_disk(sandbox_id: str) -> None:
    """Makes the guest write its cached file changes to disk, so rootfs.ext4 matches the snapshot."""
    response = httpx.post(sandbox_manager_url(sandbox_id, "/sync"), timeout=config.SYNC_TIMEOUT)
    response.raise_for_status()


def set_guest_clock(sandbox_id: str) -> None:
    """Sets the guest's clock to the host's time, since a snapshot leaves it stuck at the moment of the pause."""
    response = httpx.post(
        sandbox_manager_url(sandbox_id, "/clock"),
        json={"unix_ns": time.time_ns()},
        timeout=config.CLOCK_HTTP_TIMEOUT,
    )
    response.raise_for_status()


def try_set_guest_clock(sandbox_id: str) -> bool:
    """Sets the guest's clock, logging a warning instead of failing if it can't; gives back whether it worked."""
    try:
        set_guest_clock(sandbox_id)
        return True
    except httpx.HTTPError as error:   # e.g. a sandbox manager from before /clock answers 404
        logger.warning("could not set the clock in %s, it stays behind: %s", sandbox_id, error)
        return False


# --- commands and files -------------------------------------------------------------

# Note: this name hides Python's built-in exec() in this module; kept because the plan and API use it.
# It takes more than three settings and a background switch because it mirrors the sandbox manager's /exec body.
def exec(sandbox_id: str, cmd: str, cwd: str = "/root",
         background: bool = False, timeout: int = 600) -> dict:
    """Runs a shell command in the sandbox; gives back {exit_code, stdout, stderr}, or {pid} if background."""
    body = {"cmd": cmd, "cwd": cwd, "background": background, "timeout": timeout}
    response = httpx.post(
        sandbox_manager_url(sandbox_id, "/exec"),
        json=body,
        timeout=timeout + config.EXEC_HTTP_MARGIN,
    )
    response.raise_for_status()
    return response.json()


def read_file(sandbox_id: str, path: str) -> str:
    """Gives a file's contents from inside the sandbox; raises FileNotFoundError if it's missing."""
    response = httpx.get(sandbox_manager_url(sandbox_id, "/files"), params={"path": path})
    if response.status_code == HTTP_NOT_FOUND:
        raise FileNotFoundError(f"{sandbox_id}:{path}")
    response.raise_for_status()
    return response.text


def write_file(sandbox_id: str, path: str, content: str) -> None:
    """Writes text to a file inside the sandbox, creating parent folders if needed."""
    response = httpx.put(
        sandbox_manager_url(sandbox_id, "/files"),
        params={"path": path},
        content=content.encode(),
    )
    response.raise_for_status()
