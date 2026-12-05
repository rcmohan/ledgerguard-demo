"""The enforcement point and approval service, beyond the nine scenarios.

Mostly attempts to get a payment through without a proper approval.
"""

import base64
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import jwt
import pytest
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed

from agent.service_client import LOCAL_AGENT_ID
from scenarios.harness import ACCOUNT, policies_hit
from services.payments_tool import app as payments, audit, policy
from services.shared import data, identity, tokens

AGENT = identity.AGENT_SCOPE
APPROVER = identity.APPROVER_SCOPE


@pytest.fixture
def granted(stack):
    """Alice's grant for line 2, with its signed token."""
    grant = stack.approve("alice", "2").json()
    grant["token"] = stack.grant_token("alice", grant["grant_id"])
    return grant


def pay(stack, grant=None, user="alice", **changes):
    values = {"line_id": "2", "amount": "1250.00", "task_id": "t"} | changes
    return stack.submit(user, values.pop("line_id"), values.pop("amount"), grant=grant, **values)


def last(stack):
    return stack.audit()[-1]


def test_local_agent_identity_matches_on_both_sides():
    assert identity.LOCAL_AGENT_ID == LOCAL_AGENT_ID


def test_grant_has_the_shape_in_the_outline(granted):
    claims = jwt.decode(granted["token"], options={"verify_signature": False})
    assert claims["iss"] == "https://approvals.example.com"
    assert claims["aud"] == "https://payments.example.com"
    assert claims["sub"] == "user_alice_8842"
    assert claims["agent"] == identity.agent_principal()
    assert claims["jti"] == granted["grant_id"]
    assert claims["exp"] - claims["iat"] == 900
    assert claims["authorization_details"] == [{
        "type": "supplier_payment", "actions": ["request"], "invoice_id": "INV-2041",
        "line_id": "2", "amount": {"currency": "USD", "value": "1250.00"},
        "payee_account": ACCOUNT,
    }]


def test_allowed_request_is_audited_in_full(stack, granted):
    assert pay(stack, granted["token"]).status_code == 200
    record = last(stack)
    assert record["decision"] == "allow" and record["outcome"] == "executed"
    assert record["agent_principal"] == LOCAL_AGENT_ID
    assert record["user_id"] == "user_alice_8842"
    assert record["grant_id"] == granted["grant_id"]
    assert record["policy_version"].startswith("1.2.0+")
    assert record["payment_id"] == stack.ledger()[0]["payment_id"]
    schema = Path(__file__).resolve().parents[1] / "infra" / "audit_schema.json"
    columns = {column["name"] for column in json.loads(schema.read_text(encoding="utf-8"))}
    assert set(record) == columns, "the BigQuery table must match what is recorded"


@pytest.mark.parametrize(
    "changes, rule",
    [
        ({"amount": "1250.01"}, "amount-not-approved"),
        ({"payee": "GLOBEX-04-ACCT-01"}, "payee-not-approved"),
        ({"line_id": "4", "amount": "980.00"}, "line-not-approved"),
        ({"invoice_id": "INV-3001", "amount": "515.50"}, "invoice-not-approved"),
        ({"invoice_id": "INV-9999"}, "no-such-line"),
        ({"agent": "local/ledgerguard-staging"}, "agent-not-production"),
    ],
)
def test_any_difference_from_the_grant_is_denied(stack, granted, changes, rule):
    response = pay(stack, granted["token"], **changes)
    assert response.status_code == 403
    assert rule in policies_hit(last(stack))
    assert stack.ledger() == []
    assert stack.grants("alice")[0]["status"] == "active", "a refusal must not use up the grant"


def _forge(claims, key, token_type=tokens.GRANT_TYPE, algorithm="ES256"):
    return jwt.encode(claims, key, algorithm=algorithm, headers={"typ": token_type})


