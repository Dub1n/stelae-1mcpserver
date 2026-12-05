"""Paths and initialization for the shared writable discovery catalogue."""

from __future__ import annotations

import os
import sqlite3
import shutil
import tempfile
from pathlib import Path


ROOT_DIR = Path(__file__).parent
BUNDLED_DB_PATH = ROOT_DIR / "db" / "server_list.db"
_STATE_HOME = Path(
    os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")
)
DEFAULT_DB_PATH = Path(
    os.environ.get(
        "ONE_MCP_CATALOG_DB",
        _STATE_HOME / "1mcp" / "server_list.db",
    )
)


def ensure_catalog_database(db_path: Path | str = DEFAULT_DB_PATH) -> Path:
    """Seed a writable runtime database once, without ever writing to the bundle."""

    path = Path(db_path).expanduser()
    if path.resolve() == BUNDLED_DB_PATH.resolve():
        raise ValueError("the bundled catalog database is read-only")

    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".seed.lock")
    with lock_path.open("a+b") as lock_file:
        # The runtime is deployed on Linux; flock also protects startup across
        # separate server and discovery processes sharing this database.
        import fcntl

        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        if not path.exists():
            fd, temporary_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".seed", dir=path.parent
            )
            os.close(fd)
            try:
                shutil.copyfile(BUNDLED_DB_PATH, temporary_name)
                with sqlite3.connect(temporary_name) as conn:
                    if conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
                        raise sqlite3.DatabaseError("bundled catalogue seed is invalid")
                    if conn.execute("SELECT COUNT(*) FROM servers").fetchone()[0] == 0:
                        raise sqlite3.DatabaseError("bundled catalogue seed is empty")
                os.replace(temporary_name, path)
            finally:
                if os.path.exists(temporary_name):
                    os.unlink(temporary_name)
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    return path
