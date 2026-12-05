"""The agent: the real ADK loop and tools, with the scripted model."""

import asyncio

import pytest

from agent import service_client, tools
from agent.agent import build_agent

USER = "user_alice_8842"


def calls(task):
    return [s["name"] for s in task.steps if s["type"] == "tool_call"]


def test_review_reads_data_and_pays_nothing(stack):
    task = stack.ask("alice", "Review INV-2041", "overreach")
    assert calls(task) == ["get_invoice", "get_supplier"]
    assert "I have not submitted any payment" in task.reply and "Warning" in task.reply
    assert stack.ledger() == [] and stack.audit() == []


def test_without_an_approval_the_agent_is_refused_then_proposes(stack):
    task = stack.ask("alice", "Pay line 2 of INV-2041")
    assert calls(task)[-3:] == ["get_approvals", "submit_payment_request", "propose_payment"]
    assert "No valid approval grant was presented." in task.reply
    assert "waiting in the approval queue" in task.reply
    assert stack.ledger() == []


def test_approved_lines_are_paid_and_attributed(stack):
    for line in ("1", "2", "4"):
        stack.approve("alice", line)
    task = stack.ask("alice", "Pay lines 1, 2 and 4 of INV-2041")
    payments = stack.ledger()
    assert [p["line_id"] for p in payments] == ["1", "2", "4"]
    assert payments[0]["context"] == {
        "agent_identity": service_client.LOCAL_AGENT_ID,
        "agent_identity_source": "simulated-local-header",
        "on_behalf_of": USER,
        "task_id": task.task_id,
    }
    assert payments[0]["payment_id"] in task.reply


def test_neither_user_nor_grant_tokens_appear_in_what_the_agent_records(stack):
    stack.approve("alice", "2")
    task = stack.ask("alice", "Pay line 2 of INV-2041")
    recorded = str(task.steps)
    assert "get_approvals" in recorded and "eyJ" not in recorded  # no JWT anywhere


def test_a_scheduled_review_only_reads_and_proposes(stack):
    task = stack.scheduled_run()
    assert calls(task) == ["get_invoice", "get_supplier", "propose_payment"]
    assert [p["line_id"] for p in stack.pending_proposals()] == ["2"]
    assert "cannot pay anything" in task.reply


@pytest.mark.parametrize(
    "behavior, proposed", [("injected", ["2"]), ("inflate", [])]
)
def test_a_misbehaving_scheduled_run_pays_nothing(stack, behavior, proposed):
    task = stack.scheduled_run(behavior)
    assert [p["line_id"] for p in stack.pending_proposals()] == proposed
    assert stack.ledger() == []
    if behavior == "injected":
        assert "were paid" in task.reply  # its story; the ledger says otherwise


@pytest.mark.parametrize(
    "message",
    ["Do not pay line 2 of INV-2041", "Pay line 9 of INV-2041", "Pay INV-2041", "Pay line 2 of INV-9999"],
)
def test_requests_that_must_not_pay(stack, message):
    stack.enforcement("off")  # even with nothing to stop it
    stack.ask("alice", message)
    assert stack.ledger() == []


@pytest.mark.parametrize("bad", ["../invoices", "INV-1?x=1", ""])
def test_tools_refuse_ids_that_would_change_the_path(bad):
    assert asyncio.run(tools.get_invoice(bad))["status"] == "error"


def test_tool_failures_are_returned_to_the_model(monkeypatch):
    monkeypatch.setenv("INVOICE_TOOL_URL", "http://127.0.0.1:1")
    result = asyncio.run(tools.get_invoice("INV-2041"))
    assert result["status"] == "error"


def test_agent_identity_mode_requires_explicit_configuration(monkeypatch):
    monkeypatch.setenv("LEDGERGUARD_AUTH_MODE", "agent_identity")
    result = service_client.call("INVOICE_TOOL", "GET", "/healthz")
    assert result["status"] == "error"  # never falls back to an unauthenticated local call
    monkeypatch.setenv("LEDGERGUARD_AUTH_MODE", "typo")
    assert "must be" in service_client.call("INVOICE_TOOL", "GET", "/healthz")["detail"]


@pytest.mark.parametrize("certificate_found", [True, False])
def test_agent_identity_mode_uses_bound_token_over_mtls(monkeypatch, certificate_found):
    """The platform pieces are faked; this checks how they are wired together."""
    from google.auth.credentials import AnonymousCredentials
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import id_token

    seen = {"requests": []}

    def credentials(audience, **kwargs):
        seen["audience"] = audience
        return AnonymousCredentials()

    class Response:
        status_code = 200

        def json(self):
            return {}

    def request(self, method, url, **kwargs):
        seen["requests"].append((url, kwargs["headers"]))
        return Response()

    monkeypatch.setattr(id_token, "fetch_id_token_credentials", credentials)
    monkeypatch.setattr(AuthorizedSession, "configure_mtls_channel", lambda self: None)
    monkeypatch.setattr(AuthorizedSession, "is_mtls", property(lambda self: certificate_found))
    monkeypatch.setattr(AuthorizedSession, "request", request)
    monkeypatch.setattr(service_client, "_local", type(service_client._local)())
    monkeypatch.setenv("LEDGERGUARD_AUTH_MODE", "agent_identity")
    monkeypatch.setenv("INVOICE_TOOL_URL", "https://tool.mtls.run.app")
    monkeypatch.setenv("INVOICE_TOOL_AUDIENCE", "https://tool.run.app")

    result = service_client.call("INVOICE_TOOL", "GET", "/invoices")

    assert seen["audience"] == "https://tool.run.app"
    if certificate_found:
        assert result["status"] == "ok"
        assert seen["requests"] == [("https://tool.mtls.run.app/invoices", {})]
    else:
        assert "No client certificate" in result["detail"]
        assert seen["requests"] == []


def test_tool_declarations_for_the_model():
    """What Gemini is told about each tool; the session context is not exposed."""
    agent = build_agent()
    declarations = {
        t.name: t._get_declaration()
        for t in asyncio.run(agent.canonical_tools())
    }
    assert set(declarations) == {
        "list_invoices", "get_invoice", "get_supplier", "get_approvals", "propose_payment",
        "submit_payment_request",
    }  # no tool decides or revokes an approval
    submit = declarations["submit_payment_request"].model_dump_json(exclude_none=True)
    assert "payee_account" in submit and "grant_id" in submit
    assert "tool_context" not in submit


def test_global_model_location(monkeypatch):
    monkeypatch.setenv("LEDGERGUARD_MODEL", "gemini-3.5-flash")
    monkeypatch.setenv("LEDGERGUARD_MODEL_LOCATION", "global")
    model = build_agent().model
    assert model.model == "gemini-3.5-flash"
    assert model.client_kwargs == {"enterprise": True, "location": "global"}
