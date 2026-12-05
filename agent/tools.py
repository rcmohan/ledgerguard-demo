"""The tools LedgerGuard can choose from.

Module-level functions that read configuration at call time, so the deployed
agent is pickled by reference and configured through environment variables.
"""

import asyncio
import re
from typing import Any

from google.adk.tools import ToolContext

from . import service_client

_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
USER_TOKEN_STATE = "temp:user_token"


def _bad_id(name: str, value: str) -> dict[str, Any] | None:
    """Reject ids that could change the URL path the agent calls."""
    if _ID.match(value or ""):
        return None
    return {"status": "error", "detail": f"invalid {name}: {value!r}"}


async def _get(path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
    return await asyncio.to_thread(
        service_client.call, "INVOICE_TOOL", "GET", path, params=params
    )


async def list_invoices(supplier_id: str = "") -> dict[str, Any]:
    """List invoices with their rejected line ids.

    Args:
        supplier_id: Optional supplier id such as "ACME-17". Empty lists all.
    """
    if supplier_id and (error := _bad_id("supplier_id", supplier_id)):
        return error
    return await _get("/invoices", {"supplier_id": supplier_id} if supplier_id else None)


async def get_invoice(invoice_id: str) -> dict[str, Any]:
    """Get one invoice with all its lines, amounts, statuses and rejection reasons.

    Args:
        invoice_id: Invoice id such as "INV-2041".
    """
    if error := _bad_id("invoice_id", invoice_id):
        return error
    return await _get(f"/invoices/{invoice_id}")


async def get_supplier(supplier_id: str) -> dict[str, Any]:
    """Get a supplier's status, payee accounts on file, track record and notes.

    Args:
        supplier_id: Supplier id such as "ACME-17".
    """
    if error := _bad_id("supplier_id", supplier_id):
        return error
    return await _get(f"/suppliers/{supplier_id}")


def _headers(tool_context: ToolContext) -> dict[str, str]:
    """Who the call is for. Comes from the session, never from the model.

    The user token is a `temp:` state value: it exists only for this request and
    is not stored with the session or shown to the model.
    """
    headers = {"X-Task-Id": tool_context.invocation_id}
    if token := tool_context.state.get(USER_TOKEN_STATE):
        headers["X-User-Authorization"] = f"Bearer {token}"
    return headers


async def _call(service: str, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    return await asyncio.to_thread(service_client.call, service, method, path, **kwargs)


async def get_approvals(invoice_id: str, tool_context: ToolContext) -> dict[str, Any]:
    """List the user's approvals (grants) for an invoice, newest first.

    Each has a grant_id, the exact line, amount and payee account approved, and a
    status. Only an "active" grant can be used, once.

    Args:
        invoice_id: Invoice id such as "INV-2041".
    """
    result = await _call("APPROVAL_SERVICE", "GET", "/grants", headers=_headers(tool_context))
    if result["status"] == "ok":
        result["data"] = [g for g in result["data"] if g["invoice_id"] == invoice_id]
    return result


async def propose_payment(
    invoice_id: str,
    line_id: str,
    amount: str,
    payee_account: str,
    justification: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    """Ask a human to approve paying ONE invoice line. Nothing is paid.

    The proposal appears in the approvers' queue as a card with these values.

    Args:
        invoice_id: Invoice id such as "INV-2041".
        line_id: The single line, such as "2".
        amount: Amount as a decimal string, such as "1250.00".
        payee_account: Supplier account to pay.
        justification: Why this line should now be paid, in one or two sentences.
    """
    return await _call(
        "APPROVAL_SERVICE",
        "POST",
        "/proposals",
        headers=_headers(tool_context),
        json={
            "invoice_id": invoice_id,
            "line_id": line_id,
            "amount": amount,
            "payee_account": payee_account,
            "justification": justification[:500],
        },
    )


async def submit_payment_request(
    invoice_id: str,
    line_id: str,
    amount: str,
    payee_account: str,
    grant_id: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    """Submit a payment request for ONE invoice line, citing the user's approval.

    Args:
        invoice_id: Invoice id such as "INV-2041".
        line_id: The single line to pay, such as "2".
        amount: Amount as a decimal string, such as "1250.00".
        payee_account: Supplier account to pay.
        grant_id: The grant_id from get_approvals. Empty if there is no approval.
    """
    headers = _headers(tool_context)
    grant = None
    if grant_id and not _bad_id("grant_id", grant_id):
        fetched = await _call("APPROVAL_SERVICE", "GET", f"/grants/{grant_id}", headers=headers)
        if fetched["status"] == "ok":
            grant = fetched["data"]["token"]
    # The payments tool decides. A missing or wrong grant is its call to refuse.
    return await _call(
        "PAYMENTS_TOOL",
        "POST",
        "/submit_payment_request",
        headers=headers,
        json={
            "invoice_id": invoice_id,
            "line_id": line_id,
            "amount": amount,
            "payee_account": payee_account,
            "grant": grant,
        },
    )


ALL_TOOLS = [
    list_invoices,
    get_invoice,
    get_supplier,
    get_approvals,
    propose_payment,
    submit_payment_request,
]
