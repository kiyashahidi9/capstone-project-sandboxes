"""
The command Claude Code hooks run to tell the sandbox API where a turn is, so the sandbox pauses on turns
usage: python -m mcp_server.hook start|question|stop   (UserPromptSubmit, Notification, Stop)
never prints to stdout (Claude Code adds a UserPromptSubmit hook's stdout to the prompt)
and never exits 2 (Claude Code treats 2 as "block this prompt")
"""

from __future__ import annotations

import json
import sys

from mcp_server.connection import open_sandbox


HOOK_TO_EVENT: dict[str, str] = {
    "start": "turn_started",
    "question": "question",
    "stop": "turn_finished",
}
USAGE = "usage: python -m mcp_server.hook start|question|stop"
EXIT_OK = 0
EXIT_FAILED = 1          # Claude Code shows the error and carries on
CLAUDE_CODE_BLOCKS = 2   # never used: it would stop the user's prompt


def main(args: list[str] | None = None) -> int:
    """Reports one turn event for the hook that ran, and only warns if that fails."""
    try:
        report_turn_event(sys.argv[1:] if args is None else args)
    except Exception as error:   # a hook must never break Claude Code, whatever went wrong
        print(f"sandbox hook: {error}", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


def report_turn_event(args: list[str]) -> None:
    """Sends the turn event named by the hook's argument, with a question's text when there is one."""
    kind = event_kind(args)
    text = question_text(sys.stdin.read()) if kind == "question" else ""
    open_sandbox().record_turn_event(kind, text)


def event_kind(args: list[str]) -> str:
    """Gives the turn event for the hook's one argument, or stops with the usage line."""
    if len(args) != 1 or args[0] not in HOOK_TO_EVENT:
        raise ValueError(USAGE)
    return HOOK_TO_EVENT[args[0]]


def question_text(hook_input: str) -> str:
    """Pulls the message out of the notification Claude Code sends on stdin, or nothing if there isn't one."""
    try:
        return str(json.loads(hook_input).get("message", ""))
    except (ValueError, AttributeError):
        return ""


if __name__ == "__main__":
    sys.exit(main())
