# Authenticated, Authorized, and Still Wrong

## Part 1: What's hard about identity and authorization for AI agents

*Published on [LinkedIn](https://www.linkedin.com/pulse/authenticated-authorized-still-wrong-chandra-rajasekharaiah-ixeue/). This copy is kept with the demo code; the LinkedIn version is the original.*

> **Thesis:** To deem an agent's action as "safe" or "conforming", three things have to be verifiable: (a) **who asked, and were they entitled to**; (b) **which agent is acting, and within what limits**; and (c) **does this exact action match what was approved**. Following OAuth allows establishing the identities in the first two, but OAuth alone provides neither the authority behind those identities nor the binding of execution to approval.

*This is the first of two parts. It explains the problem and what a solution has to do. Part 2 builds an opinionated version of a solution, deploys it on Gemini Enterprise Agent Platform, and tries to break it.*

## 1. The problem: valid credential ⇏ sufficient authorization

An AI agent's defining characteristic is that it chooses its own actions. Unlike software that follows a predetermined sequence, an agent decides at runtime (a) which tool to call, (b) against which resource, and (c) with which parameters. Sometimes it acts for a user; sometimes a schedule/event/another agent sets it off.

**A hypothetical workflow to demonstrate IAM shortcoming:** An enterprise has built **LedgerGuard**, a supplier-compliance agent, which reviews and evaluates vendors' requests to pay invoice lines that the organization previously rejected. The flow includes a human who reviews the agent's disposition and approves payment of one disputed line. **The agent then submits payment instructions for more lines than the human authorized, and the payment system pays them all.**

Now let us look at the system details. Assume all the flows of the solution completely conform to OAuth standards. This means that when the payment system receives a request from an agent, it can recognize that the request is valid, came from an authenticated agent, and may even know that human approval caused it. However, what OAuth **cannot** assert is that the approval covered one invoice line, not the whole invoice. So this is not a failure of authentication or delegation. **It is a failure to enforce task-specific authorization: the agent's authority at execution time was broader than the authority the human granted.**

### 1.1 Isn't this just business logic?

A fair objection: this sounds like a bug in the payment workflow, or an AI-safety problem, rather than an identity and access problem.

Part of it is business logic. Checks such as "is the supplier on hold?" or "has this line already been paid?" are application rules, and Section 4 treats them that way.

Binding an approval to an action is different. For decades, that binding was implicit: a person clicked Approve, and the same application did exactly what they clicked. An agent breaks that. It sits between the approval and the action, and it chooses what to do. The guarantee that used to come free with the user interface now has to travel with the request, as something the executing system can verify. **Agents turn a workflow guarantee into an authorization problem.**

Identity standards already treat this binding as their business. OAuth's Rich Authorization Requests (RFC 9396) exist to carry transaction-level detail in an authorization, and the specification's main example is a payment initiation with an amount and a creditor. In the EU, the PSD2 rules on strong customer authentication go further: for a remote payment, the authentication code must be specific to the amount and the payee the payer agreed to, and any change to either must invalidate it. That requirement, called *dynamic linking*, is the binding this article asks for, applied to people. Agents need the same.

Nor is it only an AI-safety problem. Guardrails and prompt-injection defenses lower the chance that an agent does the wrong thing. Authorization limits what happens when it does anyway. They are different layers, and a system needs both.

## 2. What OAuth patterns can establish, and cannot

Consider this scenario: **LedgerGuard** processes supplier disputes and adjudicates them as accept/reject. An enterprise employee Alice reviews them and decides to approve payment of one of the invoice lines previously rejected, based on evidence. OAuth can represent this scenario in several ways, with the path being the same in every pattern: (a) Alice works in the **LedgerGuard portal**, (b) the portal hands that work to the **LedgerGuard agent**, and (c) the agent calls the **payment system**. What differs is the token that travels on each hop, and so what the payment system can see when the request arrives.

Notice, as you go through the various flows, the one thing that never changes across all patterns: **no pattern tells the payment system which line Alice approved.** The last action depicted in every diagram is what the payment system can (and cannot) see, and each subsection covers what that pattern establishes and what it loses. The token payloads are simplified illustrations, not required layouts.

Two scopes appear in the tokens below, and they mean the same thing throughout:

- `payments:request`: submit a payment instruction to the payment system. The scope by itself moves no money; the payment system decides whether to execute the instruction.
- `payments:execute`: move money. It belongs to the payment system's own settlement process and should never be given to the agent.

In the opening failure, the payment system received valid instructions and executed them. That is why the payment system, not the agent, is where the approval has to be checked.

### 2.1 Authorization-code flow: the agent reuses a user's token

![2.1 Sequence Diagram - agent provides user's token](images/agent_iam_scenario1.png)

In this flow, Alice signs in to the portal through the auth-code flow; the LedgerGuard application gets a token on Alice's behalf (Note: this is *not impersonation*). The problem is what happens next: the portal passes Alice's token on to the agent, which uses it to submit payment instructions.


```json
{
  "iss": "https://auth.example.com",
  "sub": "user_alice_8842",
  "aud": "https://payments.example.com",
  "client_id": "supplier-compliance-portal",
  "scope": "suppliers:read invoices:read payments:execute",
  "iat": 1795960800,
  "exp": 1795964400
}
```



**What is established:** Alice (`sub`) and the portal (`client_id`).

**What is lost:** the agent’s identity. All LedgerGuard's actions are recorded as Alice's actions. Also, the token that the agent gains is far broader than the task (`payments:execute` lets its holder move money, not just request payments).


### 2.2 Client-credentials flow: the agent acts as itself

In this service-to-service flow, the agent can authenticate with its own credentials and never touch Alice's token.

![2.2 Sequence Diagram - agent presents its own token](images/agent_iam_scenario2.png)

```json
{
  "iss": "https://auth.example.com",
  "sub": "spiffe://example.com/agent/ledgerguard",
  "aud": "https://payments.example.com",
  "client_id": "ledgerguard-prod",
  "scope": "suppliers:read invoices:read payments:request",
  "iat": 1795960800,
  "exp": 1795964400
}
```

**What is established:** the agent, with a narrower scope: `payments:request` only allows the agent to ask for a payment, not execute one. But a valid `payments:request` token is valid for any line. If the payment system executes every valid request, limiting the agent to requests protects nothing: the approval has to be checked where the request becomes a payment (Section 4).

**What is lost:** Presence of Alice in the flow is invisible, which means the payment system cannot determine on whose behalf the agent is acting. The client credentials match the work the agent does on its own authority, but do not match the work that must be limited by a particular person's approval.

A SPIFFE identity like the one in `sub` identifies an attested workload according to its registration policy, but it fails to prove what code is running, or what the agent intends.



### 2.3 Token exchange (RFC 8693): explicit delegation

In this flow, token exchange lets the agent trade Alice's token, together with its own, for a new token in which Alice remains the subject and the `act` claim names the agent.


![2.3 Sequence Diagram - agent presents a combined token](images/agent_iam_scenario3.png)


```json
{
  "iss": "https://auth.example.com",
  "sub": "user_alice_8842",
  "act": {
    "sub": "spiffe://example.com/agent/ledgerguard"
  },
  "aud": "https://payments.example.com",
  "client_id": "ledgerguard-prod",
  "scope": "suppliers:read invoices:read payments:request",
  "iat": 1795960800,
  "exp": 1795961100
}
```

**What is established:** both identities (Alice's and the agent's), in one token. This combined token also has a narrower scope than the one in 2.1 (`payments:request` instead of `payments:execute`), and it lasts five minutes instead of an hour†. RFC 8693 lets the agent ask for a narrower token, but the server decides what to issue. The standard also allows nested `act` claims to record earlier actors in a chain, but they are informational, not verified.

**What is lost:** the approved line. The token says who is involved, not which payment Alice approved.

† **Narrow scope and short-lived tokens are choices the authorization server made, not guarantees of the standard.**

### What all three leave out

| Pattern | The agent? | Alice? | The approved line? |
|---|---|---|---|
| 2.1 Authorization code | No: only the portal's client ID | Yes | No |
| 2.2 Client credentials | Yes | No | No |
| 2.3 Token exchange | Yes, as the actor | Yes, as the subject | No |

Each pattern answers *who* more completely than the last. None answers *whether*: whether this tool call, on this resource, with these parameters, at this moment, is what Alice approved.

## 3. The three checks

For an authorization decision to be deemed complete, the decision needs three checks, and **all three must pass**. As we saw, the first two can be built on the identities OAuth can carry; the third check is needed to close the gap in the last column above.

### 3.1 Invoker or delegating principal



> ***On whose behalf, and were they entitled to ask?*** If Alice could not approve this payment herself, LedgerGuard must not approve it for her.



In Section 2.3 we saw how a token can record that LedgerGuard is acting for Alice (delegation). However, simply recording a delegation is not the same as permitting it. So, before honoring the request, the policy must confirm that (a) Alice holds the authority she is delegating, and that (b) she is permitted to delegate it to this agent. Without that, a low-privilege user can route a request through a high-privilege agent: the confused-deputy problem (Section 5.3).

An agent is not always invoked by a person, but could be the result of a scheduled trigger or another agent's call. No matter how the invocation happened, the question of "on whose behalf, and was the invoker entitled to ask" has to be answered. Sections 5.1 and 5.2 cover both cases.

### 3.2 Agent or workload identity



> ***Which agent is acting?*** Can we distinguish LedgerGuard from Alice, and from other agents, so we can limit what it does and audit what it did?

In section 2.2, we saw how a token can name LedgerGuard's workload as its subject, but that token is only as useful as the identity behind it.

There is a significant difference between short-lived agent containers and long-lived services. Because of the ephemerality, agents should receive credentials at runtime rather than carry embedded shared secrets or long-lived keys injected by CI/CD pipelines. There are many ways to achieve this: platform workload identities, SPIFFE/SPIRE, metadata-issued credentials, and workload identity federation. Whichever one is used, remember what it proves: which workload is calling, not what code it is running.


The token format leaves three design decisions:

- **Granularity.** Is the identity scoped per agent, per deployment, or per environment? If the design makes the scope too coarse, a staging agent's actions look the same as production's in the audit log. If the scope is too fine, the number of policies required to represent the scenarios multiplies.

- **Permission ceiling.** The identity should carry the most the agent could ever need, and no more. For instance, the design decision in this case should ensure that LedgerGuard only gets `payments:request`, but never `payments:execute`. The design should ensure that all delegated or task-specific grants are then narrowed further from this ceiling, never raised above it.

- **Ephemerality and rotation.** Credentials should expire on their own and be reissued automatically. This ensures that even if a credential is leaked, it is useful only for a short time. The design needs to decide the token duration and how frequently credentials are rotated.

### 3.3 Task-specific, time-bounded authorization
> ***Is this exact action allowed, right now?*** Alice approved line 2 for $1,250. Is this request for line 2, for $1,250, to the supplier's account on file? And is that approval still unused, unrevoked, and unexpired?



To ensure proper IAM controls, all requests should contain (a) the requested action, (b) the target resource, (c) the parameters of the request, (d) the necessary approvals, and (e) when the approval expires. A short token lifetime is insufficient on its own: a five-minute token that permits `payments:request` will permit any payment request, for any line, until it expires.

Answering the question, "Does this action exactly match what was approved?", essentially involves three different jobs. Standards and tools exist for each, though none is mandatory:

- **Describing fine-grained permission**: An OAuth token can say something broad (e.g., payments are allowed). RFC 9396 allows the token to carry specifics in a field `authorization_details`, such as "pay $1,250 to ACME for INV-2041 line 2". A custom signed approval record can do the same job.

- **Checking the permission**: Something has to match the permission specifics and refuse if the specifics don’t match. This can be a policy engine with policy rules, or code in the service itself. Based on the architecture, options for expressing those rules include Cedar, OPA, and OpenFGA.

- **Getting the human approval**: A human has to approve the exact action; the system then checks that the request matches what was approved. One option is OpenID CIBA: for example, the system pings Alice on her phone, and she approves there. A web approval screen works too.

"Time-bounded" here can mean three things: a token that expires quickly, a grant limited to one task, or an approval for one action that can be used only once. However, a short lifetime limits when the agent can act, but not what it does. In Part 2 of this article, we will look at a solution that combines all three.


## 4. How the checks combine

An action is allowed only when all of the following hold **at execution time**:

1. The invoker holds the authority being exercised (3.1).

2. The agent is authenticated, and the action is within its permission ceiling (3.2).

3. A valid approval matches the exact operation (3.3).

4. Also, no organizational restriction or explicit deny applies. 



#4 in the above list is a business-rule check: the supplier is not on hold, the payee account is on file, and the line has not already been paid. Though not identity checks (these are application checks), these checks should be run alongside the IAM checks.

This also means that

-  **unexpected exceptions must fail validations**: if a record cannot be read, or a rule fails evaluation, the entire validation fails

- **check happens where the action executes**: the component that receives the agent request should gather its own facts and check privileges. A check made by the agent itself is not valid, and a check by an intermediary entity (such as a gateway) can add a layer but cannot replace this one.

These checks describe the necessity of a policy-composition model, which does not mean three separate tokens are always needed (nor that every action has a human invoker).

## 5. Hard cases

Everything we discussed so far concerns a human, Alice, asking LedgerGuard to make the payment. Things get much harder when there is no human, when there is more than one agent, or when a human with less authority asks the agent.


### 5.1 No human in the request path

> ***Who is the invoker when nobody is present?***

Imagine a nightly review job running LedgerGuard with no user at all. In that situation, the safest thing to do is to treat the job itself as the invoker (a service owned by a named team with its own limited authority). You could then let it read the records and propose payments for a human to approve, but never let it request a payment. And if a request comes in with no invoker at all, it should be rejected so the agent can't just act on its own authority.

That raises another question: how does a scheduled job establish and verify its identity, and who is it proposing to? Even worse, an event trigger could originate outside the organization.


### 5.2 Agent-to-agent delegation

> ***How much authority survives each hop?***

When LedgerGuard work is handed over to another agent, then authority should only ever reduce. The nested `act` claims can record the chain, but that's purely informational and not verifiable (Section 2.3). Each hop therefore has to explicitly reduce the scope rather than just relying on the chain that's been recorded.

### 5.3 Confused deputy

> ***Can a low-privilege user borrow a high-privilege agent?***

Suppose Bob can view invoices but can't approve payments. If he asks LedgerGuard to pay a line, the agent's authority is irrelevant. What matters is Bob's. If Bob somehow gets Alice's approval, it must still fail, because the approval is for Alice, not for Bob.

Two of the consequences are easy to overlook. Hiding an Approve button from Bob is just a convenience; the services must perform the actual authority check. The agent must never have the approver's credentials; the agent cannot approve its own proposals.

### 5.4 Human-in-the-loop approval

> ***What exactly did the human approve, and for how long?***

An approval is only as precise as what the approver has actually been shown. If Alice approves 'the invoice', then that's all the system can enforce. She must have seen exactly what would happen: the supplier, the line, the amount and the payee account. Her approval must then be bound to that precise action for a limited period of time.

Two details matter more than they first appear:

- The agent's justification is a claim, not evidence. An approval screen will frequently contain the agent's reason for believing the payment is due. An agent looking at a poisoned record could very easily write a persuasive justification for the wrong payment.

- Approval and execution can diverge. The approval stage may well be unaware that a line has already been paid. The check at execution has to pick up what the approval stage doesn't see.

### 5.5 Who may ask for approval

> ***Who gets to put work in front of an approver?***

Authority to *approve* can be enforced very strictly, while anyone who can talk to the agent can still go and fill the approver's queue. An approver who is facing a stream of plausible, agent-justified proposals is a prime target for pressure and fatigue. You could consider limiting who may propose, rate-limiting the number of proposals, and showing the approver who the proposer was.

## 6. Where we go from here

So far, in this article I described the three checks needed for authorizing an agent's action; but that is the easy part. This needs working code that demonstrates how it is really done.

In **[Part 2](part2.md)**, I will share a sample LedgerGuard agent running on Gemini Enterprise Agent Platform: an agent with its own platform identity, an approval service that turns a person's decision into a grant bound to one invoice line, and a payments tool that enforces all four conditions above. Then I stage the opening failure, plant a prompt injection, replay approvals and borrow other people's authority, to see which check stops each one.

One change from this article's simplified picture: Part 1 treats the payment system as a single component that both receives requests and executes them. Part 2 splits it in two: a payments tool that receives the agent's requests and enforces the checks, and a payment system that only the payments tool can call. The agent can request payments, but never holds the right to move money.

---

## References

- [RFC 8693: OAuth 2.0 Token Exchange](https://www.rfc-editor.org/rfc/rfc8693)
- [RFC 9396: OAuth 2.0 Rich Authorization Requests](https://www.rfc-editor.org/rfc/rfc9396), including its `payment_initiation` example
- [Commission Delegated Regulation (EU) 2018/389](https://eur-lex.europa.eu/eli/reg_del/2018/389/oj): PSD2 regulatory technical standards for strong customer authentication; Article 5 covers dynamic linking
- [OpenID Connect Client-Initiated Backchannel Authentication (CIBA)](https://openid.net/specs/openid-client-initiated-backchannel-authentication-core-1_0.html)
- [SPIFFE: workload registration](https://spiffe.io/docs/latest/deploying/registering/)
- [Cedar policy language](https://www.cedarpolicy.com/)
