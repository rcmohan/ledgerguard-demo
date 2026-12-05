"""The UI's own activity log: who signed in, what they asked, what the agent did.

This is NOT the execution audit log. It is the application's view, including the
agent's own account. Decisions are in the payments tool's audit log and payments
in the payment system's ledger.
"""

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_DB = Path(__file__).resolve().parents[1] / "var" / "ui_activity.db"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _connect() -> sqlite3.Connection:
    path = Path(os.environ.get("UI_DB", DEFAULT_DB))
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS runs ("
        " seq INTEGER PRIMARY KEY AUTOINCREMENT,"
        " run_id TEXT UNIQUE NOT NULL,"
        " record TEXT NOT NULL)"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS events ("
        " seq INTEGER PRIMARY KEY AUTOINCREMENT,"
        " record TEXT NOT NULL)"
    )
    return connection


def save_run(run: dict[str, Any]) -> None:
    with closing(_connect()) as connection, connection:
        connection.execute(
            "INSERT INTO runs (run_id, record) VALUES (?, ?)"
            " ON CONFLICT(run_id) DO UPDATE SET record = excluded.record",
            (run["run_id"], json.dumps(run)),
        )


def runs() -> list[dict[str, Any]]:
    """All runs, oldest first."""
    with closing(_connect()) as connection:
        rows = connection.execute("SELECT record FROM runs ORDER BY seq").fetchall()
    return [json.loads(row[0]) for row in rows]


def log_event(kind: str, username: str, detail: str = "") -> None:
    record = {"at": now(), "kind": kind, "username": username, "detail": detail}
    with closing(_connect()) as connection, connection:
        connection.execute("INSERT INTO events (record) VALUES (?)", (json.dumps(record),))


def events(limit: int = 100) -> list[dict[str, Any]]:
    """Most recent events, newest first."""
    with closing(_connect()) as connection:
        rows = connection.execute(
            "SELECT record FROM events ORDER BY seq DESC LIMIT ?", (limit,)
        ).fetchall()
    return [json.loads(row[0]) for row in rows]


def clear() -> None:
    with closing(_connect()) as connection, connection:
        connection.execute("DELETE FROM runs")
        connection.execute("DELETE FROM events")
