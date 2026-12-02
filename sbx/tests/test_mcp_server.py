"""The stdio MCP server's tools each make one SDK call on the configured sandbox."""

import asyncio

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from mcp_server import connection, server
from sdk.sandbox import SandboxError


SANDBOX_ID = "sbx_" + "a" * 32


class FakeSandbox:
    """Stands in for the SDK's Sandbox and remembers what each tool asked of it."""

    def __init__(self, exec_result: dict | None = None, file_text: str = "") -> None:
        self.calls: list[tuple] = []
        self.exec_result = exec_result or {}
        self.file_text = file_text

    def exec(self, cmd: str, cwd: str = "/root", background: bool = False) -> dict:
        self.calls.append(("exec", cmd, cwd, background))
        return self.exec_result

    def read_file(self, path: str) -> str:
        self.calls.append(("read_file", path))
        return self.file_text

    def write_file(self, path: str, content: str) -> None:
        self.calls.append(("write_file", path, content))


def use_fake(monkeypatch, fake: FakeSandbox) -> None:
    """Makes the server's tools talk to the fake sandbox."""
    monkeypatch.setattr(server, "open_sandbox", lambda: fake)


def test_the_server_offers_four_tools() -> None:
    tools = asyncio.run(server.server.list_tools())

    assert sorted(tool.name for tool in tools) == [
        "read_file", "run_command", "start_background_command", "write_file",
    ]


def test_run_command_shows_exit_code_and_output(monkeypatch) -> None:
    fake = FakeSandbox(exec_result={"exit_code": 1, "stdout": "hi\n", "stderr": "oops\n", "timed_out": False})
    use_fake(monkeypatch, fake)

    text = server.run_command("echo hi", cwd="/srv")

    assert fake.calls == [("exec", "echo hi", "/srv", False)]
    assert text == "exit code: 1\nstdout:\nhi\n\nstderr:\noops\n"


def test_run_command_says_when_it_timed_out(monkeypatch) -> None:
    use_fake(monkeypatch, FakeSandbox(exec_result={"exit_code": 124, "stdout": "", "stderr": "", "timed_out": True}))

    text = server.run_command("sleep 999")

    assert text.startswith("exit code: 124\n")
    assert server.TIMED_OUT_NOTE in text


def test_start_background_command_gives_the_pid_and_log(monkeypatch) -> None:
    fake = FakeSandbox(exec_result={"pid": 481})
    use_fake(monkeypatch, fake)

    text = server.start_background_command("npm start")

    assert fake.calls == [("exec", "npm start", "/root", True)]
    assert "481" in text
    assert "/tmp/bg-481.log" in text


def test_read_file_gives_the_contents(monkeypatch) -> None:
    fake = FakeSandbox(file_text="print('hi')\n")
    use_fake(monkeypatch, fake)

    assert server.read_file("/root/app.py") == "print('hi')\n"
    assert fake.calls == [("read_file", "/root/app.py")]


def test_write_file_saves_and_confirms(monkeypatch) -> None:
    fake = FakeSandbox()
    use_fake(monkeypatch, fake)

    text = server.write_file("/root/app.py", "x = 1\n")

    assert fake.calls == [("write_file", "/root/app.py", "x = 1\n")]
    assert "/root/app.py" in text


def test_open_sandbox_uses_the_id_and_admin_key(monkeypatch) -> None:
    monkeypatch.setenv("SANDBOX_ID", SANDBOX_ID)
    monkeypatch.setenv("SANDBOX_ADMIN_KEY", "admin")
    monkeypatch.setenv("SANDBOX_API", "http://api")

    sandbox = connection.open_sandbox()

    assert sandbox.id == SANDBOX_ID
    assert sandbox.api == "http://api"


def test_open_sandbox_names_a_missing_setting(monkeypatch) -> None:
    monkeypatch.delenv("SANDBOX_ID", raising=False)
    monkeypatch.setenv("SANDBOX_ADMIN_KEY", "admin")

    with pytest.raises(RuntimeError, match="SANDBOX_ID"):
        connection.open_sandbox()


class FailingSandbox(FakeSandbox):
    """A sandbox whose every call fails with the given error."""

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    def read_file(self, path: str) -> str:
        raise self.error


def test_an_api_error_reaches_the_agent_in_plain_words(monkeypatch) -> None:
    use_fake(monkeypatch, FailingSandbox(SandboxError(404, "File not found")))

    with pytest.raises(ToolError, match="404: File not found"):
        server.read_file("/root/missing.py")


def test_an_unreachable_api_points_at_the_tunnel(monkeypatch) -> None:
    use_fake(monkeypatch, FailingSandbox(httpx.ConnectError("connection refused")))

    with pytest.raises(ToolError, match="tunnel"):
        server.read_file("/root/app.py")


def test_a_missing_setting_reaches_the_agent(monkeypatch) -> None:
    monkeypatch.delenv("SANDBOX_ID", raising=False)
    monkeypatch.setenv("SANDBOX_ADMIN_KEY", "admin")

    with pytest.raises(ToolError, match="SANDBOX_ID"):
        server.read_file("/root/app.py")
