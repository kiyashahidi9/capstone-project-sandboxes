"""
"Connect to the host" for CLI commands: use the API if it already answers at the saved address,
otherwise open a gcloud SSH tunnel to the saved VM for as long as the command runs
only the CLI uses this; the SDK itself never starts processes
the admin key goes to the local port, so a listener there is trusted only if it runs as this user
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
LOOPBACK = "127.0.0.1"      # never "localhost": that is also ::1, where another program could listen

# what probe finds at the address
API = "api"                 # the host's API (an unauthenticated GET /sandboxes gives 401)
FREE = "free"               # nothing listens
NOT_API = "not api"         # something answers, but not like the API
SILENT = "silent"           # something accepts connections but gives no proper answer


## A CONNECTION ##

class HostConnectionError(Exception):
    """The host can't be reached; the message says why and what to do."""


class Connection:
    """The API address a command should use, and whether this command started the tunnel to it."""

    def __init__(self, api: str, started: bool, tunnel: subprocess.Popen | None = None, output: IO[str] | None = None):
        self.api = api
        self.started = started
        self.tunnel = tunnel
        self.output = output

    def wait(self) -> None:
        """Blocks while the tunnel runs; raises HostConnectionError with gcloud's output if it stops by itself."""
        if self.tunnel is None:
            return
        self.tunnel.wait()
        raise HostConnectionError(
            f"The tunnel to the host closed by itself (gcloud exited with {self.tunnel.returncode}). gcloud said:\n"
            + last_output(self.output)
        )


## CONNECTING ##

@contextlib.contextmanager
def host_connection(tunnel_env: dict[str, str] | None = None) -> Iterator[Connection]:
    """
    The host's API for the length of the `with` block, opening a tunnel when needed and always closing one it opened
    `tunnel_env` is the environment for the tunnel's process (default: this one's)
    """
    saved = config.load()
    if not saved.get("api"):
        raise HostConnectionError("No host is set up on this computer: run `penguinbox install` first.")

    port = urlsplit(saved["api"]).port or HOST_API_PORT
    api = f"http://{LOOPBACK}:{port}"
    state = probe(api)
    if state == API:
        require_own_listener(port)
        yield Connection(api, started=False)
        return
    if state != FREE:
        raise HostConnectionError(port_in_use(port, state))

    with tempfile.TemporaryFile(mode="w+") as output, stopping_on_termination():
        tunnel = start_tunnel(saved, port, output, tunnel_env)
        try:
            wait_until_answering(api, port, tunnel, output, saved)
            yield Connection(api, started=True, tunnel=tunnel, output=output)
        finally:
            stop(tunnel)


def probe(api: str) -> str:
    """What answers at `api`: API, FREE, NOT_API or SILENT; proxy settings are ignored, since only this computer's port matters."""
    try:
        answer = httpx.get(f"{api}/sandboxes", timeout=PROBE_TIMEOUT, trust_env=False)
    except httpx.ConnectError:
        return FREE
    except httpx.HTTPError:
        return SILENT
    return API if answer.status_code == 401 else NOT_API


def port_in_use(port: int, state: str) -> str:
    """The message for a port held by something that isn't the host's API."""
    if state == SILENT:
        return (f"port {port} is in use by another program that doesn't answer (it may be an old penguinbox tunnel "
                "that lost its connection). Stop it and try again.")
    return f"port {port} is in use by another program, so the tunnel to the host can't use it. Stop that program and try again."


## WHO IS LISTENING ##

def require_own_listener(port: int) -> None:
    """Stops unless the program listening on the port runs as this user, so the admin key never goes to someone else's."""
    if not owned_by_me(port):
        raise HostConnectionError(
            f"Something on port {port} answers like the penguinbox API but isn't running as you, "
            "so your admin key won't be sent to it. Stop it and try again."
        )


def owned_by_me(port: int) -> bool:
    """Whether a program run by this user listens on the loopback port, asked of lsof."""
    command = ["lsof", "-nP", "-a", "-u", str(os.getuid()), f"-iTCP@{LOOPBACK}:{port}", "-sTCP:LISTEN", "-t"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=PROBE_TIMEOUT * 5)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        raise HostConnectionError(
            f"Can't check who is listening on port {port} because lsof isn't available, "
            "so your admin key won't be sent there. Install lsof and try again."
        ) from None
    return bool(result.stdout.strip())


