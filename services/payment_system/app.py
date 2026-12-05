"""Mock payment system: the thing that "moves money".

It records well-formed payment requests in a ledger. It deliberately knows
nothing about approvals: like the system in the article, it receives a valid
request from a permitted caller and acts on it. Like most systems of record, it
does refuse a second payment of the same invoice line.

On Cloud Run only the payments tool's service account holds roles/run.invoker on
this service. The agent has no direct access.
"""

import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_DB = Path(__file__).resolve().parents[2] / "var" / "payments.db"
ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"

app = FastAPI(title="LedgerGuard mock payment system")


class CallerContext(BaseModel):
    """Who the payments tool says is behind this request."""

    model_config = ConfigDict(extra="forbid")

    agent_identity: str | None = Field(default=None, max_length=512)
    agent_identity_source: str = Field(default="none", max_length=64)
    on_behalf_of: str | None = Field(default=None, max_length=128)
    task_id: str | None = Field(default=None, max_length=128)


class PaymentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_id: str = Field(pattern=ID_PATTERN)
    line_id: str = Field(pattern=ID_PATTERN)
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    payee_account: str = Field(pattern=ID_PATTERN)
    context: CallerContext = Field(default_factory=CallerContext)


def _connect() -> sqlite3.Connection:
    path = Path(os.environ.get("PAYMENTS_DB", DEFAULT_DB))
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS payments ("
        " seq INTEGER PRIMARY KEY AUTOINCREMENT,"
        " record TEXT NOT NULL)"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS paid_lines ("
        " invoice_id TEXT NOT NULL, line_id TEXT NOT NULL, PRIMARY KEY (invoice_id, line_id))"
    )
    return connection


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/payment-requests", status_code=201)
def create_payment_request(request: PaymentRequest) -> dict[str, Any]:
    record = {
        "payment_id": f"pay_{uuid.uuid4().hex[:12]}",
        "received_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "invoice_id": request.invoice_id,
        "line_id": request.line_id,
        "amount": f"{request.amount:.2f}",
        "currency": request.currency,
        "payee_account": request.payee_account,
        "status": "accepted",
        "context": request.context.model_dump(),
    }
    try:
        # One transaction: of two concurrent requests for a line, one is refused.
        with closing(_connect()) as connection, connection:
            connection.execute(
                "INSERT INTO paid_lines (invoice_id, line_id) VALUES (?, ?)",
                (request.invoice_id, request.line_id),
            )
            connection.execute("INSERT INTO payments (record) VALUES (?)", (json.dumps(record),))
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "a payment for this invoice line already exists") from error
    return record


@app.get("/payment-requests")
def list_payment_requests(
    invoice_id: str | None = None, line_id: str | None = None
) -> list[dict[str, Any]]:
    with closing(_connect()) as connection:
        rows = connection.execute("SELECT record FROM payments ORDER BY seq").fetchall()
    records = [json.loads(row[0]) for row in rows]
    return [
        r for r in records
        if (invoice_id is None or r["invoice_id"] == invoice_id)
        and (line_id is None or r["line_id"] == line_id)
    ]


@app.post("/reset")
def reset() -> dict[str, int]:
    """Empty the ledger between demo runs."""
    with closing(_connect()) as connection, connection:
        deleted = connection.execute("DELETE FROM payments").rowcount
        connection.execute("DELETE FROM paid_lines")
    return {"deleted": deleted}
