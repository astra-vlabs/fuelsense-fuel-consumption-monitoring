"""SQLite access: one connection per request (or per background call), WAL mode so the
live stream and the ingest endpoint can read and write at the same time."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from flask import current_app, g


def connect(path: str | Path) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA synchronous = NORMAL")
    return con


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


# Columns added after the first release, with their types: older databases get them
# through ALTER TABLE so start.bat can upgrade a database in place.
MIGRATIONS = {
    "measurements": [("water_raw", "INTEGER"), ("temperature_c", "REAL"), ("humidity_pct", "REAL")],
}


def init_db(con: sqlite3.Connection) -> None:
    schema = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
    con.executescript(schema)
    for table, columns in MIGRATIONS.items():
        existing = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
        for name, kind in columns:
            if name not in existing:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


class transaction:
    """``with transaction(db): ...`` — BEGIN IMMEDIATE / COMMIT / ROLLBACK."""

    def __init__(self, con: sqlite3.Connection):
        self.con = con

    def __enter__(self):
        self.con.execute("BEGIN IMMEDIATE")
        return self.con

    def __exit__(self, exc_type, exc, tb):
        self.con.execute("ROLLBACK" if exc_type else "COMMIT")
        return False
