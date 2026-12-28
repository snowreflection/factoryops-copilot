"""SQLite connection factories enforcing least-privilege read-only separation.

Analytical queries, the SQL sandbox, and Agent SQL tools always open SQLite in
explicit read-only URI mode (`?mode=ro`) with `PRAGMA query_only = ON`.
Only initialization, SOP indexing, and Agent audit logging open read-write connections.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from urllib.parse import quote


def _to_sqlite_ro_uri(db_path: Path) -> str:
    """Convert a local filesystem path into a POSIX-normalized read-only SQLite URI."""
    posix = db_path.resolve().as_posix()
    # On Windows, `D:/foo/bar.db` becomes `file:///D:/foo/bar.db?mode=ro`
    if not posix.startswith("/"):
        posix = "/" + posix
    encoded = quote(posix, safe="/:")
    return f"file:{encoded}?mode=ro"


@contextmanager
def get_rw_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Yield a read-write SQLite connection with foreign keys and WAL enabled."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def get_ro_connection(
    db_path: Path,
    progress_steps: int | None = None,
) -> Iterator[sqlite3.Connection]:
    """Yield a strict read-only SQLite connection (`mode=ro` + `query_only=ON`).

    If `progress_steps` is set, installs a SQLite VM instruction counter to abort
    runaway queries cleanly before they can starve the process.
    """
    uri = _to_sqlite_ro_uri(db_path)
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON;")
        if progress_steps and progress_steps > 0:
            ticks = 0

            def _abort_if_slow() -> int:
                nonlocal ticks
                ticks += 1
                # Each callback runs every 1,000 VM ops; abort once limit exceeded.
                return 1 if ticks * 1000 > progress_steps else 0

            conn.set_progress_handler(_abort_if_slow, 1000)
        yield conn
    finally:
        if progress_steps:
            conn.set_progress_handler(None, 0)
        conn.close()
