# Setup and deploy

How to deploy LedgerGuard to Google Cloud's Gemini Enterprise Agent Platform and
test it.

> **Deployed once.** These steps were run on a real project on 2026-12-12, where
> one approved payment went through end to end. Only that allowed path was tested
> in the cloud, so expect to fix some things on your first try. They create billable resources and change IAM. Use a new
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

## Run it locally

You can run everything on your machine first, with no cloud account and no API key.
The agent is then simulated, so its mistakes can be repeated on demand.

### Install

```powershell
git clone https://github.com/rcmohan/ledgerguard-demo.git
cd ledgerguard-demo

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**Using Conda instead of venv?** Replace the two `venv` lines with the following,
then carry on as written. `conda activate` needs `conda init powershell` to have
been run once. Without it, call the environment's `python.exe` by its full path.

```powershell
conda create -n ledgerguard python=3.13
conda activate ledgerguard
```

### Start the demo

```powershell
python run_local.py --reset
```

This starts the four services (ports 8001 to 8004) and the web app (port 8000). Wait
for "LedgerGuard is running", then open <http://127.0.0.1:8000/>. Leave that
terminal open, and press Ctrl+C to stop everything.

| Login | Password | Can do |
|---|---|---|
| `alice` | `alice-demo` | Approve lines (limit $5,000), decide proposals, ask the agent |
| `bob` | `bob-demo` | View invoices and ask the agent. No approval authority |
| `admin` | `admin-demo` | See every decision; switch the task check and agent behavior; run the nightly review |

`--reset` erases the ledger, approvals and logs. Leave it out to keep them.

### Try the failure, then the fix

1. As `admin`, set **Task check (3.3)** to *off*. Leave the simulated agent on
   *over-reach*.
2. As `alice`, tick line 2 of `INV-2041` and choose **Approve & ask**.
3. As `admin`, see three lines paid, two of them without a valid approval.
4. Choose **Clear payments** and turn the task check *on*.
5. As `alice`, start a new conversation and approve line 2 again. Only line 2 is
   paid.

### Other things to run

```powershell
python -m scenarios.run_all              # run and check every scenario
python -m scenarios.run_all 5            # one scenario
python -m pytest -q                      # the test suite
python -m jobs.nightly_review            # the scheduled run, while the demo is running
```

### Use a real Gemini model locally

Create a file named `.env` in the project folder. Git ignores it:

```
GEMINI_API_KEY=your-key
```

Then restart with:

```powershell
python run_local.py --model gemini-3.5-flash
```

A real model will usually behave well, so the admin screen's simulated behaviors
no longer apply. Values in `.env` override variables set in your terminal. To use a
different key, edit `.env` and restart.

### If something is wrong

- **"Port(s) already in use"**: another copy is still running. Stop it, then start
  again.
- **The browser says it can't connect**: the terminal running `run_local.py` has
  closed or stopped. Start it again.
- **"No module named ..."**: the environment isn't active, or `pip install` wasn't
  run in it.
- **"DLL load failed ... An Application Control policy has blocked this file"**: the
  a Windows security setting (such as Smart App Control) is blocking `cedarpy`, the
  compiled library that evaluates the policies, so the payments tool cannot start on
  that machine. Run the demo on another machine, or in WSL or
  a container. Don't switch the security setting off just for this demo. The
  deployed version is not affected, because it runs on Linux in Google Cloud.

## 1. Set up Google Cloud

Deploy and run from the same folder, because it stores the user-token keys
(`var/`) and the deployment state (`.deploy-state.json`). Use the environment you
created in "Run it locally".

```powershell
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
