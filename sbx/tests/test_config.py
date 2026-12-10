"""
Where the SDK gets the API address and token: argument, then environment, then ~/.config/penguinbox/config.toml,
then the default (task 0005); a missing or unreadable config file counts as absent
"""

import os
import stat

import pytest

from penguinbox import Sandbox, config
from penguinbox.config import config_file as real_config_file

CONFIG = 'api = "http://config:9000"\nadmin_key = "config-key"\nvm = "sbx-node-1"\nzone = "us-east1-b"\nproject = "p"\n'


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home folder with no config, no SANDBOX_* variables, and the real config path under it."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(config, "config_file", real_config_file)
    for name in ("SANDBOX_API", "SANDBOX_TOKEN", "SANDBOX_ADMIN_KEY", "SANDBOX_ID"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def write_config(home, text: str = CONFIG):
    path = home / ".config" / "penguinbox" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    return path


def token_of(sandbox: Sandbox) -> str | None:
    header = sandbox._headers.get("Authorization")
    return header.removeprefix("Bearer ") if header else None


## THE ORDER ##

def test_nothing_set_gives_the_default_address_and_no_token(home):
    sandbox = Sandbox("sbx1")

    assert (sandbox.api, token_of(sandbox)) == ("http://localhost:8000", None)


def test_the_config_file_comes_before_the_default(home):
    write_config(home)

    sandbox = Sandbox("sbx1")

    assert (sandbox.api, token_of(sandbox)) == ("http://config:9000", "config-key")


def test_the_environment_comes_before_the_config_file(home, monkeypatch):
    write_config(home)
    monkeypatch.setenv("SANDBOX_API", "http://env:1")
    monkeypatch.setenv("SANDBOX_ADMIN_KEY", "admin-env")

    sandbox = Sandbox("sbx1")

    assert (sandbox.api, token_of(sandbox)) == ("http://env:1", "admin-env")


def test_sandbox_token_comes_before_sandbox_admin_key(home, monkeypatch):
    monkeypatch.setenv("SANDBOX_TOKEN", "turn-token")
    monkeypatch.setenv("SANDBOX_ADMIN_KEY", "admin-env")

    assert token_of(Sandbox("sbx1")) == "turn-token"


def test_arguments_come_first(home, monkeypatch):
    write_config(home)
    monkeypatch.setenv("SANDBOX_API", "http://env:1")
    monkeypatch.setenv("SANDBOX_TOKEN", "turn-token")

    sandbox = Sandbox("sbx1", api="http://arg:2", token="arg-key")

    assert (sandbox.api, token_of(sandbox)) == ("http://arg:2", "arg-key")


def test_from_env_and_create_use_the_same_order(home, monkeypatch):
    write_config(home)
    monkeypatch.setenv("SANDBOX_ID", "sbx7")

    attached = Sandbox.from_env()
    assert (attached.api, token_of(attached)) == ("http://config:9000", "config-key")

    seen = {}

    def fake_call(method, url, timeout, headers):
        seen.update(url=url, headers=headers)
        return type("Response", (), {"json": lambda self: {"id": "sbx9"}})()

    monkeypatch.setattr("penguinbox.sandbox._call_api", fake_call)
    created = Sandbox.create()

    assert seen == {"url": "http://config:9000/sandboxes", "headers": {"Authorization": "Bearer config-key"}}
    assert (created.api, token_of(created)) == ("http://config:9000", "config-key")


## THE SAVED KEY GOES ONLY TO THE SAVED ADDRESS ##

def test_an_address_from_the_environment_gets_no_saved_key(home, monkeypatch):
    write_config(home)
    monkeypatch.setenv("SANDBOX_API", "http://teammate:8000")

    sandbox = Sandbox("sbx1")

    assert (sandbox.api, token_of(sandbox)) == ("http://teammate:8000", None)


def test_an_address_given_as_an_argument_gets_no_saved_key(home):
    write_config(home)

    assert token_of(Sandbox("sbx1", api="http://staging:8000")) is None


def test_the_config_file_is_read_once_per_sandbox(home, monkeypatch):
    write_config(home)
    loads = []
    real_load = config.load
    monkeypatch.setattr(config, "load", lambda: loads.append(1) or real_load())

    Sandbox("sbx1")

    assert len(loads) == 1


## A BAD CONFIG IS ABSENT ##

@pytest.mark.parametrize("text", ["this is = not [toml", 'api = 5\nadmin_key = ["x"]\n'])
def test_a_config_that_does_not_parse_or_has_wrong_types_counts_as_absent(home, text):
    write_config(home, text)

    sandbox = Sandbox("sbx1")

    assert (sandbox.api, token_of(sandbox)) == ("http://localhost:8000", None)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_an_unreadable_config_counts_as_absent(home):
    path = write_config(home)
    path.chmod(0)

    sandbox = Sandbox("sbx1")

    assert (sandbox.api, token_of(sandbox)) == ("http://localhost:8000", None)


## WRITING ##

def test_saving_writes_every_field_readable_only_by_the_owner(home):
    config.save({"api": "http://localhost:8000", "admin_key": 'k"ey\\', "vm": "v", "zone": "z", "project": "p"})

    path = home / ".config" / "penguinbox" / "config.toml"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert config.load() == {"api": "http://localhost:8000", "admin_key": 'k"ey\\', "vm": "v", "zone": "z", "project": "p"}


def test_saving_again_replaces_the_file_and_keeps_it_private(home):
    path = write_config(home)
    path.chmod(0o644)

    config.save({"api": "a", "admin_key": "new", "vm": "v", "zone": "z", "project": "p"})

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert config.load()["admin_key"] == "new"
