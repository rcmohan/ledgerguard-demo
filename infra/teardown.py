"""Remove everything the deployment scripts created. Nothing changes without --apply.

    python -m infra.teardown --project P                                  # show the plan
    python -m infra.teardown --project P --staging-bucket gs://B --apply  # do it

It removes the agent and its permissions, the Cloud Run services and their images
and uploaded source, the service accounts, the audit dataset, the signing key
version and, if you name it, the staging bucket WITH EVERYTHING IN IT.

Cloud KMS never deletes keys or key rings. The key version is scheduled for
destruction, and a later deployment to the same project cannot use it. If you
plan to deploy there again, pass --keep-key.

APIs stay enabled, because other work in the project may use them. Anything
already gone is skipped, so the script is safe to run again.
"""

import argparse
import re
import subprocess

from .common import ROOT, SERVICES, STATE_FILE, Gcloud, load_state
from .deploy_agent import bindings, client
from .deploy_services import DATASET, KEY, KEY_RING, service_account_id

# What `gcloud run deploy --source` creates on the side.
IMAGE_REPOSITORY = "cloud-run-source-deploy"
SOURCE_BUCKET = "run-sources-{project}-{region}"

_GONE = re.compile(r"not[ _]?found|could not be found|does not exist|matched no objects", re.IGNORECASE)
_DENIED = re.compile(r"denied|forbidden", re.IGNORECASE)


def already_gone(message: str) -> bool:
    """A refusal is never read as absence."""
    return bool(_GONE.search(message)) and not _DENIED.search(message)


class Teardown(Gcloud):
    """Like Gcloud, but one failure does not stop the rest of the cleanup."""

    def __init__(self, project: str, apply: bool) -> None:
        super().__init__(project, apply)
        self.failures: list[str] = []

    def _execute(self, tool: str, args: list[str]) -> None:
        command = f"{tool} " + " ".join(args)
        print(f"  $ {command}", flush=True)
        if not self.apply:
            return
        quiet = ["--quiet"] if tool == "gcloud" else []
        result = subprocess.run(
            [self._find(tool), *args, *quiet],
            capture_output=True, text=True, cwd=ROOT, stdin=subprocess.DEVNULL,
        )
        if result.returncode == 0:
            return
        message = f"{result.stderr}\n{result.stdout}".strip()
        if already_gone(message):
            print("    already gone")
        else:
            print(f"    FAILED: {message}")
            self.failures.append(command)


def remove_agent(gcloud: Teardown, state: dict[str, str]) -> None:
    print("Remove the agent's permissions and delete its runtime")
    if state.get("project") != gcloud.project or not state.get("resource_name"):
        print(
            "  SKIPPED: .deploy-state.json records no agent for this project. If one\n"
            "  exists, delete it in the console and remove its IAM bindings."
        )
        return
    bindings(gcloud, state, "remove")
    print(f"  delete runtime {state['resource_name']}")
    if not gcloud.apply:
        return
    try:
        client(gcloud.project, state["region"]).runtimes.delete(
            name=state["resource_name"], force=True
        )
    except Exception as error:  # keep going; the rest still costs money
        if already_gone(str(error)):
            print("    already gone")
        else:
            print(f"    FAILED: {error}")
            gcloud.failures.append(f"delete runtime {state['resource_name']}")


def teardown(gcloud: Teardown, args: argparse.Namespace) -> None:
    project, region = gcloud.project, f"--region={args.region}"
    location, ring = f"--location={args.region}", f"--keyring={KEY_RING}"
    accounts = [f"{service_account_id(s)}@{project}.iam.gserviceaccount.com" for s in SERVICES]

    # The agent goes first: it is the caller, and it needs its record to be found.
    remove_agent(gcloud, load_state())

    print("Delete the Cloud Run services")
    for service in SERVICES:
        gcloud.run("run", "services", "delete", service, region)

    print("Remove the services' permissions on the signing key")
    for service, role in (("ledgerguard-approval-service", "roles/cloudkms.signer"),
                          ("ledgerguard-payments-tool", "roles/cloudkms.publicKeyViewer")):
        account = f"{service_account_id(service)}@{project}.iam.gserviceaccount.com"
        gcloud.run("kms", "keys", "remove-iam-policy-binding", KEY, ring, location,
                   f"--member=serviceAccount:{account}", f"--role={role}")

    print("Delete the service accounts")
    for account in accounts:
        gcloud.run("iam", "service-accounts", "delete", account)

    if args.keep_audit:
        print("Keeping the audit dataset")
    else:
        print("Delete the audit dataset, including the audit log")
        gcloud.bq("rm", "-r", "-f", "-d", f"{project}:{DATASET}")

    if args.keep_key:
        print("Keeping the signing key")
    else:
        print("Schedule the signing key version for destruction")
        gcloud.run("kms", "keys", "versions", "destroy", "1", f"--key={KEY}", ring, location)

    print("Delete the container images and uploaded source")
    images = f"{args.region}-docker.pkg.dev/{project}/{IMAGE_REPOSITORY}"
    sources = "gs://" + SOURCE_BUCKET.format(project=project, region=args.region)
    for service in SERVICES:
        gcloud.run("artifacts", "docker", "images", "delete", f"{images}/{service}", "--delete-tags")
        gcloud.run("storage", "rm", "--recursive", f"{sources}/services/{service}")

    if args.staging_bucket:
        print("Delete the staging bucket and everything in it")
        gcloud.run("storage", "rm", "--recursive", args.staging_bucket)
    else:
        print("No --staging-bucket given, so no staging bucket is deleted")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", required=True)
    parser.add_argument("--region", default="us-central1")
    parser.add_argument("--staging-bucket", help="gs://bucket to delete with all its contents")
    parser.add_argument("--keep-key", action="store_true", help="needed to deploy here again")
    parser.add_argument("--keep-audit", action="store_true", help="keep the audit log")
    parser.add_argument("--apply", action="store_true", help="make the changes")
    parser.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    args = parser.parse_args(argv)
    if args.staging_bucket and not re.fullmatch(r"gs://[a-z0-9._-]+/?", args.staging_bucket):
        parser.error("--staging-bucket must be a whole bucket, like gs://my-bucket")

    if not args.apply:
        print("DRY RUN. Add --apply to make these changes.\n")
    elif not args.yes:
        print(f"This permanently deletes the LedgerGuard deployment in {args.project}.")
        if input("Type the project ID to continue: ").strip() != args.project:
            print("Nothing was changed.")
            return 1

    gcloud = Teardown(args.project, args.apply)
    teardown(gcloud, args)

    if not args.apply:
        return 0
    if gcloud.failures:
        print(f"\n{len(gcloud.failures)} step(s) failed. Fix the cause and run this again:")
        for command in gcloud.failures:
            print(f"  {command}")
        return 1
    if load_state().get("project") == args.project:
        STATE_FILE.unlink()
    print(
        "\nDone. Still there: enabled APIs, the KMS key ring and key, the\n"
        f"{IMAGE_REPOSITORY} image repository and the source upload bucket."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
