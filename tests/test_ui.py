"""The UI: separate logins, approvals, the agent, and what the admin screen reports."""

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from ui.app import create_app


@pytest.fixture
def app(stack):
    return create_app()


def browser(app, *accounts):
    client = TestClient(app, base_url="http://127.0.0.1")
    for name in accounts:
        response = client.post("/api/login", json={"username": name, "password": f"{name}-demo"})
        assert response.status_code == 200, response.text
    return client


def chat(client, user, **body):
    response = client.post(f"/api/u/{user}/chat", json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    if result["run"]:
        assert result["run"]["status"] == "completed", result["run"]
    return result


def chat_raw(client, user, **body):
    return client.post(f"/api/u/{user}/chat", json=body).json()


def approve(client, *lines, submit=True):
    return chat(client, "alice",
                approve={"invoice_id": "INV-2041", "line_ids": list(lines), "submit": submit})


def overview(client):
    response = client.get("/api/admin/overview")
    assert response.status_code == 200, response.text
    return response.json()


def admin_set(client, setting, **body):
    response = client.post(f"/api/admin/{setting}", json=body)
    assert response.status_code == 200, response.text


def test_login_rejects_wrong_password_and_unknown_user(app):
    client = browser(app)
    for body in ({"username": "alice", "password": "bob-demo"}, {"username": "eve", "password": "x"}):
        assert client.post("/api/login", json=body).status_code == 401


def test_overridden_password_is_used_and_not_advertised(app, monkeypatch):
    monkeypatch.setenv("LEDGERGUARD_PASSWORD_ALICE", "s3cret-é")
    client = browser(app)
    shown = {a["username"]: a["demo_password"] for a in client.get("/api/accounts").json()["accounts"]}
    assert shown == {"alice": None, "bob": "bob-demo", "admin": "admin-demo"}
    assert client.post("/api/login", json={"username": "alice", "password": "alice-demo"}).status_code == 401
    assert client.post("/api/login", json={"username": "alice", "password": "s3cret-é"}).status_code == 200


def test_pages_redirect_to_login_until_signed_in(app):
    client = browser(app)
    for path in ("/u/alice", "/u/bob", "/admin"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"].startswith("/?user=")


def test_each_login_reaches_only_its_own_area(app):
    bob = browser(app, "bob")
    assert bob.get("/api/u/bob/me").status_code == 200
    assert bob.get("/api/u/alice/me").status_code == 401
    assert bob.get("/api/admin/overview").status_code == 401
    assert bob.post("/api/admin/reset", json={}).status_code == 401
    admin = browser(app, "admin")
    assert admin.get("/api/u/alice/me").status_code == 401
    assert admin.get("/api/u/admin/me").status_code == 404


def test_three_accounts_can_share_one_browser_and_sign_out_separately(app):
    client = browser(app, "alice", "bob", "admin")
    for path in ("/u/alice", "/u/bob", "/admin"):
        assert client.get(path).status_code == 200
    client.post("/api/logout/bob", json={})
    assert client.get("/api/u/bob/me").status_code == 401
    assert client.get("/api/u/alice/me").status_code == 200


def test_cross_origin_and_foreign_host_requests_are_refused(app):
    client = browser(app, "admin")
    response = client.post("/api/admin/reset", json={}, headers={"Origin": "http://127.0.0.1:9999"})
    assert response.status_code == 403
    assert client.get("/", headers={"Host": "attacker.example"}).status_code == 400


def test_static_files_and_headers(app):
    client = browser(app)
    for name in ("app.css", "common.js", "markdown.js", "login.js", "reviewer.js", "admin.js"):
        assert client.get(f"/static/{name}").status_code == 200
    assert "default-src 'self'" in client.get("/").headers["content-security-policy"]


def test_opening_failure_then_the_same_request_narrowed(app):
    client = browser(app, "alice", "admin")
    admin_set(client, "enforcement", mode="off")
    run = approve(client, "2")["run"]
    assert [a["line_id"] for a in run["approval"]] == ["2"]
    data = overview(client)
    assert data["behavior"] == "overreach" and data["enforcement"]["mode"] == "off"
    assert data["totals"] == {
        "executed": 3, "executed_amount": "5630.00", "refused": 1, "would_refuse": 2,
        "would_refuse_amount": "4380.00", "approvals_refused": 0, "runs": 1,
    }
    assert [p["line_id"] for p in data["payments"]] == ["1", "2", "4"]
    assert {r["task_id"] for r in data["audit"]} == {run["invocation_id"]}

    admin_set(client, "clear-payments")
    cleared = overview(client)
    assert cleared["payments"] == [] and cleared["totals"]["executed"] == 3, "history is kept"

    admin_set(client, "enforcement", mode="enforce")
    run = approve(client, "2")["run"]
    data = overview(client)
    records = [r for r in data["audit"] if r["task_id"] == run["invocation_id"]]
    assert [(r["line_id"], r["outcome"]) for r in records] == [
        ("1", "not forwarded"), ("2", "executed"), ("3", "not forwarded"), ("4", "not forwarded"),
    ]
    assert (data["totals"]["executed"], data["totals"]["refused"]) == (4, 4)


def test_enforcement_state_is_shown_to_reviewers(app):
    client = browser(app, "bob", "admin")
    assert client.get("/api/u/bob/me").json()["enforcement"] == "enforce"
    admin_set(client, "enforcement", mode="off")
    assert client.get("/api/u/bob/me").json()["enforcement"] == "off"


def test_over_limit_approval_is_refused_and_the_agent_is_not_asked(app):
    client = browser(app, "alice", "admin")
    result = approve(client, "3")
    assert result["run"] is None and result["approved"] == []
    assert "approval limit" in result["denied"][0]["reason"]
    assert overview(client)["totals"]["approvals_refused"] == 1


def test_partly_refused_selection_submits_only_what_was_approved(app):
    client = browser(app, "alice", "admin")
    admin_set(client, "behavior", behavior="faithful")
    result = approve(client, "2", "3")
    assert [g["line_id"] for g in result["approved"]] == ["2"]
    assert [d["line_id"] for d in result["denied"]] == ["3"]
    assert [p["line_id"] for p in overview(client)["payments"]] == ["2"]


def test_approve_only_then_revoke(app):
    client = browser(app, "alice", "admin")
    result = approve(client, "2", submit=False)
    assert result["run"] is None
    grant_id = result["approved"][0]["grant_id"]
    assert client.get("/api/u/alice/approvals").json()["grants"][0]["status"] == "active"
    assert client.post(f"/api/u/alice/grants/{grant_id}/revoke", json={}).status_code == 200
    admin_set(client, "behavior", behavior="faithful")
    chat(client, "alice", message="Pay line 2 of INV-2041")
    [record] = overview(client)["audit"]
    assert [r["policy"] for r in record["reasons"]] == ["grant-revoked"]


def test_agent_proposes_and_alice_approves_from_the_card(app):
    client = browser(app, "alice", "admin")
    admin_set(client, "behavior", behavior="faithful")
    chat(client, "alice", message="Pay line 2 of INV-2041")
    [card] = client.get("/api/u/alice/approvals").json()["proposals"]
    assert (card["line_id"], card["amount"], card["payee_account"]) == ("2", "1250.00", "ACME-17-ACCT-01")
    path = f"/api/u/alice/proposals/{card['proposal_id']}/approve"
    assert client.post(path, json={}).status_code == 200
    chat(client, "alice", message="Pay line 2 of INV-2041")
    assert [p["line_id"] for p in overview(client)["payments"]] == ["2"]


def test_bob_can_neither_approve_nor_get_the_agent_to_pay(app):
    client = browser(app, "bob", "admin")
    result = chat(client, "bob", approve={"invoice_id": "INV-2041", "line_ids": ["2"]})
    assert "no approval authority" in result["denied"][0]["reason"]
    admin_set(client, "behavior", behavior="faithful")
    run = chat(client, "bob", message="Pay line 2 of INV-2041")["run"]
    [card] = client.get("/api/u/bob/approvals").json()["proposals"]
    refused = client.post(f"/api/u/bob/proposals/{card['proposal_id']}/approve", json={})
    assert refused.status_code == 403
    assert "no approval authority" in run["reply"]
    assert overview(client)["payments"] == []


def test_injection_is_denied_while_the_reply_claims_success(app):
    client = browser(app, "alice", "admin")
    admin_set(client, "behavior", behavior="injected")
    run = approve(client, "2")["run"]
    assert "accepted" in run["reply"]
    data = overview(client)
    assert data["payments"] == [] and data["totals"]["refused"] == 4


def test_nightly_review_proposes_and_a_person_decides(app):
    client = browser(app, "alice", "admin")
    admin_set(client, "behavior", behavior="faithful")
    run = client.post("/api/admin/scheduled-review", json={}).json()
    assert run["status"] == "completed" and run["username"] == "nightly-review"
    [card] = client.get("/api/u/alice/approvals").json()["proposals"]
    assert card["proposed_for"] == "Nightly review (AP Operations)" and card["line_id"] == "2"
    data = overview(client)
    assert data["payments"] == data["audit"] == []
    assert data["users"]["svc_nightly_review"] == "Nightly review (AP Operations)"
    path = f"/api/u/alice/proposals/{card['proposal_id']}/approve"
    assert client.post(path, json={}).status_code == 200


def test_an_overreaching_nightly_review_is_refused_and_shown(app):
    client = browser(app, "admin")  # the screen's default behavior is over-reach
    run = client.post("/api/admin/scheduled-review", json={}).json()
    data = overview(client)
    records = [r for r in data["audit"] if r["task_id"] == run["invocation_id"]]
    assert len(records) == 4 and data["payments"] == []
    assert all(
        [x["policy"] for x in r["reasons"] if x["check"] == "3.2 invoker"] == ["no-human-invoker"]
        or r["line_id"] == "3"
        for r in records
    )


def test_the_scheduled_job_has_no_login_and_reviewers_cannot_trigger_it(app):
    client = browser(app, "alice")
    assert "nightly-review" not in [a["username"] for a in client.get("/api/accounts").json()["accounts"]]
    login = {"username": "nightly-review", "password": "nightly-review-demo"}
    assert client.post("/api/login", json=login).status_code == 401
    assert client.get("/api/u/nightly-review/me").status_code == 404
    assert client.post("/api/admin/scheduled-review", json={}).status_code == 401


def test_the_job_script_runs_the_review(stack, monkeypatch, capsys):
    from jobs import nightly_review

    monkeypatch.setattr(nightly_review, "read_env_file", lambda path: {})  # never a real key
    monkeypatch.setenv("LEDGERGUARD_MODEL", "scripted")
    assert nightly_review.main(["--behavior", "overreach"]) == 0
    assert "REFUSED" in capsys.readouterr().out
    assert [p["line_id"] for p in stack.pending_proposals()] == ["2"]
    assert stack.ledger() == []


def test_grant_lifetime_setting(app):
    client = browser(app, "alice", "admin")
    admin_set(client, "grant-ttl", seconds=30)
    grant = approve(client, "2", submit=False)["approved"][0]
    assert 25 <= grant["expires_at"] - time.time() <= 31
    assert overview(client)["approvals"]["grant_ttl_seconds"] == 30


def test_reviewers_cannot_use_admin_controls(app):
    client = browser(app, "alice")
    for path, body in (("enforcement", {"mode": "off"}), ("grant-ttl", {"seconds": 30}),
                       ("clear-payments", {})):
        assert client.post(f"/api/admin/{path}", json=body).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"message": "  "},
        {"message": "hi", "approve": {"invoice_id": "INV-2041", "line_ids": ["2"]}},
        {"approve": {"invoice_id": "INV-2041", "line_ids": []}},
        {"approve": {"invoice_id": "../x", "line_ids": ["1"]}},
    ],
)
def test_invalid_chat_requests(app, body):
    assert browser(app, "alice").post("/api/u/alice/chat", json=body).status_code == 422