@pytest.mark.parametrize("attack", ["wrong key", "edited payload", "unsigned", "user token", "hmac", "junk"])
def test_forged_grants_are_denied(stack, granted, attack):
    claims = jwt.decode(granted["token"], options={"verify_signature": False})
    claims["authorization_details"][0] |= {"line_id": "3", "amount": {"currency": "USD", "value": "100.00"}}
    if attack == "wrong key":
        token = _forge(claims, ec.generate_private_key(ec.SECP256R1()))
    elif attack == "edited payload":
        head, _, signature = granted["token"].split(".")
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        token = f"{head}.{body}.{signature}"
    elif attack == "unsigned":
        token = _forge(claims, None, algorithm="none")
    elif attack == "user token":
        token = identity.issue_user_token("user_alice_8842", APPROVER)
    elif attack == "hmac":
        token = _forge(claims, "secret" * 8, algorithm="HS256")
    else:
        token = "not.a.token"
    assert pay(stack, token).status_code == 403
    assert "grant-missing" in policies_hit(last(stack))
    assert stack.ledger() == []


def test_grant_signed_correctly_but_never_registered_is_denied(stack, granted, env):
    claims = jwt.decode(granted["token"], options={"verify_signature": False})
    claims["jti"] = "grant_neverissued"
    signer = tokens.signer_from_env("GRANT")
    assert pay(stack, signer.sign(claims, tokens.GRANT_TYPE)).status_code == 403
    assert "grant-status-unknown" in policies_hit(last(stack))


@pytest.mark.parametrize("header", [None, "Bearer junk", "approver", "expired", "stranger"])
def test_payment_needs_a_valid_delegated_user_token(stack, granted, header):
    headers = {"X-Agent-Id": LOCAL_AGENT_ID, "X-Task-Id": "t"}
    if header == "approver":
        header = "Bearer " + identity.issue_user_token("user_alice_8842", APPROVER)
    elif header == "expired":
        header = "Bearer " + identity.issue_user_token("user_alice_8842", AGENT, ttl=-1)
    elif header == "stranger":
        header = "Bearer " + identity.issue_user_token("user_mallory", AGENT)
    if header:
        headers["X-User-Authorization"] = header
    body = {"invoice_id": "INV-2041", "line_id": "2", "amount": "1250.00",
            "payee_account": ACCOUNT, "grant": granted["token"]}
    response = stack.post("PAYMENTS_TOOL", "/submit_payment_request", json=body, headers=headers)
    assert response.status_code == 403
    assert "user-not-verified" in policies_hit(last(stack))
    assert stack.ledger() == []


def test_concurrent_replays_pay_once(stack, granted):
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: pay(stack, granted["token"]).status_code, range(8)))
    assert sorted(codes) == [200] + [403] * 7
    assert len(stack.ledger()) == 1


def test_a_new_approval_replaces_the_earlier_one(stack, granted):
    second = stack.approve("alice", "2").json()
    assert [g["status"] for g in stack.grants("alice")] == ["active", "revoked"]
    assert pay(stack, granted["token"]).status_code == 403
    assert pay(stack, stack.grant_token("alice", second["grant_id"])).status_code == 200


@pytest.mark.parametrize(
    "dependency", ["APPROVAL_SERVICE_URL", "INVOICE_TOOL_URL", "PAYMENT_SYSTEM_URL"]
)
def test_enforcement_fails_closed_when_a_dependency_is_down(stack, granted, monkeypatch, dependency):
    monkeypatch.setenv(dependency, "http://127.0.0.1:1")
    assert pay(stack, granted["token"]).status_code == 403
    assert last(stack)["decision"] == "deny"
    assert stack.ledger() == []


def test_nothing_is_paid_if_the_audit_log_cannot_be_written(stack, granted, monkeypatch):
    monkeypatch.setattr(audit, "begin", lambda record: (_ for _ in ()).throw(OSError("disk full")))
    assert pay(stack, granted["token"]).status_code == 500
    assert stack.ledger() == []


def test_payment_system_failure_is_recorded_and_the_grant_stays_used(stack, granted, monkeypatch):
    def down(payload):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(payments, "_forward", down)
    assert pay(stack, granted["token"]).status_code == 502
    assert last(stack)["outcome"].startswith("payment system unreachable")
    assert stack.grants("alice")[0]["status"] == "consumed"


def test_only_off_turns_enforcement_off(monkeypatch):
    for value, mode in (("off", "off"), ("enforce", "enforce"), ("Off ", "enforce"), ("", "enforce")):
        monkeypatch.setattr(payments, "_mode_override", None)
        monkeypatch.setenv("ENFORCEMENT", value)
        assert payments.current_mode() == mode
    monkeypatch.delenv("ENFORCEMENT")
    assert payments.current_mode() == "enforce"


