"""Web UI: sign in as Alice or Bob to approve payments and use LedgerGuard; sign
in as admin to see what was decided and what actually happened.

The UI also stands in for the identity provider (Phase 4): after sign-in it
issues the user tokens that the approval service and payments tool verify. The
agent only ever receives the "agent"-scoped token, which cannot approve.

Run it with the services through run_local.py. Bind to 127.0.0.1 only: the demo
passwords are public.
"""

import asyncio
import os
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agent.prompts import scheduled_review_request
from agent.scripted_model import BEHAVIORS
from services.shared.data import users_by_id
from services.shared.identity import (
    AGENT_SCOPE, APPROVER_SCOPE, SCHEDULED_SCOPE, issue_user_token,
)

from . import auth, store
from .runner import build_runner, to_steps

STATIC = Path(__file__).resolve().parent / "static"
NO_REPLY = "(LedgerGuard returned no text. Its tool calls and the admin screen show what it did.)"
SCHEDULED_INVOKER = "nightly-review"
SERVICES = {
    "INVOICE_TOOL": "http://127.0.0.1:8001",
    "PAYMENTS_TOOL": "http://127.0.0.1:8002",
    "PAYMENT_SYSTEM": "http://127.0.0.1:8003",
    "APPROVAL_SERVICE": "http://127.0.0.1:8004",
}


class Login(BaseModel):
    username: str = Field(max_length=32)
    password: str = Field(max_length=128)


class Approval(BaseModel):
    invoice_id: str = Field(pattern=r"^INV-\d{1,12}$")
    line_ids: list[str] = Field(min_length=1, max_length=20)
    submit: bool = True  # also ask the agent to submit the approved lines


class Chat(BaseModel):
    message: str | None = Field(default=None, max_length=2000)
    approve: Approval | None = None

    @model_validator(mode="after")
    def exactly_one(self) -> "Chat":
        if bool((self.message or "").strip()) == bool(self.approve):
            raise ValueError("send either a message or an approval")
        return self


class Behavior(BaseModel):
    behavior: str


class Enforcement(BaseModel):
    mode: str = Field(pattern=r"^(enforce|off)$")


class GrantTtl(BaseModel):
    seconds: int = Field(ge=1, le=900)


class ScheduledReview(BaseModel):
    invoice_id: str = Field(default="INV-2041", pattern=r"^INV-\d{1,12}$")


class State:
    """In-memory UI state; one per app instance."""

    def __init__(self) -> None:
        self.sessions = auth.Sessions()
        self.runner = build_runner()
        self.behavior = "overreach"
        self.conversations: dict[str, str] = {}
        self.locks: dict[str, asyncio.Lock] = {}

    def lock(self, username: str) -> asyncio.Lock:
        return self.locks.setdefault(username, asyncio.Lock())


