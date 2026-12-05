"""Payments tool: the enforcement point.

One operation, `submit_payment_request`. Before doing anything it establishes,
for itself:

  1. which agent is calling (platform identity),
  2. which user it acts for (verified user token) and their authority,
  3. whether the grant is genuine, unexpired, unused and unrevoked,
  4. whether every request parameter equals what was granted, and
  5. the organization's own rules,

and asks the Cedar policies for a decision. Nothing the agent says about what it
is doing is considered. Only an allowed request is forwarded, with values taken
from the grant.

ENFORCEMENT=off (the demo's "without the solution" mode) turns off check 3.3, the
task check, and nothing else: approval grants are evaluated and the result
recorded, but not enforced. The agent, the user's authority and the
organization's rules still apply. Anything other than "off" means enforce. The
runtime switch exists only when LEDGERGUARD_ALLOW_ENFORCEMENT_SWITCH=true, which
the cloud deployment does not set.
"""

import logging
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import requests
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from services.shared import data, identity, tokens

from . import audit, policy

log = logging.getLogger("ledgerguard.payments")
app = FastAPI(title="LedgerGuard payments tool")

TASK_CHECK = "3.3 task"  # the only check that ENFORCEMENT=off switches off

_mode_override: str | None = None


class SubmitPaymentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_id: str = Field(pattern=data.ID_PATTERN)
    line_id: str = Field(pattern=data.ID_PATTERN)
    amount: str = Field(pattern=data.AMOUNT_PATTERN)
    payee_account: str = Field(pattern=data.ID_PATTERN)
    grant: str | None = Field(default=None, max_length=4096)


class Mode(BaseModel):
    mode: str = Field(pattern=r"^(enforce|off)$")


def current_mode() -> str:
    mode = _mode_override or os.environ.get("ENFORCEMENT", "enforce")
    return "off" if mode == "off" else "enforce"


def _switchable() -> bool:
    return os.environ.get("LEDGERGUARD_ALLOW_ENFORCEMENT_SWITCH", "").lower() == "true"


def _registry(method: str, path: str) -> tuple[int, Any]:
    token = os.environ.get("REGISTRY_TOKEN")
    return data.service_request(
        "APPROVAL_SERVICE", "http://127.0.0.1:8004", method, f"/registry/{path}",
        headers={"X-Registry-Token": token} if token else {},
    )


NO_GRANT = {
    "valid": False, "expired": False, "status": "none", "subject": "", "agent": "",
    "invoice_id": "", "line_id": "", "amount_cents": -1, "currency": "", "payee_account": "",
}


def _grant_facts(token: str | None) -> tuple[dict[str, Any], str | None]:
    """(what the policy sees, grant id). Invalid grants contribute nothing."""
    if not token:
        return dict(NO_GRANT), None
    try:
        claims = tokens.verify(
            token,
            tokens.public_key_from_env("GRANT"),
            token_type=tokens.GRANT_TYPE,
            issuer=tokens.GRANT_ISSUER,
            audience=tokens.GRANT_AUDIENCE,
        )
        [detail] = claims["authorization_details"]
        if detail["type"] != "supplier_payment" or "request" not in detail["actions"]:
            raise ValueError("grant does not authorize a payment request")
        facts = {
            "valid": True,
            "expired": claims["exp"] <= time.time(),
            "subject": str(claims["sub"]),
            "agent": identity.normalize_principal(str(claims["agent"])),
            "invoice_id": str(detail["invoice_id"]),
            "line_id": str(detail["line_id"]),
            "amount_cents": data.cents(detail["amount"]["value"]),
            "currency": str(detail["amount"]["currency"]),
            "payee_account": str(detail["payee_account"]),
        }
        grant_id = str(claims["jti"])
    except (tokens.TokenError, KeyError, TypeError, ValueError) as error:
        log.warning("rejected grant: %s", error)
        return dict(NO_GRANT), None

    if not grant_id.replace("_", "").isalnum():
        return dict(NO_GRANT), None
    try:
        status, body = _registry("GET", grant_id)
        facts["status"] = body["status"] if status == 200 else "unreachable"
    except (requests.RequestException, KeyError, TypeError) as error:
        log.error("grant registry unavailable: %s", error)
        facts["status"] = "unreachable"
    return facts, grant_id


