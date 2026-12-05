"""Loads the Cedar policies and asks for a decision.

Fails closed: policies that do not validate against the schema are refused at
load time, and any evaluation error is a deny. (Cedar by itself SKIPS a policy
that errors, which would silently drop a `forbid`.)
"""

import hashlib
import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import cedarpy

from services.shared.data import ROOT

AGENT_GROUP = "production-ledgerguard"


@dataclass(frozen=True)
class PolicySet:
    policies: str
    schema: str
    annotations: dict[str, dict[str, str]]  # Cedar's policy id -> annotations
    version: str


@lru_cache(maxsize=4)
def _load(directory: str) -> PolicySet:
    base = Path(directory)
    policies = (base / "ledgerguard.cedar").read_text(encoding="utf-8")
    schema = (base / "ledgerguard.cedarschema").read_text(encoding="utf-8")
    result = cedarpy.validate_policies(policies, schema)
    if not result.validation_passed:
        raise RuntimeError("invalid Cedar policies: " + "; ".join(map(str, result.errors)))
    parsed = json.loads(cedarpy.policies_to_json_str(policies))
    annotations = {pid: p.get("annotations", {}) for pid, p in parsed["staticPolicies"].items()}
    digest = hashlib.sha256((policies + schema).replace("\r\n", "\n").encode()).hexdigest()[:12]
    label = (base / "VERSION").read_text(encoding="utf-8").strip()
    return PolicySet(policies, schema, annotations, f"{label}+{digest}")


def load() -> PolicySet:
    return _load(os.environ.get("LEDGERGUARD_POLICY_DIR", str(ROOT / "policies")))


def _uid(kind: str, identifier: str) -> str:
    return f"LedgerGuard::{kind}::{json.dumps(identifier)}"


def decide(context: dict[str, Any], expected_agent: str) -> dict[str, Any]:
    """{"allow": bool, "reasons": [{policy, check, reason}], "policy_version": str}"""
    policy_set = load()
    agent = context["agent_id"] or "unknown"
    line = f"{context['request']['invoice_id']}/{context['request']['line_id']}"
    group = {"type": "LedgerGuard::AgentGroup", "id": AGENT_GROUP}
    result = cedarpy.is_authorized(
        {
            "principal": _uid("Agent", agent),
            "action": _uid("Action", "submitPaymentRequest"),
            "resource": _uid("InvoiceLine", line),
            "context": context,
        },
        policy_set.policies,
        [
            {
                "uid": {"type": "LedgerGuard::Agent", "id": agent},
                "attrs": {},
                "parents": [group] if agent == expected_agent else [],
            },
            {"uid": group, "attrs": {}, "parents": []},
        ],
        schema=policy_set.schema,
    )
    allow = result.decision == cedarpy.Decision.Allow and not result.diagnostics.errors

    reasons = []
    if not allow:
        for pid in sorted(result.diagnostics.reasons, key=lambda p: int(p.removeprefix("policy"))):
            notes = policy_set.annotations.get(pid, {})
            if "reason" in notes:
                reasons.append(
                    {"policy": notes["id"], "check": notes["check"], "reason": notes["reason"]}
                )
        reasons += [
            {"policy": "evaluation-error", "check": "organization", "reason": str(error)}
            for error in result.diagnostics.errors
        ]
        if not reasons:
            reasons = [{"policy": "default-deny", "check": "organization",
                        "reason": "No policy permits this request."}]
    return {"allow": allow, "reasons": reasons, "policy_version": policy_set.version}
