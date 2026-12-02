"""Network slots: which sandbox holds which slot number (and so which namespace and IP).

The "slots" table in /var/sbx/state.db is the only record of this, so there is no second copy
to drift out of sync. The API server (1g) keeps its own "sandboxes" table in the same file.

Every function opens its own connection, because the API server calls us from several threads
and a SQLite connection shouldn't be shared between threads. Each statement is atomic on its
own (SQLite wraps it in a transaction), so none of them needs BEGIN ... COMMIT.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing

from host_manager import config, paths

SLOTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS slots (
    n           INTEGER PRIMARY KEY CHECK (n BETWEEN 1 AND 250),  -- one row per taken slot
    sandbox_id  TEXT NOT NULL UNIQUE                              -- a sandbox holds at most one slot
)
"""

DB_BUSY_TIMEOUT = 5.0             # seconds a writer waits for another writer before giving up


class NoFreeSlotsError(RuntimeError):
    """Signals that the host is full and no new sandbox can start until one is destroyed."""


def open_db() -> sqlite3.Connection:
    """Opens the state database, creating the file and the slots table if needed."""
    os.makedirs(os.path.dirname(paths.db_path()), exist_ok=True)   # /var/sbx on the host; SBX_DB's folder in tests
    conn = sqlite3.connect(paths.db_path(), timeout=DB_BUSY_TIMEOUT, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(SLOTS_SCHEMA)
    return conn


def try_claim(conn: sqlite3.Connection, n: int, sandbox_id: str) -> bool:
    """Tries to take slot n for the sandbox; gives back False if another sandbox already holds it."""
    try:
        conn.execute("INSERT INTO slots (n, sandbox_id) VALUES (?, ?)", (n, sandbox_id))
    except sqlite3.IntegrityError:
        return False
    return True


def claim_free_slot(sandbox_id: str) -> int:
    """Reserves the lowest free slot for the sandbox and gives back its number."""
    with closing(open_db()) as conn:
        for n in range(config.MIN_SANDBOX_NUMBER, config.MAX_SANDBOX_NUMBER + 1):
            if try_claim(conn, n, sandbox_id):
                return n
    raise NoFreeSlotsError(f"all {config.MAX_SANDBOX_NUMBER} sandbox slots are in use")


def find_slot(sandbox_id: str) -> int | None:
    """Gives the slot this sandbox holds, or None if it holds none."""
    with closing(open_db()) as conn:
        row = conn.execute("SELECT n FROM slots WHERE sandbox_id = ?", (sandbox_id,)).fetchone()
    return row[0] if row else None


def release_slot(n: int, sandbox_id: str) -> None:
    """Frees slot n, but only if this sandbox still holds it."""
    with closing(open_db()) as conn:
        conn.execute("DELETE FROM slots WHERE n = ? AND sandbox_id = ?", (n, sandbox_id))


def slot_holders() -> list[str]:
    """Gives the IDs of every sandbox that holds a slot."""
    with closing(open_db()) as conn:
        return [row[0] for row in conn.execute("SELECT sandbox_id FROM slots ORDER BY n")]


def require_slot(sandbox_id: str) -> int:
    """Gives the sandbox's slot, or raises LookupError if there's no such sandbox (1g turns this into a 404)."""
    paths.validate_sandbox_id(sandbox_id)
    n = find_slot(sandbox_id)
    if n is None:
        raise LookupError(f"no such sandbox: {sandbox_id}")
    return n