## THE TUNNEL ##

def start_tunnel(saved: dict[str, str], port: int, output: IO[str], env: dict[str, str] | None = None) -> subprocess.Popen:
    """Starts gcloud forwarding the loopback `port` to the API on the saved VM, its output going to `output`."""
    # ExitOnForwardFailure: if another program took the port first, ssh quits instead of running without the forward
    forward = ["-o", "ExitOnForwardFailure=yes", "-N", "-L", f"{LOOPBACK}:{port}:localhost:{HOST_API_PORT}"]
    try:
        # its own session, so Ctrl-C reaches only this command, which then stops the tunnel itself
        return subprocess.Popen(ssh_command(saved) + ["--", *forward], stdin=subprocess.DEVNULL, stdout=output,
                                stderr=subprocess.STDOUT, start_new_session=True, env=env)
    except FileNotFoundError:
        raise HostConnectionError("gcloud isn't installed, so no tunnel to the host can be opened: https://cloud.google.com/sdk/docs/install") from None


def ssh_command(saved: dict[str, str]) -> list[str]:
    """The gcloud command that logs in to the saved VM."""
    return [
        "gcloud", "compute", "ssh", f"{VM_USER}@{saved.get('vm', '')}",
        f"--zone={saved.get('zone', '')}", f"--project={saved.get('project', '')}",
    ]


def wait_until_answering(api: str, port: int, tunnel: subprocess.Popen, output: IO[str], saved: dict[str, str]) -> None:
    """Returns once the API answers through this user's tunnel; raises with gcloud's output if it exits or CONNECT_TIMEOUT passes."""
    deadline = time.monotonic() + CONNECT_TIMEOUT
    while time.monotonic() < deadline:
        if probe(api) == API:
            require_own_listener(port)
            return
        if tunnel.poll() is not None:
            raise HostConnectionError(
                f"gcloud exited (code {tunnel.returncode}) before the tunnel to the host opened. gcloud said:\n"
                + last_output(output) + "\n" + try_by_hand(saved)
            )
        time.sleep(POLL_SECONDS)
    raise HostConnectionError(
        f"The tunnel to the host didn't start answering within {CONNECT_TIMEOUT} seconds. gcloud said:\n"
        + last_output(output) + "\n" + try_by_hand(saved)
    )


def last_output(output: IO[str] | None) -> str:
    """The last lines gcloud printed, indented."""
    if output is None:
        return "  (no output)"
    output.seek(0)
    lines = output.read().strip().splitlines()[-GCLOUD_OUTPUT_SHOWN:]
    return "\n".join(f"  {line}" for line in lines) or "  (gcloud printed nothing)"


def try_by_hand(saved: dict[str, str]) -> str:
    """The hint for a tunnel that didn't open: the command to try."""
    return f"Check that the VM is running and that this works: {' '.join(ssh_command(saved))}"


## STOPPING ##

@contextlib.contextmanager
def stopping_on_termination() -> Iterator[None]:
    """
    Turns SIGTERM and SIGHUP (a closed terminal) into SystemExit inside the block, so a started tunnel is still stopped;
    the tunnel is in its own session, so nothing else would stop it
    """
    def exit_on(number, frame):
        raise SystemExit(128 + number)

    previous = {number: signal.signal(number, exit_on) for number in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def stop(tunnel: subprocess.Popen) -> None:
    """Stops the tunnel's whole process group (gcloud runs ssh as a child), killing it after STOP_TIMEOUT; a second Ctrl-C can't cut this short."""
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        signal_group(tunnel, signal.SIGTERM)
        try:
            tunnel.wait(timeout=STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            signal_group(tunnel, signal.SIGKILL)
            tunnel.wait()
    finally:
        signal.signal(signal.SIGINT, previous)


def signal_group(tunnel: subprocess.Popen, number: int) -> None:
    """Sends a signal to every process in the tunnel's session; one that already ended is no error."""
    try:
        os.killpg(tunnel.pid, number)
    except ProcessLookupError:
        pass
