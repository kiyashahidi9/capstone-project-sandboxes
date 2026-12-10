"""
Records each OpenAI chat.completions.create call as an llm_request line, during an @agent turn on the host
only the request: the response is recorded by sandbox.tools().run, so nothing here reads or wraps the response
"""

## IMPORTS ##

from __future__ import annotations

import contextlib
import functools
import sys
import traceback
from typing import Iterator

from penguinbox.history import assistant_message
from penguinbox.tools import call_record, emit, field


## TURNING ON RECORDING ##

@contextlib.contextmanager
def recording_model_calls() -> Iterator[None]:
    """While inside, every sync and async chat.completions.create prints its llm_request before sending; without openai it does nothing."""
    try:
        from openai.resources.chat.completions import AsyncCompletions, Completions
    except ImportError:
        yield
        return

    sync_create, async_create = Completions.create, AsyncCompletions.create
    Completions.create = wrap_sync_create(sync_create)
    AsyncCompletions.create = wrap_async_create(async_create)
    try:
        yield
    finally:
        Completions.create, AsyncCompletions.create = sync_create, async_create


def wrap_sync_create(create):
    """`create` that records its request first."""
    @functools.wraps(create)
    def create_and_record(self, *args, **kwargs):
        kwargs = readable_twice(kwargs)
        record_request(kwargs)
        return create(self, *args, **kwargs)
    return create_and_record


def wrap_async_create(create):
    """Async `create` that records its request first."""
    @functools.wraps(create)
    async def create_and_record(self, *args, **kwargs):
        kwargs = readable_twice(kwargs)
        record_request(kwargs)
        return await create(self, *args, **kwargs)
    return create_and_record


def readable_twice(arguments: dict) -> dict:
    """The arguments with `messages` and `tools` given as an iterator (such as a generator) turned into lists, so recording doesn't use them up."""
    return {
        name: list(value) if name in ("messages", "tools") and isinstance(value, Iterator) else value
        for name, value in arguments.items()
    }


## THE RECORD ##

def record_request(arguments: dict) -> None:
    """Prints the llm_request for one call's keyword arguments; a failure goes to stderr so the call still goes ahead."""
    try:
        emit(request_event(arguments))
    except Exception:
        print("penguinbox couldn't record this llm_request; the model call goes ahead:", file=sys.stderr)
        traceback.print_exc()


def request_event(arguments: dict) -> dict:
    """
    The llm_request: model, the first system message's content as system, tools, and every other message
    in the shape penguinbox.history rebuilds, so replay can compare the record with its rebuild
    """
    system = None
    messages: list[dict] = []
    for message in list(arguments.get("messages") or []):
        if system is None and field(message, "role") == "system":
            system = field(message, "content")
            continue
        messages.append(history_message(message))

    return {
        "type": "llm_request",
        "model": arguments.get("model"),
        "system": system,
        "tools": list(arguments.get("tools") or []),
        "messages": messages,
    }


def history_message(message: object) -> dict:
    """One message, an SDK object or a dict, as history writes it: role, content, and tool_call_id when present."""
    role = field(message, "role")
    if role == "assistant":
        return assistant_history_message(message)

    normalized = {"role": role, "content": field(message, "content")}
    tool_call_id = field(message, "tool_call_id")
    if tool_call_id is not None:
        normalized["tool_call_id"] = tool_call_id
    return normalized


def assistant_history_message(message: object) -> dict:
    """
    An assistant message rebuilt the way replay rebuilds it from its llm_response:
    text or refusal as content, and tool-call arguments re-serialized
    """
    calls = [call_record(call) for call in field(message, "tool_calls") or []]
    text = field(message, "content") or field(message, "refusal")
    response: dict = {"tool_calls": calls} if calls else {}
    if text or not calls:
        response["text"] = text or ""
    return assistant_message(response)
