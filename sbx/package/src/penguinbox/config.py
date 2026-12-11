"""
Local settings in ~/.config/penguinbox/config.toml, written by `penguinbox install`
the SDK reads the API address and admin key from it when no argument or environment variable gives them (see resolve)
"""

## IMPORTS ##

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path


## CONFIG ##

DEFAULT_API = "http://127.0.0.1:8000"   # the IPv4 loopback, where penguinbox tunnel listens; "localhost" could reach ::1
FIELDS = ("api", "admin_key", "vm", "zone", "project")


## READING ##

def config_file() -> Path:
    """Where the settings live."""
    return Path.home() / ".config" / "penguinbox" / "config.toml"


def load() -> dict[str, str]:
    """The saved settings that are text; a missing, unreadable or unparsable file gives none."""
    try:
        with open(config_file(), "rb") as file:
            saved = tomllib.load(file)
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    return {name: value for name, value in saved.items() if name in FIELDS and isinstance(value, str)}


def resolve(api: str | None, token: str | None) -> tuple[str, str | None]:
    """
    The API address and token, reading the config file at most once
    address: the argument, then SANDBOX_API, then the config file, then 127.0.0.1:8000
    token: the argument, then SANDBOX_TOKEN, then SANDBOX_ADMIN_KEY, then the config file's admin key, else none;
    the saved admin key goes only to an address that didn't come from an argument or SANDBOX_API, so it never reaches another host
    """
    chosen_api = api or os.environ.get("SANDBOX_API")
    chosen_token = token or os.environ.get("SANDBOX_TOKEN") or os.environ.get("SANDBOX_ADMIN_KEY")
    if chosen_api:
        return chosen_api, chosen_token or None

    saved = load()
    return saved.get("api") or DEFAULT_API, chosen_token or saved.get("admin_key")


## WRITING ##

def save(settings: dict[str, str]) -> None:
    """Replaces the config file with `settings`, readable and writable only by this user, never readable by others even for a moment."""
    path = config_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.unlink(missing_ok=True)

    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(toml_text(settings))
    os.replace(temporary, path)


def toml_text(settings: dict[str, str]) -> str:
    """The settings as TOML lines; a JSON string is a valid TOML basic string for the plain text these settings hold."""
    return "".join(f"{name} = {json.dumps(value, ensure_ascii=False)}\n" for name, value in settings.items())
