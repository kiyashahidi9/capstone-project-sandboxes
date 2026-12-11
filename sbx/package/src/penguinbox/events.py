"""
How a printed line of an agent's output becomes a stored event, under the agent contract (docs/agent_contract.md)
the host's runner stores lines with these rules, and `penguinbox dev` builds its history with the same ones
"""

## IMPORTS ##

from __future__ import annotations

import json


## CONFIG ##

MAX_TEXT_CHARS = 64_000          # longer text in an event is cut, so one huge output can't bloat state.db
RECORDED_STEPS = ("llm_request", "llm_response", "tool_started", "tool_completed")


## ONE LINE ##

def line_event(line: str) -> tuple[str, dict] | None:
    """
    The event one printed line is stored as, as (type, data); None for a line that stores nothing
    a blank line is skipped
    a JSON object with "type": "question" is a question
    a JSON object with "type": "agent_output" is one output event, even when its text has many lines
    a JSON object with a recorded step type is that event
    anything else is plain output, one event per line
    """
    if not line.strip():
        return None

    try:
        parsed = json.loads(line)
    except ValueError:
        parsed = None

    if isinstance(parsed, dict) and parsed.get("type") == "question":
        return "question", {"text": capped(str(parsed.get("text", "")))}

    if isinstance(parsed, dict) and parsed.get("type") == "agent_output":
        text = str(parsed.get("text", ""))
        return ("agent_output", {"text": capped(text)}) if text.strip() else None

    if isinstance(parsed, dict) and parsed.get("type") in RECORDED_STEPS:
        return parsed["type"], capped({key: value for key, value in parsed.items() if key != "type"})

    return "agent_output", {"text": capped(line)}


def capped(value):
    """Cuts every string longer than MAX_TEXT_CHARS, inside dicts and lists too, and says how much was cut."""
    if isinstance(value, str) and len(value) > MAX_TEXT_CHARS:
        cut = len(value) - MAX_TEXT_CHARS
        return value[:MAX_TEXT_CHARS] + f"\n[truncated {cut} characters]"
    if isinstance(value, dict):
        return {key: capped(item) for key, item in value.items()}
    if isinstance(value, list):
        return [capped(item) for item in value]
    return value
