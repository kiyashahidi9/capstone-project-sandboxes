import json
import os
from collections.abc import Iterator
from urllib.parse import urlsplit

import httpx

from penguinbox.config import resolve
from penguinbox.tools import SandboxTools

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

# Creating waits for the VM to boot; exec can run up to the sandbox manager's 600 s default.
CREATE_TIMEOUT = 120
EXEC_TIMEOUT = 660
DEFAULT_TIMEOUT = 30

# A pause writes the VM's whole memory to disk (~15 s, more if the guest is slow to sync).
# File calls and destroy may wait for a pause under way, then resume, so they get the same allowance.
PAUSE_TIMEOUT = 120


class SandboxError(Exception):
    """Raised when the sandbox API responds with an error status.

    Attributes:
        status: The HTTP status code, e.g. 404.
        detail: The error message returned by the API.
    """

    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


def _call_api(
        method: str, 
        url: str, 
        timeout: float = DEFAULT_TIMEOUT, 
        **kwargs
        ) -> httpx.Response:
    """Send one HTTP request to the sandbox API.

    Used internally by every `Sandbox` method.

    Args:
        method: The HTTP method, e.g. "POST".
        url: The full URL to call.
        timeout: Seconds to wait for a response.
        **kwargs: Passed through to `httpx.request` (json, params, content).

    Returns:
        The successful response.

    Raises:
        SandboxError: If the API responds with a 4xx or 5xx status.
    """

    res = httpx.request(method, url, timeout=timeout, trust_env=follows_proxy_settings(url), **kwargs)
    
    if res.is_error:
        raise SandboxError(res.status_code, _error_detail(res))
    
    return res


def follows_proxy_settings(url: str) -> bool:
    """Whether a request to `url` may go through a proxy from the environment: never to this computer's loopback, where the admin key must not leave."""
    return urlsplit(url).hostname not in LOOPBACK_HOSTS


def _error_detail(res: httpx.Response) -> str:
    """The API's error message, or the raw body when it is not JSON."""
    try:
        detail = res.json().get("detail", res.text)
    except ValueError:
        detail = res.text
    return str(detail)


def _event_line(line: str) -> dict | None:
    """One streamed event. A blank line or an SSE comment is skipped."""
    text = line.strip()
    if not text or text.startswith(":"):
        return None
    if text.startswith("data:"):
        text = text[len("data:"):].strip()
        if not text:
            return None
    return json.loads(text)


def auth_headers(token: str | None) -> dict[str, str]:
    """The Authorization header for a token, or no headers without one."""
    if token is None:
        return {}
    return {"Authorization": f"Bearer {token}"}


