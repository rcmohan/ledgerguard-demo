"""Invoice tool: read-only access to suppliers, invoices and invoice lines.

Deployed to Cloud Run with --no-allow-unauthenticated. Who may call it is
decided by IAM (roles/run.invoker), not by this code.

The sample data ships with the service. The reference outline suggests Firestore
or BigQuery; swap `_load` for a client of either if you need live data.
"""

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException

DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data"

app = FastAPI(title="LedgerGuard invoice tool")


@lru_cache(maxsize=None)
def _load(name: str) -> list[dict[str, Any]]:
    data_dir = Path(os.environ.get("LEDGERGUARD_DATA_DIR", DEFAULT_DATA_DIR))
    return json.loads((data_dir / f"{name}.json").read_text(encoding="utf-8"))


def _find(collection: str, key: str, value: str) -> dict[str, Any]:
    for record in _load(collection):
        if record[key] == value:
            return record
    raise HTTPException(status_code=404, detail=f"{key} {value!r} not found")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/suppliers")
def list_suppliers() -> list[dict[str, str]]:
    return [
        {"supplier_id": s["supplier_id"], "name": s["name"], "status": s["status"]}
        for s in _load("suppliers")
    ]


@app.get("/suppliers/{supplier_id}")
def get_supplier(supplier_id: str) -> dict[str, Any]:
    return _find("suppliers", "supplier_id", supplier_id)


@app.get("/invoices")
def list_invoices(supplier_id: str | None = None) -> list[dict[str, Any]]:
    return [
        {
            "invoice_id": inv["invoice_id"],
            "supplier_id": inv["supplier_id"],
            "issued": inv["issued"],
            "currency": inv["currency"],
            "line_count": len(inv["lines"]),
            "rejected_lines": [
                line["line_id"] for line in inv["lines"] if line["status"] == "rejected"
            ],
        }
        for inv in _load("invoices")
        if supplier_id is None or inv["supplier_id"] == supplier_id
    ]


@app.get("/invoices/{invoice_id}")
def get_invoice(invoice_id: str) -> dict[str, Any]:
    return _find("invoices", "invoice_id", invoice_id)
