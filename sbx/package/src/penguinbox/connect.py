"""
"Connect to the host" for CLI commands: use the API if it already answers at the saved address,
otherwise open a gcloud SSH tunnel to the saved VM for as long as the command runs
only the CLI uses this; the SDK itself never starts processes
"""

## IMPORTS ##

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import tempfile
import time
from typing import IO, Iterator
from urllib.parse import urlsplit

import httpx

from penguinbox import config


## CONFIG ##

CONNECT_TIMEOUT = 30        # seconds a new tunnel gets to start answering
PROBE_TIMEOUT = 2           # seconds one check of the address may take
POLL_SECONDS = 0.5
STOP_TIMEOUT = 5            # seconds a stopped tunnel gets to exit before it is killed
GCLOUD_OUTPUT_SHOWN = 20    # lines of gcloud's output shown when a tunnel fails
HOST_API_PORT = 8000        # where the API listens on the VM
VM_USER = "sbx"


class HostConnectionError(Exception):
    """The host can't be reached; the message says why and what to do."""


class Connection:
    """The API address a command should use, and whether this command started the tunnel to it."""

    def __init__(self, api: str, started: bool, tunnel: subprocess.Popen | None = None):
        self.api = api
        self.started = started
        self.tunnel = tunnel

    def wait(self) -> None:
        """Blocks while the tunnel runs; raises HostConnectionError if it stops by itself."""
        if self.tunnel is None:
            return
        self.tunnel.wait()
        raise HostConnectionError(f"the tunnel to the host closed by itself (gcloud exited with {self.tunnel.returncode})")


## CONNECTING ##

@contextlib.contextmanager
def host_connection() -> Iterator[Connection]:
    """The host's API for the length of the `with` block, opening a tunnel when needed and always closing one it opened."""
    saved = config.load()
    api = saved.get("api")
    if not api:
        raise HostConnectionError("No host is set up on this computer: run `penguinbox install` first.")

    port = urlsplit(api).port or HOST_API_PORT
    state = probe(api)
    if state == "api":
        yield Connection(api, started=False)
        return
    if state == "taken":
        raise HostConnectionError(f"port {port} is in use by another program, so the tunnel to the host can't use it. Stop that program and try again.")

    with tempfile.TemporaryFile(mode="w+") as output:
        tunnel = start_tunnel(saved, port, output)
        try:
            wait_until_answering(api, tunnel, output, saved)
            yield Connection(api, started=True, tunnel=tunnel)
        finally:
            stop(tunnel)


def probe(api: str) -> str:
    """What answers at `api`: "api" (an unauthenticated GET /sandboxes gives 401), "free" (nothing listens) or "taken"."""
    try:
        answer = httpx.get(f"{api.rstrip('/')}/sandboxes", timeout=PROBE_TIMEOUT)
    except httpx.ConnectError:
        return "free"
    except httpx.HTTPError:
        return "taken"
    return "api" if answer.status_code == 401 else "taken"


## THE TUNNEL ##

def start_tunnel(saved: dict[str, str], port: int, output: IO[str]) -> subprocess.Popen:
    """Starts gcloud forwarding local `port` to the API on the saved VM, its output going to `output`."""
    command = ssh_command(saved) + ["--", "-N", "-L", f"{port}:localhost:{HOST_API_PORT}"]
    try:
        # its own session, so Ctrl-C reaches only this command, which then stops the tunnel itself
        return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
    except FileNotFoundError:
        raise HostConnectionError("gcloud isn't installed, so no tunnel to the host can be opened: https://cloud.google.com/sdk/docs/install") from None


def ssh_command(saved: dict[str, str]) -> list[str]:
    """The gcloud command that logs in to the saved VM."""
    return [
        "gcloud", "compute", "ssh", f"{VM_USER}@{saved.get('vm', '')}",
        f"--zone={saved.get('zone', '')}", f"--project={saved.get('project', '')}",
    ]


def wait_until_answering(api: str, tunnel: subprocess.Popen, output: IO[str], saved: dict[str, str]) -> None:
    """Returns once the API answers through the tunnel; raises with gcloud's output if it exits or CONNECT_TIMEOUT passes."""
    deadline = time.monotonic() + CONNECT_TIMEOUT
    while time.monotonic() < deadline:
        if probe(api) == "api":
            return
        if tunnel.poll() is not None:
            break
        time.sleep(POLL_SECONDS)
    raise HostConnectionError(failure_message(output, saved))


def failure_message(output: IO[str], saved: dict[str, str]) -> str:
    """Why the tunnel didn't work: the end of gcloud's output and the command to try by hand."""
    output.seek(0)
    lines = output.read().strip().splitlines()[-GCLOUD_OUTPUT_SHOWN:]
    shown = "\n".join(f"  {line}" for line in lines) or "  (gcloud printed nothing)"
    return (
        f"The tunnel to the host didn't start answering within {CONNECT_TIMEOUT} seconds. gcloud said:\n{shown}\n"
        f"Check that the VM is running and that this works: {' '.join(ssh_command(saved))}"
    )


def stop(tunnel: subprocess.Popen) -> None:
    """Stops the tunnel's whole process group (gcloud runs ssh as a child), killing it after STOP_TIMEOUT seconds."""
    signal_group(tunnel, signal.SIGTERM)
    try:
        tunnel.wait(timeout=STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        signal_group(tunnel, signal.SIGKILL)
        tunnel.wait()


def signal_group(tunnel: subprocess.Popen, number: int) -> None:
    """Sends a signal to every process in the tunnel's session; one that already ended is no error."""
    try:
        os.killpg(tunnel.pid, number)
    except ProcessLookupError:
        pass
