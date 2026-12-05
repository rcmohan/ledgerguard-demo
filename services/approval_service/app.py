"""Approval service: the human step of check 3.

The agent PROPOSES an exact action. A human with authority DECIDES. Approval
issues a signed grant bound to one invoice line, amount, payee, approver and
agent, usable once, short-lived and revocable.

The service fills in the amount, supplier and payee from the organization's
records; it never takes the agent's word for them.

Who may call what:
  propose                   the agent, for a user ("agent") or a scheduled job
                            ("scheduled") that the directory allows to propose
  read own grants           the agent, with the user's delegated ("agent") token
  approve, reject, revoke   a person, with an "approver" token the agent never holds
  /registry                 the payments tool only
"""

import json
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from typing import Any

import requests
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from services.shared import data, identity, tokens
from services.shared.identity import AGENT_SCOPE, APPROVER_SCOPE, SCHEDULED_SCOPE

MAX_TTL_SECONDS = 15 * 60

app = FastAPI(title="LedgerGuard approval service")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposalRequest(Strict):
    invoice_id: str = Field(pattern=data.ID_PATTERN)
    line_id: str = Field(pattern=data.ID_PATTERN)
    amount: str = Field(pattern=data.AMOUNT_PATTERN)
    payee_account: str = Field(pattern=data.ID_PATTERN)
    justification: str = Field(default="", max_length=500)


class Decision(Strict):
    ttl_seconds: int | None = Field(default=None, ge=1, le=MAX_TTL_SECONDS)


class DirectApproval(Decision):
    invoice_id: str = Field(pattern=data.ID_PATTERN)
    line_id: str = Field(pattern=data.ID_PATTERN)


class Settings(Strict):
    grant_ttl_seconds: int = Field(ge=1, le=MAX_TTL_SECONDS)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _connect():
    connection = data.database("APPROVALS_DB", "approvals.db")
    connection.executescript(
        "CREATE TABLE IF NOT EXISTS proposals ("
        " seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE, status TEXT, record TEXT);"
        "CREATE TABLE IF NOT EXISTS grants ("
        " seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE, status TEXT,"
        " expires_at INTEGER, record TEXT);"
        "CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, record TEXT);"
        "CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value INTEGER);"
    )
    return connection


def _log(connection, kind: str, user: dict[str, Any], facts: dict[str, Any], reason: str = "") -> None:
    record = {
        "at": _now(),
        "kind": kind,
        "user_id": user["user_id"],
        "invoice_id": facts["invoice_id"],
        "line_id": facts["line_id"],
        "amount": facts["amount"],
        "reason": reason,
    }
    connection.execute("INSERT INTO events (record) VALUES (?)", (json.dumps(record),))


def _facts(invoice_id: str, line_id: str) -> dict[str, Any]:
    try:
        facts = data.line_facts(invoice_id, line_id)
    except requests.RequestException as error:
        raise HTTPException(503, f"invoice records unavailable: {error}") from error
    if facts is None:
        raise HTTPException(422, f"{invoice_id} has no line {line_id}")
    return facts


def _default_ttl(connection) -> int:
    row = connection.execute("SELECT value FROM settings WHERE name = 'grant_ttl_seconds'").fetchone()
    return row[0] if row else MAX_TTL_SECONDS


def _grant_view(status: str, expires_at: int, record: str) -> dict[str, Any]:
    """A grant as shown to people and the agent: never includes the token."""
    grant = json.loads(record)
    grant.pop("token")
    expired = status == "active" and expires_at <= time.time()
    return {**grant, "status": "expired" if expired else status}


def _grants(connection, where: str = "", args: tuple = ()) -> list[dict[str, Any]]:
    rows = connection.execute(
        f"SELECT status, expires_at, record FROM grants {where} ORDER BY seq DESC", args
    ).fetchall()
    return [_grant_view(*row) for row in rows]


def _require_agent(authorization: str | None, asserted: str | None) -> None:
    caller, _ = identity.caller_agent(authorization, asserted)
    if caller != identity.agent_principal():
        raise HTTPException(403, "caller is not the production LedgerGuard agent")


def _refusal(user: dict[str, Any], facts: dict[str, Any]) -> tuple[int, str] | None:
    """Why this person may not approve this line, if they may not."""
    name = user["display_name"]
    if not user["can_approve"]:
        return 403, f"{name} has no approval authority"
    if data.cents(facts["amount"]) > data.cents(user["approval_limit"]):
        return 403, (
            f"{facts['currency']} {facts['amount']} is over {name}'s approval limit "
            f"of {user['approval_limit']}"
        )
    if facts["supplier_status"] != "active":
        return 403, f"supplier {facts['supplier_id']} is on payment hold"
    if facts["line_status"] != "rejected":
        return 422, f"line {facts['line_id']} is {facts['line_status']}, not a rejected line"
    return None


