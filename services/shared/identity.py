"""Who is calling: the agent (check 1), the user (check 2), a peer service, or
the demo administrator."""

import base64
import hmac
import json
import os
import time
import uuid
from typing import Any

from fastapi import HTTPException

from . import tokens
from .data import users_by_id

# Must equal agent.service_client.LOCAL_AGENT_ID (a test checks this).
LOCAL_AGENT_ID = "local/ledgerguard-prod (simulated identity)"

AGENT_SCOPE = "agent"  # delegated to the agent: propose, read approvals, pay
APPROVER_SCOPE = "approver"  # held only by the approval UI: decide and revoke
SCHEDULED_SCOPE = "scheduled"  # held by a scheduled job: read and propose only
USER_TOKEN_SECONDS = 600


def normalize_principal(value: str) -> str:
    for prefix in ("principal://", "spiffe://"):
        value = value.removeprefix(prefix)
    return value


def agent_principal() -> str:
    """The one agent allowed to propose and submit payments."""
    return normalize_principal(os.environ.get("AGENT_PRINCIPAL") or LOCAL_AGENT_ID)


def platform_trusted() -> bool:
    return os.environ.get("TRUST_PLATFORM_IDENTITY", "").lower() == "true"


def bearer(header: str | None) -> str | None:
    if header and header.lower().startswith("bearer "):
        return header.split(" ", 1)[1].strip()
    return None


def platform_claims(authorization: str | None) -> dict[str, Any]:
    """Decode the claims of a bearer JWT WITHOUT verifying it.

    Only meaningful behind Cloud Run IAM, which verifies the token before the
    request reaches this process.
    """
    token = bearer(authorization)
    if not token:
        return {}
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError):
        return {}
    return claims if isinstance(claims, dict) else {}


def caller_agent(authorization: str | None, asserted: str | None) -> tuple[str | None, str]:
    """(identity, how we know it). Behind Cloud Run the header is ignored."""
    if platform_trusted():
        claims = platform_claims(authorization)
        identity = claims.get("sub") or claims.get("email")
        if identity:
            return normalize_principal(str(identity)), "cloud-run-iam"
        return None, "none"
    if asserted:
        return normalize_principal(asserted), "simulated-local-header"
    return None, "none"


def issue_user_token(user_id: str, scope: str, ttl: int = USER_TOKEN_SECONDS) -> str:
    """Stand-in for the identity provider. Only the UI holds the signing key."""
    now = int(time.time())
    claims = {
        "iss": tokens.USER_ISSUER,
        "aud": tokens.USER_AUDIENCE,
        "sub": user_id,
        "scope": scope,
        "iat": now,
        "exp": now + ttl,
        "jti": uuid.uuid4().hex,
    }
    return tokens.signer_from_env("USER_TOKEN").sign(claims, tokens.USER_TYPE)


def verify_user(header: str | None, *scopes: str) -> dict[str, Any]:
    """The directory record of the user named by a valid, unexpired user token."""
    token = bearer(header)
    if not token:
        raise HTTPException(401, "no user token")
    try:
        claims = tokens.verify(
            token,
            tokens.public_key_from_env("USER_TOKEN"),
            token_type=tokens.USER_TYPE,
            issuer=tokens.USER_ISSUER,
            audience=tokens.USER_AUDIENCE,
        )
    except tokens.TokenError as error:
        raise HTTPException(401, f"invalid user token: {error}") from error
    if claims["exp"] <= time.time():
        raise HTTPException(401, "user token has expired")
    if claims.get("scope") not in scopes:
        raise HTTPException(403, f"this operation needs a {' or '.join(scopes)} token")
    user = users_by_id().get(claims["sub"])
    if not user:
        raise HTTPException(403, "user is not in the directory")
    # A job can only ever be a job, and a person never one, whatever was issued.
    if is_service(user) != (claims["scope"] == SCHEDULED_SCOPE):
        raise HTTPException(403, "this token's scope does not fit the invoker")
    return user


def is_service(user: dict[str, Any]) -> bool:
    return user.get("kind") == "service"


def _matches(supplied: str | None, expected: str) -> bool:
    return hmac.compare_digest((supplied or "").encode(), expected.encode())


def require_admin(token: str | None) -> None:
    """Demo controls. Disabled entirely unless DEMO_ADMIN_TOKEN is configured."""
    expected = os.environ.get("DEMO_ADMIN_TOKEN")
    if not expected:
        raise HTTPException(404, "demo administration is not enabled")
    if not _matches(token, expected):
        raise HTTPException(403, "wrong admin token")


def require_registry_caller(authorization: str | None, token: str | None) -> None:
    """Only the payments tool may read grant status and consume grants."""
    if platform_trusted():
        expected = os.environ.get("REGISTRY_CALLER")
        if expected and platform_claims(authorization).get("email") == expected:
            return
    else:
        expected = os.environ.get("REGISTRY_TOKEN")
        if expected and _matches(token, expected):
            return
    raise HTTPException(403, "only the payments tool may use the grant registry")
