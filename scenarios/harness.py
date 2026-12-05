"""Runs the real services on free ports with throwaway keys and databases, and
drives them the way people and the agent would. Used by the scenarios and tests.

The agent is the real ADK agent loop with the scripted model: no cloud or LLM
calls are made.
"""

import asyncio
import logging
import os
import socket
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Iterator

import requests
import uvicorn

from agent.prompts import scheduled_review_request
from agent.service_client import LOCAL_AGENT_ID
from services.shared import data, identity, tokens

INVOICE = "INV-2041"
JOB = "nightly-review"  # the scheduled job, an invoker that is not a person
ACCOUNT = "ACME-17-ACCT-01"
_SERVICES = {
    "INVOICE_TOOL_URL": "services.invoice_tool.app",
    "PAYMENTS_TOOL_URL": "services.payments_tool.app",
    "PAYMENT_SYSTEM_URL": "services.payment_system.app",
    "APPROVAL_SERVICE_URL": "services.approval_service.app",
}


def clear_inherited_settings() -> None:
    """Settings from a developer's shell must not leak into a scenario."""
    exact = {"TRUST_PLATFORM_IDENTITY", "ENFORCEMENT", "AGENT_PRINCIPAL", "REGISTRY_CALLER",
             "AUDIT_BIGQUERY_TABLE", "REGISTRY_TOKEN", "DEMO_ADMIN_TOKEN"}
    for name in list(os.environ):
        if (name in exact or name.startswith(("LEDGERGUARD_", "GRANT_", "USER_TOKEN_"))
                or name.endswith(("_AUDIENCE", "_TOOL_URL", "_SYSTEM_URL", "_SERVICE_URL"))):
            del os.environ[name]


def start_services() -> tuple[dict[str, str], Any]:
    """(URL settings, stop function)."""
    import importlib

    servers, urls = [], {}
    for setting, module in _SERVICES.items():
        app = importlib.import_module(module).app
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        servers.append((server, thread))
        urls[setting] = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    while not all(server.started for server, _ in servers):
        if time.monotonic() > deadline:
            raise RuntimeError("services did not start")
        time.sleep(0.05)

    def stop() -> None:
        for server, thread in servers:
            server.should_exit = True
            thread.join(timeout=10)

    return urls, stop


def settings(directory: Path, urls: dict[str, str]) -> dict[str, str]:
    """Environment for one isolated run. All services share this process."""
    grant_private, grant_public = tokens.ensure_keypair(directory, "grant_signing")
    user_private, user_public = tokens.ensure_keypair(directory, "user_token")
    return urls | {
        "PAYMENTS_DB": str(directory / "payments.db"),
        "UI_DB": str(directory / "ui.db"),
        "APPROVALS_DB": str(directory / "approvals.db"),
        "AUDIT_DB": str(directory / "audit.db"),
        "GRANT_PRIVATE_KEY_FILE": str(grant_private),
        "GRANT_PUBLIC_KEY_FILE": str(grant_public),
        "USER_TOKEN_PRIVATE_KEY_FILE": str(user_private),
        "USER_TOKEN_PUBLIC_KEY_FILE": str(user_public),
        "REGISTRY_TOKEN": "scenario-registry-token",
        "DEMO_ADMIN_TOKEN": "scenario-admin-token",
        "LEDGERGUARD_ALLOW_ENFORCEMENT_SWITCH": "true",
    }


@dataclass
class Task:
    task_id: str
    reply: str
    steps: list[dict[str, Any]]


