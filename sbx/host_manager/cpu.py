"""How much CPU a sandbox uses, read from its cgroup's cpu.stat file."""

from __future__ import annotations

from host_manager import paths

USAGE_KEY = "usage_usec"          # the line in cpu.stat with the total CPU time, in microseconds
MICROSECONDS_PER_SECOND = 1_000_000
PERCENT = 100


def read_cpu_stat(sandbox_id: str) -> str | None:
    """Reads the sandbox cgroup's cpu.stat file, or gives back None if it isn't there."""
    try:
        with open(f"{paths.cgroup_dir(sandbox_id)}/cpu.stat", encoding="utf-8") as stat:
            return stat.read()
    except OSError:
        return None


def int_or_none(text: str) -> int | None:
    """Turns text into a whole number, or gives back None if it isn't one."""
    try:
        return int(text.strip())
    except ValueError:
        return None


def parse_usage_usec(cpu_stat: str) -> int | None:
    """Picks the total CPU time out of cpu.stat's text, or None if it's missing or unreadable."""
    for line in cpu_stat.splitlines():
        key, _, value = line.partition(" ")
        if key == USAGE_KEY:
            return int_or_none(value)
    return None


def read_cpu_usage_usec(sandbox_id: str) -> int | None:
    """Gives the sandbox's total CPU time so far in microseconds, or None if it can't be read."""
    paths.validate_sandbox_id(sandbox_id)
    cpu_stat = read_cpu_stat(sandbox_id)
    if cpu_stat is None:
        return None
    return parse_usage_usec(cpu_stat)


def cpu_percent(earlier_usec: int | None, later_usec: int | None, elapsed_seconds: float) -> float | None:
    """Gives the percent of one core used between two readings, or None if there's no usable span."""
    if earlier_usec is None or later_usec is None or elapsed_seconds <= 0 or later_usec < earlier_usec:
        return None   # a first reading, a zero gap, or a counter that went backwards
    used_seconds = (later_usec - earlier_usec) / MICROSECONDS_PER_SECOND
    return used_seconds / elapsed_seconds * PERCENT
