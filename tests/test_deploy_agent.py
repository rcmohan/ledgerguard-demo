"""The agent update request, built by the real SDK with the upload faked."""

import sys

import agentplatform
from agentplatform._genai import _runtimes_utils
from agentplatform.frameworks import AdkApp
from google.auth.credentials import AnonymousCredentials

from agent.agent import build_agent
from agent.scripted_model import ScriptedLedgerModel
from infra import deploy_agent


def update_request(monkeypatch, *, fixed):
    monkeypatch.setattr(_runtimes_utils, "_prepare", lambda **_: None)  # no upload
    runtimes = agentplatform.Client(
        project="demo-project", location="us-central1", credentials=AnonymousCredentials()
    ).runtimes
    if fixed:
        deploy_agent.send_python_version(runtimes)
    return runtimes._prepare_update_config(
        agent=AdkApp(agent=build_agent(ScriptedLedgerModel())),
        runtime=None,
        config={
            "staging_bucket": "gs://stage",
            "requirements": deploy_agent.RUNTIME_REQUIREMENTS,
        },
    )


def test_an_update_sets_the_python_version(monkeypatch):
    request = update_request(monkeypatch, fixed=True)
    assert request["spec"]["package_spec"]["python_version"] == "{}.{}".format(*sys.version_info)
    assert deploy_agent.PYTHON_VERSION_FIELD in request["update_mask"].split(",")


def test_the_sdk_still_needs_the_fix(monkeypatch):
    """If this fails after an SDK upgrade, remove send_python_version."""
    request = update_request(monkeypatch, fixed=False)
    assert deploy_agent.PYTHON_VERSION_FIELD not in request["update_mask"].split(",")