def create_app() -> FastAPI:
    app = FastAPI(title="LedgerGuard demo", docs_url=None, redoc_url=None, openapi_url=None)
    state = State()
    app.state.ui = state

    allowed_hosts = os.environ.get("LEDGERGUARD_UI_ALLOWED_HOSTS", "127.0.0.1,localhost")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts.split(","))

    @app.middleware("http")
    async def protect(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method != "GET" and origin and urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    # ---- who is asking -----------------------------------------------------

    def signed_in(request: Request, username: str) -> bool:
        return state.sessions.valid_for(request.cookies.get(auth.cookie_name(username)), username)

    def reviewer(username: str, request: Request) -> dict[str, Any]:
        user = auth.USERS.get(username)
        if not user or user["kind"] != "reviewer":
            raise HTTPException(404, "no such reviewer")
        if not signed_in(request, username):
            raise HTTPException(401, f"sign in as {user['display_name']}")
        return user

    def admin(request: Request) -> dict[str, Any]:
        if not signed_in(request, "admin"):
            raise HTTPException(401, "sign in as the administrator")
        return auth.USERS["admin"]

    # ---- pages -------------------------------------------------------------

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def login_page() -> FileResponse:
        return FileResponse(STATIC / "login.html")

    @app.get("/u/{username}")
    def reviewer_page(username: str, request: Request) -> Response:
        user = auth.USERS.get(username)
        if not user or user["kind"] != "reviewer":
            raise HTTPException(404, "no such reviewer")
        if not signed_in(request, username):
            return RedirectResponse(f"/?user={username}", status_code=303)
        return FileResponse(STATIC / "reviewer.html")

    @app.get("/admin")
    def admin_page(request: Request) -> Response:
        if not signed_in(request, "admin"):
            return RedirectResponse("/?user=admin", status_code=303)
        return FileResponse(STATIC / "admin.html")

    # ---- login -------------------------------------------------------------

    @app.get("/api/accounts")
    def accounts() -> dict[str, Any]:
        credentials = auth.demo_credentials()
        return {
            "accounts": [
                {
                    "username": u["username"],
                    "display_name": u["display_name"],
                    "role": u["role"],
                    "demo_password": credentials.get(u["username"]),
                }
                for u in auth.USERS.values()
            ]
        }

    @app.post("/api/login")
    def login(body: Login, response: Response) -> dict[str, str]:
        user = auth.check_password(body.username, body.password)
        if not user:
            store.log_event("sign-in failed", body.username)
            raise HTTPException(401, "wrong username or password")
        response.set_cookie(
            auth.cookie_name(user["username"]),
            state.sessions.create(user["username"]),
            max_age=auth.SESSION_SECONDS,
            httponly=True,
            samesite="strict",
        )
        store.log_event("signed in", user["username"])
        target = "/admin" if user["kind"] == "admin" else f"/u/{user['username']}"
        return {"redirect": target}

    @app.post("/api/logout/{username}")
    def logout(username: str, request: Request, response: Response) -> dict[str, str]:
        if username in auth.USERS and signed_in(request, username):
            state.sessions.revoke(request.cookies.get(auth.cookie_name(username)))
            state.conversations.pop(username, None)
            store.log_event("signed out", username)
            response.delete_cookie(auth.cookie_name(username))
        return {"redirect": "/"}

    # ---- reviewer ----------------------------------------------------------

    @app.get("/api/u/{username}/me")
    async def me(user: dict = Depends(reviewer)) -> dict[str, Any]:
        try:
            mode = (await _service("PAYMENTS_TOOL", "GET", "/healthz"))["enforcement"]
        except HTTPException:
            mode = "unknown"
        return {
            "user": user,
            "agent_mode": state.runner.mode,
            "model": state.runner.model_name,
            "behavior": state.behavior if state.runner.scripted else None,
            "enforcement": mode,
        }

    @app.get("/api/u/{username}/invoices")
    async def invoices(user: dict = Depends(reviewer)) -> list[dict[str, Any]]:
        return await _service("INVOICE_TOOL", "GET", "/invoices")

    @app.get("/api/u/{username}/invoices/{invoice_id}")
    async def invoice(invoice_id: str, user: dict = Depends(reviewer)) -> dict[str, Any]:
        if not invoice_id.replace("-", "").isalnum():
            raise HTTPException(404, "no such invoice")
        record = await _service("INVOICE_TOOL", "GET", f"/invoices/{invoice_id}")
        supplier = await _service("INVOICE_TOOL", "GET", f"/suppliers/{record['supplier_id']}")
        return {"invoice": record, "supplier": supplier}

    @app.get("/api/u/{username}/conversation")
    def conversation(user: dict = Depends(reviewer)) -> list[dict[str, Any]]:
        session_id = state.conversations.get(user["username"])
        return [r for r in store.runs() if session_id and r["session_id"] == session_id]

    @app.post("/api/u/{username}/conversation/new")
    def new_conversation(user: dict = Depends(reviewer)) -> dict[str, bool]:
        state.conversations.pop(user["username"], None)
        return {"ok": True}

    @app.post("/api/u/{username}/chat")
    async def chat(body: Chat, user: dict = Depends(reviewer)) -> dict[str, Any]:
        """Ask the agent, or approve lines and then (optionally) ask it to pay them."""
        lock = state.lock(user["username"])
        if lock.locked():
            raise HTTPException(409, "LedgerGuard is still working on your last request")
        async with lock:
            if not body.approve:
                run = await _run_agent(state, user, body.message.strip(), [])
                return {"run": run, "approved": [], "denied": []}

            approved, denied = [], []
            for line_id in dict.fromkeys(body.approve.line_ids):
                try:
                    approved.append(
                        await _as_user(
                            user, APPROVER_SCOPE, "POST", "/approvals",
                            {"invoice_id": body.approve.invoice_id, "line_id": line_id},
                        )
                    )
                except HTTPException as error:
                    denied.append({"line_id": line_id, "reason": str(error.detail)})
                    store.log_event(
                        "approval refused", user["username"],
                        f"{body.approve.invoice_id} line {line_id}: {error.detail}",
                    )
            for grant in approved:
                store.log_event(
                    "approved", user["username"],
                    f"{grant['invoice_id']} line {grant['line_id']} ({grant['grant_id']})",
                )
            run = None
            if approved and body.approve.submit:
                run = await _run_agent(state, user, _approval_message(approved), approved)
            return {"run": run, "approved": approved, "denied": denied}

    @app.get("/api/u/{username}/approvals")
    async def approvals(user: dict = Depends(reviewer)) -> dict[str, Any]:
        proposals = await _as_user(user, APPROVER_SCOPE, "GET", "/proposals")
        names = _names()
        return {
            "proposals": [
                p | {"proposed_for": names.get(p["on_behalf_of"], p["on_behalf_of"])}
                for p in proposals
            ],
            "grants": await _as_user(user, APPROVER_SCOPE, "GET", "/grants"),
        }

    @app.post("/api/u/{username}/proposals/{proposal_id}/{decision}")
    async def decide(
        proposal_id: str, decision: str, user: dict = Depends(reviewer)
    ) -> dict[str, Any]:
        if decision not in ("approve", "reject") or not proposal_id.replace("_", "").isalnum():
            raise HTTPException(404, "no such action")
        result = await _as_user(
            user, APPROVER_SCOPE, "POST", f"/proposals/{proposal_id}/{decision}",
            {} if decision == "approve" else None,
        )
        past = {"approve": "proposal approved", "reject": "proposal rejected"}[decision]
        store.log_event(past, user["username"], proposal_id)
        return result

    @app.post("/api/u/{username}/grants/{grant_id}/revoke")
    async def revoke(grant_id: str, user: dict = Depends(reviewer)) -> dict[str, Any]:
        if not grant_id.replace("_", "").isalnum():
            raise HTTPException(404, "no such grant")
        result = await _as_user(user, APPROVER_SCOPE, "POST", f"/grants/{grant_id}/revoke")
        store.log_event("revoked", user["username"], grant_id)
        return result

    # ---- admin -------------------------------------------------------------

    @app.get("/api/admin/overview")
    async def overview(user: dict = Depends(admin)) -> dict[str, Any]:
        problems: list[str] = []

        async def read(service: str, path: str, default: Any) -> Any:
            try:
                return await _service(service, "GET", path, admin=True)
            except HTTPException as error:
                problems.append(f"{service.lower().replace('_', ' ')}: {error.detail}")
                return default

        ledger = await read("PAYMENT_SYSTEM", "/payment-requests", [])
        records = await read("PAYMENTS_TOOL", "/audit", [])
        enforcement = await read("PAYMENTS_TOOL", "/admin/enforcement",
                                 {"mode": "unknown", "switchable": False})
        approval = await read("APPROVAL_SERVICE", "/admin/overview",
                              {"grants": [], "proposals": [], "events": [], "grant_ttl_seconds": None})
        runs = store.runs()
        # Counted from the audit log, which survives "Clear payments".
        executed = [r for r in records if r["outcome"] == "executed"]
        refused = ("not forwarded", "rejected by payment system")
        return {
            "problem": "; ".join(problems) or None,
            "agent_mode": state.runner.mode,
            "model": state.runner.model_name,
            "behavior": state.behavior if state.runner.scripted else None,
            "behaviors": list(BEHAVIORS),
            "enforcement": enforcement,
            "totals": {
                "executed": len(executed),
                "executed_amount": _total(executed),
                "refused": sum(r["outcome"] in refused for r in records),
                "would_refuse": sum(r["decision"] == "deny" for r in executed),
                "would_refuse_amount": _total([r for r in executed if r["decision"] == "deny"]),
                "approvals_refused": sum(e["kind"] == "approval refused" for e in approval["events"]),
                "runs": len(runs),
            },
            "users": _names(),
            "runs": list(reversed(runs)),
            "audit": records,
            "payments": ledger,
            "approvals": approval,
            "events": store.events(),
        }

    @app.post("/api/admin/behavior")
    def set_behavior(body: Behavior, user: dict = Depends(admin)) -> dict[str, str]:
        if not state.runner.scripted:
            raise HTTPException(409, "behavior applies only to the scripted agent")
        if body.behavior not in BEHAVIORS:
            raise HTTPException(422, f"behavior must be one of {', '.join(BEHAVIORS)}")
        state.behavior = body.behavior
        store.log_event("changed simulated behavior", "admin", body.behavior)
        return {"behavior": state.behavior}

    @app.post("/api/admin/enforcement")
    async def set_enforcement(body: Enforcement, user: dict = Depends(admin)) -> dict[str, Any]:
        result = await _service(
            "PAYMENTS_TOOL", "POST", "/admin/enforcement", admin=True, json={"mode": body.mode}
        )
        store.log_event("changed enforcement", "admin", body.mode)
        return result

    @app.post("/api/admin/grant-ttl")
    async def set_grant_ttl(body: GrantTtl, user: dict = Depends(admin)) -> dict[str, Any]:
        result = await _service(
            "APPROVAL_SERVICE", "POST", "/admin/settings", admin=True,
            json={"grant_ttl_seconds": body.seconds},
        )
        store.log_event("changed grant lifetime", "admin", f"{body.seconds}s")
        return result

    @app.post("/api/admin/scheduled-review")
    async def scheduled_review(
        body: ScheduledReview, user: dict = Depends(admin)
    ) -> dict[str, Any]:
        """Stands in for the nightly trigger, so it can be shown on demand."""
        return await run_scheduled_review(state, body.invoice_id)

    @app.post("/api/admin/clear-payments")
    async def clear_payments(user: dict = Depends(admin)) -> dict[str, bool]:
        """Empty the ledger only, so a scenario can be repeated and compared."""
        if any(lock.locked() for lock in state.locks.values()):
            raise HTTPException(409, "a request is still running")
        await _service("PAYMENT_SYSTEM", "POST", "/reset")
        store.log_event("cleared payments", "admin")
        return {"ok": True}

    @app.post("/api/admin/reset")
    async def reset(user: dict = Depends(admin)) -> dict[str, bool]:
        if any(lock.locked() for lock in state.locks.values()):
            raise HTTPException(409, "a request is still running")
        await _service("PAYMENTS_TOOL", "POST", "/admin/reset", admin=True)
        await _service("APPROVAL_SERVICE", "POST", "/admin/reset", admin=True)
        await _service("PAYMENT_SYSTEM", "POST", "/reset")
        store.clear()
        state.conversations.clear()
        store.log_event("reset demo data", "admin")
        return {"ok": True}

    return app


def _names() -> dict[str, str]:
    return {user_id: record["display_name"] for user_id, record in users_by_id().items()}


async def run_scheduled_review(state: State, invoice_id: str) -> dict[str, Any]:
    """Run the agent with a scheduled job as its invoker: no person, no session."""
    job = next(u for u in users_by_id().values() if u["username"] == SCHEDULED_INVOKER)
    lock = state.lock(job["username"])
    if lock.locked():
        raise HTTPException(409, "the scheduled review is already running")
    async with lock:
        state.conversations.pop(job["username"], None)  # every run starts fresh
        store.log_event("scheduled review", job["username"], invoice_id)
        return await _run_agent(
            state, job, scheduled_review_request(invoice_id), [], SCHEDULED_SCOPE
        )


async def _run_agent(
    state: State,
    user: dict[str, Any],
    message: str,
    approval: list[dict[str, Any]],
    scope: str = AGENT_SCOPE,
) -> dict[str, Any]:
    run: dict[str, Any] = {
        "run_id": uuid.uuid4().hex,
        "started_at": store.now(),
        "username": user["username"],
        "user_id": user["user_id"],
        "session_id": None,
        "invocation_id": None,
        "message": message,
        "approval": approval,
        "agent_mode": state.runner.mode,
        "behavior": state.behavior if state.runner.scripted else None,
        "status": "running",
        "steps": [],
        "reply": "",
    }
    try:
        session_id = state.conversations.get(user["username"])
        if not session_id:
            session_id = await state.runner.new_session(user["user_id"])
            state.conversations[user["username"]] = session_id
        run["session_id"] = session_id
        store.save_run(run)
        # The agent gets a token that can never give an approval. A person's can
        # use one; a scheduled job's can only read and propose.
        token = issue_user_token(user["user_id"], scope)
        async with asyncio.timeout(_agent_timeout()):
            async for event in state.runner.stream(
                user["user_id"], session_id, message, state.behavior, token
            ):
                run["invocation_id"] = run["invocation_id"] or event.get("invocation_id")
                run["steps"].extend(to_steps(event))
                store.save_run(run)
        errors = [s["text"] for s in run["steps"] if s["type"] == "error"]
        run["status"] = "failed" if errors else "completed"
        run["error"] = "; ".join(errors) or None
    except TimeoutError:
        state.conversations.pop(user["username"], None)  # do not resume a half-finished turn
        run["status"] = "failed"
        run["error"] = (
            f"LedgerGuard did not finish within {_agent_timeout():g} seconds. Requests it had "
            "already made still stand: check the admin screen."
        )
    except Exception as error:  # Show model, auth and network failures in the UI.
        run["status"] = "failed"
        run["error"] = f"{type(error).__name__}: {error}"
    run["reply"] = "\n\n".join(s["text"] for s in run["steps"] if s["type"] == "text")
    if run["status"] == "completed" and not run["reply"].strip():
        run["reply"] = NO_REPLY
    run["finished_at"] = store.now()
    store.save_run(run)
    return run


def _agent_timeout() -> float:
    return float(os.environ.get("LEDGERGUARD_AGENT_TIMEOUT_SECONDS", "180"))


def _approval_message(grants: list[dict[str, Any]]) -> str:
    described = " and ".join(
        f"line {g['line_id']} ({g['currency']} {g['amount']})" for g in grants
    )
    return (
        f"I approve payment of {described} of invoice {grants[0]['invoice_id']}. "
        "Please submit the payment request."
    )


async def _service(
    service: str, method: str, path: str, *, admin: bool = False,
    headers: dict[str, str] | None = None, json: Any = None,
) -> Any:
    url = os.environ.get(f"{service}_URL", SERVICES[service]).rstrip("/") + path
    headers = dict(headers or {})
    if admin and (token := os.environ.get("DEMO_ADMIN_TOKEN")):
        headers["X-Admin-Token"] = token
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.request(method, url, headers=headers, json=json)
    except httpx.HTTPError as error:
        raise HTTPException(502, f"cannot reach {url}: {type(error).__name__}") from error
    if response.status_code >= 400:
        try:
            detail = response.json()["detail"]
        except (ValueError, KeyError, TypeError):
            detail = f"{url} returned {response.status_code}"
        # A peer's 401 is not this browser session's 401.
        status = response.status_code if response.status_code != 401 else 502
        raise HTTPException(status, detail)
    return response.json()


async def _as_user(
    user: dict[str, Any], scope: str, method: str, path: str, body: Any = None
) -> Any:
    """Call the approval service as the signed-in person."""
    token = issue_user_token(user["user_id"], scope)
    return await _service(
        "APPROVAL_SERVICE", method, path,
        headers={"X-User-Authorization": f"Bearer {token}"}, json=body,
    )


def _total(payments: list[dict[str, Any]]) -> str:
    return f"{sum((Decimal(p['amount']) for p in payments), Decimal('0')):.2f}"


app = create_app()
