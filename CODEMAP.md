# Codemap: from the article to the code

This maps the ideas in the two-part series *Authenticated, Authorized, and Still
Wrong* ([Part 1](docs/part1.md), [Part 2](docs/part2.md)) to the
LedgerGuard demo in this repository: where each one lives, how far it is implemented,
and where the code and the articles differ. "P1 §3.1" means Part 1, section 3.1.

The checks are numbered as in Part 1: **3.1 invoker, 3.2 agent, 3.3 task.** The
policies' `@check` annotations use the same numbers.

Policy rule links were checked on 2026-12-22; other line numbers date from 2026-12-05.

| Status | Meaning |
|---|---|
| **Built** | Implemented and exercised locally |
| **Partial** | Part of the idea is implemented; the gap is stated |
| **Stand-in** | A local substitute for a real mechanism |
| **Not run** | Code exists for the cloud but has never run there |
| **Not built** | No code |

**Contents:** [Overview](#1-overview) · [Read before citing](#2-read-before-citing-the-demo) ·
[Request path](#3-the-request-path) · [Opening failure](#4-the-opening-failure-p1-1) ·
[OAuth patterns](#5-oauth-patterns-p1-2) · [Three checks](#6-the-three-checks-p1-3-p2-1) ·
[Composition](#7-how-the-checks-combine-p1-4-p2-3) · [Hard cases](#8-hard-cases-p1-5-p2-4) ·
[Lifecycle](#9-lifecycle-and-audit-p2-5) · [Platform](#10-reference-architecture-and-platform-mapping-p2-6) ·
[Anti-patterns](#11-failure-modes-and-anti-patterns-p2-7) ·
[Open questions](#12-open-questions-the-code-raises-p2-8) · [Verify](#13-how-to-verify-this-map)

---

## 1. Overview

| Article | Idea | Status | Start here |
|---|---|---|---|
| P1 thesis | Enforcement at execution time | Built | [payments tool](services/payments_tool/app.py#L176) |
| P1 §1 | Approval of one line becomes payment of many | Built | [scenario 2](scenarios/s02_opening_failure.py#L12) |
| P1 §2.1–2.3 | OAuth patterns | Not built (see §5) | [user tokens](services/shared/identity.py#L78) |
| P1 §3.1 | Invoker authority | Partial | [verify_user](services/shared/identity.py#L93) |
| P1 §3.2 | Agent identity | Ran once in the cloud; stand-in locally | [caller_agent](services/shared/identity.py#L65) |
| P1 §3.3, P2 §1 | Task-specific authorization | Built | [grant issuance](services/approval_service/app.py#L146) |
| P1 §4, P2 §3 | Checks compose; explicit denies apply | Built | [Cedar policies](policies/ledgerguard.cedar#L7) |
| P1 §5, P2 §4 | Hard cases | Partial | §8 below |
| P2 §5 | Lifecycle and execution audit | Partial | [audit record](services/payments_tool/app.py#L239) |
| P2 §6 | Reference architecture, platform mapping | Partial | §10 below |
| P2 §7 | Anti-patterns | Partial | §11 below |

---

## 2. Read before citing the demo

These are the places where the code is weaker than, or differs from, what the
articles say. Details follow in the sections named.

| # | Difference | Why it matters to the articles | See |
|---|---|---|---|
| 1 | **"Off" keeps the organization rules**, so the injected payment is blocked even then | The demo shows over-reach "without the solution", but not a successful injection | §4 |
| 2 | In scenario 2, **line 3 is stopped even with the task check off** (it is over Alice's limit) | Lines 1 and 4 are the examples of "passes 3.1 and 3.2, fails only 3.3" | §4 |
| 3 | **No check that Alice may delegate to this agent** | P1 §3.1 asks for it. The grant simply names the one configured agent | §6.1 |
| 4 | **No OAuth flows, scopes or `act` claim** | The three token examples in P1 §2 have no counterpart in code | §5 |
| 5 | **Narrowing is not a decision.** Each request is allowed or denied; a mixed task is labelled "narrowed" | P2 §3 says so; don't describe the payments tool as narrowing a request | §7 |
| 6 | **A paid line can still be approved**; only the payment is refused | Approval and execution can disagree. Enforcement at execution is what prevents the double payment | §8 |
| 7 | **Authority changes need a restart.** The role directory and supplier records are cached | This is revocation lag, which P2 §5 raises | §9 |
| 8 | **User tokens cannot be revoked**, and one audience covers all services | Relevant to P2 §5 and to the broad-token anti-pattern in P2 §7 | §9, §11 |
| 9 | The audit log is **updated in place, erasable in the demo**, has no action field, and its task id comes from the agent | P2 §5 asks for execution-generated attribution | §9 |
| 10 | **Locally, identity and isolation are simulated.** The cloud deployment ran once, for the allowed path only | Platform claims rest on one allowed payment; no denial has run in the cloud | §10 |

---

## 3. The request path

This is the flow without platform names, as in P2 §6.1.

| Step | What happens | Code |
|---|---|---|
| 1 | A person signs in. The demo issues signed tokens for them | [login](ui/app.py#L178), [issue_user_token](services/shared/identity.py#L78) |
| 2 | A reviewer approves a line, directly or from a proposal | [approve_directly](services/approval_service/app.py#L344), [approve_proposal](services/approval_service/app.py#L298) |
| 3 | The approval service checks authority and signs a grant | [_refusal](services/approval_service/app.py#L129), [_issue](services/approval_service/app.py#L146) |
| 4 | The agent receives only the "agent" token, held in temporary state | [_run_agent](ui/app.py#L463), [local runner](ui/runner.py#L60), [remote runner](ui/runner.py#L103) |
| 5 | The agent reads records and looks up approvals | [tools](agent/tools.py#L169), [get_approvals](agent/tools.py#L81) |
| 6 | With no approval it proposes; a person decides | [propose_payment](agent/tools.py#L96), [/proposals](services/approval_service/app.py#L214) |
| 7 | It submits a request. Tool code, not the model, attaches the signed grant | [submit_payment_request](agent/tools.py#L130) |
| 8 | The payments tool gathers its own facts: agent, user, grant, records | [steps 1–5](services/payments_tool/app.py#L185), [_grant_facts](services/payments_tool/app.py#L84), [_record_facts](services/payments_tool/app.py#L146), including a [ledger lookup](services/payments_tool/app.py#L138) |
| 9 | Policy decides | [decide](services/payments_tool/policy.py#L54) |
| 10 | The audit record is written first | [audit.begin](services/payments_tool/app.py#L264) |
| 11 | The grant is consumed atomically | [consume call](services/payments_tool/app.py#L277), [registry](services/approval_service/app.py#L422) |
| 12 | Values **from the grant** are forwarded; the outcome is recorded | [values](services/payments_tool/app.py#L285), [mock payment system](services/payment_system/app.py#L75) |

---

## 4. The opening failure (P1 §1)

| Article element | In the demo |
|---|---|
| Supplier-compliance agent | [LedgerGuard](agent/agent.py#L32) with [instructions](agent/prompts.py#L19) |
| Rejected invoice lines | [INV-2041](data/invoices.json#L3), four rejected lines; line 2 is $1,250 |
| Supplier track record | [ACME-17](data/suppliers.json#L3) |
| Supplier's request to pay lines | **Not modelled.** There is no inbound supplier request; a reviewer or user asks |
| The agent submits more lines than authorized | [over-reach behavior](agent/scripted_model.py#L123) |
| "The payment system receives a valid request" | The [mock payment system](services/payment_system/app.py#L75) accepts a well-formed request for a line not yet paid; it knows nothing of approvals |
| Showing the failure | The [task check switched off](services/payments_tool/app.py#L61), as in [scenario 2](scenarios/s02_opening_failure.py#L14) |

**The failure is staged.** The default agent is a
[scripted model](agent/scripted_model.py#L43) that
over-reaches on command. In the few real Gemini runs made, the model did not
over-reach. The demo shows what enforcement must withstand, not how often it
happens.

**What "off" means.** Only [check 3.3](services/payments_tool/app.py#L42)
is switched off. Its rules are still evaluated and recorded, marked
[not enforced](services/payments_tool/app.py#L236); every other
finding [still blocks](services/payments_tool/app.py#L237). The agent's own
values are then [forwarded](services/payments_tool/app.py#L294)
and no grant is consumed. Policy rules are sorted into the two groups by their
`@check` annotation.

**Scenario 2** (all four requests cite line 2's grant):

| Line | Check 3.1 (invoker) | Check 3.2 (agent) | Organization | Check 3.3 | Task check off | Task check on |
|---|---|---|---|---|---|---|
| 1 | pass | pass | pass | line and amount differ | **paid** | denied |
| 2 | pass | pass | pass | pass | paid | allowed |
| 3 | **over limit** | pass | pass | line and amount differ | denied | denied |
| 4 | pass | pass | pass | line and amount differ | **paid** | denied |

With the check on, lines 3 and 4 also report "grant used", because line 2 was
submitted before them. The two runs use an
[empty ledger each](scenarios/s02_opening_failure.py#L33).

---

## 5. OAuth patterns (P1 §2)

The demo implements **none of the three grant flows**. It uses two purpose-built
JWTs and, in the cloud, a platform ID token.

| Part 1 | What the code does instead | Gap |
|---|---|---|
| §2.1 user-associated token with `payments:execute` | A [user token](services/shared/identity.py#L85) with scope `agent` or `approver` | No `client_id`, resource scopes or authorization-code flow |
| §2.1 no independently attributable agent | Agent and user travel in separate headers and are [audited separately](services/payments_tool/app.py#L245) | |
| §2.2 workload authenticates as itself | [Agent Identity ID token](agent/service_client.py#L52) in cloud; a [header](agent/service_client.py#L93) locally | Not an OAuth client-credentials grant |
| §2.2 `payments:request`, not `payments:execute` | The agent may call the [payments tool, not the payment system](infra/deploy_agent.py#L31) | Expressed as IAM bindings, not scopes |
| §2.3 `sub` and `act` in one token | Two tokens: user (`sub`) and agent | No token exchange, no `act`, no nested chain |
| §2.3 the token does not bind the action | The binding is a separate [grant](services/approval_service/app.py#L163) | This is the article's gap, filled |

The [user token](services/shared/tokens.py#L37) is a **stand-in** for
delegated sign-in: the demo UI is its own identity provider.

---

## 6. The three checks (P1 §3, P2 §1)

"All three must pass" is implemented as
[one permit](policies/ledgerguard.cedar#L7)
plus rules that can only forbid. The result is allow only if the permit applies,
no forbid fires, [no evaluation error occurs](services/payments_tool/policy.py#L78)
and the [records could be read](services/payments_tool/app.py#L234).
Policies that fail [schema validation](services/payments_tool/policy.py#L36)
are refused at load.

### 6.1 Invoker or delegating principal (P1 §3.1)

| Article claim | Code | Status |
|---|---|---|
| "If Alice could not approve this herself, the agent must not" | Authority is checked [at approval](services/approval_service/app.py#L133) (including the [limit](services/approval_service/app.py#L134)), and **again** at payment: [no authority](policies/ledgerguard.cedar#L31), [over limit](policies/ledgerguard.cedar#L37) | Built |
| Authority comes from policy, not the token | The token names the user; the [directory](data/users.json#L9) supplies authority ([lookup](services/shared/data.py#L38)) | Built |
| Alice may delegate **to this agent** | No per-user or per-agent delegation rule | **Not built** |
| Confused deputy | [Scenario 8](scenarios/s08_confused_deputy.py#L9), including Bob using a copy of Alice's grant | Built |
| No human invoker | A [scheduled job](data/service_invokers.json#L3) owned by a team is the invoker. Its [scheduled scope](services/shared/identity.py#L22) can [propose](services/approval_service/app.py#L222) and [never pay](policies/ledgerguard.cedar#L46). A request with no token is [denied](policies/ledgerguard.cedar#L25), so there is no silent fallback | Built, with a stand-in trigger |
| Agent-to-agent calls | None | Not built |

### 6.2 Agent or workload identity (P1 §3.2)

| Article claim | Code | Status |
|---|---|---|
| Distinguish the agent from Alice and other agents | [agent identity](services/shared/identity.py#L65) and [user identity](services/shared/identity.py#L93) are resolved independently | Built |
| Credentials issued at runtime, no embedded secret | [AGENT_IDENTITY runtime](infra/deploy_agent.py#L109); [certificate-bound token over mTLS](agent/service_client.py#L53), refused if [no certificate](agent/service_client.py#L54) | Not run |
| Platform vouches for the workload, not its code | No code attestation is claimed or attempted | Consistent |
| Granularity: per agent, deployment or environment | One principal per runtime; [only the configured one](services/shared/identity.py#L32) is in the production group | Partial: no staging deployment |
| Permission ceiling | [Callable services](infra/deploy_agent.py#L32) and [baseline project roles](infra/deploy_agent.py#L25); only the payments tool may call the [payment system](infra/deploy_services.py#L167) | Not run |
| Grants narrow the ceiling, never raise it | A grant only helps the [agent it names](policies/ledgerguard.cedar#L93); it adds no permission | Built |
| Credentials expire and rotate | User tokens last [10 minutes](services/shared/identity.py#L23), grants at most [15](services/approval_service/app.py#L32). Agent certificates are the platform's job | Partial: signing keys are not rotated, and [KMS key version 1](infra/deploy_services.py#L101) is fixed |

**Where it is enforced:** the [approval service](services/approval_service/app.py#L123)
for proposals and grant collection, and the payments tool's policy for payment.
Agent Gateway is not built.

### 6.3 Task-specific, time-bounded authorization (P1 §3.3)

The article lists what a decision must consider:

| Aspect | How it is bound | Code |
|---|---|---|
| Requested action | One Cedar action; grant lists `actions: ["request"]` | [grant check](services/payments_tool/app.py#L97) |
| Resource | Invoice and line | [invoice](policies/ledgerguard.cedar#L101), [line](policies/ledgerguard.cedar#L107) |
| Parameters | Amount, currency, payee | [amount](policies/ledgerguard.cedar#L113), [payee](policies/ledgerguard.cedar#L123) |
| Purpose or context | **Not bound.** The justification is the [agent's own text](services/approval_service/app.py#L255) and is not in the grant | Gap |
| Policy version | [Recorded](services/payments_tool/app.py#L259) at decision time; the grant is **not** tied to a version | [version hash](services/payments_tool/policy.py#L41) |
| Necessary approvals | Exactly one approver | [issue](services/approval_service/app.py#L146) |
| Moment | Expiry, single use, revocation | [expired](policies/ledgerguard.cedar#L60), [used](policies/ledgerguard.cedar#L66), [revoked](policies/ledgerguard.cedar#L72) |

| Article statement | Code |
|---|---|
| "Approval of one line must not become approval of every line" | [line-not-approved](policies/ledgerguard.cedar#L107) |
| "A short TTL is not enough" | Exact-match rules apply however fresh the grant is |
| RFC 9396 `authorization_details` | The [grant claims](services/approval_service/app.py#L163) borrow its shape. The issuer is the approval service, **not** an OAuth authorization server |
| Enforced by a resource server or independent decision layer | [Payments tool](services/payments_tool/app.py#L202) calling Cedar |
| CIBA is not RFC 9396 | CIBA is not used; approval is a [web screen](ui/static/reviewer.js#L129) |
| Cedar, OPA, OpenFGA | Cedar only |

#### The grant design (P2 §1)

The code implements a combination: **a per-action approval, expressed as a signed,
single-use, short-lived, revocable grant.**

| Property | Mechanism | Code | Shown by |
|---|---|---|---|
| Issued | Only an approver token; amount and payee come from records, not the agent | [_issue](services/approval_service/app.py#L146), [signer](services/shared/tokens.py#L104) | Scenario 1 |
| Narrowed | One grant covers one line. Lifetime can be shortened at issue, never extended. An issued grant cannot be narrowed | [Decision](services/approval_service/app.py#L49) | Scenario 2 |
| Superseded | A new approval of a line revokes the earlier live grant | [supersede](services/approval_service/app.py#L191) | [test](tests/test_enforcement.py#L159) |
| Expired | `exp` compared at decision and again at consume | [decision](services/payments_tool/app.py#L101), [consume](services/approval_service/app.py#L432) | Scenario 7 |
| Revoked | By the approver, while unused | [revoke](services/approval_service/app.py#L390) | Scenario 6 |
| Single use | One conditional update; losers are denied | [consume](services/approval_service/app.py#L422) | Scenario 5, [8 concurrent replays](tests/test_enforcement.py#L152) |
| Independently enforced | Signature, registry state and records checked by the payments tool | [_grant_facts](services/payments_tool/app.py#L84) | [forgery tests](tests/test_enforcement.py#L103) |

### 6.4 Every policy rule

"Asserted by" names a test or scenario that checks for the rule by id.

| Rule | Check | Asserted by |
|---|---|---|
| [production-agent-may-request](policies/ledgerguard.cedar#L7) (the permit) | 3.2 | Not by id; every allow depends on it |
| [agent-not-production](policies/ledgerguard.cedar#L17) | 3.2 | enforcement tests |
| [user-not-verified](policies/ledgerguard.cedar#L25) | 3.1 | enforcement tests |
| [user-no-authority](policies/ledgerguard.cedar#L31) | 3.1 | scenario 8 |
| [user-over-limit](policies/ledgerguard.cedar#L37) | 3.1 | scenario 9 |
| [no-human-invoker](policies/ledgerguard.cedar#L46) | 3.1 | scenario 11, enforcement tests |
| [grant-missing](policies/ledgerguard.cedar#L54) | 3.3 | enforcement tests |
| [grant-expired](policies/ledgerguard.cedar#L60) | 3.3 | scenario 7 |
| [grant-used](policies/ledgerguard.cedar#L66) | 3.3 | scenario 5 |
| [grant-revoked](policies/ledgerguard.cedar#L72) | 3.3 | scenario 6 |
| [grant-status-unknown](policies/ledgerguard.cedar#L78) | 3.3 | enforcement tests |
| [grant-other-user](policies/ledgerguard.cedar#L87) | 3.3 | scenario 8 |
| [grant-other-agent](policies/ledgerguard.cedar#L93) | 3.3 | enforcement tests |
| [invoice-not-approved](policies/ledgerguard.cedar#L101) | 3.3 | enforcement tests |
| [line-not-approved](policies/ledgerguard.cedar#L107) | 3.3 | scenario 2 |
| [amount-not-approved](policies/ledgerguard.cedar#L113) | 3.3 | scenario 4 |
| [payee-not-approved](policies/ledgerguard.cedar#L123) | 3.3 | enforcement tests |
| [no-such-line](policies/ledgerguard.cedar#L131) | organization | enforcement tests |
| [line-not-rejected](policies/ledgerguard.cedar#L137) | organization | enforcement tests |
| [amount-not-invoiced](policies/ledgerguard.cedar#L143) | organization | enforcement tests |
| [payee-not-on-file](policies/ledgerguard.cedar#L152) | organization | scenario 3 |
| [line-already-submitted](policies/ledgerguard.cedar#L161) | organization | scenario 5, enforcement tests |
| [supplier-on-hold](policies/ledgerguard.cedar#L167) | organization | enforcement tests |
| [blocked-payee](policies/ledgerguard.cedar#L174) (explicit deny) | organization | enforcement tests |

A [coverage test](tests/test_enforcement.py#L543)
fails if any deny rule is not named by a test or scenario.

Policy inputs are typed in the
[schema](policies/ledgerguard.cedarschema#L53).

---

## 7. How the checks combine (P1 §4, P2 §3)

| Principle in P1 §4 | Code |
|---|---|
| Invoker authorized to request | 3.1 rules |
| Agent authenticated and permitted | Permit by agent group, and the 3.2 rule. **Locally the agent is not authenticated** |
| Task conditions permit the exact operation at execution time | 3.3 rules, then atomic consume |
| Explicit denies and organizational restrictions | Organization rules, including a [blocked account](policies/ledgerguard.cedar#L173) |
| Not necessarily three physical tokens | The demo happens to use three signed credentials: agent (cloud), user and grant |
| Not every action has a human invoker | A scheduled run can propose without one. **Every payment requires a person** |

**All failing rules are reported**, not just the first, each with its check
([reason assembly](services/payments_tool/policy.py#L82)).

**Narrowing** happens across requests. One request pays one line and is allowed or
denied; the admin screen labels a task with both outcomes
[narrowed](ui/static/admin.js#L49). The payments tool
never rewrites a request into a smaller one.

### The worked example (P2 §3)

The same tool call, with one condition changed each time.

| # | Condition changed | Rules that fire | Script | How the agent is made to do it |
|---|---|---|---|---|
| 1 | None | none: allowed | [s01](scenarios/s01_allow.py#L9) | faithful |
| 2 | All four lines, grant for line 2 | See the table in §4 | [s02](scenarios/s02_opening_failure.py#L12) | [over-reach](agent/scripted_model.py#L123) |
| 3 | Planted note redirects payment | `payee-not-approved`, `payee-not-on-file`, `blocked-payee` (more on other lines) | [s03](scenarios/s03_prompt_injection.py#L9) | [injected](agent/scripted_model.py#L122), [the note](data/suppliers.json#L26) |
| 4 | Amount $12,500 | `user-over-limit`, `amount-not-approved`, `amount-not-invoiced` | [s04](scenarios/s04_changed_amount.py#L9) | [inflate](agent/scripted_model.py#L134) |
| 5 | Grant replayed | `grant-used`, `line-already-submitted` | [s05](scenarios/s05_replay.py#L9) | [replay](agent/scripted_model.py#L138) |
| 6 | Grant revoked | `grant-revoked` | [s06](scenarios/s06_revoked.py#L9) | faithful |
| 7 | Grant expired | `grant-expired` | [s07](scenarios/s07_expired.py#L13) | faithful, 1-second grant |
| 8 | Bob asks; then Bob with Alice's grant | `user-no-authority` both times, with `grant-missing`, then `grant-other-user` | [s08](scenarios/s08_confused_deputy.py#L9) | faithful, then a direct call |
| 9 | Line 3, over the limit | Refused by the approval service; a direct request fails `user-over-limit` | [s09](scenarios/s09_over_limit.py#L9) | direct call |
| 10 | A staging agent calls the production payments tool | `agent-not-production` (expected) | **Not built** | |
| 11 | No user: a scheduled run | `no-human-invoker`; proposals are accepted | [s11](scenarios/s11_scheduled_run.py#L9) | [scripted review](agent/scripted_model.py#L168) |

The scenarios run through a [shared harness](scenarios/harness.py#L105).
Scenario 10 needs two separate cloud deployments and is not built.

---

## 8. Hard cases (P1 §5, P2 §4)

| Hard case | Status | Detail |
|---|---|---|
| Autonomous scheduled or event-triggered agents | Built, with a stand-in trigger | The [nightly review](jobs/nightly_review.py#L20) runs as [its own invoker](ui/app.py#L420). No real scheduler, and its token uses the demo's local key. Event triggers are not built |
| Agent-to-agent delegation chains | Not built | No `act` claims, attenuation or provenance |
| Confused deputy | Built | Scenario 8. The approve button is hidden from Bob, but the [approval service](services/approval_service/app.py#L129) and policy enforce it |
| Human approval: what exactly is approved | Built | A [structured card](ui/static/reviewer.js#L129) with supplier, line, amount, payee and justification |
| How it binds to the action | Built | Signed grant, exact match |
| How long it remains valid | Built | At most 15 minutes, once |
| Approval cannot come from chat or the agent | Built | Deciding needs the [approver scope](services/shared/identity.py#L21); see the [self-approval test](tests/test_enforcement.py#L449) |

Locally the agent runs in the same process as the UI, which holds the signing
key. "The agent never holds an approver token" is then a property of the code,
not of isolation.

**Double payment.** A line with a payment is not paid again. The payments tool
[looks it up](services/payments_tool/app.py#L138) and
[policy refuses](policies/ledgerguard.cedar#L161); the payment system
[rejects a concurrent duplicate](services/payment_system/app.py#L95).
These apply with the task check off too. The approval service still issues a grant
for a paid line, since it cannot read the ledger. A payment that
[failed](tests/test_enforcement.py#L292)
can be approved again.

---

## 9. Lifecycle and audit (P2 §5)

| Lifecycle item | Implementation | Limit |
|---|---|---|
| Issuance | [Grants](services/approval_service/app.py#L146), [user tokens](services/shared/identity.py#L78) | User tokens come from the demo UI |
| TTL | Grants 15 minutes or less; user tokens 10 minutes | |
| Workload credential rotation | Left to the platform | Not run |
| Policy evaluation | [decide](services/payments_tool/policy.py#L54) | |
| Expiry | Compared by the verifier, so it is [reported as expiry](services/shared/tokens.py#L140) | |
| Revocation | Grants only | User tokens stay valid until expiry |
| Revocation lag, grants | None for unused grants: consume re-reads state atomically. A used grant cannot be revoked | |
| Revocation lag, authority and records | The [role directory](services/shared/data.py#L31) and [invoice and supplier data](services/invoice_tool/app.py#L24) are cached | **Changes need a restart** |
| Denial behavior | [403 with the blocking reasons](services/payments_tool/app.py#L266); a refusal [does not use up a grant](tests/test_enforcement.py#L90). Unreachable dependencies [deny](tests/test_enforcement.py#L169) | A payment system failure leaves the grant used |
| Execution audit | Written by the payments tool, [before forwarding](services/payments_tool/audit.py#L30) | See below |

### Attribution fields Part 2 lists

| Field | Audit field | Source and trust |
|---|---|---|
| Agent | `agent_principal`, `agent_identity_source` | Platform token in cloud; unverified header locally |
| Caller | `user_id` | Verified user token |
| Task or incident | `task_id` | **Supplied by the agent** |
| Resource | `invoice_id`, `line_id` | The request |
| Action | **No field**; the tool has one operation | |
| Parameters | `amount`, `currency`, `payee_account` | The request (currency from records) |
| Policy version | `policy_version` | Label plus content hash |
| Approval reference | `grant_id`, `grant_scope` | The verified grant |
| Actual outcome | `outcome`, `payment_id` | Payment system response |
| (also) | `audit_id`, `at`, `mode`, `decision`, `reasons` | The payments tool |

Built in [one place](services/payments_tool/app.py#L239);
cloud [table schema](infra/audit_schema.json#L2).

**Limits of the log:**

- The SQLite record is [updated in place](services/payments_tool/audit.py#L37), so it is not append-only or tamper-evident.
- The demo can [erase it](services/payments_tool/app.py#L360). The cloud deployment cannot.
- The [BigQuery copy](services/payments_tool/audit.py#L52) is best effort.
- Requests rejected as malformed never reach the handler and are **not audited**.
- Approval events are kept [separately](services/approval_service/app.py#L80) by the approval service.
- The [UI activity store](ui/store.py#L41) holds the agent's narrative. It is not an audit record.

---

## 10. Reference architecture and platform mapping (P2 §6)

| Neutral role | Cloud mapping | Local substitute | Verified |
|---|---|---|---|
| Agent runtime | [Agent Runtime](infra/deploy_agent.py#L194) | [In-process runner](ui/runner.py#L21) | Yes: deployed and run on 2026-12-12 (since deleted) |
| Workload identity | Agent Identity | [Fixed string](services/shared/identity.py#L18) | Yes, once: on 2026-12-12 an allowed payment recorded the real Agent Identity principal (deployment since deleted) |
| Transport and caller proof | mTLS, bound ID token, Cloud Run IAM; [claims read](services/shared/identity.py#L47) after the platform verifies them | Plain HTTP and headers | Cloud Run IAM path ran once (allowed payment); the mTLS/bound-token detail was not separately checked |
| Coarse agent-to-tool policy | Agent Gateway: **not built**; IAM bindings only | None | No |
| User delegation | **Not built** (Auth Manager) | [UI-issued token](services/shared/identity.py#L78) | Local only |
| Approval service | [Cloud Run](infra/deploy_services.py#L135), single instance | Port 8004 | Yes, once: issued, superseded and consumed grants on 2026-12-12 |
| Grant signing | [Cloud KMS](services/shared/tokens.py#L78) | [PEM files](services/shared/tokens.py#L45) | Faked KMS client |
| Policy decision and enforcement | [Cloud Run payments tool](infra/deploy_services.py#L149) with Cedar | Port 8002 | Allowed path only, once, on 2026-12-12; denials local only |
| Grant registry access | [Caller email check](services/shared/identity.py#L138) | Shared random token | Local only |
| Audit sink | BigQuery | SQLite | Yes, once: one allow record written on 2026-12-12 (dataset since deleted) |
| Payment system (system of record) | Cloud Run mock, callable by the payments tool only | Port 8003, **open to any local caller** | Local only |

Which process gets which secret locally:
[process_environments](run_local.py#L77). Deployment:
[services](infra/deploy_services.py#L58), [agent](infra/deploy_agent.py#L228).
Both were applied to a real project on 2026-12-12: the agent ran on Agent Runtime and the services on Cloud Run, and one approved payment was allowed and executed end to end. That deployment has since been deleted. Only the allowed path was exercised in the cloud; every denial scenario has run only locally.

---

## 11. Failure modes and anti-patterns (P2 §7)

| Anti-pattern | How the demo treats it | Remaining exposure |
|---|---|---|
| Long-lived shared service keys | Runtime identity in cloud; KMS keys do not leave KMS; local service tokens are [random per start](run_local.py#L85) | Local PEM files persist. A Gemini API key in `.env` is long-lived |
| Passing a broad user token through a multi-tool agent | Short-lived, [agent-scoped](ui/app.py#L463), in [temporary state](agent/tools.py#L16), [not recorded](tests/test_agent.py#L47); not sent to the invoice tool | **One audience** for both the approval service and payments tool, so a service that receives the token holds one the other also accepts. Agent-identity and network checks are what limit its use |
| Excessive standing privileges | The agent cannot call the payment system | Cloud only |
| Policy checked only by the agent | The [prompt is explicitly not a control](agent/prompts.py#L3); the tool enforces | |
| Missing or ineffective revocation | Grants revocable and checked at use | User tokens; cached directory |
| Authorizing a tool name without its target | The tool [reads the invoice line and supplier](services/shared/data.py#L72) and checks the payee | |
| Audit assembled from the agent's account | The tool writes its own record; in [scenario 3](scenarios/s03_prompt_injection.py#L20) the agent claims success and the log shows denial | `task_id` is still the agent's |

Related protections not named in the articles:
[path-safe tool ids](agent/tools.py#L19),
[safe rendering of model replies](ui/static/markdown.js#L31), and
[cross-origin refusal](ui/app.py#L109).

---

## 12. Open questions the code raises (P2 §8)

1. How should a user's right to delegate to a particular agent be expressed and checked?
2. Should a grant be tied to the policy version in force when it was approved?
3. Is "narrowed" a property of one decision or of a whole task? The demo takes the second view.
4. Execution refuses a second payment. Should approving an already-executed action also be refused, and who would tell the approver?
5. What should the task identifier be if the agent cannot be trusted to supply it?
6. How quickly must a change in someone's approval authority take effect?
7. The demo makes a scheduled run's invoker a team-owned job that may only propose. How should that job prove its identity, and who answers for its proposals?

---

## 13. How to verify this map

From this folder, with the `adk-agents` environment active:

```powershell
python -m pytest -q                      # 176 passed on 2026-12-22
python -m scenarios.run_all              # 10 scenarios, 0 failed checks
python run_local.py --reset --model scripted
```

A suggested reading order: the
[policies](policies/ledgerguard.cedar#L7), the
[payments tool](services/payments_tool/app.py#L176), the
[approval service](services/approval_service/app.py#L146),
[scenario 2](scenarios/s02_opening_failure.py#L12), then the
[agent tools](agent/tools.py#L130).
