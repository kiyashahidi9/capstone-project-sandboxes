"""Commands and files inside a sandbox, passed to the sandbox manager (sandbox_manager/) for the client."""

from __future__ import annotations

import secrets
from contextlib import contextmanager
from typing import Iterator

import httpx
from fastapi import HTTPException

import host_manager
from api import db
from api.guards import HTTP_BAD_GATEWAY, HTTP_BAD_REQUEST, HTTP_NOT_FOUND
from api.models import EventType, ExecuteBackgroundResponse, ExecuteRequest, ExecuteResponse

GUEST_FAILED = "Guest agent failed"
NOT_TEXT = "File body must be text"

EXEC_TOOL_NAME = "exec"            # how a command run through the API shows up as a tool call in the log
EXEC_TOOL_CALL_PREFIX = "exec_"
TOOL_CALL_ID_BYTES = 8


# ---------------------------------------------------------------------------
# Turning the sandbox manager's errors into answers for the client
# ---------------------------------------------------------------------------

def client_status_for(guest_status: int) -> int:
    """Gives the status to send the client: a 4xx from the sandbox manager passes through, anything else is 502."""
    if 400 <= guest_status < 500:
        return guest_status
    return HTTP_BAD_GATEWAY


def guest_error_detail(response: httpx.Response) -> str:
    """Gives the sandbox manager's own error message, or a general one if it sent none."""
    try:
        body = response.json()
    except ValueError:
        return GUEST_FAILED
    if isinstance(body, dict) and isinstance(body.get("error"), str):
        return body["error"]
    return GUEST_FAILED


def guest_error_to_http(error: httpx.HTTPStatusError) -> HTTPException:
    """Turns a sandbox manager error into the answer for the client."""
    return HTTPException(
        status_code=client_status_for(error.response.status_code),
        detail=guest_error_detail(error.response),
    )


@contextmanager
def guest_errors_as_http() -> Iterator[None]:
    """Turns any failure talking to the sandbox manager inside the block into an answer for the client."""
    try:
        yield
    except httpx.HTTPStatusError as error:
        raise guest_error_to_http(error) from error
    except httpx.RequestError as error:
        raise HTTPException(status_code=HTTP_BAD_GATEWAY, detail=GUEST_FAILED) from error


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def run_command(sandbox_id: str, request: ExecuteRequest) -> dict:
    """Runs a command inside the sandbox and gives back the sandbox manager's raw answer."""
    with guest_errors_as_http():
        return host_manager.exec(
            sandbox_id,
            request.cmd,
            cwd=request.cwd,
            background=request.background,
            timeout=request.timeout,
        )


def record_tool_started(sandbox_id: str, cmd: str) -> str:
    """Writes a command to the sandbox's log as a tool call that has started, and gives back the call's id."""
    tool_call_id = f"{EXEC_TOOL_CALL_PREFIX}{secrets.token_hex(TOOL_CALL_ID_BYTES)}"
    db.append_event(sandbox_id, EventType.TOOL_STARTED, {
        "tool_call_id": tool_call_id,
        "name": EXEC_TOOL_NAME,
        "arguments": {"cmd": cmd},
    })
    return tool_call_id


def record_tool_completed(sandbox_id: str, tool_call_id: str) -> None:
    """Writes to the sandbox's log that a command's tool call has finished."""
    db.append_event(sandbox_id, EventType.TOOL_COMPLETED, {"tool_call_id": tool_call_id})


def run_recorded_command(sandbox_id: str, request: ExecuteRequest) -> dict:
    """Runs a command while the sandbox's log shows it as an open tool call, so it isn't paused mid-command."""
    tool_call_id = record_tool_started(sandbox_id, request.cmd)
    try:
        return run_command(sandbox_id, request)
    finally:
        record_tool_completed(sandbox_id, tool_call_id)


def to_execute_response(result: dict) -> ExecuteResponse:
    """Shapes a finished command's output for the client."""
    return ExecuteResponse.model_validate(result)


def to_background_response(result: dict) -> ExecuteBackgroundResponse:
    """Shapes a background command's process number for the client."""
    return ExecuteBackgroundResponse.model_validate(result)


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def fetch_file(sandbox_id: str, path: str) -> str:
    """Reads a file from inside the sandbox, or answers 404 if it isn't there."""
    with guest_errors_as_http():
        try:
            return host_manager.read_file(sandbox_id, path)
        except FileNotFoundError as error:
            raise HTTPException(status_code=HTTP_NOT_FOUND, detail=f"no such file: {path}") from error


def text_from_body(raw: bytes) -> str:
    """Reads an uploaded file as text, or answers 400 if the bytes are not text."""
    try:
        return raw.decode()
    except UnicodeDecodeError as error:
        raise HTTPException(status_code=HTTP_BAD_REQUEST, detail=NOT_TEXT) from error


def store_file(sandbox_id: str, path: str, content: str) -> None:
    """Saves text to a file inside a running sandbox."""
    with guest_errors_as_http():
        host_manager.write_file(sandbox_id, path, content)
