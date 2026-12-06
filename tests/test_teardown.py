"""The teardown script, with every cloud call faked."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from infra import common, teardown

STATE = {
    "project": "demo-project",
    "region": "us-central1",
    "resource_name": "projects/1/locations/us-central1/reasoningEngines/2",
    "principal": "principal://agent",
}


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    """Records commands. Set cloud.fail to {substring: error text} to make some fail."""
    state = tmp_path / "state.json"
    state.write_text(json.dumps(STATE), encoding="utf-8")
    monkeypatch.setattr(common, "STATE_FILE", state)
    monkeypatch.setattr(teardown, "STATE_FILE", state)
    fake = SimpleNamespace(commands=[], deleted=[], fail={}, state=state)

    def run(command, **_):
        line = " ".join(command)
        fake.commands.append(line)
        error = next((text for part, text in fake.fail.items() if part in line), "")
        return subprocess.CompletedProcess(command, 1 if error else 0, "", error)

    runtimes = SimpleNamespace(delete=lambda name, force: fake.deleted.append(name))
    monkeypatch.setattr(teardown.subprocess, "run", run)
    monkeypatch.setattr(common.shutil, "which", lambda tool: tool)
    monkeypatch.setattr(teardown, "client", lambda *_: SimpleNamespace(runtimes=runtimes))
    return fake


def apply(*extra):
    return teardown.main(["--project", "demo-project", "--apply", "--yes", *extra])


def test_without_apply_nothing_is_run(cloud, capsys):
    assert teardown.main(["--project", "demo-project"]) == 0
    assert cloud.commands == [] and cloud.deleted == [] and cloud.state.exists()
    assert "DRY RUN" in capsys.readouterr().out


def test_a_wrong_confirmation_changes_nothing(cloud, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert teardown.main(["--project", "demo-project", "--apply"]) == 1
    assert cloud.commands == [] and cloud.deleted == []


def test_everything_is_removed(cloud):
    assert apply("--staging-bucket", "gs://stage") == 0
    everything = "\n".join(cloud.commands)
    assert cloud.deleted == [STATE["resource_name"]]
    for service in common.SERVICES:
        assert f"run services delete {service}" in everything
    assert everything.count("iam service-accounts delete") == 4
    assert "bq --project_id=demo-project rm -r -f -d demo-project:ledgerguard" in everything
    assert "kms keys versions destroy 1" in everything
    assert "storage rm --recursive gs://stage" in everything
    assert "services disable" not in everything and "projects delete" not in everything
    assert not cloud.state.exists()


def test_key_audit_and_staging_bucket_can_be_kept(cloud):
    assert apply("--keep-key", "--keep-audit") == 0
    everything = "\n".join(cloud.commands)
    assert "versions destroy" not in everything and " rm -r -f -d " not in everything
    assert "gs://stage" not in everything


def test_things_already_gone_are_not_failures(cloud):
    cloud.fail = {"run services delete": "ERROR: Service could not be found."}
    assert apply() == 0


def test_a_refusal_is_a_failure_and_the_rest_still_runs(cloud):
    cloud.fail = {"run services delete": "PERMISSION_DENIED: denied (or it does not exist)"}
    assert apply() == 1
    assert any("iam service-accounts delete" in c for c in cloud.commands)
    assert cloud.state.exists()  # so that a second run can finish the job


def test_only_a_whole_bucket_is_accepted(cloud):
    with pytest.raises(SystemExit):
        apply("--staging-bucket", "gs://stage/some/folder")
    assert cloud.commands == []