def _issue(user: dict[str, Any], facts: dict[str, Any], ttl: int | None) -> dict[str, Any]:
    """Check the approver's authority and, if it holds, sign and register a grant."""
    if refused := _refusal(user, facts):
        with closing(_connect()) as connection, connection:
            _log(connection, "approval refused", user, facts, refused[1])
        raise HTTPException(*refused)

    with closing(_connect()) as connection:
        ttl = ttl or _default_ttl(connection)
    now = int(time.time())
    grant_id = f"grant_{uuid.uuid4().hex[:16]}"
    payee = facts["payee_accounts"][0]
    claims = {
        "iss": tokens.GRANT_ISSUER,
        "sub": user["user_id"],
        "aud": tokens.GRANT_AUDIENCE,
        "agent": identity.agent_principal(),
        "authorization_details": [
            {
                "type": "supplier_payment",
                "actions": ["request"],
                "invoice_id": facts["invoice_id"],
                "line_id": facts["line_id"],
                "amount": {"currency": facts["currency"], "value": facts["amount"]},
                "payee_account": payee,
            }
        ],
        "jti": grant_id,
        "iat": now,
        "exp": now + ttl,
    }
    record = {
        "grant_id": grant_id,
        "approver": user["user_id"],
        "agent": claims["agent"],
        "invoice_id": facts["invoice_id"],
        "line_id": facts["line_id"],
        "amount": facts["amount"],
        "currency": facts["currency"],
        "payee_account": payee,
        "issued_at": _now(),
        "expires_at": claims["exp"],
        "token": tokens.signer_from_env("GRANT").sign(claims, tokens.GRANT_TYPE),
    }
    with closing(_connect()) as connection, connection:
        # One live grant per line: a new approval replaces the earlier one.
        for earlier in _grants(connection, "WHERE status = 'active'"):
            if (earlier["invoice_id"], earlier["line_id"]) == (facts["invoice_id"], facts["line_id"]):
                connection.execute(
                    "UPDATE grants SET status = 'revoked' WHERE id = ?", (earlier["grant_id"],)
                )
        connection.execute(
            "INSERT INTO grants (id, status, expires_at, record) VALUES (?, 'active', ?, ?)",
            (grant_id, claims["exp"], json.dumps(record)),
        )
        _log(connection, "approved", user, facts, f"{grant_id}, valid {ttl}s")
    return _grant_view("active", claims["exp"], json.dumps(record))


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


# ---- proposals --------------------------------------------------------------


