"""Demo logins for Alice, Bob and the administrator.

This is a LOCAL DEMO login, not the delegated user authentication of Phase 4:
the identity established here is never proven to the payments tool.

Each account has its own cookie, so Alice, Bob and the admin screen can be open
in three tabs of one browser at the same time.
"""

import hmac
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

USERS_FILE = Path(__file__).resolve().parents[1] / "data" / "users.json"
SESSION_SECONDS = 8 * 60 * 60

USERS: dict[str, dict[str, Any]] = {
    user["username"]: user for user in json.loads(USERS_FILE.read_text(encoding="utf-8"))
}
USERS_BY_ID = {user["user_id"]: user for user in USERS.values()}


def _password_env(username: str) -> str:
    return f"LEDGERGUARD_PASSWORD_{username.upper()}"


def _password(username: str) -> str:
    return os.environ.get(_password_env(username)) or f"{username}-demo"


def demo_credentials() -> dict[str, str]:
    """Default passwords to show on the login page. Overridden ones stay hidden."""
    return {
        name: _password(name) for name in USERS if not os.environ.get(_password_env(name))
    }


def check_password(username: str, password: str) -> dict[str, Any] | None:
    user = USERS.get(username)
    expected = _password(username) if user else secrets.token_hex(16)
    matches = hmac.compare_digest(password.encode(), expected.encode())
    return user if user and matches else None


def cookie_name(username: str) -> str:
    return f"lg_session_{username}"


class Sessions:
    """Server-side session table. Restarting the UI signs everyone out."""

    def __init__(self) -> None:
        self._sessions: dict[str, tuple[str, float]] = {}

    def create(self, username: str) -> str:
        token = secrets.token_urlsafe(32)
        self._sessions[token] = (username, time.time() + SESSION_SECONDS)
        return token

    def valid_for(self, token: str | None, username: str) -> bool:
        entry = self._sessions.get(token or "")
        if not entry:
            return False
        if entry[1] < time.time():
            del self._sessions[token]
            return False
        return entry[0] == username

    def revoke(self, token: str | None) -> None:
        self._sessions.pop(token or "", None)
