import json
import re
import threading
import time
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient

import host_manager
from api import auth, db
from api.main import app, iter_event_lines
from api.models import CreateSandboxResponse, EventType, SandboxState, TurnState
from runner import runner


ID_PATTERN = re.compile(r"sbx_[0-9a-f]{32}")
ADMIN_KEY = "test-admin-key"


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Calls the API with the admin key, like the chat app does."""
    monkeypatch.setenv("SBX_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("SANDBOX_ADMIN_KEY", ADMIN_KEY)
    db.create_tables()
    with TestClient(app, headers={"Authorization": f"Bearer {ADMIN_KEY}"}) as test_client:
        yield test_client


def remember_slot(sandbox_id: str, n: int) -> None:
    """Records the slot a fake boot would have claimed."""
    with closing(db.connect()) as conn:
        conn.execute("INSERT INTO slots (n, sandbox_id) VALUES (?, ?)", (n, sandbox_id))


def test_create_returns_a_running_sandbox(client, monkeypatch):
    def boot(sandbox_id: str | None = None) -> host_manager.Sandbox:
        remember_slot(sandbox_id, 4)
        return host_manager.Sandbox(
            id=sandbox_id,
            n=4,
            ip=host_manager.guest_ip_for(4),
            pid=10,
            boot_seconds=1.25,
        )

    monkeypatch.setattr(host_manager, "create_sandbox", boot)
    response = client.post("/sandboxes")

    assert response.status_code == 201
    created = CreateSandboxResponse.model_validate(response.json())
    assert ID_PATTERN.fullmatch(created.id)
    assert created.state == SandboxState.RUNNING
    assert created.ip == "10.201.0.4"
    assert created.boot_seconds == 1.25
    row = db.get_sandbox(created.id)
    assert row is not None
    assert row.state == SandboxState.RUNNING
    assert row.n == 4


def test_two_creates_get_different_ids(client, monkeypatch):
    made = {"n": 0}

    def boot(sandbox_id: str | None = None) -> host_manager.Sandbox:
        made["n"] += 1
        n = made["n"]
        remember_slot(sandbox_id, n)
        return host_manager.Sandbox(
            id=sandbox_id,
            n=n,
            ip=host_manager.guest_ip_for(n),
            pid=100 + n,
            boot_seconds=0.5,
        )

    monkeypatch.setattr(host_manager, "create_sandbox", boot)
    first = client.post("/sandboxes")
    second = client.post("/sandboxes")

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] != second.json()["id"]


def test_failed_boot_marks_the_row_destroyed(client, monkeypatch):
    def boom(sandbox_id: str | None = None) -> host_manager.Sandbox:
        raise RuntimeError("boot failed")

    monkeypatch.setattr(host_manager, "create_sandbox", boom)
    response = client.post("/sandboxes")

    assert response.status_code == 500
    assert response.json()["detail"] == "Sandbox failed to start"
    rows = db.list_sandboxes()
    assert len(rows) == 1
    assert rows[0].state == SandboxState.DESTROYED
    assert rows[0].n is None


def test_full_host_answers_503_and_marks_the_row_destroyed(client, monkeypatch):
    def full(sandbox_id: str | None = None) -> host_manager.Sandbox:
        raise host_manager.NoFreeSlotsError("all 250 sandbox slots are in use")

    monkeypatch.setattr(host_manager, "create_sandbox", full)
    response = client.post("/sandboxes")

    assert response.status_code == 503
    assert response.json()["detail"] == "No sandbox slots available"
    rows = db.list_sandboxes()
    assert len(rows) == 1
    assert rows[0].state == SandboxState.DESTROYED


def boot_into_slot(sandbox_id: str | None, n: int) -> host_manager.Sandbox:
    """Pretends a boot claimed slot n and came up healthy."""
    remember_slot(sandbox_id, n)
    return host_manager.Sandbox(
        id=sandbox_id,
        n=n,
        ip=host_manager.guest_ip_for(n),
        pid=10 + n,
        boot_seconds=1.25,
    )


def test_list_is_empty_before_any_sandbox(client):
    response = client.get("/sandboxes")

    assert response.status_code == 200
    assert response.json() == {"sandboxes": []}


def test_list_shows_a_running_sandbox(client, monkeypatch):
    monkeypatch.setattr(host_manager, "create_sandbox", lambda sandbox_id=None: boot_into_slot(sandbox_id, 4))
    created = client.post("/sandboxes").json()

    response = client.get("/sandboxes")

    assert response.status_code == 200
    assert response.json() == {
        "sandboxes": [
            {
                "id": created["id"],
                "state": "running",
                "ip": "10.201.0.4",
                "created_at": created["created_at"],
                "updated_at": created["updated_at"],
                "turn_state": "idle",
                "paused_at": None,
            }
        ]
    }


def test_list_keeps_destroyed_rows_oldest_first(client, monkeypatch):
    times = iter([1_000, 1_000, 2_000, 2_000])
    monkeypatch.setattr(db, "now", lambda: next(times))

    def boot(sandbox_id: str | None = None) -> host_manager.Sandbox:
        return boot_into_slot(sandbox_id, 4)

    def boom(sandbox_id: str | None = None) -> host_manager.Sandbox:
        raise RuntimeError("boot failed")

    monkeypatch.setattr(host_manager, "create_sandbox", boot)
    first = client.post("/sandboxes")
    monkeypatch.setattr(host_manager, "create_sandbox", boom)
    second = client.post("/sandboxes")

    response = client.get("/sandboxes")
    sandboxes = response.json()["sandboxes"]
    destroyed_id = next(row.id for row in db.list_sandboxes() if row.state == SandboxState.DESTROYED)

    assert first.status_code == 201
    assert second.status_code == 500
    assert response.status_code == 200
    assert [item["id"] for item in sandboxes] == [first.json()["id"], destroyed_id]
    assert sandboxes[0]["state"] == "running"
    assert sandboxes[0]["ip"] == "10.201.0.4"
    assert sandboxes[0]["created_at"] == 1_000
    assert sandboxes[1]["state"] == "destroyed"
    assert sandboxes[1]["ip"] is None
    assert sandboxes[1]["created_at"] == 2_000
    assert "n" not in sandboxes[0]
    assert "boot_seconds" not in sandboxes[0]


def test_get_returns_one_running_sandbox(client, monkeypatch):
    monkeypatch.setattr(host_manager, "create_sandbox", lambda sandbox_id=None: boot_into_slot(sandbox_id, 4))
    created = client.post("/sandboxes").json()

    response = client.get(f"/sandboxes/{created['id']}")

    assert response.status_code == 200
    assert response.json() == {
        "id": created["id"],
        "state": "running",
        "ip": "10.201.0.4",
        "created_at": created["created_at"],
        "updated_at": created["updated_at"],
        "turn_state": "idle",
        "paused_at": None,
    }


def test_get_unknown_id_is_not_found(client):
    response = client.get("/sandboxes/unknown")

    assert response.status_code == 404
    assert response.json() == {"detail": "Sandbox not found"}


def test_get_destroyed_sandbox_is_still_found(client, monkeypatch):
    def boom(sandbox_id: str | None = None) -> host_manager.Sandbox:
        raise RuntimeError("boot failed")

    monkeypatch.setattr(host_manager, "create_sandbox", boom)
    client.post("/sandboxes")
    sandbox_id = db.list_sandboxes()[0].id

    response = client.get(f"/sandboxes/{sandbox_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == sandbox_id
    assert body["state"] == "destroyed"
    assert body["ip"] is None


def fake_destroy(calls: list[str]):
    """Pretends the host manager (host_manager.py) stopped the VM and freed its slot."""
    def destroy(sandbox_id: str) -> None:
        calls.append(sandbox_id)
        with closing(db.connect()) as conn:
            conn.execute("DELETE FROM slots WHERE sandbox_id = ?", (sandbox_id,))
    return destroy


def test_delete_tears_down_a_running_sandbox_once(client, monkeypatch):
    monkeypatch.setattr(host_manager, "create_sandbox", lambda sandbox_id=None: boot_into_slot(sandbox_id, 4))
    calls: list[str] = []
    monkeypatch.setattr(host_manager, "destroy_sandbox", fake_destroy(calls))
    created = client.post("/sandboxes").json()

    first = client.delete(f"/sandboxes/{created['id']}")
    second = client.delete(f"/sandboxes/{created['id']}")
    row = db.get_sandbox(created["id"])

    assert first.status_code == 200
    assert first.json() == {"ok": True}
    assert second.status_code == 200
    assert second.json() == {"ok": True}
    assert calls == [created["id"]]
    assert row is not None
    assert row.state == SandboxState.DESTROYED
    assert row.n is None
    fetched = client.get(f"/sandboxes/{created['id']}")
    assert fetched.json()["state"] == "destroyed"
    assert fetched.json()["ip"] is None


def test_delete_unknown_id_is_not_found(client, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(host_manager, "destroy_sandbox", fake_destroy(calls))

    response = client.delete("/sandboxes/unknown")

    assert response.status_code == 404
    assert response.json() == {"detail": "Sandbox not found"}
    assert calls == []


def test_delete_skips_a_sandbox_that_is_already_destroyed(client, monkeypatch):
    def boom(sandbox_id: str | None = None) -> host_manager.Sandbox:
        raise RuntimeError("boot failed")

    monkeypatch.setattr(host_manager, "create_sandbox", boom)
    calls: list[str] = []
    monkeypatch.setattr(host_manager, "destroy_sandbox", fake_destroy(calls))
    client.post("/sandboxes")
    sandbox_id = db.list_sandboxes()[0].id

    response = client.delete(f"/sandboxes/{sandbox_id}")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert calls == []
    assert db.get_sandbox(sandbox_id).state == SandboxState.DESTROYED


def test_delete_tears_down_a_sandbox_that_is_still_starting(client, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(host_manager, "destroy_sandbox", fake_destroy(calls))
    sandbox_id = "sbx_" + "a" * 32
    db.insert_sandbox(sandbox_id)

    response = client.delete(f"/sandboxes/{sandbox_id}")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert calls == [sandbox_id]
    assert db.get_sandbox(sandbox_id).state == SandboxState.DESTROYED


def make_running_sandbox(client, monkeypatch) -> str:
    """Creates one running sandbox through the API and returns its id."""
    monkeypatch.setattr(host_manager, "create_sandbox", lambda sandbox_id=None: boot_into_slot(sandbox_id, 4))
    return client.post("/sandboxes").json()["id"]


def scripted_exec(calls: list[dict], result: dict):
    """Pretends the sandbox manager (sandbox_manager/) ran a command and records what it was asked."""
    def run(sandbox_id: str, cmd: str, cwd: str = "/root", background: bool = False, timeout: int = 600) -> dict:
        calls.append({
            "sandbox_id": sandbox_id,
            "cmd": cmd,
            "cwd": cwd,
            "background": background,
            "timeout": timeout,
        })
        return result
    return run


def guest_http_error(status: int, message: str) -> httpx.HTTPStatusError:
    """Builds the error httpx raises when the sandbox manager answers with an HTTP error."""
    request = httpx.Request("POST", "http://guest/exec")
    response = httpx.Response(status, json={"error": message}, request=request)
    return httpx.HTTPStatusError(message, request=request, response=response)


def test_exec_returns_a_finished_command(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    calls: list[dict] = []
    monkeypatch.setattr(host_manager, "exec", scripted_exec(calls, {
        "exit_code": 0,
        "stdout": "Linux\n",
        "stderr": "",
        "timed_out": False,
    }))

    response = client.post(f"/sandboxes/{sandbox_id}/exec", json={"cmd": "uname -a"})

    assert response.status_code == 200
    assert response.json() == {
        "exit_code": 0,
        "stdout": "Linux\n",
        "stderr": "",
        "timed_out": False,
    }
    assert calls == [{
        "sandbox_id": sandbox_id,
        "cmd": "uname -a",
        "cwd": "/root",
        "background": False,
        "timeout": 600,
    }]


def test_exec_returns_a_pid_for_a_background_command(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    calls: list[dict] = []
    monkeypatch.setattr(host_manager, "exec", scripted_exec(calls, {"pid": 481}))

    response = client.post(
        f"/sandboxes/{sandbox_id}/exec",
        json={"cmd": "npm start", "background": True},
    )

    assert response.status_code == 200
    assert response.json() == {"pid": 481}
    assert calls[0]["background"] is True
    assert calls[0]["cmd"] == "npm start"


def test_exec_reports_a_command_timeout_in_the_body(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    monkeypatch.setattr(host_manager, "exec", scripted_exec([], {
        "exit_code": 124,
        "stdout": "",
        "stderr": "",
        "timed_out": True,
    }))

    response = client.post(
        f"/sandboxes/{sandbox_id}/exec",
        json={"cmd": "sleep 999", "timeout": 1},
    )

    assert response.status_code == 200
    assert response.json()["exit_code"] == 124
    assert response.json()["timed_out"] is True


def test_exec_unknown_id_is_not_found(client, monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(host_manager, "exec", scripted_exec(calls, {}))

    response = client.post("/sandboxes/unknown/exec", json={"cmd": "true"})

    assert response.status_code == 404
    assert response.json() == {"detail": "Sandbox not found"}
    assert calls == []


def test_exec_rejects_a_sandbox_that_is_not_running(client, monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(host_manager, "exec", scripted_exec(calls, {}))
    starting_id = "sbx_" + "a" * 32
    db.insert_sandbox(starting_id)

    def boom(sandbox_id: str | None = None) -> host_manager.Sandbox:
        raise RuntimeError("boot failed")

    monkeypatch.setattr(host_manager, "create_sandbox", boom)
    client.post("/sandboxes")
    destroyed_id = next(row.id for row in db.list_sandboxes() if row.state == SandboxState.DESTROYED)

    starting = client.post(f"/sandboxes/{starting_id}/exec", json={"cmd": "true"})
    destroyed = client.post(f"/sandboxes/{destroyed_id}/exec", json={"cmd": "true"})

    assert starting.status_code == 409
    assert destroyed.status_code == 409
    assert starting.json() == {"detail": "Sandbox is not running"}
    assert destroyed.json() == {"detail": "Sandbox is not running"}
    assert calls == []


def test_exec_rejects_a_request_that_breaks_the_type(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    calls: list[dict] = []
    monkeypatch.setattr(host_manager, "exec", scripted_exec(calls, {}))

    empty_cmd = client.post(f"/sandboxes/{sandbox_id}/exec", json={"cmd": ""})
    huge_timeout = client.post(
        f"/sandboxes/{sandbox_id}/exec",
        json={"cmd": "true", "timeout": 3601},
    )

    assert empty_cmd.status_code == 422
    assert huge_timeout.status_code == 422
    assert calls == []


def test_exec_passes_a_guest_client_error_through(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)

    def reject(*args, **kwargs):
        raise guest_http_error(400, "cwd does not exist: /missing")

    monkeypatch.setattr(host_manager, "exec", reject)
    response = client.post(
        f"/sandboxes/{sandbox_id}/exec",
        json={"cmd": "true", "cwd": "/missing"},
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "cwd does not exist: /missing"}


def test_exec_turns_a_dead_guest_into_bad_gateway(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)

    def down(*args, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(host_manager, "exec", down)
    response = client.post(f"/sandboxes/{sandbox_id}/exec", json={"cmd": "true"})

    assert response.status_code == 502
    assert response.json() == {"detail": "Guest agent failed"}



def tool_events(sandbox_id: str) -> list:
    """Gives back the sandbox's tool_started and tool_completed events, oldest first."""
    kinds = (EventType.TOOL_STARTED, EventType.TOOL_COMPLETED)
    return [event for event in db.list_events(sandbox_id) if event.type in kinds]


