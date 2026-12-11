"""
sandbox.tools(): run_command, read_file and write_file for an OpenAI chat-completions agent
the same tools, results and recorded steps as the example agent, so replay, history and the dashboard read them as they do today
"""

## IMPORTS ##

from __future__ import annotations

import functools
import inspect
import json
import os
import posixpath
import re
import unicodedata
from typing import TYPE_CHECKING, Callable

from penguinbox.history import tool_message

if TYPE_CHECKING:
    from penguinbox.sandbox import Sandbox


## CONFIG ##

TOOL_NAMES = ("run_command", "read_file", "write_file")
OUTPUT_LINES_SHOWN = 5   # how much of a command's output the progress line shows
OUTPUT_INDENT = "      "
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")   # all but newline and tab


## SCHEMAS ##

def build_schemas(workdir: str) -> list[dict]:
    """The three tools' schemas, telling the model which directory it works in."""
    path_rule = f"Relative paths are resolved against {workdir}; absolute paths are used as-is."

    return [
        {
            "type": "function",
            "function": {
                "name": "run_command",
                "description": (
                    f"Run a shell command in the sandbox. Commands run in {workdir}. "
                    "Set background=true for servers."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "cmd": {"type": "string"},
                        "background": {"type": "boolean"},
                    },
                    "required": ["cmd"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": f"Read a file in the sandbox. {path_rule}",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "write_file",
                "description": f"Write a file in the sandbox. {path_rule}",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                },
            },
        },
    ]


## THE TOOL SET ##

class SandboxTools:
    """The sandbox's tools for one agent: `.schemas` to send the model, `.run(reply)` to do what it asks."""

    def __init__(self, sandbox: Sandbox, workdir: str = "/root", only: list[str] | None = None, echo: bool = True):
        wanted = list(TOOL_NAMES) if only is None else list(only)
        unknown = [name for name in wanted if name not in TOOL_NAMES]
        if unknown:
            raise ValueError(f"unknown tool in only: {', '.join(unknown)} (the tools are {', '.join(TOOL_NAMES)})")

        self.sandbox = sandbox
        self.workdir = workdir
        self.echo = echo
        self.schemas = [schema for schema in build_schemas(workdir) if schema["function"]["name"] in wanted]
        self.names = [schema["function"]["name"] for schema in self.schemas]

    def run(self, reply: object, extra: dict[str, Callable] | None = None) -> list[dict]:
        """
        Runs one model reply's tool calls in order and gives the tool messages to add to the chat
        on the host it records the reply first, then tool_started before and tool_completed after each call, as the example agent does
        `extra` maps tool names to your own functions; the model chooses every argument, so a call passing a name the
        function's signature doesn't list is refused, even if it takes **kwargs
        raises ValueError if an `extra` name is also in `.names`, or an `extra` function's parameters can't be read
        """
        extra = extra or {}
        clash = sorted(set(extra) & set(self.names))
        if clash:
            raise ValueError(f"extra tools can't reuse a name in .names: {', '.join(clash)}")
        for extra_name, function in extra.items():
            named_parameters(extra_name, function)

        content = field(reply, "content") or field(reply, "refusal")
        calls = [call_record(call) for call in field(reply, "tool_calls") or []]
        record_reply(content, calls)

        messages: list[dict] = []
        for call in calls:
            record({"type": "tool_started", **call})
            try:
                result = json_safe(self.run_call(call["name"], call["arguments"], extra))
            except (Exception, SystemExit) as error:   # a call left without tool_completed reads as still working
                result = f"error: {error}"
            record({"type": "tool_completed", "tool_call_id": call["tool_call_id"], "result": result})
            messages.append(tool_message(call["tool_call_id"], result))
        return messages

    def run_call(self, name: str, arguments: object, extra: dict[str, Callable]) -> object:
        """Runs one tool call and gives its result; raises for anything the model should see as an error."""
        if not isinstance(arguments, dict):
            raise ValueError("tool arguments are not a JSON object")

        if name in extra:
            self.say(f"[{name}]")
            refuse_unnamed_arguments(name, extra[name], arguments)
            return refuse_unfinished(name, extra[name](**arguments))
        if name not in self.names:
            raise ValueError(f"unknown tool {name}")

        if name == "run_command":
            return self.run_command(arguments["cmd"], arguments.get("background", False))

        path = posixpath.join(self.workdir, arguments["path"])
        if name == "read_file":
            self.say(f"[read] {path}")
            return {"path": path, "content": self.sandbox.read_file(path)}

        self.say(f"[write] {path}")
        self.sandbox.write_file(path, arguments["content"])
        return {"path": path, "content": arguments["content"]}

    def run_command(self, cmd: str, background: bool) -> dict:
        """Runs a command in the workdir and shows the first lines of its output."""
        self.say(f"[run] {cmd}" + ("   (background)" if background else ""))
        result: dict = self.sandbox.exec(cmd, cwd=self.workdir, background=background)

        output = result.get("stdout", "") + result.get("stderr", "")
        self.say("\n".join(OUTPUT_INDENT + line for line in output.splitlines()[:OUTPUT_LINES_SHOWN]))
        return result

    def say(self, text: str) -> None:
        """Shows the user one progress line: one agent_output on the host, a plain print elsewhere; blank text is skipped."""
        if not self.echo or not text.strip():
            return
        if on_host():
            emit({"type": "agent_output", "text": text})
        else:
            print(terminal_safe(text), flush=True)