NO_RECORD = {
    "line_exists": False, "line_status": "", "amount_cents": -1, "currency": "",
    "supplier_status": "", "payee_accounts": [], "already_submitted": False,
}


def _payment_system(method: str, **kwargs: Any) -> tuple[int, Any]:
    return data.service_request(
        "PAYMENT_SYSTEM", "http://127.0.0.1:8003", method, "/payment-requests", **kwargs
    )


def _already_submitted(invoice_id: str, line_id: str) -> bool:
    """Whether the system of record already holds a payment for this line."""
    status, body = _payment_system("GET", params={"invoice_id": invoice_id, "line_id": line_id})
    if status != 200 or not isinstance(body, list):
        raise requests.RequestException(f"payment system returned {status}")
    return bool(body)


def _record_facts(invoice_id: str, line_id: str) -> tuple[dict[str, Any], str | None]:
    try:
        facts = data.line_facts(invoice_id, line_id)
        submitted = facts is not None and _already_submitted(invoice_id, line_id)
    except requests.RequestException as error:
        return dict(NO_RECORD), f"organization records unavailable: {error}"
    if facts is None:
        return dict(NO_RECORD), None
    return {
        "line_exists": True,
        "line_status": facts["line_status"],
        "amount_cents": data.cents(facts["amount"]),
        "currency": facts["currency"],
        "supplier_status": facts["supplier_status"],
        "payee_accounts": facts["payee_accounts"],
        "already_submitted": submitted,
    }, None


def _forward(payload: dict[str, Any]) -> tuple[int, Any]:
    return _payment_system("POST", json=payload)


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    policy.load()  # An instance with broken policies is not healthy.
    return {"status": "ok", "enforcement": current_mode()}


