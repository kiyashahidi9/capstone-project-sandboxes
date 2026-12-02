"""
Opens the one sandbox the MCP server and the Claude Code hooks work on
settings come from the environment or the repo's .env (the SDK loads it):
SANDBOX_ID (required), SANDBOX_ADMIN_KEY (required), SANDBOX_API (default http://localhost:8000, the SSH tunnel)
"""

from __future__ import annotations

import os

from sdk.sandbox import DEFAULT_API, Sandbox


SANDBOX_ID_SETTING = "SANDBOX_ID"
ADMIN_KEY_SETTING = "SANDBOX_ADMIN_KEY"
API_SETTING = "SANDBOX_API"


class MissingSetting(RuntimeError):
    """A setting the MCP server or hook needs is not set."""


def open_sandbox() -> Sandbox:
    """Attaches to the sandbox named in the settings, signed in with the admin key."""
    sandbox_id = require_setting(SANDBOX_ID_SETTING)
    admin_key = require_setting(ADMIN_KEY_SETTING)
    api = os.environ.get(API_SETTING, DEFAULT_API)
    return Sandbox(sandbox_id, api=api, token=admin_key)


def require_setting(name: str) -> str:
    """Gives back a setting's value, or stops with a message naming the missing setting."""
    value = os.environ.get(name, "")
    if not value:
        raise MissingSetting(f"{name} is not set: add it to the MCP server's env or to .env")
    return value
