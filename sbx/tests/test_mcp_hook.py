"""The Claude Code hook command reports one turn event and never blocks Claude Code."""

import io
import json

from mcp_server import hook
from sdk.sandbox import SandboxError


class RecordingSandbox:
    """Stands in for the SDK's Sandbox and remembers each turn event."""

    def __init__(self, error: Exception | None = None) -> None:
        self.events: list[tuple[str, str]] = []
        self.error = error

    def record_turn_event(self, kind: str, text: str = "") -> int:
        if self.error is not None:
            raise self.error
        self.events.append((kind, text))
        return len(self.events)


def run_hook(monkeypatch, args: list[str], stdin: str = "", sandbox: RecordingSandbox | None = None):
    """Runs the hook with these arguments and stdin, and gives back its exit code and the fake sandbox."""
    fake = sandbox or RecordingSandbox()
    monkeypatch.setattr(hook, "open_sandbox", lambda: fake)
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return hook.main(args), fake


def test_start_and_stop_report_the_turn(monkeypatch) -> None:
    code_start, started = run_hook(monkeypatch, ["start"], stdin='{"prompt": "fix the tests"}')
    code_stop, stopped = run_hook(monkeypatch, ["stop"], stdin="{}")

    assert (code_start, code_stop) == (0, 0)
    assert started.events == [("turn_started", "")]
    assert stopped.events == [("turn_finished", "")]


def test_question_passes_on_the_notification_message(monkeypatch) -> None:
    stdin = json.dumps({"hook_event_name": "Notification", "message": "Claude needs your permission to use Bash"})

    code, fake = run_hook(monkeypatch, ["question"], stdin=stdin)

    assert code == 0
    assert fake.events == [("question", "Claude needs your permission to use Bash")]


def test_question_without_readable_input_still_reports(monkeypatch) -> None:
    code, fake = run_hook(monkeypatch, ["question"], stdin="not json")

    assert code == 0
    assert fake.events == [("question", "")]


def test_an_unknown_argument_fails_without_blocking(monkeypatch) -> None:
    code, fake = run_hook(monkeypatch, ["pause"])

    assert code == hook.EXIT_FAILED
    assert code != hook.CLAUDE_CODE_BLOCKS
    assert fake.events == []


def test_an_api_error_fails_without_blocking(monkeypatch) -> None:
    broken = RecordingSandbox(error=SandboxError(409, "The agent on the host is in a turn"))

    code, _fake = run_hook(monkeypatch, ["stop"], sandbox=broken)

    assert code == hook.EXIT_FAILED