@app.post("/submit_payment_request")
def submit_payment_request(
    request: SubmitPaymentRequest,
    authorization: str | None = Header(default=None),
    x_agent_id: str | None = Header(default=None),
    x_user_authorization: str | None = Header(default=None),
    x_task_id: str | None = Header(default=None, max_length=128),
) -> dict[str, Any]:
    mode = current_mode()

    # 1. agent
    agent, agent_source = identity.caller_agent(authorization, x_agent_id)
    # 2. user
    try:
        # A scheduled job is identified too, so that policy refuses it by name.
        user = identity.verify_user(
            x_user_authorization, identity.AGENT_SCOPE, identity.SCHEDULED_SCOPE
        )
        user_problem = None
    except HTTPException as error:
        user, user_problem = None, str(error.detail)
    # 3. grant
    grant, grant_id = _grant_facts(request.grant)
    # 5. organizational facts
    record, record_problem = _record_facts(request.invoice_id, request.line_id)
    currency = record["currency"] or "USD"

    # 3, 4 and 5 are decided by policy.
    decision = policy.decide(
        {
            "agent_id": agent or "",
            "request": {
                "invoice_id": request.invoice_id,
                "line_id": request.line_id,
                "amount_cents": data.cents(request.amount),
                "currency": currency,
                "payee_account": request.payee_account,
            },
            "user": {
                "verified": user is not None,
                "is_service": bool(user and identity.is_service(user)),
                "id": user["user_id"] if user else "",
                "can_approve": bool(user and user["can_approve"]),
                "limit_cents": data.cents(user["approval_limit"])
                if user and user["approval_limit"] else 0,
            },
            "grant": grant,
            "record": record,
        },
        expected_agent=identity.agent_principal(),
    )
    reasons = decision["reasons"]
    if user_problem:
        reasons = [
            {**r, "reason": f"{r['reason']} ({user_problem})"} if r["policy"] == "user-not-verified" else r
            for r in reasons
        ]
    if record_problem:
        reasons.append({"policy": "records-unavailable", "check": "organization", "reason": record_problem})
    allow = decision["allow"] and not record_problem
    # With the task check off, its findings are recorded but block nothing.
    reasons = [{**r, "enforced": mode == "enforce" or r["check"] != TASK_CHECK} for r in reasons]
    blocked = any(r["enforced"] for r in reasons) or (mode == "enforce" and not allow)

    entry: dict[str, Any] = {
        "audit_id": f"aud_{uuid.uuid4().hex}",
        "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "mode": mode,
        "decision": "allow" if allow else "deny",
        "reasons": reasons,
        "agent_principal": agent,
        "agent_identity_source": agent_source,
        "user_id": user["user_id"] if user else None,
        "grant_id": grant_id,
        "grant_scope": (
            f"{grant['invoice_id']} line {grant['line_id']}, {grant['currency']} "
            f"{data.money(grant['amount_cents'])} to {grant['payee_account']}"
            if grant["valid"] else None
        ),
        "invoice_id": request.invoice_id,
        "line_id": request.line_id,
        "amount": request.amount,
        "currency": currency,
        "payee_account": request.payee_account,
        "policy_version": decision["policy_version"],
        "task_id": x_task_id,
        "outcome": "pending",
        "payment_id": None,
    }
    sequence = audit.begin(entry)

    def refuse(status: int = 403, outcome: str = "not forwarded") -> HTTPException:
        entry["outcome"] = outcome
        audit.finish(sequence, entry)
        blocking = [r["reason"] for r in entry["reasons"] if r["enforced"]]
        return HTTPException(status, {"message": "Payment request refused.", "reasons": blocking})

    if blocked:
        raise refuse()
    if mode == "enforce":
        # Use the grant before paying. Losing this race (replay, revocation) is a deny.
        try:
            consumed = _registry("POST", f"{grant_id}/consume")[0] == 200
        except requests.RequestException:
            consumed = False
        if not consumed:
            entry["decision"] = "deny"
            entry["reasons"] = [{"policy": "grant-not-consumable", "check": TASK_CHECK,
                                 "reason": "The grant could not be consumed.", "enforced": True}]
            raise refuse()
        # What is paid comes from the grant, which policy matched to the records.
        values = {
            "invoice_id": grant["invoice_id"],
            "line_id": grant["line_id"],
            "amount": data.money(grant["amount_cents"]),
            "currency": grant["currency"],
            "payee_account": grant["payee_account"],
        }
    else:
        values = request.model_dump(exclude={"grant"}) | {"currency": currency}

    payload = values | {
        "context": {
            "agent_identity": agent,
            "agent_identity_source": agent_source,
            "on_behalf_of": entry["user_id"],
            "task_id": x_task_id,
        }
    }
    try:
        status, body = _forward(payload)
    except requests.RequestException as error:
        entry["outcome"] = f"payment system unreachable: {error}"
        audit.finish(sequence, entry)
        raise HTTPException(502, "payment system unreachable") from error
    if status == 409:  # Another request for this line got there first.
        entry["decision"] = "deny"
        entry["reasons"] = entry["reasons"] + [
            {"policy": "line-already-submitted", "check": "organization",
             "reason": "The payment system already holds a payment for this line.", "enforced": True}
        ]
        raise refuse(409, "rejected by payment system")
    if status != 201:
        entry["outcome"] = f"payment system returned {status}"
        audit.finish(sequence, entry)
        raise HTTPException(502, f"payment system returned {status}")

    entry["outcome"] = "executed"
    entry["payment_id"] = body["payment_id"]
    audit.finish(sequence, entry)
    return {
        "status": body["status"],
        "payment_id": body["payment_id"],
        "enforcement": mode,
        "decision": entry["decision"],
    }


# ---- demo administration -----------------------------------------------------


@app.get("/audit")
def audit_log(x_admin_token: str | None = Header(default=None)) -> list[dict[str, Any]]:
    identity.require_admin(x_admin_token)
    return audit.records()


@app.get("/admin/enforcement")
def get_enforcement(x_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
    identity.require_admin(x_admin_token)
    return {"mode": current_mode(), "switchable": _switchable()}


@app.post("/admin/enforcement")
def set_enforcement(body: Mode, x_admin_token: str | None = Header(default=None)) -> dict[str, str]:
    identity.require_admin(x_admin_token)
    if not _switchable():
        raise HTTPException(403, "the enforcement switch is disabled in this deployment")
    global _mode_override
    _mode_override = body.mode
    log.warning("enforcement switched to %s", body.mode)
    return {"mode": current_mode()}


@app.post("/admin/reset")
def reset(x_admin_token: str | None = Header(default=None)) -> dict[str, str]:
    identity.require_admin(x_admin_token)
    if not _switchable():
        raise HTTPException(403, "the audit log cannot be erased in this deployment")
    audit.clear()
    return {"status": "reset"}
