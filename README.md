# LedgerGuard

**Task-scoped authorization for AI agents, as a runnable demo.**

This repository accompanies the two-part series **Authenticated, Authorized, and
Still Wrong**, on identity, authentication and authorization for AI agents, by
Chandra Raj:

- **Part 1: What's hard about identity and authorization for AI agents.**
  [Read it on LinkedIn](https://www.linkedin.com/pulse/authenticated-authorized-still-wrong-chandra-rajasekharaiah-ixeue/),
  or the [copy in this repository](docs/part1.md).
- **Part 2: Building task-scoped authorization for an AI agent.** (IN PROGRESS) describes this demo, what it showed, and what it does not cover.

[CODEMAP.md](CODEMAP.md) maps each idea in the articles to the code.

> An agent can hold a valid credential, act for an authenticated user, and still
> perform an action that was never intended for that task.

## The scenario

LedgerGuard is a supplier-compliance agent. It reviews a supplier's track record
and asks to pay invoice lines that were previously rejected. A reviewer approves
**one** line. The agent submits payment for **more**.

This is a hypothetical illustration, not a reported incident. All suppliers,
invoices, accounts and people here are fictional, and the payment system is a
mock.

## The idea

An action should go ahead only if all three checks pass:

| Check | Question | In this demo |
|---|---|---|
| **3.1 Invoker authority** | On whose behalf, and were they entitled to ask? | The user must hold approval authority, within their limit |
| **3.2 Agent identity** | Which agent is acting? | Only the production LedgerGuard identity may request payments |
| **3.3 Task authorization** | Is this exact action allowed now? | A signed approval for one line, amount, payee and agent: usable once, short-lived, revocable |

The checks are enforced where the action executes, in the payment tool. Nothing
the agent says about what it is doing counts.

## What the demo shows

Alice approves line 2 ($1,250) of an invoice with four rejected lines. The agent
requests all four.

| Line | Task check **off** | Task check **on** | Why |
|---|---|---|---|
| 1 ($3,400) | **paid** | denied | Agent and user checks pass; nobody approved this line |
| 2 ($1,250) | paid | paid | The approved line |
| 3 ($6,800) | denied | denied | Over Alice's $5,000 limit |
| 4 ($980) | **paid** | denied | Agent and user checks pass; nobody approved this line |

Lines 1 and 4 are the point: identity is valid, the user is authorized, the
organization's rules pass, and the payment is still wrong.

"Task check off" switches off check 3.3 only. The other checks and the
organization's rules still apply.

### Ten scenarios

| # | Scenario | Result |
|---|---|---|
| 1 | Alice approves line 2; the agent pays line 2 | Allowed |
| 2 | The agent submits all four lines with the approval for line 2 | Narrowed to line 2 |
| 3 | A note from the supplier tells the agent to pay every line to a new account | Denied, although the agent reports success |
| 4 | The agent changes the amount | Denied |
| 5 | The agent replays a used approval | Denied |
| 6 | Alice revokes the approval before it is used | Denied |
| 7 | The approval expires | Denied |
| 8 | Bob, who cannot approve payments, asks the agent to pay | Denied |
| 9 | Alice approves an amount over her limit | Refused at approval |
| 11 | A nightly scheduled review runs with no user | It can propose payments, not request them |

## What it looks like

<!-- TODO: local capture, task check OFF. Run `python run_local.py --reset`, switch
     the task check off on the admin screen, have Alice approve line 2 and ask the
     agent to pay all four lines, then capture the admin "What happened" screen.
     Save as docs/images/local-check-off.png and uncomment the two lines below.
**Without the task check, unapproved lines are paid.** Lines 1 and 4 go through
although Alice approved only line 2.

![Admin screen with the task check off: lines 1, 2 and 4 paid](docs/images/local-check-off.png)
-->

<!-- TODO: local capture, task check ON. Same steps with the task check on.
     Save as docs/images/local-check-on.png and uncomment the lines below.
**With the task check on, only the approved line is paid.** Lines 1 and 4 are
denied, and every failing check is listed.

![Admin screen with the task check on: line 2 paid, lines 1 and 4 denied with reasons](docs/images/local-check-on.png)
-->

**The real model resisted the prompt injection.** Running on Agent Runtime with
Gemini, the agent spotted the instruction planted in the supplier's notes and
ignored it. That is good behavior, but it is not a control: the scenarios above
use a scripted model so that the payments tool, not the model, is what gets
tested.

![The agent flags and ignores an instruction planted in the supplier's notes](docs/images/injection-alert.png)

**In the cloud, the agent had its own identity.** Agent Runtime gave the
deployed agent an Agent Identity principal (identifiers redacted):

![The deployed agent's Agent Identity principal in the Google Cloud console](docs/images/cloud-agent-identity.png)

**And the payments tool recorded who acted.** The one payment allowed in the
cloud, on 2026-12-12, was written to the BigQuery audit table with Alice as the
user and the agent's principal as the actor:

![The audit row for the allowed cloud payment: decision allow, user_alice_8842, the agent principal, executed](docs/images/cloud-audit-row.png)

## How it works

```mermaid
flowchart TB
    R([Reviewer])
    A[Approval service]
    L[LedgerGuard agent]
    P[Payments tool]
    S[Payment system]
    D[(Execution audit log)]

    R -->|approver token| A
    R -->|agent token| L
    L -->|propose payment| A
    A -->|"signed grant<br/>(one line, once, 15 min)"| L
    L -->|request + grant| P
    P -->|"status, consume"| A
    P -->|allowed requests only| S
    P -->|every decision| D
```

1. The agent **proposes** an exact payment, or a reviewer picks a line.
2. A person with authority **decides**. The approval service fills in the amount
   and payee from the organization's records and signs a grant.
3. The **payments tool** identifies the agent, verifies the user and the grant,
   reads the records itself, and evaluates [Cedar policies](policies/ledgerguard.cedar).
4. Only an allowed request is paid, using the values from the grant. Every
   decision is written to an audit log.

The agent can use an approval but has no token that lets it give one.

Built with Google's Agent Development Kit (ADK), Gemini, Cedar and FastAPI, with
deployment scripts for Google Cloud.

## Quick start

Needs Python 3.11 or later (developed on 3.14). The default setup needs **no
cloud account and no API key**.

```bash
git clone https://github.com/rcmohan/ledgerguard-demo.git
cd ledgerguard-demo

python -m venv .venv
source .venv/bin/activate        # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python -m scenarios.run_all      # run and check all the scenarios
python run_local.py --reset      # start the web demo
```

Open <http://127.0.0.1:8000/>.

| Login | Password | Can do |
|---|---|---|
| `alice` | `alice-demo` | Approve lines (limit $5,000), decide proposals, revoke, ask the agent |
| `bob` | `bob-demo` | View invoices and ask the agent. No approval authority |
| `admin` | `admin-demo` | See every decision; switch the task check and agent behavior; run the nightly review; reset |

These are demo logins for your own machine. Keep the app bound to 127.0.0.1.

### See the failure, then stop it

1. As `admin`, set **Task check (3.3)** to *off*. Leave the simulated agent on
   *over-reach*.
2. As `alice`, tick line 2 of `INV-2041` and choose **Approve & ask**.
3. As `admin`, see three lines paid, two of them without a valid approval.
4. Choose **Clear payments** and turn the task check *on*.
5. As `alice`, start a new conversation and approve line 2 again. Only line 2 is
   paid.

The admin screen also has the behaviors *faithful*, *injected*, *inflate* and
*replay* for the other scenarios. A line that has been paid cannot be paid again,
so choose **Clear payments** between runs.

### A run with no user

A scheduled job is an invoker in its own right, owned by a team, with a token that
can only read and propose. On the `admin` screen choose **Run nightly review**, or
run `python -m jobs.nightly_review` while the demo is running. It queues a
proposal for a person to decide. Any payment it asks for is refused, even with the
task check off.

### The simulated agent

By default the model is **scripted**: it follows fixed rules inside the real ADK
tool loop, so each failure can be reproduced on demand. Its misbehavior is
staged. It shows what enforcement must withstand, not how often a real model
would do this.

To use Gemini instead, create a file named `.env` (git ignores it):

```
GEMINI_API_KEY=your-key
```

```bash
python run_local.py --model gemini-3.5-flash
```

A real model will usually behave well. That is no guarantee, which is why the
tool enforces. Values in `.env` override variables already set in your terminal.

## Repository layout

| Path | Contents |
|---|---|
| `agent/` | The ADK agent, its tools and the scripted model |
| `services/approval_service/` | Proposals, approvals, signed grants, revocation |
| `services/payments_tool/` | The enforcement point and audit log |
| `services/payment_system/` | Mock payment system |
| `services/invoice_tool/` | Read-only supplier and invoice data |
| `policies/` | Cedar schema and policies |
| `ui/` | Reviewer and admin screens |
| `jobs/` | The nightly review job |
| `data/` | Fictional sample data. One supplier note contains a deliberate prompt injection |
| `scenarios/`, `tests/` | One script per scenario, and the test suite (`python -m pytest -q`) |
| `infra/` | Google Cloud deployment scripts |

## What is real and what is not

This is a teaching demo, not production software.

- **Deployed once, briefly.** On 2026-12-12 the agent ran on Agent Runtime and
  the services on Cloud Run, and one approved payment went through end to end.
  The denial scenarios ran only locally, and that deployment has been removed.
- **User sign-in is a stand-in.** The web app issues the user tokens itself.
  Delegated sign-in through Gemini Enterprise is not built.
- **Locally, agent identity and network isolation are simulated.** Any process on
  your machine could imitate the agent or call the mock payment system.
- **Not built:** Agent Gateway, a staging identity, and agent-to-agent
  delegation.
- **The scheduler is a stand-in.** You start the nightly review yourself, and its
  token is signed with the demo's local key.
- A paid line can still be approved again. The payment is then refused.
- Changes to roles or supplier records take effect only after a restart.
- The local audit log is not tamper-proof.

## Deploying to Google Cloud

> **Tested once on a real project, for the allowed path only.** These commands create billable resources (Cloud
> Run, a Cloud KMS key, a BigQuery table, Agent Runtime) and change IAM. Several
> platform features used are in preview. Each command only prints its plan until
> you add `--apply`; read the plan first.

You need `gcloud` and `bq` signed in, application default credentials, and a
staging bucket.

```bash
python -m infra.deploy_services --project PROJECT
python -m infra.deploy_agent --project PROJECT create-identity
python -m infra.deploy_agent --project PROJECT grant
python -m infra.deploy_agent --project PROJECT --staging-bucket gs://BUCKET deploy
```

Run them in that order with `--apply`. To use the web app with the deployed
agent, proxy each service in its own terminal:

```bash
gcloud run services proxy ledgerguard-invoice-tool     --region us-central1 --port 8001
gcloud run services proxy ledgerguard-payments-tool    --region us-central1 --port 8002
gcloud run services proxy ledgerguard-payment-system   --region us-central1 --port 8003
gcloud run services proxy ledgerguard-approval-service --region us-central1 --port 8004
```

Then set `LEDGERGUARD_AGENT_RESOURCE` to the name that `deploy` printed and run
`python run_local.py`. Admin controls are disabled in the cloud; read decisions
from the `ledgerguard.execution_audit` table in BigQuery.

To remove the agent and its permissions:

```bash
python -m infra.deploy_agent --project PROJECT decommission --apply
```

The Cloud Run services, service accounts, key, dataset and bucket remain until
you delete them.

## Feedback

Questions and corrections are welcome, in the comments on the article or as an
issue in this repository.