def test_exec_records_the_command_as_an_open_then_closed_tool_call(client, monkeypatch):
    """While a command runs, the log shows an open tool call, so the sandbox isn't paused under it."""
    sandbox_id = make_running_sandbox(client, monkeypatch)
    monkeypatch.setattr(host_manager, "exec", scripted_exec([], {
        "exit_code": 0, "stdout": "", "stderr": "", "timed_out": False,
    }))

    client.post(f"/sandboxes/{sandbox_id}/exec", json={"cmd": "sleep 60"})

    started, completed = tool_events(sandbox_id)
    assert started.type == EventType.TOOL_STARTED
    assert started.data["name"] == "exec"
    assert started.data["arguments"] == {"cmd": "sleep 60"}
    assert completed.type == EventType.TOOL_COMPLETED
    assert completed.data["tool_call_id"] == started.data["tool_call_id"]


def test_exec_closes_its_tool_call_when_the_guest_fails(client, monkeypatch):
    """A failed command still closes its tool call, so the sandbox doesn't look busy forever."""
    sandbox_id = make_running_sandbox(client, monkeypatch)

    def down(*args, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(host_manager, "exec", down)
    client.post(f"/sandboxes/{sandbox_id}/exec", json={"cmd": "true"})

    kinds = [event.type for event in tool_events(sandbox_id)]
    assert kinds == [EventType.TOOL_STARTED, EventType.TOOL_COMPLETED]


def test_a_background_exec_records_no_tool_call(client, monkeypatch):
    """A background command returns at once, so there is no call to keep open."""
    sandbox_id = make_running_sandbox(client, monkeypatch)
    monkeypatch.setattr(host_manager, "exec", scripted_exec([], {"pid": 481}))

    client.post(f"/sandboxes/{sandbox_id}/exec", json={"cmd": "npm start", "background": True})

    assert tool_events(sandbox_id) == []

class MemoryFiles:
    """A stand-in for the files inside one sandbox."""

    def __init__(self) -> None:
        self.saved: dict[tuple[str, str], str] = {}

    def read(self, sandbox_id: str, path: str) -> str:
        try:
            return self.saved[(sandbox_id, path)]
        except KeyError as error:
            raise FileNotFoundError(path) from error

    def write(self, sandbox_id: str, path: str, content: str) -> None:
        self.saved[(sandbox_id, path)] = content


def test_write_then_read_round_trips_the_file(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    files = MemoryFiles()
    monkeypatch.setattr(host_manager, "read_file", files.read)
    monkeypatch.setattr(host_manager, "write_file", files.write)

    written = client.put(
        f"/sandboxes/{sandbox_id}/files",
        params={"path": "/tmp/hello.txt"},
        content="Hello from FastAPI",
        headers={"Content-Type": "text/plain"},
    )
    read = client.get(
        f"/sandboxes/{sandbox_id}/files",
        params={"path": "/tmp/hello.txt"},
    )

    assert written.status_code == 200
    assert written.json() == {"ok": True}
    assert read.status_code == 200
    assert read.text == "Hello from FastAPI"
    assert read.headers["content-type"].startswith("text/plain")


def test_write_replaces_the_old_text(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    files = MemoryFiles()
    monkeypatch.setattr(host_manager, "read_file", files.read)
    monkeypatch.setattr(host_manager, "write_file", files.write)
    url = f"/sandboxes/{sandbox_id}/files"
    client.put(url, params={"path": "/tmp/hello.txt"}, content="first")
    client.put(url, params={"path": "/tmp/hello.txt"}, content="second")

    read = client.get(url, params={"path": "/tmp/hello.txt"})

    assert read.status_code == 200
    assert read.text == "second"


def test_read_missing_file_is_not_found(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    files = MemoryFiles()
    monkeypatch.setattr(host_manager, "read_file", files.read)

    response = client.get(
        f"/sandboxes/{sandbox_id}/files",
        params={"path": "/tmp/missing.txt"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "no such file: /tmp/missing.txt"}


def test_files_unknown_sandbox_is_not_found(client, monkeypatch):
    files = MemoryFiles()
    monkeypatch.setattr(host_manager, "read_file", files.read)
    monkeypatch.setattr(host_manager, "write_file", files.write)

    read = client.get("/sandboxes/unknown/files", params={"path": "/tmp/hello.txt"})
    write = client.put(
        "/sandboxes/unknown/files",
        params={"path": "/tmp/hello.txt"},
        content="hello",
    )

    assert read.status_code == 404
    assert write.status_code == 404
    assert read.json() == {"detail": "Sandbox not found"}
    assert write.json() == {"detail": "Sandbox not found"}
    assert files.saved == {}


def test_files_reject_a_sandbox_that_is_not_running(client, monkeypatch):
    files = MemoryFiles()
    monkeypatch.setattr(host_manager, "read_file", files.read)
    monkeypatch.setattr(host_manager, "write_file", files.write)
    starting_id = "sbx_" + "b" * 32
    db.insert_sandbox(starting_id)

    def boom(sandbox_id: str | None = None) -> host_manager.Sandbox:
        raise RuntimeError("boot failed")

    monkeypatch.setattr(host_manager, "create_sandbox", boom)
    client.post("/sandboxes")
    destroyed_id = next(row.id for row in db.list_sandboxes() if row.state == SandboxState.DESTROYED)

    for sandbox_id in (starting_id, destroyed_id):
        read = client.get(f"/sandboxes/{sandbox_id}/files", params={"path": "/tmp/hello.txt"})
        write = client.put(
            f"/sandboxes/{sandbox_id}/files",
            params={"path": "/tmp/hello.txt"},
            content="hello",
        )
        assert read.status_code == 409
        assert write.status_code == 409
        assert read.json() == {"detail": "Sandbox is not running"}
        assert write.json() == {"detail": "Sandbox is not running"}
    assert files.saved == {}


def test_files_require_a_path(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    files = MemoryFiles()
    monkeypatch.setattr(host_manager, "read_file", files.read)
    monkeypatch.setattr(host_manager, "write_file", files.write)

    read = client.get(f"/sandboxes/{sandbox_id}/files")
    write = client.put(f"/sandboxes/{sandbox_id}/files", content="hello")

    assert read.status_code == 422
    assert write.status_code == 422
    assert files.saved == {}


def test_write_passes_a_guest_client_error_through(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)

    def reject(*args, **kwargs):
        raise guest_http_error(400, "?path= must be an absolute path")

    monkeypatch.setattr(host_manager, "write_file", reject)
    response = client.put(
        f"/sandboxes/{sandbox_id}/files",
        params={"path": "tmp/hello.txt"},
        content="hello",
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "?path= must be an absolute path"}


def test_read_turns_a_dead_guest_into_bad_gateway(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)

    def down(*args, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(host_manager, "read_file", down)
    response = client.get(
        f"/sandboxes/{sandbox_id}/files",
        params={"path": "/tmp/hello.txt"},
    )

    assert response.status_code == 502
    assert response.json() == {"detail": "Guest agent failed"}


def test_write_rejects_bytes_that_are_not_text(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    files = MemoryFiles()
    monkeypatch.setattr(host_manager, "write_file", files.write)

    response = client.put(
        f"/sandboxes/{sandbox_id}/files",
        params={"path": "/tmp/hello.txt"},
        content=b"\xff",
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "File body must be text"}
    assert files.saved == {}


# ---------------------------------------------------------------------------
# Messages and events
# ---------------------------------------------------------------------------

TURN_WAIT = 5   # seconds a test waits for the background turn thread


class FakeRunner:
    """
    Stands in for runner.run_turn
    records which sandboxes it was started for
    finish=True ends the turn like a real agent that exits 0; otherwise the turn stays running
    """

    def __init__(self, finish: bool):
        self.finish = finish
        self.started: list[str] = []
        self.done = threading.Event()

    def run_turn(self, sandbox_id: str) -> None:
        self.started.append(sandbox_id)
        if self.finish:
            db.append_event(sandbox_id, EventType.TURN_FINISHED, {"exit_code": 0})
            db.set_turn_state(sandbox_id, TurnState.IDLE)
        self.done.set()

    def wait(self) -> None:
        """Blocks until the turn thread has run, and resets for the next turn."""
        assert self.done.wait(TURN_WAIT), "the turn never started"
        self.done.clear()


def fake_runner(monkeypatch, finish: bool = False) -> FakeRunner:
    fake = FakeRunner(finish)
    monkeypatch.setattr(runner, "run_turn", fake.run_turn)
    return fake


def test_message_becomes_event_one_and_starts_a_turn(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    fake = fake_runner(monkeypatch)

    response = client.post(f"/sandboxes/{sandbox_id}/messages", json={"text": "hi"})

    assert response.status_code == 202
    assert response.json() == {"seq": 1}
    fake.wait()
    assert fake.started == [sandbox_id]
    assert client.get(f"/sandboxes/{sandbox_id}").json()["turn_state"] == "working"


def test_events_after_zero_returns_the_message(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    fake = fake_runner(monkeypatch)
    client.post(f"/sandboxes/{sandbox_id}/messages", json={"text": "hi"})
    fake.wait()

    response = client.get(f"/sandboxes/{sandbox_id}/events", params={"after": 0})

    assert response.status_code == 200
    events = response.json()["events"]
    assert len(events) == 1
    assert events[0]["seq"] == 1
    assert events[0]["type"] == "user_message"
    assert events[0]["data"] == {"text": "hi"}
    assert isinstance(events[0]["at"], int)


def test_events_after_defaults_to_zero(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    fake = fake_runner(monkeypatch)
    client.post(f"/sandboxes/{sandbox_id}/messages", json={"text": "hi"})
    fake.wait()

    response = client.get(f"/sandboxes/{sandbox_id}/events")

    assert [event["seq"] for event in response.json()["events"]] == [1]


def test_events_after_the_last_seq_returns_nothing(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    fake = fake_runner(monkeypatch)
    client.post(f"/sandboxes/{sandbox_id}/messages", json={"text": "hi"})
    fake.wait()

    response = client.get(f"/sandboxes/{sandbox_id}/events", params={"after": 1})

    assert response.status_code == 200
    assert response.json() == {"events": []}


def test_second_message_during_a_turn_is_a_conflict(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    fake = fake_runner(monkeypatch)
    client.post(f"/sandboxes/{sandbox_id}/messages", json={"text": "first"})
    fake.wait()

    second = client.post(f"/sandboxes/{sandbox_id}/messages", json={"text": "second"})

    assert second.status_code == 409
    assert second.json() == {"detail": "A turn is already running"}
    assert fake.started == [sandbox_id]
    events = client.get(f"/sandboxes/{sandbox_id}/events").json()["events"]
    assert [event["data"] for event in events] == [{"text": "first"}]


def test_message_after_the_turn_ends_is_accepted(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    fake = fake_runner(monkeypatch, finish=True)
    client.post(f"/sandboxes/{sandbox_id}/messages", json={"text": "first"})
    fake.wait()

    second = client.post(f"/sandboxes/{sandbox_id}/messages", json={"text": "second"})
    fake.wait()

    assert second.status_code == 202
    assert second.json() == {"seq": 3}
    events = client.get(f"/sandboxes/{sandbox_id}/events").json()["events"]
    assert [event["type"] for event in events] == [
        "user_message",
        "turn_finished",
        "user_message",
        "turn_finished",
    ]


def test_message_to_an_unknown_sandbox_is_not_found(client, monkeypatch):
    fake = fake_runner(monkeypatch)

    response = client.post(f"/sandboxes/sbx_{'0' * 32}/messages", json={"text": "hi"})

    assert response.status_code == 404
    assert fake.started == []


def test_message_to_a_sandbox_that_is_not_running_is_a_conflict(client, monkeypatch):
    fake = fake_runner(monkeypatch)
    starting_id = "sbx_" + "a" * 32
    db.insert_sandbox(starting_id)

    response = client.post(f"/sandboxes/{starting_id}/messages", json={"text": "hi"})

    assert response.status_code == 409
    assert response.json() == {"detail": "Sandbox is not running"}
    assert fake.started == []
    assert db.list_events(starting_id) == []
    assert db.get_sandbox(starting_id).turn_state == TurnState.IDLE


def test_message_needs_text(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    fake = fake_runner(monkeypatch)

    empty = client.post(f"/sandboxes/{sandbox_id}/messages", json={"text": ""})
    missing = client.post(f"/sandboxes/{sandbox_id}/messages", json={})

    assert empty.status_code == 422
    assert missing.status_code == 422
    assert fake.started == []
    assert db.get_sandbox(sandbox_id).turn_state == TurnState.IDLE


def test_events_of_an_unknown_sandbox_are_not_found(client):
    response = client.get(f"/sandboxes/sbx_{'0' * 32}/events")

    assert response.status_code == 404


def test_events_reject_a_negative_after(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)

    response = client.get(f"/sandboxes/{sandbox_id}/events", params={"after": -1})

    assert response.status_code == 422


def stream_lines(response) -> list[dict]:
    """The JSON events in a finished event stream."""
    return [json.loads(line) for line in response.iter_lines() if line]


def test_the_stream_sends_the_backlog_then_ends_when_destroyed(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    db.append_event(sandbox_id, EventType.USER_MESSAGE, {"text": "hi"})
    db.append_event(sandbox_id, EventType.TURN_FINISHED, {"exit_code": 0})
    db.set_state(sandbox_id, SandboxState.DESTROYED)

    with client.stream("GET", f"/sandboxes/{sandbox_id}/events/stream") as response:
        assert response.status_code == 200
        lines = stream_lines(response)

    assert [line["type"] for line in lines] == ["user_message", "turn_finished"]
    assert lines[0]["data"] == {"text": "hi"}
    assert lines[1]["seq"] == 2


def test_the_stream_after_a_seq_skips_what_the_client_has(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    db.append_event(sandbox_id, EventType.USER_MESSAGE, {"text": "hi"})
    db.append_event(sandbox_id, EventType.TURN_FINISHED, {"exit_code": 0})
    db.set_state(sandbox_id, SandboxState.DESTROYED)

    with client.stream("GET", f"/sandboxes/{sandbox_id}/events/stream", params={"after": 1}) as response:
        lines = stream_lines(response)

    assert [line["seq"] for line in lines] == [2]


def test_the_stream_sends_an_event_appended_while_it_is_open(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    lines = iter_event_lines(sandbox_id, 0)
    found: dict = {}

    def pull() -> None:
        found["line"] = next(line for line in lines if line.strip())

    thread = threading.Thread(target=pull)
    thread.start()
    deadline = time.monotonic() + TURN_WAIT
    while "line" not in found and time.monotonic() < deadline:
        db.append_event(sandbox_id, EventType.PAUSED, {"paused_at": 10})
        thread.join(0.05)
    thread.join(TURN_WAIT)
    lines.close()

    assert "line" in found
    event = json.loads(found["line"])
    assert event["type"] == "paused"
    assert event["data"] == {"paused_at": 10}


def test_each_sandbox_counts_its_own_seq(client):
    first_id = "sbx_" + "a" * 32
    second_id = "sbx_" + "b" * 32
    db.insert_sandbox(first_id)
    db.insert_sandbox(second_id)

    first_seqs = [
        db.append_event(first_id, EventType.AGENT_OUTPUT, {"text": "one"}),
        db.append_event(first_id, EventType.AGENT_OUTPUT, {"text": "two"}),
    ]
    second_seq = db.append_event(second_id, EventType.AGENT_OUTPUT, {"text": "one"})

    assert first_seqs == [1, 2]
    assert second_seq == 1


# ---------------------------------------------------------------------------
# Auth (2f)
# ---------------------------------------------------------------------------

def no_key(client) -> dict:
    """Headers that replace the admin key with nothing."""
    return {"Authorization": ""}


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_no_key_is_unauthorized(client):
    response = client.get("/sandboxes", headers=no_key(client))

    assert response.status_code == 401


def test_pause_and_resume_need_the_admin_key(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)

    paused = client.post(f"/sandboxes/{sandbox_id}/pause", headers=no_key(client))
    resumed = client.post(f"/sandboxes/{sandbox_id}/resume", headers=no_key(client))

    assert [paused.status_code, resumed.status_code] == [401, 401]
    assert db.get_sandbox(sandbox_id).state == SandboxState.RUNNING


def test_a_wrong_key_is_unauthorized(client):
    response = client.get("/sandboxes", headers=bearer("not-the-key"))

    assert response.status_code == 401


def test_a_turn_token_can_exec_and_use_files_on_its_own_sandbox(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    monkeypatch.setattr(host_manager, "exec", scripted_exec([], {"exit_code": 0, "stdout": "", "stderr": "", "timed_out": False}))
    monkeypatch.setattr(host_manager, "read_file", lambda sandbox_id, path: "hi")
    monkeypatch.setattr(host_manager, "write_file", lambda sandbox_id, path, content: None)
    token = auth.new_turn_token(sandbox_id)

    executed = client.post(f"/sandboxes/{sandbox_id}/exec", json={"cmd": "true"}, headers=bearer(token))
    written = client.put(f"/sandboxes/{sandbox_id}/files", params={"path": "/root/a"}, content=b"hi", headers=bearer(token))
    read = client.get(f"/sandboxes/{sandbox_id}/files", params={"path": "/root/a"}, headers=bearer(token))

    assert [executed.status_code, written.status_code, read.status_code] == [200, 200, 200]


def test_a_turn_token_cannot_touch_another_sandbox(client, monkeypatch):
    own_id = make_running_sandbox(client, monkeypatch)
    other_id = "sbx_" + "b" * 32
    token = auth.new_turn_token(own_id)

    executed = client.post(f"/sandboxes/{other_id}/exec", json={"cmd": "true"}, headers=bearer(token))
    read = client.get(f"/sandboxes/{other_id}/files", params={"path": "/root/a"}, headers=bearer(token))

    assert executed.status_code == 403
    assert read.status_code == 403


def test_a_turn_token_cannot_call_admin_routes(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    token = auth.new_turn_token(sandbox_id)

    responses = [
        client.delete(f"/sandboxes/{sandbox_id}", headers=bearer(token)),
        client.get("/sandboxes", headers=bearer(token)),
        client.post("/sandboxes", headers=bearer(token)),
        client.post(f"/sandboxes/{sandbox_id}/messages", json={"text": "hi"}, headers=bearer(token)),
        client.get(f"/sandboxes/{sandbox_id}/events", headers=bearer(token)),
        client.get(f"/sandboxes/{sandbox_id}/events/stream", headers=bearer(token)),
        client.post(f"/sandboxes/{sandbox_id}/pause", headers=bearer(token)),
        client.post(f"/sandboxes/{sandbox_id}/resume", headers=bearer(token)),
    ]

    assert [response.status_code for response in responses] == [403] * 8
    assert db.get_sandbox(sandbox_id).state == SandboxState.RUNNING


def test_a_dropped_turn_token_stops_working(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)
    token = auth.new_turn_token(sandbox_id)
    auth.drop_turn_token(token)

    response = client.post(f"/sandboxes/{sandbox_id}/exec", json={"cmd": "true"}, headers=bearer(token))

    assert response.status_code == 401


def test_the_server_refuses_to_start_without_an_admin_key(tmp_path, monkeypatch):
    monkeypatch.setenv("SBX_DB", str(tmp_path / "state.db"))
    monkeypatch.delenv("SANDBOX_ADMIN_KEY", raising=False)

    with pytest.raises(RuntimeError, match="SANDBOX_ADMIN_KEY"):
        with TestClient(app):
            pass


# ---------------------------------------------------------------------------
# Turn events from agents outside the host (Claude Code hooks)
# ---------------------------------------------------------------------------

def test_a_turn_event_is_saved_to_the_log(client, monkeypatch):
    """A hook's turn_started lands in the log, so the pause judge sees a turn running."""
    sandbox_id = make_running_sandbox(client, monkeypatch)

    response = client.post(f"/sandboxes/{sandbox_id}/events", json={"type": "turn_started"})

    assert response.status_code == 201
    saved = db.list_events(sandbox_id)[-1]
    assert response.json() == {"seq": saved.seq}
    assert saved.type == EventType.TURN_STARTED
    assert saved.data == {}


def test_a_question_event_keeps_its_text(client, monkeypatch):
    sandbox_id = make_running_sandbox(client, monkeypatch)

    client.post(f"/sandboxes/{sandbox_id}/events", json={"type": "question", "text": "Allow npm install?"})

    saved = db.list_events(sandbox_id)[-1]
    assert saved.type == EventType.QUESTION
    assert saved.data == {"text": "Allow npm install?"}


def test_only_turn_events_can_be_posted(client, monkeypatch):
    """Other event types, like paused or user_message, belong to the API and the runner."""
    sandbox_id = make_running_sandbox(client, monkeypatch)

    response = client.post(f"/sandboxes/{sandbox_id}/events", json={"type": "paused"})

    assert response.status_code == 422


def test_a_turn_event_for_an_unknown_sandbox_is_not_found(client):
    response = client.post("/sandboxes/unknown/events", json={"type": "turn_finished"})

    assert response.status_code == 404


def test_a_turn_event_is_refused_while_the_host_agent_runs_a_turn(client, monkeypatch):
    """An outside turn_finished must not end the runner's turn early and let the sandbox pause."""
    sandbox_id = make_running_sandbox(client, monkeypatch)
    db.set_turn_state(sandbox_id, TurnState.WORKING)

    response = client.post(f"/sandboxes/{sandbox_id}/events", json={"type": "turn_finished"})

    assert response.status_code == 409
    assert db.list_events(sandbox_id) == []
