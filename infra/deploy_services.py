"""Deploy the four services to Cloud Run, with their signing key and audit table.

    python -m infra.deploy_services --project MY_PROJECT            # show the plan
    python -m infra.deploy_services --project MY_PROJECT --apply    # do it

All services require authentication, and each has its own service account:

  grant signing key (Cloud KMS)   approval service signs; payments tool reads the public key
  payment system                  callable by the payments tool only
  grant registry                  the payments tool only (checked by the approval service)
  audit table (BigQuery)          written by the payments tool

Enforcement is fixed to "enforce"; the demo switch is not available here. The
agent's own bindings are added by deploy_agent.py.
"""

import argparse
import base64

from services.shared.tokens import ensure_keypair

from .common import ROOT, SERVICES, Gcloud, service_url

APIS = [
    "run.googleapis.com",
    "cloudbuild.googleapis.com",
    "artifactregistry.googleapis.com",
    "aiplatform.googleapis.com",
    "cloudkms.googleapis.com",
    "bigquery.googleapis.com",
]
KEY_RING = "ledgerguard"
KEY = "grant-signing"
DATASET = "ledgerguard"
TABLE = "execution_audit"

INVOICE = "ledgerguard-invoice-tool"
PAYMENTS = "ledgerguard-payments-tool"
SYSTEM = "ledgerguard-payment-system"
APPROVALS = "ledgerguard-approval-service"


def service_account_id(service: str) -> str:
    return service.replace("ledgerguard-", "lg-")


def user_token_public_key(apply: bool) -> str:
    """The key the services use to verify the demo UI's user tokens (Phase 4 stand-in).

    The private half stays on this machine, in var/keys, for the UI.
    """
    if not apply:
        return "BASE64_PUBLIC_KEY"
    _, public = ensure_keypair(ROOT / "var" / "keys", "user_token")
    return base64.b64encode(public.read_bytes()).decode()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", required=True)
    parser.add_argument("--region", default="us-central1")
    parser.add_argument("--apply", action="store_true", help="make the changes")
    args = parser.parse_args()
    region = f"--region={args.region}"

    gcloud = Gcloud(args.project, args.apply)
    if not args.apply:
        print("DRY RUN. Add --apply to make these changes.\n")
    number = gcloud.project_number()

    print("Enable APIs")
    gcloud.run("services", "enable", *APIS)

    print("Create one service account per service")
    accounts = {}
    for service in SERVICES:
        account = service_account_id(service)
        accounts[service] = f"{account}@{args.project}.iam.gserviceaccount.com"
        if not gcloud.read("iam", "service-accounts", "describe", accounts[service]):
            gcloud.run("iam", "service-accounts", "create", account)

    def member(service: str) -> str:
        return f"--member=serviceAccount:{accounts[service]}"

    print("Create the grant signing key; only the approval service may sign with it")
    location = f"--location={args.region}"
    ring = f"--keyring={KEY_RING}"
    if not gcloud.read("kms", "keyrings", "describe", KEY_RING, location):
        gcloud.run("kms", "keyrings", "create", KEY_RING, location)
    if not gcloud.read("kms", "keys", "describe", KEY, ring, location):
        gcloud.run(
            "kms", "keys", "create", KEY, ring, location,
            "--purpose=asymmetric-signing", "--default-algorithm=ec-sign-p256-sha256",
        )
    for service, role in ((APPROVALS, "roles/cloudkms.signer"),
                          (PAYMENTS, "roles/cloudkms.publicKeyViewer")):
        gcloud.run("kms", "keys", "add-iam-policy-binding", KEY, ring, location,
                   member(service), f"--role={role}")
    key_version = (
        f"projects/{args.project}/locations/{args.region}/keyRings/{KEY_RING}"
        f"/cryptoKeys/{KEY}/cryptoKeyVersions/1"
    )

    print("Create the execution audit table; the payments tool may write to it")
    table = f"{args.project}:{DATASET}.{TABLE}"
    if not gcloud.bq_exists("--dataset", f"{args.project}:{DATASET}"):
        gcloud.bq("mk", "--dataset", f"--location={args.region}", f"{args.project}:{DATASET}")
    if not gcloud.bq_exists(table):
        gcloud.bq("mk", "--table", table, "infra/audit_schema.json")
    gcloud.bq("add-iam-policy-binding", member(PAYMENTS), "--role=roles/bigquery.dataEditor", table)

    user_key = user_token_public_key(args.apply)

    def peer(prefix: str, service: str) -> dict[str, str]:
        url = service_url(service, number, args.region)
        return {f"{prefix}_URL": url, f"{prefix}_AUDIENCE": url}

    def deploy(service: str, env: dict[str, str], *extra: str) -> None:
        env = {"SERVICE_MODULE": SERVICES[service], **env}
        gcloud.run(
            "run", "deploy", service,
            "--source=.",
            region,
            f"--service-account={accounts[service]}",
            "--no-allow-unauthenticated",
            "--set-env-vars=" + ",".join(f"{k}={v}" for k, v in env.items()),
            *extra,
        )

    print("Deploy the invoice tool and the payment system (mock)")
    deploy(INVOICE, {})
    # Demo databases live in the instance and are lost when it stops.
    deploy(SYSTEM, {"PAYMENTS_DB": "/tmp/payments.db"}, "--max-instances=1")

    print("Deploy the approval service")
    deploy(
        APPROVALS,
        {
            **peer("INVOICE_TOOL", INVOICE),
            "GRANT_KMS_KEY_VERSION": key_version,
            "USER_TOKEN_PUBLIC_KEY_B64": user_key,
            "TRUST_PLATFORM_IDENTITY": "true",
            "REGISTRY_CALLER": accounts[PAYMENTS],
            "APPROVALS_DB": "/tmp/approvals.db",
        },
        "--max-instances=1",
    )

    print("Deploy the payments tool, the enforcement point")
    deploy(
        PAYMENTS,
        {
            **peer("INVOICE_TOOL", INVOICE),
            **peer("APPROVAL_SERVICE", APPROVALS),
            **peer("PAYMENT_SYSTEM", SYSTEM),
            "GRANT_KMS_KEY_VERSION": key_version,
            "USER_TOKEN_PUBLIC_KEY_B64": user_key,
            "TRUST_PLATFORM_IDENTITY": "true",
            "ENFORCEMENT": "enforce",
            "AUDIT_DB": "/tmp/audit.db",
            "AUDIT_BIGQUERY_TABLE": f"{args.project}.{DATASET}.{TABLE}",
        },
    )

    print("Allow only the calls the design needs")
    for target, callers in (
        (SYSTEM, [PAYMENTS]),
        (INVOICE, [PAYMENTS, APPROVALS]),
        (APPROVALS, [PAYMENTS]),
    ):
        for caller in callers:
            gcloud.run("run", "services", "add-iam-policy-binding", target, region,
                       member(caller), "--role=roles/run.invoker")

    print("\nNext: python -m infra.deploy_agent --project", args.project, "create-identity")


if __name__ == "__main__":
    main()
