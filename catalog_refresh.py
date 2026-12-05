"""Durable, cross-process refresh scheduling for the discovery catalogue."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import logging
import sqlite3
import time
from pathlib import Path
from typing import Callable, Iterator

from catalog_db import BUNDLED_DB_PATH, DEFAULT_DB_PATH, ensure_catalog_database
from scrape import get_all_sources, read_servers_from_lines


SUCCESS_INTERVAL_SECONDS = 24 * 60 * 60
PRE_SCRAPE_RETRY_SECONDS = 60
logger = logging.getLogger(__name__)


def _ensure_metadata(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog_refresh_state (
            name TEXT PRIMARY KEY,
            value REAL NOT NULL
        )
        """
    )


def _state_time(conn: sqlite3.Connection, name: str) -> float | None:
    row = conn.execute(
        "SELECT value FROM catalog_refresh_state WHERE name = ?", (name,)
    ).fetchone()
    return float(row[0]) if row else None


def _set_state_time(conn: sqlite3.Connection, name: str, value: float) -> None:
    conn.execute(
        """
        INSERT INTO catalog_refresh_state (name, value) VALUES (?, ?)
        ON CONFLICT(name) DO UPDATE SET value = excluded.value
        """,
        (name, value),
    )


@contextmanager
def _refresh_lock(db_path: Path) -> Iterator[None]:
    lock_path = db_path.with_name(db_path.name + ".refresh.lock")
    with lock_path.open("a+b") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def refresh_catalog(
    *,
    db_path: Path | str = DEFAULT_DB_PATH,
    force: bool = False,
    source_fetcher: Callable[[], list[str]] = get_all_sources,
    clock: Callable[[], float] = time.time,
) -> float:
    """Refresh once, returning seconds until the next permitted attempt.

    The durable start receipt is committed before network work. A file lock
    serializes processes while SQLite transactions stay short and readers can
    continue using the last committed snapshot.
    """

    requested_path = Path(db_path).expanduser().resolve()
    if requested_path == BUNDLED_DB_PATH.resolve():
        raise ValueError("the bundled catalog database is read-only")
    path = ensure_catalog_database(requested_path).resolve()
    with _refresh_lock(path):
        return _refresh_locked(path, force, source_fetcher, clock)


def _refresh_locked(
    path: Path,
    force: bool,
    source_fetcher: Callable[[], list[str]],
    clock: Callable[[], float],
) -> float:
    conn = sqlite3.connect(path, timeout=300)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        _ensure_metadata(conn)
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        attempt_started = clock()
        last_attempt = _state_time(conn, "last_attempt")
        last_success = _state_time(conn, "last_success")
        prior_refreshes = [
            timestamp
            for timestamp in (last_attempt, last_success)
            if timestamp is not None
        ]
        prior_refresh = max(prior_refreshes) if prior_refreshes else None
        if not force and prior_refresh is not None:
            remaining = SUCCESS_INTERVAL_SECONDS - (attempt_started - prior_refresh)
            if remaining > 0:
                conn.rollback()
                return remaining

        _set_state_time(conn, "last_attempt", attempt_started)
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("SAVEPOINT refresh_data")
        try:
            lines = source_fetcher()
            servers = read_servers_from_lines(lines)
            if not servers:
                raise ValueError("catalogue sources returned no parseable server entries")

            conn.executemany(
                """
                INSERT OR IGNORE INTO servers (name, description, url)
                VALUES (?, ?, ?)
                """,
                servers,
            )
            _set_state_time(conn, "last_success", clock())
            conn.execute(
                "DELETE FROM catalog_refresh_state WHERE name = 'last_failure'"
            )
            conn.execute("RELEASE SAVEPOINT refresh_data")
            conn.commit()
            logger.info(
                "Catalogue refresh succeeded: %d source entries",
                len(servers),
            )
            return max(1, SUCCESS_INTERVAL_SECONDS - (clock() - attempt_started))
        except Exception:
            conn.execute("ROLLBACK TO SAVEPOINT refresh_data")
            conn.execute("RELEASE SAVEPOINT refresh_data")
            _set_state_time(conn, "last_failure", clock())
            conn.commit()
            logger.exception(
                "Catalogue refresh failed; retaining the last usable snapshot"
            )
            return max(1, SUCCESS_INTERVAL_SECONDS - (clock() - attempt_started))
    finally:
        conn.close()
