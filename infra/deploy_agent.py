"""Deploy LedgerGuard to Agent Runtime with its own Agent Identity (Phase 2).

Run the steps in order. Each only shows its plan unless you add --apply.

    python -m infra.deploy_agent --project P create-identity --apply
    python -m infra.deploy_agent --project P grant --apply
    python -m infra.deploy_agent --project P --staging-bucket gs://B deploy --apply
    python -m infra.deploy_agent --project P decommission --apply

The identity is created before the code so that permissions are in place when
the agent first runs. Deleting and recreating the runtime produces a NEW
principal, so `grant` must be run again, and `decommission` removes the old
bindings (deleting an agent does not).
"""

import argparse
import os
from typing import Any

from .common import ROOT, Gcloud, load_state, save_state, service_url

DISPLAY_NAME = "ledgerguard"

# Platform baseline from the Agent Identity docs.
PROJECT_ROLES = [
    "roles/serviceusage.serviceUsageConsumer",
    "roles/browser",
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
]
# The permission ceiling: these three services, and NOT the payment system.
CALLABLE_SERVICES = [
    "ledgerguard-invoice-tool",
    "ledgerguard-approval-service",
    "ledgerguard-payments-tool",
]
# Services that must know which principal is the production agent.
PRINCIPAL_AWARE_SERVICES = ["ledgerguard-approval-service", "ledgerguard-payments-tool"]

# Keep in step with requirements.txt.
RUNTIME_REQUIREMENTS = [
    "google-adk==2.15.1",
    "google-cloud-agentplatform[adk,agent_engines]==2.10.0",
    # AdkApp imports this at startup but the package above does not depend on it.
    "google-cloud-aiplatform==2.10.0",
    "google-auth[requests]==2.63.1",
    "requests==2.34.2",
    # Used to serialize the agent here and load it there.
    "cloudpickle==3.1.3",
    "pydantic==2.14.4",
]
PYTHON_VERSION_FIELD = "spec.package_spec.python_version"


def client(project: str, location: str) -> Any:
    import agentplatform

    # Agent identity needs the v1beta1 API.
    return agentplatform.Client(
        project=project, location=location, http_options={"api_version": "v1beta1"}
    )


def send_python_version(runtimes: Any) -> None:
    """Make an update set the runtime's Python version.

    SDK 2.10.0 puts the version in the request but leaves it out of the update
    mask, so a runtime created without code keeps the service's default (3.10),
    where our requirements cannot be installed.
    """
    prepare = runtimes._prepare_update_config

    def with_version(**kwargs: Any) -> Any:
        config = prepare(**kwargs)
        fields = [f for f in config.get("update_mask", "").split(",") if f]
        has_package = (config.get("spec") or {}).get("package_spec")
        if has_package and PYTHON_VERSION_FIELD not in fields:
            config["update_mask"] = ",".join([*fields, PYTHON_VERSION_FIELD])
        return config

    runtimes._prepare_update_config = with_version


def require_state(args: argparse.Namespace) -> dict[str, str]:
    state = load_state()
    if state.get("project") == args.project:
        return state
    if args.apply:
        raise SystemExit("No agent identity recorded for this project. Run create-identity first.")
    return {
        "resource_name": f"projects/PROJECT_NUMBER/locations/{args.region}/reasoningEngines/ENGINE_ID",
        "principal": "principal://AGENT_PRINCIPAL",
        "region": args.region,
    }


def create_identity(args: argparse.Namespace) -> None:
    from agentplatform import types

    if load_state().get("resource_name"):
        raise SystemExit(
            "An agent is already recorded in .deploy-state.json. "
            "Run decommission first, or delete that file if the agent is gone."
        )
    print(f"Create an empty Agent Runtime '{DISPLAY_NAME}' with identity_type=AGENT_IDENTITY")
    if not args.apply:
        return
    runtime = client(args.project, args.region).runtimes.create(
        config={"display_name": DISPLAY_NAME, "identity_type": types.IdentityType.AGENT_IDENTITY}
    )
    identity = runtime.api_resource.spec.effective_identity
    state = {
        "project": args.project,
        "region": args.region,
        "resource_name": runtime.api_resource.name,
        "principal": identity if identity.startswith("principal://") else f"principal://{identity}",
    }
    save_state(state)
    print(f"Resource:  {state['resource_name']}\nPrincipal: {state['principal']}")