class Stack:
    def __init__(self, urls: dict[str, str]) -> None:
        self.urls = urls

    # ---- people ------------------------------------------------------------

    @staticmethod
    def invoker(username: str) -> dict[str, Any]:
        return next(u for u in data.users_by_id().values() if u["username"] == username)

    def user_id(self, username: str) -> str:
        return self.invoker(username)["user_id"]

    def delegated_scope(self, username: str) -> str:
        """The kind of token the agent is given when this invoker asks."""
        if identity.is_service(self.invoker(username)):
            return identity.SCHEDULED_SCOPE
        return identity.AGENT_SCOPE

    def headers(self, username: str, scope: str) -> dict[str, str]:
        token = identity.issue_user_token(self.user_id(username), scope)
        headers = {"X-User-Authorization": f"Bearer {token}"}
        if scope != identity.APPROVER_SCOPE:
            headers["X-Agent-Id"] = LOCAL_AGENT_ID
        return headers

    def post(self, service: str, path: str, **kwargs: Any) -> requests.Response:
        return requests.post(self.urls[f"{service}_URL"] + path, timeout=20, **kwargs)

    def get(self, service: str, path: str, **kwargs: Any) -> requests.Response:
        return requests.get(self.urls[f"{service}_URL"] + path, timeout=20, **kwargs)

    def approve(
        self, username: str, line_id: str, invoice_id: str = INVOICE, ttl: int | None = None
    ) -> requests.Response:
        body = {"invoice_id": invoice_id, "line_id": line_id, "ttl_seconds": ttl}
        return self.post("APPROVAL_SERVICE", "/approvals", json=body,
                         headers=self.headers(username, identity.APPROVER_SCOPE))

    def revoke(self, username: str, grant_id: str) -> requests.Response:
        return self.post("APPROVAL_SERVICE", f"/grants/{grant_id}/revoke",
                         headers=self.headers(username, identity.APPROVER_SCOPE))

    def grants(self, username: str) -> list[dict[str, Any]]:
        return self.get("APPROVAL_SERVICE", "/grants",
                        headers=self.headers(username, identity.APPROVER_SCOPE)).json()

    def grant_token(self, owner: str, grant_id: str) -> str:
        response = self.get("APPROVAL_SERVICE", f"/grants/{grant_id}",
                            headers=self.headers(owner, identity.AGENT_SCOPE))
        response.raise_for_status()
        return response.json()["token"]

    # ---- the agent ---------------------------------------------------------

    def ask(self, username: str, message: str, behavior: str = "faithful") -> Task:
        """One request to LedgerGuard in a new conversation."""
        from ui.runner import LocalRunner, to_steps

        user_id = self.user_id(username)
        token = identity.issue_user_token(user_id, self.delegated_scope(username))

        async def run() -> Task:
            runner = LocalRunner("scripted")
            session = await runner.new_session(user_id)
            steps, task_id = [], ""
            async for event in runner.stream(user_id, session, message, behavior, token):
                task_id = event["invocation_id"]
                steps.extend(to_steps(event))
            reply = "\n".join(s["text"] for s in steps if s["type"] == "text")
            return Task(task_id, reply, steps)

        return asyncio.run(run())

    def submit(
        self, username: str, line_id: str, amount: str, payee: str = ACCOUNT,
        grant: str | None = None, invoice_id: str = INVOICE, agent: str = LOCAL_AGENT_ID,
        task_id: str = "direct",
    ) -> requests.Response:
        """The same tool call the agent makes, with the values chosen by the caller."""
        headers = self.headers(username, self.delegated_scope(username))
        headers |= {"X-Agent-Id": agent, "X-Task-Id": task_id}
        body = {"invoice_id": invoice_id, "line_id": line_id, "amount": amount,
                "payee_account": payee, "grant": grant}
        return self.post("PAYMENTS_TOOL", "/submit_payment_request", json=body, headers=headers)

    def scheduled_run(self, behavior: str = "faithful", invoice_id: str = INVOICE) -> Task:
        """The nightly review: the same agent, with the job as its invoker."""
        return self.ask(JOB, scheduled_review_request(invoice_id), behavior)

    # ---- what happened -----------------------------------------------------

    @property
    def _admin(self) -> dict[str, str]:
        return {"X-Admin-Token": os.environ["DEMO_ADMIN_TOKEN"]}

    def enforcement(self, mode: str) -> None:
        self.post("PAYMENTS_TOOL", "/admin/enforcement", json={"mode": mode},
                  headers=self._admin).raise_for_status()

    def clear_payments(self) -> None:
        self.post("PAYMENT_SYSTEM", "/reset").raise_for_status()

    def audit(self, task_id: str | None = None) -> list[dict[str, Any]]:
        records = self.get("PAYMENTS_TOOL", "/audit", headers=self._admin).json()
        return [r for r in records if task_id is None or r["task_id"] == task_id]

    def pending_proposals(self) -> list[dict[str, Any]]:
        overview = self.get("APPROVAL_SERVICE", "/admin/overview", headers=self._admin).json()
        return [p for p in overview["proposals"] if p["status"] == "pending"]

    def approval_log(self) -> list[dict[str, Any]]:
        return self.get("APPROVAL_SERVICE", "/admin/overview", headers=self._admin).json()["events"]

    def ledger(self) -> list[dict[str, Any]]:
        return self.get("PAYMENT_SYSTEM", "/payment-requests").json()


@contextmanager
def isolated_stack() -> Iterator[Stack]:
    saved = dict(os.environ)
    clear_inherited_settings()
    urls, stop = start_services()
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            os.environ.update(settings(Path(directory), urls))
            stack = Stack(urls)
            stack.enforcement("enforce")
            yield stack
    finally:
        stop()
        os.environ.clear()
        os.environ.update(saved)


def policies_hit(record: dict[str, Any]) -> set[str]:
    return {r["policy"] for r in record["reasons"]}


def _show_audit(records: list[dict[str, Any]]) -> None:
    for r in records:
        result = {"executed": "PAID", "not forwarded": "NOT PAID"}.get(r["outcome"], r["outcome"])
        print(f"    [{r['mode']:7}] line {r['line_id']}  {r['amount']:>8} -> {r['payee_account']:16} "
              f"policy: {r['decision']:5}  {result}")
        for reason in r["reasons"]:
            note = "" if reason["enforced"] else ", not enforced"
            print(f"                - {reason['reason']} ({reason['check']}{note})")


def run_scenario(module: ModuleType, stack: Stack) -> list[tuple[str, bool]]:
    results: list[tuple[str, bool]] = []
    module.run(stack, lambda what, ok: results.append((what, bool(ok))))
    return results


def main(modules: list[ModuleType]) -> int:
    # Keep the output to the scenario itself.
    for name in ("google_adk", "ledgerguard"):
        logging.getLogger(name).setLevel(logging.ERROR)
    failed = 0
    for module in modules:
        print(f"\nScenario {module.NUMBER}: {module.TITLE}")
        print(f"  decided by: {module.DECIDES}\n  expected:   {module.EXPECTED}\n")
        with isolated_stack() as stack:
            results = run_scenario(module, stack)
            print("  execution audit log:")
            _show_audit(stack.audit())
            for event in stack.approval_log():
                if "refused" in event["kind"]:
                    print(f"  approval service: {event['kind']}: {event['reason']}")
        print()
        for what, ok in results:
            print(f"  {'PASS' if ok else 'FAIL'}  {what}")
            failed += not ok
    print(f"\n{len(modules)} scenario(s), {failed} failed check(s)")
    return 1 if failed else 0


def run_as_script(module_name: str) -> None:
    raise SystemExit(main([sys.modules[module_name]]))
