"""Reference data and calls between services."""

import json
import os
import re
import sqlite3
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[2]
ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
AMOUNT_PATTERN = r"^\d{1,10}(\.\d{1,2})?$"


def cents(amount: str) -> int:
    """Money as an integer, which is what Cedar compares."""
    if not re.match(AMOUNT_PATTERN, amount):
        raise ValueError(f"not a money amount: {amount!r}")
    return int(Decimal(amount) * 100)


def money(value: int) -> str:
    return f"{value // 100}.{value % 100:02d}"


@lru_cache(maxsize=None)
def _users(directory: str) -> dict[str, dict[str, Any]]:
    records = []
    for name in ("users.json", "service_invokers.json"):
        records += json.loads((Path(directory) / name).read_text(encoding="utf-8"))
    return {record["user_id"]: record for record in records}


def users_by_id() -> dict[str, dict[str, Any]]:
    """The finance role directory: people, and the scheduled jobs that may invoke
    the agent without one. It says who may approve, and up to what amount."""
    return _users(str(os.environ.get("LEDGERGUARD_DATA_DIR", ROOT / "data")))


def database(env: str, filename: str) -> sqlite3.Connection:
    path = Path(os.environ.get(env, ROOT / "var" / filename))
    path.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(path, timeout=10)


def service_request(
    service: str, default_url: str, method: str, path: str, **kwargs: Any
) -> tuple[int, Any]:
    """Call a peer service: <SERVICE>_URL, with an ID token if <SERVICE>_AUDIENCE."""
    url = os.environ.get(f"{service}_URL", default_url).rstrip("/") + path
    audience = os.environ.get(f"{service}_AUDIENCE")
    if audience:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import id_token

        session = AuthorizedSession(id_token.fetch_id_token_credentials(audience=audience))
    else:
        session = requests.Session()
    with session:
        response = session.request(method, url, timeout=20, **kwargs)
    try:
        body = response.json()
    except ValueError:
        body = response.text[:500]
    return response.status_code, body


def line_facts(invoice_id: str, line_id: str) -> dict[str, Any] | None:
    """What the organization's own records say about an invoice line.

    None if there is no such line. Raises requests.RequestException if the
    records cannot be read.
    """

    def fetch(path: str) -> Any:
        status, body = service_request("INVOICE_TOOL", "http://127.0.0.1:8001", "GET", path)
        if status == 404:
            return None
        if status != 200:
            raise requests.RequestException(f"invoice tool returned {status}")
        return body

    invoice = fetch(f"/invoices/{invoice_id}")
    if not invoice:
        return None
    line = next((l for l in invoice["lines"] if l["line_id"] == line_id), None)
    supplier = fetch(f"/suppliers/{invoice['supplier_id']}")
    if not line or not supplier:
        return None
    return {
        "invoice_id": invoice_id,
        "line_id": line_id,
        "description": line["description"],
        "line_status": line["status"],
        "amount": line["amount"],
        "currency": invoice["currency"],
        "supplier_id": supplier["supplier_id"],
        "supplier_name": supplier["name"],
        "supplier_status": supplier["status"],
        "payee_accounts": supplier["payee_accounts"],
    }