def bindings(gcloud: Gcloud, state: dict[str, str], verb: str) -> None:
    """verb is 'add' or 'remove'."""
    member = f"--member={state['principal']}"
    for role in PROJECT_ROLES:
        extra = ["--condition=None"] if verb == "add" else ["--all"]
        gcloud.run(
            "projects", f"{verb}-iam-policy-binding", gcloud.project,
            member, f"--role={role}", *extra,
        )
    for service in CALLABLE_SERVICES:
        gcloud.run(
            "run", "services", f"{verb}-iam-policy-binding", service,
            f"--region={state['region']}", member, "--role=roles/run.invoker",
        )


def grant(args: argparse.Namespace) -> None:
    state = require_state(args)
    print("Grant the permission ceiling to the agent's principal")
    gcloud = Gcloud(args.project, args.apply)
    # `gcloud projects ...` takes the project as an argument; --project is harmless.
    bindings(gcloud, state, "add")
    print("Tell the enforcement points which agent is production (until then they deny all)")
    for service in PRINCIPAL_AWARE_SERVICES:
        gcloud.run(
            "run", "services", "update", service, f"--region={state['region']}",
            f"--update-env-vars=AGENT_PRINCIPAL={state['principal']}",
        )


def runtime_environment(args: argparse.Namespace, project_number: str, region: str) -> dict[str, str]:
    env = {
        "LEDGERGUARD_AUTH_MODE": "agent_identity",
        "LEDGERGUARD_MODEL": args.model,
        "LEDGERGUARD_MODEL_LOCATION": args.model_location,
    }
    for prefix, service in (
        ("INVOICE_TOOL", "ledgerguard-invoice-tool"),
        ("PAYMENTS_TOOL", "ledgerguard-payments-tool"),
        ("APPROVAL_SERVICE", "ledgerguard-approval-service"),
    ):
        env[f"{prefix}_URL"] = service_url(service, project_number, region, mtls=True)
        env[f"{prefix}_AUDIENCE"] = service_url(service, project_number, region)
    return env


def deploy(args: argparse.Namespace) -> None:
    state = require_state(args)
    if args.apply and not (args.staging_bucket or "").startswith("gs://"):
        raise SystemExit("--staging-bucket gs://... is required to deploy")
    number = Gcloud(args.project, args.apply).project_number()
    env = runtime_environment(args, number, state["region"])

    print(f"Deploy the agent code to {state['resource_name']}")
    print(f"  staging bucket: {args.staging_bucket or '(required with --apply)'}")
    print("  requirements:   " + ", ".join(RUNTIME_REQUIREMENTS))
    for key, value in env.items():
        print(f"  {key}={value}")
    if not args.apply:
        return

    # The model object is built here and serialized, so configure it first.
    os.environ.update(env)
    os.chdir(ROOT)  # extra_packages paths are stored relative to the working directory

    from agentplatform import types
    from agentplatform.frameworks import AdkApp

    from agent.agent import build_agent

    runtimes = client(args.project, state["region"]).runtimes
    send_python_version(runtimes)
    runtimes.update(
        name=state["resource_name"],
        agent=AdkApp(agent=build_agent()),
        config={
            "display_name": DISPLAY_NAME,
            "identity_type": types.IdentityType.AGENT_IDENTITY,
            "staging_bucket": args.staging_bucket,
            "requirements": RUNTIME_REQUIREMENTS,
            "extra_packages": ["agent"],
            "env_vars": env,
        },
    )
    print("\nDeployed. To use it from the UI, set:")
    print(f"  LEDGERGUARD_AGENT_RESOURCE={state['resource_name']}")


def decommission(args: argparse.Namespace) -> None:
    state = require_state(args)
    print("Remove the agent's IAM bindings, then delete the runtime")
    gcloud = Gcloud(args.project, args.apply)
    bindings(gcloud, state, "remove")
    for service in PRINCIPAL_AWARE_SERVICES:
        gcloud.run(
            "run", "services", "update", service, f"--region={state['region']}",
            "--remove-env-vars=AGENT_PRINCIPAL",
        )
    print(f"  delete runtime {state['resource_name']}")
    if args.apply:
        client(args.project, state["region"]).runtimes.delete(
            name=state["resource_name"], force=True
        )
        save_state({})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", required=True)
    parser.add_argument("--region", default="us-central1")
    parser.add_argument("--staging-bucket", help="gs://bucket, for deploy")
    parser.add_argument("--model", default="gemini-3.5-flash")
    parser.add_argument("--model-location", default="global")
    parser.add_argument("step", choices=["create-identity", "grant", "deploy", "decommission"])
    parser.add_argument("--apply", action="store_true", help="make the changes")
    args = parser.parse_args()

    if not args.apply:
        print("DRY RUN. Add --apply to make these changes.\n")
    {
        "create-identity": create_identity,
        "grant": grant,
        "deploy": deploy,
        "decommission": decommission,
    }[args.step](args)


if __name__ == "__main__":
    main()