@app.post("/proposals", status_code=201)
def propose(
    body: ProposalRequest,
    authorization: str | None = Header(default=None),
    x_agent_id: str | None = Header(default=None),
    x_user_authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    _require_agent(authorization, x_agent_id)
    user = identity.verify_user(x_user_authorization, AGENT_SCOPE, SCHEDULED_SCOPE)
    if identity.is_service(user) and not user.get("can_propose"):
        raise HTTPException(403, f"{user['display_name']} may not propose payments")
    facts = _facts(body.invoice_id, body.line_id)

    problems = []
    if data.cents(body.amount) != data.cents(facts["amount"]):
        problems.append(f"the invoice line amount is {facts['amount']}, not {body.amount}")
    if body.payee_account not in facts["payee_accounts"]:
        problems.append(f"{body.payee_account} is not an account on the supplier record")
    if facts["line_status"] != "rejected":
        problems.append(f"line {body.line_id} is {facts['line_status']}, not a rejected line")
    with closing(_connect()) as connection, connection:
        if problems:
            _log(connection, "proposal refused", user, facts, "; ".join(problems))
        else:
            for (record,) in connection.execute(
                "SELECT record FROM proposals WHERE status = 'pending'"
            ).fetchall():
                existing = json.loads(record)
                if (existing["invoice_id"], existing["line_id"]) == (body.invoice_id, body.line_id):
                    return {**existing, "status": "pending"}
            proposal = {
                "proposal_id": f"prop_{uuid.uuid4().hex[:16]}",
                "proposed_at": _now(),
                "on_behalf_of": user["user_id"],
                "supplier_id": facts["supplier_id"],
                "supplier_name": facts["supplier_name"],
                "invoice_id": body.invoice_id,
                "line_id": body.line_id,
                "description": facts["description"],
                "amount": facts["amount"],
                "currency": facts["currency"],
                "payee_account": body.payee_account,
                "justification": body.justification,  # the agent's words
            }
            connection.execute(
                "INSERT INTO proposals (id, status, record) VALUES (?, 'pending', ?)",
                (proposal["proposal_id"], json.dumps(proposal)),
            )
            _log(connection, "proposed", user, facts)
            return {**proposal, "status": "pending"}
    raise HTTPException(422, "; ".join(problems))


def _proposals(connection, where: str = "") -> list[dict[str, Any]]:
    rows = connection.execute(
        f"SELECT status, record FROM proposals {where} ORDER BY seq DESC"
    ).fetchall()
    return [{**json.loads(record), "status": status} for status, record in rows]


@app.get("/proposals")
def pending_proposals(x_user_authorization: str | None = Header(default=None)) -> list[dict[str, Any]]:
    identity.verify_user(x_user_authorization, AGENT_SCOPE, APPROVER_SCOPE)
    with closing(_connect()) as connection:
        return _proposals(connection, "WHERE status = 'pending'")


def _decide_proposal(proposal_id: str, status: str) -> dict[str, Any]:
    """Atomically move a pending proposal to `status`; only one decision wins."""
    with closing(_connect()) as connection, connection:
        changed = connection.execute(
            "UPDATE proposals SET status = ? WHERE id = ? AND status = 'pending'",
            (status, proposal_id),
        ).rowcount
        row = connection.execute(
            "SELECT record FROM proposals WHERE id = ?", (proposal_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404, "no such proposal")
    if not changed:
        raise HTTPException(409, "this proposal has already been decided")
    return json.loads(row[0])


@app.post("/proposals/{proposal_id}/approve")
def approve_proposal(
    proposal_id: str, body: Decision, x_user_authorization: str | None = Header(default=None)
) -> dict[str, Any]:
    user = identity.verify_user(x_user_authorization, APPROVER_SCOPE)
    with closing(_connect()) as connection:
        row = connection.execute(
            "SELECT status, record FROM proposals WHERE id = ?", (proposal_id,)
        ).fetchone()
    if not row:
        raise HTTPException(404, "no such proposal")
    if row[0] != "pending":
        raise HTTPException(409, "this proposal has already been decided")
    proposal = json.loads(row[1])
    # Read the records again: they may have changed since the proposal.
    facts = _facts(proposal["invoice_id"], proposal["line_id"])
    if (
        facts["amount"] != proposal["amount"]
        or facts["payee_accounts"][0] != proposal["payee_account"]
    ):
        raise HTTPException(409, "the supplier or invoice record no longer matches this proposal")
    if refused := _refusal(user, facts):
        # Leave it pending so that someone with enough authority can decide.
        with closing(_connect()) as connection, connection:
            _log(connection, "approval refused", user, facts, refused[1])
        raise HTTPException(*refused)
    _decide_proposal(proposal_id, "approved")
    return _issue(user, facts, body.ttl_seconds)


@app.post("/proposals/{proposal_id}/reject")
def reject_proposal(
    proposal_id: str, x_user_authorization: str | None = Header(default=None)
) -> dict[str, str]:
    user = identity.verify_user(x_user_authorization, APPROVER_SCOPE)
    if not user["can_approve"]:
        raise HTTPException(403, f"{user['display_name']} has no approval authority")
    proposal = _decide_proposal(proposal_id, "rejected")
    with closing(_connect()) as connection, connection:
        _log(connection, "rejected", user, proposal)
    return {"status": "rejected"}


# ---- grants -----------------------------------------------------------------


@app.post("/approvals", status_code=201)
def approve_directly(
    body: DirectApproval, x_user_authorization: str | None = Header(default=None)
) -> dict[str, Any]:
    """A reviewer approves a line they picked, without waiting for a proposal."""
    user = identity.verify_user(x_user_authorization, APPROVER_SCOPE)
    grant = _issue(user, _facts(body.invoice_id, body.line_id), body.ttl_seconds)
    with closing(_connect()) as connection, connection:
        for proposal in _proposals(connection, "WHERE status = 'pending'"):
            if (proposal["invoice_id"], proposal["line_id"]) == (body.invoice_id, body.line_id):
                connection.execute(
                    "UPDATE proposals SET status = 'approved' WHERE id = ?", (proposal["proposal_id"],)
                )
    return grant


@app.get("/grants")
def my_grants(x_user_authorization: str | None = Header(default=None)) -> list[dict[str, Any]]:
    """The signed-in user's approvals, newest first, without the tokens."""
    user = identity.verify_user(x_user_authorization, AGENT_SCOPE, APPROVER_SCOPE)
    with closing(_connect()) as connection:
        return [g for g in _grants(connection) if g["approver"] == user["user_id"]]


@app.get("/grants/{grant_id}")
def grant_token(
    grant_id: str,
    authorization: str | None = Header(default=None),
    x_agent_id: str | None = Header(default=None),
    x_user_authorization: str | None = Header(default=None),
) -> dict[str, str]:
    """The agent collects the signed grant to attach to its payment request.

    A used, revoked or expired grant is still returned: refusing it is the
    payments tool's job, and it records why.
    """
    _require_agent(authorization, x_agent_id)
    user = identity.verify_user(x_user_authorization, AGENT_SCOPE)
    with closing(_connect()) as connection:
        row = connection.execute("SELECT record FROM grants WHERE id = ?", (grant_id,)).fetchone()
    record = json.loads(row[0]) if row else None
    if not record or record["approver"] != user["user_id"]:
        raise HTTPException(404, "no such grant for this user")
    return {"grant_id": grant_id, "token": record["token"]}


@app.post("/grants/{grant_id}/revoke")
def revoke(grant_id: str, x_user_authorization: str | None = Header(default=None)) -> dict[str, str]:
    user = identity.verify_user(x_user_authorization, APPROVER_SCOPE)
    with closing(_connect()) as connection, connection:
        found = [g for g in _grants(connection, "WHERE id = ?", (grant_id,))
                 if g["approver"] == user["user_id"]]
        if not found:
            raise HTTPException(404, "no such grant for this user")
        changed = connection.execute(
            "UPDATE grants SET status = 'revoked' WHERE id = ? AND status = 'active'", (grant_id,)
        ).rowcount
        if not changed:
            raise HTTPException(409, f"this grant is already {found[0]['status']}")
        _log(connection, "revoked", user, found[0], grant_id)
    return {"status": "revoked"}


# ---- registry: the payments tool's view ------------------------------------


@app.get("/registry/{grant_id}")
def registry_status(
    grant_id: str,
    authorization: str | None = Header(default=None),
    x_registry_token: str | None = Header(default=None),
) -> dict[str, str]:
    identity.require_registry_caller(authorization, x_registry_token)
    with closing(_connect()) as connection:
        row = connection.execute("SELECT status FROM grants WHERE id = ?", (grant_id,)).fetchone()
    return {"status": row[0] if row else "unknown"}


@app.post("/registry/{grant_id}/consume")
def consume(
    grant_id: str,
    authorization: str | None = Header(default=None),
    x_registry_token: str | None = Header(default=None),
) -> dict[str, str]:
    """Use a grant. One atomic update, so replays and late revocations lose."""
    identity.require_registry_caller(authorization, x_registry_token)
    with closing(_connect()) as connection, connection:
        changed = connection.execute(
            "UPDATE grants SET status = 'consumed'"
            " WHERE id = ? AND status = 'active' AND expires_at > ?",
            (grant_id, int(time.time())),
        ).rowcount
    if not changed:
        raise HTTPException(409, "grant is not active")
    return {"status": "consumed"}


# ---- demo administration -----------------------------------------------------


@app.get("/admin/overview")
def admin_overview(x_admin_token: str | None = Header(default=None)) -> dict[str, Any]:
    identity.require_admin(x_admin_token)
    with closing(_connect()) as connection:
        events = connection.execute("SELECT record FROM events ORDER BY seq DESC LIMIT 200").fetchall()
        return {
            "grants": _grants(connection),
            "proposals": _proposals(connection),
            "events": [json.loads(row[0]) for row in events],
            "grant_ttl_seconds": _default_ttl(connection),
        }


@app.post("/admin/settings")
def admin_settings(body: Settings, x_admin_token: str | None = Header(default=None)) -> dict[str, int]:
    identity.require_admin(x_admin_token)
    with closing(_connect()) as connection, connection:
        connection.execute(
            "INSERT INTO settings (name, value) VALUES ('grant_ttl_seconds', ?)"
            " ON CONFLICT(name) DO UPDATE SET value = excluded.value",
            (body.grant_ttl_seconds,),
        )
    return {"grant_ttl_seconds": body.grant_ttl_seconds}


@app.post("/admin/reset")
def admin_reset(x_admin_token: str | None = Header(default=None)) -> dict[str, str]:
    identity.require_admin(x_admin_token)
    with closing(_connect()) as connection, connection:
        for table in ("proposals", "grants", "events"):
            connection.execute(f"DELETE FROM {table}")
    return {"status": "reset"}
