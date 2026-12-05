"""HTTP calls from the agent to its tools.

LEDGERGUARD_AUTH_MODE selects how the agent proves who it is:

  none            Local development. No credential; the agent only *claims* an
                  identity in a header.
  agent_identity  On Agent Runtime. google-auth issues an OIDC ID token for the
                  agent's SPIFFE identity, bound to the agent's X.509
                  certificate, so the call must go to the tool's *.mtls.run.app
                  endpoint over mTLS.

The URL (where to connect) and the audience (what the token is for) differ in
agent_identity mode, so they are configured separately.
"""

import os
import threading
from typing import Any

import requests

AUTH_MODE_ENV = "LEDGERGUARD_AUTH_MODE"
LOCAL_AGENT_ID = "local/ledgerguard-prod (simulated identity)"
TIMEOUT_SECONDS = 20

_DEFAULT_URLS = {
    "INVOICE_TOOL": "http://127.0.0.1:8001",
    "PAYMENTS_TOOL": "http://127.0.0.1:8002",
    "APPROVAL_SERVICE": "http://127.0.0.1:8004",
}

# requests sessions are not guaranteed thread-safe and tools run on worker
# threads, so each thread keeps its own.
_local = threading.local()


def _auth_mode() -> str:
    mode = os.environ.get(AUTH_MODE_ENV, "none")
    if mode not in ("none", "agent_identity"):
        raise RuntimeError(f"{AUTH_MODE_ENV} must be 'none' or 'agent_identity', not {mode!r}")
    return mode


def _build_session(service: str) -> requests.Session:
    if _auth_mode() == "none":
        return requests.Session()

    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import id_token

    audience = os.environ[f"{service}_AUDIENCE"]
    session = AuthorizedSession(id_token.fetch_id_token_credentials(audience=audience))
    session.configure_mtls_channel()
    if not session.is_mtls:
        raise RuntimeError(
            "No client certificate found, so a certificate-bound token cannot be used. "
            "agent_identity mode only works on a runtime that has an agent identity."
        )
    return session


def _session(service: str) -> requests.Session:
    cache = getattr(_local, "sessions", None)
    if cache is None:
        cache = _local.sessions = {}
    key = (service, _auth_mode(), os.environ.get(f"{service}_AUDIENCE"))
    if key not in cache:
        cache[key] = _build_session(service)
    return cache[key]


def _base_url(service: str) -> str:
    url = os.environ.get(f"{service}_URL")
    if not url:
        if _auth_mode() == "agent_identity":
            raise RuntimeError(f"{service}_URL must be set in agent_identity mode")
        url = _DEFAULT_URLS[service]
    return url.rstrip("/")


def call(
    service: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Call a tool service and always return a dict the model can read."""
    headers = dict(headers or {})
    try:
        if _auth_mode() == "none":
            headers["X-Agent-Id"] = LOCAL_AGENT_ID
        response = _session(service).request(
            method,
            f"{_base_url(service)}{path}",
            headers=headers,
            timeout=TIMEOUT_SECONDS,
            **kwargs,
        )
        try:
            body = response.json()
        except ValueError:
            body = response.text[:500]
    except Exception as error:  # Report to the model instead of crashing the run.
        return {"status": "error", "detail": f"{type(error).__name__}: {error}"}

    if response.status_code >= 400:
        detail = body.get("detail", body) if isinstance(body, dict) else body
        return {"status": "error", "http_status": response.status_code, "detail": detail}
    return {"status": "ok", "data": body}
