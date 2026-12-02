"""
A stdio MCP server that lets an agent such as Claude Code work inside one sandbox
the agent starts it as a child process: uv run --directory <repo>/sbx python -m mcp_server.server
each tool is one SDK call; a paused sandbox resumes by itself on the next call
stdout carries the MCP messages, so nothing here may print
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from mcp_server.connection import MissingSetting, open_sandbox
from sdk.sandbox import SandboxError


SERVER_NAME = "sandbox"
INSTRUCTIONS = (
    "Run shell commands and read or write files inside a persistent Linux sandbox (you are root, "
    "home is /root). Files, installed packages and background processes stay between calls, even "
    "after the sandbox pauses. Use absolute paths."
)
DEFAULT_CWD = "/root"
TIMED_OUT_NOTE = "(stopped: the command ran past the 600-second limit)"
BACKGROUND_LOG = "/tmp/bg-{pid}.log"   # where the sandbox manager writes a background command's output
UNREACHABLE = "can't reach the sandbox API; is the SSH tunnel to the VM open?"

server = MCPServer(SERVER_NAME, instructions=INSTRUCTIONS)


@server.tool()
def run_command(cmd: str, cwd: str = DEFAULT_CWD) -> str:
    """Runs a shell command in the sandbox, waits for it to finish, and shows its exit code and output."""
    with explain_sandbox_errors():
        result = open_sandbox().exec(cmd, cwd=cwd)
    return describe_finished_command(result)


@server.tool()
def start_background_command(cmd: str, cwd: str = DEFAULT_CWD) -> str:
    """Starts a long-running command, such as a dev server, without waiting; read its log file for output."""
    with explain_sandbox_errors():
        result = open_sandbox().exec(cmd, cwd=cwd, background=True)
    return describe_background_command(result["pid"])


@server.tool()
def read_file(path: str) -> str:
    """Gives back the text of a file in the sandbox, by absolute path."""
    with explain_sandbox_errors():
        return open_sandbox().read_file(path)


@server.tool()
def write_file(path: str, content: str) -> str:
    """Saves text to a file in the sandbox by absolute path, replacing it and creating folders as needed."""
    with explain_sandbox_errors():
        open_sandbox().write_file(path, content)
    return f"wrote {len(content)} characters to {path}"


@contextmanager
def explain_sandbox_errors() -> Iterator[None]:
    """Hands sandbox, connection and setup errors to the agent in plain words, not as a generic failure."""
    try:
        yield
    except SandboxError as error:
        raise ToolError(f"the sandbox API answered {error.status}: {error.detail}") from error
    except httpx.HTTPError as error:
        raise ToolError(f"{UNREACHABLE} ({error})") from error
    except MissingSetting as error:
        raise ToolError(str(error)) from error


def describe_finished_command(result: dict) -> str:
    """Turns a finished command's exit code, output and errors into text the agent can read."""
    parts = [f"exit code: {result['exit_code']}"]
    if result.get("timed_out"):
        parts.append(TIMED_OUT_NOTE)
    if result.get("stdout"):
        parts.append(f"stdout:\n{result['stdout']}")
    if result.get("stderr"):
        parts.append(f"stderr:\n{result['stderr']}")
    return "\n".join(parts)


def describe_background_command(pid: int) -> str:
    """Tells the agent which process started and where its output goes."""
    return f"started as process {pid}; output goes to {BACKGROUND_LOG.format(pid=pid)}"


def main() -> None:
    """Serves the tools over stdin and stdout until the agent closes the connection."""
    server.run("stdio")


if __name__ == "__main__":
    main()