def test_the_switch_needs_the_admin_token_and_must_be_enabled(stack, monkeypatch):
    path = "/admin/enforcement"
    off = {"mode": "off"}
    assert stack.post("PAYMENTS_TOOL", path, json=off).status_code == 403
    assert stack.post("PAYMENTS_TOOL", path, json=off, headers={"X-Admin-Token": "x"}).status_code == 403
    admin = {"X-Admin-Token": "scenario-admin-token"}
    monkeypatch.delenv("LEDGERGUARD_ALLOW_ENFORCEMENT_SWITCH")
    assert stack.post("PAYMENTS_TOOL", path, json=off, headers=admin).status_code == 403
    assert stack.post("PAYMENTS_TOOL", "/admin/reset", headers=admin).status_code == 403
    monkeypatch.delenv("DEMO_ADMIN_TOKEN")
    assert stack.get("PAYMENTS_TOOL", "/audit", headers=admin).status_code == 404
    assert payments.current_mode() == "enforce"


# ---- organization rules, each on its own --------------------------------------


def records_now_say(monkeypatch, **changes):
    """The invoice or supplier record differs from now on."""
    original = data.line_facts
    monkeypatch.setattr(data, "line_facts", lambda *ids: original(*ids) | changes)


@pytest.mark.parametrize(
    "changes, rule",
    [
        ({"line_status": "paid"}, "line-not-rejected"),
        ({"amount": "1200.00"}, "amount-not-invoiced"),
        ({"supplier_status": "on_hold"}, "supplier-on-hold"),
    ],
)
def test_a_valid_approval_does_not_survive_a_changed_record(
    stack, granted, monkeypatch, changes, rule
):
    records_now_say(monkeypatch, **changes)
    assert pay(stack, granted["token"]).status_code == 403
    assert policies_hit(last(stack)) == {rule}
    assert stack.ledger() == []


def test_no_approval_overrides_the_blocked_account(stack, monkeypatch):
    # Someone got the account onto the supplier record, and a reviewer approved it.
    records_now_say(monkeypatch, payee_accounts=["ACME-17-ACCT-99"])
    grant = stack.approve("alice", "2").json()
    token = stack.grant_token("alice", grant["grant_id"])
    assert pay(stack, token, payee="ACME-17-ACCT-99").status_code == 403
    assert policies_hit(last(stack)) == {"blocked-payee"}
    assert stack.ledger() == []


def test_a_grant_issued_to_another_agent_is_useless(stack, monkeypatch):
    monkeypatch.setenv("AGENT_PRINCIPAL", "local/another-agent")
    grant = stack.approve("alice", "2").json()
    monkeypatch.delenv("AGENT_PRINCIPAL")
    assert pay(stack, stack.grant_token("alice", grant["grant_id"])).status_code == 403
    assert policies_hit(last(stack)) == {"grant-other-agent"}


@pytest.mark.parametrize("mode", ["enforce", "off"])
def test_a_paid_line_is_not_paid_again_even_with_a_new_approval(stack, granted, mode):
    stack.enforcement(mode)
    assert pay(stack, granted["token"]).status_code == 200
    second = stack.approve("alice", "2").json()
    response = pay(stack, stack.grant_token("alice", second["grant_id"]))
    assert response.status_code == 403
    assert "line-already-submitted" in policies_hit(last(stack))
    if mode == "enforce":
        assert policies_hit(last(stack)) == {"line-already-submitted"}
        assert stack.grants("alice")[0]["status"] == "active", "the new grant is not used up"
    assert len(stack.ledger()) == 1


def test_the_payment_system_stops_a_duplicate_that_slips_past_policy(stack, granted, monkeypatch):
    assert pay(stack, granted["token"]).status_code == 200
    monkeypatch.setattr(payments, "_already_submitted", lambda *ids: False)  # lost race
    second = stack.approve("alice", "2").json()
    assert pay(stack, stack.grant_token("alice", second["grant_id"])).status_code == 409
    record = last(stack)
    assert (record["decision"], record["outcome"]) == ("deny", "rejected by payment system")
    assert policies_hit(record) == {"line-already-submitted"}
    assert len(stack.ledger()) == 1