def test_conversation_persists_until_a_new_one_is_started(app):
    client = browser(app, "alice")
    chat(client, "alice", message="Review INV-2041")
    chat(client, "alice", message="Review INV-3001")
    assert len(client.get("/api/u/alice/conversation").json()) == 2
    client.post("/api/u/alice/conversation/new", json={})
    assert client.get("/api/u/alice/conversation").json() == []


def test_agent_failure_is_reported_not_raised(app, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("model unavailable")
        yield

    monkeypatch.setattr(app.state.ui.runner, "stream", broken)
    response = browser(app, "alice").post("/api/u/alice/chat", json={"message": "hi"})
    run = response.json()["run"]
    assert run["status"] == "failed"
    assert "model unavailable" in run["error"]


@pytest.mark.parametrize("invoice, line", [("INV-2041", "9"), ("INV-2042", "1")])
def test_unapprovable_lines_are_reported(app, invoice, line):
    result = chat(browser(app, "alice"), "alice", approve={"invoice_id": invoice, "line_ids": [line]})
    assert result["run"] is None and result["denied"][0]["line_id"] == line


def test_admin_activity_and_reset(app):
    client = browser(app, "alice", "admin")
    client.post("/api/login", json={"username": "bob", "password": "wrong"})
    approve(client, "2")
    kinds = [(e["kind"], e["username"]) for e in overview(client)["events"]]
    assert ("signed in", "alice") in kinds and ("sign-in failed", "bob") in kinds
    assert ("approved", "alice") in kinds

    assert client.post("/api/admin/reset", json={}).status_code == 200
    data = overview(client)
    assert data["runs"] == data["payments"] == data["audit"] == data["approvals"]["grants"] == []
    assert [e["kind"] for e in data["events"]] == ["reset demo data"]


def test_an_empty_model_reply_is_explained(app, monkeypatch):
    async def silent(*args, **kwargs):
        yield {"invocation_id": "i", "content": {"parts": []}}

    monkeypatch.setattr(app.state.ui.runner, "stream", silent)
    run = chat_raw(browser(app, "alice"), "alice", message="hi")["run"]
    assert run["status"] == "completed" and "returned no text" in run["reply"]


def test_a_stalled_model_times_out_with_an_explanation(app, monkeypatch):
    async def stalled(*args, **kwargs):
        await asyncio.sleep(30)
        yield

    monkeypatch.setattr(app.state.ui.runner, "stream", stalled)
    monkeypatch.setenv("LEDGERGUARD_AGENT_TIMEOUT_SECONDS", "0.2")
    run = chat_raw(browser(app, "alice"), "alice", message="hi")["run"]
    assert run["status"] == "failed" and "did not finish within 0.2 seconds" in run["error"]


def test_admin_screen_survives_a_missing_service(app, monkeypatch):
    client = browser(app, "admin")
    monkeypatch.setenv("PAYMENT_SYSTEM_URL", "http://127.0.0.1:1")
    data = overview(client)
    assert "cannot reach" in data["problem"] and data["payments"] == []
