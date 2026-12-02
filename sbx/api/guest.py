"""Commands and files inside a sandbox, passed to the sandbox manager (sandbox_manager/) for the client."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import httpx
from fastapi import HTTPException

import host_manager
from api.guards import HTTP_BAD_GATEWAY, HTTP_BAD_REQUEST, HTTP_NOT_FOUND
from api.models import ExecuteBackgroundResponse, ExecuteRequest, ExecuteResponse

GUEST_FAILED = "Guest agent failed"
NOT_TEXT = "File body must be text"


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
