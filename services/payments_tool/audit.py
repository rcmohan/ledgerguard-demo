"""Execution audit log: one record per decision, written by the payments tool.

It owes nothing to the agent's own account of what happened.

The record is written to SQLite before anything is forwarded (if that fails,
nothing is paid) and updated with the outcome. With AUDIT_BIGQUERY_TABLE set,
the finished record is also appended to BigQuery.
"""

import json
import logging
import os
from contextlib import closing
from typing import Any

from services.shared.data import database

log = logging.getLogger("ledgerguard.audit")


def _connect():
    connection = database("AUDIT_DB", "audit.db")
    connection.execute(
        "CREATE TABLE IF NOT EXISTS audit ("
        " seq INTEGER PRIMARY KEY AUTOINCREMENT, record TEXT NOT NULL)"
    )
    return connection


def begin(record: dict[str, Any]) -> int:
    with closing(_connect()) as connection, connection:
        return connection.execute(
            "INSERT INTO audit (record) VALUES (?)", (json.dumps(record),)
        ).lastrowid


def finish(sequence: int, record: dict[str, Any]) -> None:
    with closing(_connect()) as connection, connection:
        connection.execute(
            "UPDATE audit SET record = ? WHERE seq = ?", (json.dumps(record), sequence)
        )
    if table := os.environ.get("AUDIT_BIGQUERY_TABLE"):
        _to_bigquery(table, record)


def _bigquery_client() -> Any:
    from google.cloud import bigquery

    return bigquery.Client()


def _to_bigquery(table: str, record: dict[str, Any]) -> None:
    row = {**record, "reasons": json.dumps(record["reasons"])}
    try:
        errors = _bigquery_client().insert_rows_json(table, [row], row_ids=[record["audit_id"]])
    except Exception:  # The payment has been decided; losing the copy must not hide that.
        log.exception("could not write audit record %s to BigQuery", record["audit_id"])
        return
    if errors:
        log.error("BigQuery rejected audit record %s: %s", record["audit_id"], errors)


def records() -> list[dict[str, Any]]:
    """Oldest first."""
    with closing(_connect()) as connection:
        rows = connection.execute("SELECT record FROM audit ORDER BY seq").fetchall()
    return [json.loads(row[0]) for row in rows]


def clear() -> None:
    with closing(_connect()) as connection, connection:
        connection.execute("DELETE FROM audit")