## EXTRA TOOLS ##

NAMED_KINDS = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)


def refuse_unnamed_arguments(name: str, function: Callable, arguments: dict) -> None:
    """
    Raises unless every argument is a parameter the extra function names
    the model chooses every argument, so a **kwargs catch-all would let it set options the developer never offered
    """
    unnamed = sorted(set(arguments) - named_parameters(name, function))
    if unnamed:
        raise ValueError(f"{name} has no parameter {', '.join(unnamed)}")

    pinned = sorted(set(arguments) & pinned_keywords(function))
    if pinned:
        raise ValueError(f"{name} doesn't let the model set {', '.join(pinned)}")


def named_parameters(name: str, function: Callable) -> set[str]:
    """
    The parameters the extra function names
    raises when they can't be read (a builtin, or a decorator without functools.wraps that leaves only *args, **kwargs),
    since every argument would then be refused
    """
    unreadable = ValueError(
        f"can't read the parameters of extra tool {name}: pass a plain function, or use functools.wraps in its decorators"
    )
    try:
        parameters = inspect.signature(function).parameters.values()
    except (ValueError, TypeError) as error:
        raise unreadable from error

    named = {parameter.name for parameter in parameters if parameter.kind in NAMED_KINDS}
    if not named and any(parameter.kind not in NAMED_KINDS for parameter in parameters):
        raise unreadable
    return named


def refuse_unfinished(name: str, result: object) -> object:
    """
    Gives back an extra tool's result, or raises if it is a coroutine or generator
    those mean an async or generator function ran no work, and as text they would look like a success
    """
    if inspect.iscoroutine(result) or inspect.isgenerator(result):
        result.close()   # no "coroutine was never awaited" warning
    elif not inspect.isasyncgen(result):
        return result
    raise ValueError(f"extra tool {name} must be a plain function, not async or a generator")


def pinned_keywords(function: Callable) -> set[str]:
    """The keywords functools.partial fixed on the function, nested partials included; signature() still lists them as settable."""
    pinned: set[str] = set()
    while isinstance(function, functools.partial):
        pinned |= set(function.keywords)
        function = function.func
    return pinned


## PRINTING ##

def terminal_safe(text: str) -> str:
    """
    Model and sandbox text without what could change how a terminal shows it: control characters
    (escape sequences can set the clipboard or move the cursor) and invisible format characters
    (right-to-left overrides and zero-width marks can disguise a command); newline and tab are kept
    """
    text = CONTROL_CHARACTERS.sub("", text)
    return "".join(character for character in text if unicodedata.category(character) != "Cf")


## RECORDING ##

def on_host() -> bool:
    """Whether the runner started this process for a turn, so steps are recorded."""
    return bool(os.environ.get("SANDBOX_TOKEN"))


# set by `penguinbox dev` to collect the steps a host would store; None everywhere else
step_sink: Callable[[dict], None] | None = None


def record(step: dict) -> None:
    """Hands one step to `penguinbox dev` when it is collecting them, else prints it for the runner to store, on the host only."""
    if step_sink is not None:
        step_sink(step)
    elif on_host():
        emit(step)


def record_reply(content: str | None, calls: list[dict]) -> None:
    """Records the reply as llm_response: its text when it has some or calls no tools, and its tool calls."""
    response: dict = {}
    if content or not calls:
        response["text"] = content or ""
    if calls:
        response["tool_calls"] = calls
    record({"type": "llm_response", **response})


def emit(event: dict) -> None:
    """Prints one event as a single JSON line."""
    print(json.dumps(event, default=str), flush=True)


def json_safe(result: object) -> object:
    """A tool's result as JSON data, with values JSON can't hold (dates, sets, ...) turned into text; dict keys must already be text or numbers."""
    if isinstance(result, str):
        return result
    return json.loads(json.dumps(result, default=str))


## READING A REPLY ##

def field(value: object, name: str) -> object:
    """A field of an OpenAI object or of the same thing as a dict."""
    if isinstance(value, dict):
        return value.get(name)
    return getattr(value, name, None)


def call_record(call: object) -> dict:
    """One tool call as it is stored: id, name, and arguments as an object when the JSON parses."""
    function = field(call, "function")
    arguments = field(function, "arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            pass
    return {"tool_call_id": field(call, "id"), "name": field(function, "name"), "arguments": arguments}
