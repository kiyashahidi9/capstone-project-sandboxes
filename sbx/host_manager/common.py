"""Small tools the other host manager modules share: waiting, timing, running scripts, writing files."""

from __future__ import annotations

import subprocess
import time
from typing import Callable, TypeVar

from host_manager import config

T = TypeVar("T")


def wait_until(condition: Callable[[], bool], *, timeout: float,
               interval: float, waiting_for: str) -> None:
    """Checks a condition over and over until it's true, giving up with TimeoutError after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(interval)
    raise TimeoutError(f"gave up after {timeout}s waiting for {waiting_for}")


def timed_result(step: Callable[[], T]) -> tuple[T, float]:
    """Runs one step and gives back what it returned and how many seconds it took."""
    started = time.monotonic()
    result = step()
    return result, time.monotonic() - started


def timed(step: Callable[[], object]) -> float:
    """Runs one step and gives back how many seconds it took."""
    return timed_result(step)[1]


def run_script(script_name: str, *args: str) -> None:
    """Runs a script from scripts/ and waits; raises RuntimeError with its output if it fails."""
    command = [f"{config.SCRIPTS_DIR}/{script_name}", *args]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"{script_name} {' '.join(args)} failed "
            f"(exit {result.returncode}):\n{result.stderr or result.stdout}"
        )


def write_text_file(path: str, text: str) -> None:
    """Writes text to a file, replacing its contents."""
    with open(path, "w") as f:
        f.write(text)