class Sandbox:
    """A sandbox: an isolated Linux VM managed by the sandbox API.

    Start one with `Sandbox.create()` and call `destroy()` when you are done.

    A paused sandbox wakes up by itself: `exec()`, `read_file()` and
    `write_file()` resume it first, so those calls are just a little slower.

    Every method raises `SandboxError` when the API responds with an error:

    - 400: Bad request, e.g. a relative path or a `cwd` that does not exist.
    - 404: No sandbox exists with this id.
    - 409: The sandbox is in the wrong state for this call, e.g. it has been
      destroyed, or you paused a sandbox that is already paused.
    - 502: The API could not reach the sandbox manager (sandbox_manager/) inside the VM.

    If the API itself cannot be reached, httpx exceptions such as
    `httpx.ConnectError` and `httpx.TimeoutException` are raised unchanged.

    Attributes:
        id: The sandbox id, e.g. "sbx1".
        api: The base URL of the sandbox API.
    """

    def __init__(self, id: str, api: str | None = None, token: str | None = None):
        """Attach to an existing sandbox by id.

        This makes no API call, so it does not check that the sandbox exists.
        To start a new sandbox, use `Sandbox.create()` instead.

        Args:
            id: The id of an existing sandbox, e.g. "sbx1".
            api: The base URL of the sandbox API. Without it: `$SANDBOX_API`,
                then `api` in ~/.config/penguinbox/config.toml, then
                http://127.0.0.1:8000.
            token: Sent as `Authorization: Bearer <token>` on every request.
                Without it: `$SANDBOX_TOKEN`, then `$SANDBOX_ADMIN_KEY`, then
                `admin_key` in the config file, then no token. The saved
                admin key is only sent when `api` and `$SANDBOX_API` aren't
                set, so it never goes to a host other than the saved one.
        """
        self.id = id
        api, token = resolve(api, token)
        self.api = api.rstrip("/")
        self._url = f"{self.api}/sandboxes/{id}"
        self._headers = auth_headers(token)

    @classmethod
    def from_env(cls) -> "Sandbox":
        """Attach to the sandbox an agent was started for.

        Reads `SANDBOX_ID`, `SANDBOX_API` and `SANDBOX_TOKEN`, which the agent
        runner sets for each turn (see docs/agent_contract.md). The address
        and token fall back as in `Sandbox()`.

        Returns:
            The sandbox, ready to use.

        Raises:
            RuntimeError: If `SANDBOX_ID` is not set.
        """

        sandbox_id = os.environ.get("SANDBOX_ID")
        if not sandbox_id:
            raise RuntimeError("SANDBOX_ID is not set")

        return cls(sandbox_id)

    def __repr__(self) -> str:
        return f"Sandbox(id={self.id!r}, api={self.api!r})"

    @classmethod
    def create(cls, api: str | None = None, token: str | None = None) -> "Sandbox":
        """Start a new sandbox.

        Blocks until the sandbox's VM has booted, for up to `CREATE_TIMEOUT` seconds.

        Args:
            api: The base URL of the sandbox API; falls back as in `Sandbox()`.
            token: Sent as `Authorization: Bearer <token>`; falls back as in
                `Sandbox()`.

        Returns:
            The new, running sandbox.

        Raises:
            SandboxError: 503 if no sandboxes are available.
        """

        api, token = resolve(api, token)
        url = f"{api.rstrip('/')}/sandboxes"
        res = _call_api("POST", url, timeout=CREATE_TIMEOUT, headers=auth_headers(token))
        sandbox_id = res.json()["id"]

        return cls(sandbox_id, api, token)

    def exec(
            self, 
            cmd: str, 
            cwd: str = "/root", 
            background: bool = False
            ) -> dict:
        """Run a shell command in the sandbox.

        The command runs as root through `sh -c`. By default this waits for the
        command to finish. With `background=True` it returns immediately, which
        is how servers and other long-running processes should be started.

        A command that fails does not raise an exception; check `exit_code`.

        Args:
            cmd: The shell command to run, e.g. "npm install".
            cwd: The directory to run it in. It must already exist.
            background: If True, start the command and return without waiting.
                Its output is written to `/tmp/bg-<pid>.log`, which can be read
                with `read_file()`. It keeps running until it exits or the
                sandbox is destroyed.

        Returns:
            In the foreground, a dict with `exit_code`, `stdout`, `stderr` and
            `timed_out`. Commands are killed after 600 seconds, in which case
            `exit_code` is 124 and `timed_out` is True.

            In the background, a dict with the process's `pid`.

        Raises:
            SandboxError: 400 if `cwd` does not exist.
        """

        url = f"{self._url}/exec"
        body = {"cmd": cmd, "cwd": cwd, "background": background}
        res = _call_api("POST", url, timeout=EXEC_TIMEOUT, json=body, headers=self._headers)

        return res.json()

    def read_file(self, path: str) -> str:
        """Read a text file from the sandbox.

        Intended for text files; binary content will not decode correctly.

        Args:
            path: The absolute path of the file, e.g. "/root/app.py".

        Returns:
            The file's contents.

        Raises:
            SandboxError: 404 if the file does not exist, or 400 if `path` is
                not absolute.
        """

        url = f"{self._url}/files"
        params = {"path": path}
        res = _call_api("GET", url, timeout=PAUSE_TIMEOUT, params=params, headers=self._headers)

        return res.text

    def write_file(self, path: str, content: str) -> None:
        """Write a text file to the sandbox.

        Creates any missing parent directories and overwrites the file if it
        already exists. The write is atomic: readers never see a partially
        written file.

        Args:
            path: The absolute path of the file, e.g. "/root/app.py".
            content: The full text to write.

        Raises:
            SandboxError: 400 if `path` is not absolute.
        """

        url = f"{self._url}/files"
        params = {"path": path}
        data = content.encode()

        _call_api("PUT", url, timeout=PAUSE_TIMEOUT, params=params, content=data, headers=self._headers)

    def tools(self, workdir: str = "/root", only: list[str] | None = None, echo: bool = True) -> SandboxTools:
        """Ready-made tools for an OpenAI chat-completions agent working in this sandbox.

        Pass `.schemas` to the model as `tools=`, and give each reply to
        `.run(reply)` to run its tool calls here and get the tool messages
        to add to the chat. On the host, `.run` also records each step.

        Your own tools go in `.run(reply, extra={"name": function})`, with
        their schemas added to `.schemas` when you call the model. The model
        chooses every argument, so a call passing an argument the function
        doesn't name as a parameter is refused, even if it takes `**kwargs`.

        Args:
            workdir: Where commands run and relative paths point.
            only: The tools to offer, from `run_command`, `read_file` and
                `write_file`; all three by default.
            echo: If True, show a progress line for each call.

        Returns:
            A tool set with `.schemas` (the tool list for the model),
            `.names` (the names in it) and `.run(reply, extra=None)`, which
            runs a reply's tool calls and gives the tool messages back. `.run`
            raises ValueError if an `extra` name is also in `.names`, or
            if an `extra` function's parameters can't be read.

        Raises:
            ValueError: If `only` names a tool that doesn't exist.
        """
        return SandboxTools(self, workdir=workdir, only=only, echo=echo)

    def send_message(self, text: str) -> int:
        """Send the user's message to the sandbox's agent.

        Returns once the turn has started; the agent works in the background
        on the host. Follow its progress with `events()`. A paused sandbox is
        resumed first, so the call is a little slower.

        Args:
            text: The message, e.g. "create hello.py and run it".

        Returns:
            The message's `seq` in the event log.

        Raises:
            SandboxError: 409 if a turn is already running, or the sandbox is
                still starting or has been destroyed.
        """

        url = f"{self._url}/messages"
        res = _call_api("POST", url, timeout=PAUSE_TIMEOUT, json={"text": text}, headers=self._headers)

        return res.json()["seq"]

    def events(self, after: int = 0) -> list[dict]:
        """Get the sandbox's events with a `seq` greater than `after`.

        Args:
            after: The last `seq` already seen; 0 for everything.

        Returns:
            The new events, oldest first. Each has `seq`, `type`, `data` and
            `at` (unix seconds).
        """

        url = f"{self._url}/events"
        res = _call_api("GET", url, params={"after": after}, headers=self._headers)

        return res.json()["events"]

    def subscribe(self, after: int = 0) -> Iterator[dict]:
        """Follow this sandbox's events until the caller stops or the server closes.

        Sends the last `seq` already applied. The server sends every later event,
        then each new one, for the life of the sandbox. Closing this iterator
        unsubscribes. A dropped connection is resumed by calling it again with
        the last `seq` yielded.

        Args:
            after: The last `seq` already seen; 0 for everything.

        Yields:
            Each event, oldest first. The same shape as `events()`: `seq`,
            `type`, `data` and `at` (unix seconds).

        Raises:
            SandboxError: If the API responds with an error status.
        """

        url = f"{self._url}/events/stream"
        timeout = httpx.Timeout(DEFAULT_TIMEOUT, read=None)
        with httpx.stream(
            "GET", url, params={"after": after}, headers=self._headers, timeout=timeout,
            trust_env=follows_proxy_settings(url),
        ) as res:
            if res.is_error:
                res.read()
                raise SandboxError(res.status_code, _error_detail(res))
            for line in res.iter_lines():
                event = _event_line(line)
                if event is not None:
                    yield event

    def pause(self) -> None:
        """Save the sandbox to disk and free its memory.

        Everything is kept: files, running processes and the agent's
        conversation. An agent turn that is running is cut off. Blocks until
        the pause is done, usually about 15 seconds.

        Raises:
            SandboxError: 409 if the sandbox is not running (for example,
                already paused).
        """

        _call_api("POST", f"{self._url}/pause", timeout=PAUSE_TIMEOUT, headers=self._headers)

    def resume(self) -> None:
        """Bring a paused sandbox back exactly where it left off.

        Usually not needed: `exec()`, `read_file()` and `write_file()` resume a
        paused sandbox by themselves. Takes about 1-2 seconds.

        Raises:
            SandboxError: 409 if the sandbox is not paused.
        """

        _call_api("POST", f"{self._url}/resume", timeout=PAUSE_TIMEOUT, headers=self._headers)

    def destroy(self) -> None:
        """Stop the sandbox and delete everything in it.

        All of its files and running processes, including background ones, are
        removed. The sandbox cannot be used afterwards. If a pause is under
        way, this waits for it to finish first. Calling it twice is harmless.
        """

        _call_api("DELETE", self._url, timeout=PAUSE_TIMEOUT, headers=self._headers)