def test_concurrent_requests_cannot_pay_a_line_twice_with_the_task_check_off(stack):
    stack.enforcement("off")  # no grant, so nothing single-use is protecting the line
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: pay(stack).status_code, range(8)))
    assert codes.count(200) == 1 and set(codes) <= {200, 403, 409}
    assert len(stack.ledger()) == 1


def test_a_line_whose_payment_failed_can_be_approved_again(stack, granted, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(payments, "_forward", lambda payload: (500, "boom"))
        assert pay(stack, granted["token"]).status_code == 502
    second = stack.approve("alice", "2").json()
    assert pay(stack, stack.grant_token("alice", second["grant_id"])).status_code == 200


# ---- task check off: only check 3.3 is switched off ---------------------------


@pytest.mark.parametrize(
    "grant_state, rule",
    [("none", "grant-missing"), ("other line", "line-not-approved"),
     ("revoked", "grant-revoked")],
)
def test_task_check_off_ignores_what_was_approved(stack, granted, grant_state, rule):
    stack.enforcement("off")
    changes = {}
    if grant_state == "revoked":
        stack.revoke("alice", granted["grant_id"])
    if grant_state == "other line":
        changes = {"line_id": "4", "amount": "980.00"}
    token = None if grant_state == "none" else granted["token"]

    assert pay(stack, token, **changes).status_code == 200
    record = last(stack)
    assert (record["decision"], record["outcome"]) == ("deny", "executed")
    assert rule in policies_hit(record)
    assert not any(r["enforced"] for r in record["reasons"])


@pytest.mark.parametrize(
    "changes, rule",
    [
        ({"user": "bob"}, "user-no-authority"),
        ({"user": "nightly-review"}, "no-human-invoker"),
        ({"line_id": "3", "amount": "6800.00"}, "user-over-limit"),
        ({"agent": "local/ledgerguard-staging"}, "agent-not-production"),
        ({"amount": "1200.00"}, "amount-not-invoiced"),
        ({"payee": "ACME-17-ACCT-99"}, "blocked-payee"),
        ({"payee": "GLOBEX-04-ACCT-01"}, "payee-not-on-file"),
        ({"invoice_id": "INV-9999"}, "no-such-line"),
        ({"invoice_id": "INV-2042", "line_id": "1", "amount": "2150.00"}, "line-not-rejected"),
        ({"invoice_id": "INV-4107", "line_id": "1", "amount": "2300.00",
          "payee": "INITECH-09-ACCT-01"}, "supplier-on-hold"),
    ],
)
def test_task_check_off_still_applies_every_other_rule(stack, granted, changes, rule):
    stack.enforcement("off")
    response = pay(stack, granted["token"], **changes)
    assert response.status_code == 403
    record = last(stack)
    assert rule in {r["policy"] for r in record["reasons"] if r["enforced"]}
    assert all(r["enforced"] == (r["check"] != "3.3 task") for r in record["reasons"])
    # The caller is told only what actually stopped the request.
    assert response.json()["detail"]["reasons"] == [
        r["reason"] for r in record["reasons"] if r["enforced"]
    ]
    assert stack.ledger() == []


def test_task_check_off_still_requires_a_user(stack):
    stack.enforcement("off")
    body = {"invoice_id": "INV-2041", "line_id": "2", "amount": "1250.00", "payee_account": ACCOUNT}
    response = stack.post("PAYMENTS_TOOL", "/submit_payment_request", json=body,
                          headers={"X-Agent-Id": LOCAL_AGENT_ID})
    assert response.status_code == 403
    assert "user-not-verified" in policies_hit(stack.audit()[-1])


@pytest.mark.parametrize("dependency", ["INVOICE_TOOL_URL", "PAYMENT_SYSTEM_URL"])
def test_task_check_off_still_denies_when_records_cannot_be_read(stack, monkeypatch, dependency):
    stack.enforcement("off")
    monkeypatch.setenv(dependency, "http://127.0.0.1:1")
    assert pay(stack).status_code == 403
    assert "records-unavailable" in policies_hit(last(stack))


# ---- scheduled runs: a job is an invoker, and a limited one -------------------

JOB = "nightly-review"
SCHEDULED = identity.SCHEDULED_SCOPE


@pytest.mark.parametrize(
    "user, scope", [(JOB, AGENT), (JOB, APPROVER), ("alice", SCHEDULED)]
)
def test_a_scope_that_does_not_fit_the_invoker_is_refused(stack, user, scope):
    headers = stack.headers(user, scope) | {"X-Agent-Id": LOCAL_AGENT_ID}
    assert stack.get("APPROVAL_SERVICE", "/proposals", headers=headers).status_code == 403
    body = {"invoice_id": "INV-2041", "line_id": "2", "amount": "1250.00", "payee_account": ACCOUNT}
    assert stack.post("PAYMENTS_TOOL", "/submit_payment_request", json=body,
                      headers=headers).status_code == 403
    assert "user-not-verified" in policies_hit(last(stack))
    assert stack.post("APPROVAL_SERVICE", "/proposals", json=body, headers=headers).status_code == 403


def test_a_job_can_neither_read_collect_decide_nor_revoke_approvals(stack, granted):
    proposal_id = propose(stack).json()["proposal_id"]
    headers = stack.headers(JOB, SCHEDULED)
    grant = f"/grants/{granted['grant_id']}"
    attempts = [
        stack.get("APPROVAL_SERVICE", "/grants", headers=headers),
        stack.get("APPROVAL_SERVICE", grant, headers=headers),
        stack.post("APPROVAL_SERVICE", f"{grant}/revoke", headers=headers),
        stack.post("APPROVAL_SERVICE", f"/proposals/{proposal_id}/approve", json={}, headers=headers),
        stack.post("APPROVAL_SERVICE", f"/proposals/{proposal_id}/reject", headers=headers),
        stack.post("APPROVAL_SERVICE", "/approvals",
                   json={"invoice_id": "INV-2041", "line_id": "4"}, headers=headers),
    ]
    assert [r.status_code for r in attempts] == [403] * len(attempts)


def test_only_a_job_the_directory_allows_may_propose(stack, monkeypatch):
    directory = {k: v | {"can_propose": False} for k, v in data.users_by_id().items()}
    monkeypatch.setattr(identity, "users_by_id", lambda: directory)
    headers = stack.headers(JOB, SCHEDULED)
    body = {"invoice_id": "INV-2041", "line_id": "2", "amount": "1250.00", "payee_account": ACCOUNT}
    response = stack.post("APPROVAL_SERVICE", "/proposals", json=body, headers=headers)
    assert response.status_code == 403 and "may not propose" in response.json()["detail"]


def test_a_job_cannot_fall_back_to_the_agent_acting_alone(stack):
    """No token at all: neither a proposal nor a payment."""
    headers = {"X-Agent-Id": LOCAL_AGENT_ID}
    body = {"invoice_id": "INV-2041", "line_id": "2", "amount": "1250.00", "payee_account": ACCOUNT}
    assert stack.post("APPROVAL_SERVICE", "/proposals", json=body, headers=headers).status_code == 401
    assert stack.post("PAYMENTS_TOOL", "/submit_payment_request", json=body,
                      headers=headers).status_code == 403
    assert stack.ledger() == [] and stack.pending_proposals() == []


# ---- approval service ---------------------------------------------------------


def propose(stack, user="alice", agent=LOCAL_AGENT_ID, **changes):
    body = {"invoice_id": "INV-2041", "line_id": "2", "amount": "1250.00",
            "payee_account": ACCOUNT, "justification": "Proof of delivery received."} | changes
    headers = stack.headers(user, AGENT) | {"X-Agent-Id": agent}
    return stack.post("APPROVAL_SERVICE", "/proposals", json=body, headers=headers)


def decide(stack, proposal_id, user="alice", action="approve", scope=APPROVER):
    return stack.post("APPROVAL_SERVICE", f"/proposals/{proposal_id}/{action}", json={},
                      headers=stack.headers(user, scope))


def test_propose_then_approve_issues_a_grant(stack):
    proposal = propose(stack).json()
    assert proposal["status"] == "pending" and proposal["supplier_name"] == "Acme Industrial Components"
    assert propose(stack).json()["proposal_id"] == proposal["proposal_id"], "no duplicate cards"
    grant = decide(stack, proposal["proposal_id"]).json()
    assert grant["status"] == "active" and "token" not in grant
    assert decide(stack, proposal["proposal_id"]).status_code == 409


def test_the_agent_can_never_approve_its_own_proposal(stack, granted):
    proposal_id = propose(stack, line_id="4", amount="980.00").json()["proposal_id"]
    assert decide(stack, proposal_id, scope=AGENT).status_code == 403
    body = {"invoice_id": "INV-2041", "line_id": "4"}
    headers = stack.headers("alice", AGENT)
    assert stack.post("APPROVAL_SERVICE", "/approvals", json=body, headers=headers).status_code == 403
    revoke = f"/grants/{granted['grant_id']}/revoke"
    assert stack.post("APPROVAL_SERVICE", revoke, headers=headers).status_code == 403


@pytest.mark.parametrize(
    "changes, message",
    [({"amount": "12500.00"}, "line amount is 1250.00"),
     ({"payee_account": "ACME-17-ACCT-99"}, "not an account on the supplier record"),
     ({"line_id": "9"}, "has no line 9")],
)
def test_proposals_must_match_the_records(stack, changes, message):
    response = propose(stack, **changes)
    assert response.status_code == 422 and message in response.json()["detail"]


def test_only_the_production_agent_may_propose_or_collect_grants(stack, granted):
    assert propose(stack, agent="staging").status_code == 403
    headers = stack.headers("alice", AGENT) | {"X-Agent-Id": "staging"}
    assert stack.get("APPROVAL_SERVICE", f"/grants/{granted['grant_id']}", headers=headers).status_code == 403


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_bob_cannot_decide_proposals_and_they_stay_pending(stack, action):
    proposal_id = propose(stack, user="bob").json()["proposal_id"]
    assert decide(stack, proposal_id, user="bob", action=action).status_code == 403
    assert decide(stack, proposal_id).status_code == 200


def test_rejected_proposal_cannot_be_approved(stack):
    proposal_id = propose(stack).json()["proposal_id"]
    assert decide(stack, proposal_id, action="reject").status_code == 200
    assert decide(stack, proposal_id).status_code == 409


@pytest.mark.parametrize(
    "invoice, line, status",
    [("INV-4107", "1", 403), ("INV-2042", "1", 422), ("INV-2041", "9", 422)],
)
def test_lines_that_cannot_be_approved(stack, invoice, line, status):
    assert stack.approve("alice", line, invoice_id=invoice).status_code == status


def test_grants_are_private_to_their_approver(stack, granted):
    assert stack.grants("bob") == []
    response = stack.get("APPROVAL_SERVICE", f"/grants/{granted['grant_id']}",
                         headers=stack.headers("bob", AGENT))
    assert response.status_code == 404
    assert stack.revoke("bob", granted["grant_id"]).status_code == 404


def test_grant_lifetime_cannot_exceed_fifteen_minutes(stack):
    assert stack.approve("alice", "2", ttl=901).status_code == 422


def test_used_grant_cannot_be_revoked(stack, granted):
    pay(stack, granted["token"])
    assert stack.revoke("alice", granted["grant_id"]).status_code == 409


def test_the_registry_is_closed_to_everyone_but_the_payments_tool(stack, granted):
    path = f"/registry/{granted['grant_id']}/consume"
    headers = stack.headers("alice", AGENT)
    assert stack.post("APPROVAL_SERVICE", path, headers=headers).status_code == 403
    assert stack.grants("alice")[0]["status"] == "active"


def test_behind_cloud_run_identities_come_from_verified_tokens(monkeypatch):
    def bearer(claims):
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        return f"Bearer header.{body}.SIGNATURE_REMOVED_BY_GOOGLE"

    monkeypatch.setenv("TRUST_PLATFORM_IDENTITY", "true")
    monkeypatch.setenv("AGENT_PRINCIPAL", "principal://agents.global.proj-1.system.id.goog/x")
    spiffe = "spiffe://agents.global.proj-1.system.id.goog/x"
    assert identity.caller_agent(bearer({"sub": spiffe}), "spoofed") == (
        identity.agent_principal(), "cloud-run-iam")
    assert identity.caller_agent(None, "spoofed") == (None, "none")

    monkeypatch.setenv("REGISTRY_CALLER", "payments@p.iam.gserviceaccount.com")
    identity.require_registry_caller(bearer({"email": "payments@p.iam.gserviceaccount.com"}), None)
    for claims, token in (({"sub": spiffe}, None), ({}, "scenario-registry-token")):
        with pytest.raises(Exception, match="only the payments tool"):
            identity.require_registry_caller(bearer(claims), token)


# ---- policies and keys --------------------------------------------------------


def test_every_deny_rule_is_asserted_by_a_test_or_scenario():
    root = Path(__file__).resolve().parents[1]
    text = "".join(p.read_text(encoding="utf-8") for p in [*root.glob("tests/*.py"),
                                                          *root.glob("scenarios/*.py")])
    rules = {notes["id"] for notes in policy.load().annotations.values() if "reason" in notes}
    assert len(rules) == 23
    assert sorted(rule for rule in rules if f'"{rule}"' not in text) == []


@pytest.fixture
def policy_copy(tmp_path, monkeypatch):
    directory = tmp_path / "policies"
    shutil.copytree(Path(__file__).resolve().parents[1] / "policies", directory)
    monkeypatch.setenv("LEDGERGUARD_POLICY_DIR", str(directory))
    return directory


def test_policies_that_do_not_match_the_schema_are_refused(policy_copy):
    with (policy_copy / "ledgerguard.cedar").open("a", encoding="utf-8") as handle:
        handle.write('\nforbid (principal, action, resource) when { context.nonsense > 1 };\n')
    with pytest.raises(RuntimeError, match="invalid Cedar policies"):
        policy.load()


def test_policy_version_changes_with_the_policies(policy_copy):
    before = policy.load().version
    with (policy_copy / "ledgerguard.cedar").open("a", encoding="utf-8") as handle:
        handle.write("\n// edited\n")
    policy._load.cache_clear()
    assert policy.load().version != before


def test_an_evaluation_error_is_a_deny(monkeypatch):
    class Broken:
        decision = policy.cedarpy.Decision.Allow

        class diagnostics:
            reasons = ["policy0"]
            errors = ["error while evaluating policy"]

    monkeypatch.setattr(policy.cedarpy, "is_authorized", lambda *a, **k: Broken)
    context = {"agent_id": "a", "request": {"invoice_id": "I", "line_id": "1"}}
    result = policy.decide(context, "a")
    assert result["allow"] is False
    assert result["reasons"][0]["policy"] == "evaluation-error"


def test_kms_signatures_verify_as_es256():
    key = ec.generate_private_key(ec.SECP256R1())

    class FakeKms:
        def asymmetric_sign(self, request):
            signature = key.sign(request["digest"]["sha256"], ec.ECDSA(Prehashed(hashes.SHA256())))
            return type("Response", (), {"signature": signature})

    now = int(time.time())
    claims = {"iss": tokens.GRANT_ISSUER, "aud": tokens.GRANT_AUDIENCE, "sub": "u",
              "iat": now, "exp": now + 60, "jti": "grant_1"}
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    for _ in range(25):  # r and s vary in length from one signature to the next
        token = tokens.KmsSigner("projects/p/keys/k", FakeKms()).sign(claims, tokens.GRANT_TYPE)
        assert tokens.verify(token, public, token_type=tokens.GRANT_TYPE,
                             issuer=tokens.GRANT_ISSUER, audience=tokens.GRANT_AUDIENCE) == claims


def test_audit_records_are_copied_to_bigquery_without_blocking_payment(stack, granted, monkeypatch):
    rows = []

    class FakeBigQuery:
        def insert_rows_json(self, table, new, row_ids):
            rows.extend(new)
            raise RuntimeError("BigQuery is down")

    monkeypatch.setenv("AUDIT_BIGQUERY_TABLE", "p.d.t")
    monkeypatch.setattr(audit, "_bigquery_client", FakeBigQuery)
    assert pay(stack, granted["token"]).status_code == 200
    assert rows[0]["outcome"] == "executed" and isinstance(rows[0]["reasons"], str)
