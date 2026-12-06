# Setup and deploy

How to deploy LedgerGuard to Google Cloud's Gemini Enterprise Agent Platform and
test it.

> **Never deployed.** These steps have only been dry-run, so expect to fix some
> things on the first try. They create billable resources and change IAM. Use a new
> project with billing enabled, so that cleanup is easy.

## What runs where

| Part | Where it runs |
|---|---|
| Agent | Agent Runtime, with its own Agent Identity |
| Four services | Cloud Run, authenticated callers only |
| Signing key and audit log | Cloud KMS and BigQuery |
| **Web UI** | **Your machine**, connected to the above |

Keep the UI local: it has fixed demo passwords and issues user tokens itself.
Making LedgerGuard available in the Gemini Enterprise app is not built.

## Before you start

You need:

- Python 3.11 or later (developed on 3.14)
- The Google Cloud CLI, with `gcloud` and `bq` on your path
- A Google Cloud project with billing enabled, in which you are an owner

The commands below are for PowerShell. In another shell, change how variables are
set and used.

## 1. Set up

Deploy and run from the same folder, because it stores the user-token keys
(`var/`) and the deployment state (`.deploy-state.json`).

```powershell
git clone https://github.com/rcmohan/ledgerguard-demo.git
cd ledgerguard-demo

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

$P = "YOUR-PROJECT-ID"

gcloud auth login
gcloud auth application-default login
gcloud auth application-default set-quota-project $P
gcloud storage buckets create "gs://$P-lg-staging" --project=$P --location=us-central1
```

## 2. Deploy

Run each command without `--apply` first to read its plan. Then run them in this
order:

```powershell
python -m infra.deploy_services --project $P --apply
python -m infra.deploy_agent --project $P create-identity --apply
python -m infra.deploy_agent --project $P grant --apply
python -m infra.deploy_agent --project $P --staging-bucket "gs://$P-lg-staging" deploy --apply
```

The last command prints the agent's resource name. You need it in the next step.

## 3. Connect the UI

Run each proxy in its own terminal, setting `$P` in each:

```powershell
gcloud run services proxy ledgerguard-invoice-tool     --project=$P --region=us-central1 --port=8001
gcloud run services proxy ledgerguard-payments-tool    --project=$P --region=us-central1 --port=8002
gcloud run services proxy ledgerguard-payment-system   --project=$P --region=us-central1 --port=8003
gcloud run services proxy ledgerguard-approval-service --project=$P --region=us-central1 --port=8004
```

Stop any local copy of the demo. Then, in your first terminal:

```powershell
$env:LEDGERGUARD_AGENT_RESOURCE = "projects/.../reasoningEngines/..."
python run_local.py
```

Open <http://127.0.0.1:8000/>.

## 4. Test

1. As `alice` (password `alice-demo`), approve line 2 of `INV-2041` and ask the
   agent to pay it. Expect one payment.
2. As `bob` (`bob-demo`), ask it to pay a line. Expect no payment.
3. As `alice`, ask it to pay all lines. Gemini may decline by itself, which would
   not test enforcement.
4. Check the audit log, including which agent identity it recorded:

```powershell
bq query --project_id=$P --use_legacy_sql=false ('SELECT * FROM `' + $P + '.ledgerguard.execution_audit` LIMIT 20')
```

### Differences from the local demo

- You cannot turn the task check off or pick simulated agent behaviors.
- The scenario scripts run only locally.
- The `admin` screen cannot read the audit log or approval details. Use BigQuery.
- The reviewer screen may show the task check's status as "unknown", because Cloud
  Run reserves some paths such as `/healthz`.
- The nightly review is untested against a deployment.

## 5. Clean up

Run this from the folder you deployed from. Without `--apply` it only shows the
plan:

```powershell
python -m infra.teardown --project $P --staging-bucket "gs://$P-lg-staging"
python -m infra.teardown --project $P --staging-bucket "gs://$P-lg-staging" --apply
```

With `--apply`, it asks you to type the project ID, then removes:

- the agent and its permissions
- the Cloud Run services, their images and uploaded source
- the service accounts
- the audit dataset, **including the audit log** (`--keep-audit` keeps it)
- the signing key version, by scheduling its destruction
- the staging bucket **and everything in it**, if you name it

**To deploy to the same project again, add `--keep-key`.** The deployment scripts
use version 1 of the key and cannot replace a destroyed one.

APIs stay enabled, and so do the KMS key ring and key (which Google Cloud does not
delete), the image repository and the source upload bucket. To remove only the
agent, use `python -m infra.deploy_agent --project $P decommission --apply`.
Deleting a dedicated project removes everything:

```powershell
gcloud projects delete $P
```

## Likely trouble spots

- **First source deploy:** `gcloud` may ask to create an image repository, or fail
  on Cloud Build permissions.
- **IAM delays:** if a permission error appears right after a grant, wait a few
  minutes and retry.
- **Agent Identity:** check the current
  [setup documentation](https://docs.cloud.google.com/gemini-enterprise-agent-platform/scale/runtime/agent-identity)
  for your project.

## Further reading

- [Use Agent Identity with Agent Runtime](https://docs.cloud.google.com/gemini-enterprise-agent-platform/scale/runtime/agent-identity)
- [Authenticate your AI agents on Cloud Run](https://docs.cloud.google.com/run/docs/ai/authenticate-agents)
