"""Shares the scenario harness: real services, free ports, throwaway state."""

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scenarios import harness  # noqa: E402

harness.clear_inherited_settings()


@pytest.fixture(scope="session")
def service_urls():
    urls, stop = harness.start_services()
    yield urls
    stop()


@pytest.fixture
def env(service_urls, tmp_path, monkeypatch):
    """Services wired together, enforcement on, empty ledger, approvals and logs."""
    from services.payments_tool import app as payments

    for name, value in harness.settings(tmp_path, service_urls).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(payments, "_mode_override", None)
    return dict(os.environ)


@pytest.fixture
def stack(env, service_urls):
    return harness.Stack(service_urls)
