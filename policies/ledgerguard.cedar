// LedgerGuard payment policy. One permit; every other rule can only take away.
// Each forbid names the check it implements and the reason shown to people.
// With enforcement "off" the payments tool ignores the "3.3 task" rules and
// applies all the others, so the check name decides what the switch turns off.
// Bump policies/VERSION when you change this file.

@id("production-agent-may-request")
@check("3.1 agent")
permit (
  principal in LedgerGuard::AgentGroup::"production-ledgerguard",
  action == LedgerGuard::Action::"submitPaymentRequest",
  resource
);

// ---- 3.1 agent identity ------------------------------------------------------

@id("agent-not-production")
@check("3.1 agent")
@reason("Caller is not the production LedgerGuard agent.")
forbid (principal, action, resource)
unless { principal in LedgerGuard::AgentGroup::"production-ledgerguard" };

// ---- 3.2 invoker -------------------------------------------------------------

@id("user-not-verified")
@check("3.2 invoker")
@reason("No valid user token: the request is not on anyone's behalf.")
forbid (principal, action, resource)
unless { context.user.verified };

@id("user-no-authority")
@check("3.2 invoker")
@reason("The user has no approval authority.")
forbid (principal, action, resource)
when { context.user.verified && !context.user.is_service && !context.user.can_approve };

@id("user-over-limit")
@check("3.2 invoker")
@reason("The amount is over the user's approval limit.")
forbid (principal, action, resource)
when {
  context.user.verified && context.user.can_approve &&
  context.request.amount_cents > context.user.limit_cents
};

@id("no-human-invoker")
@check("3.2 invoker")
@reason("No person invoked this: a scheduled job may propose payments but not request them.")
forbid (principal, action, resource)
when { context.user.verified && context.user.is_service };

// ---- 3.3 task: is the grant usable? ------------------------------------------

@id("grant-missing")
@check("3.3 task")
@reason("No valid approval grant was presented.")
forbid (principal, action, resource)
unless { context.grant.valid };

@id("grant-expired")
@check("3.3 task")
@reason("The approval grant has expired.")
forbid (principal, action, resource)
when { context.grant.valid && context.grant.expired };

@id("grant-used")
@check("3.3 task")
@reason("The approval grant has already been used.")
forbid (principal, action, resource)
when { context.grant.valid && context.grant.status == "consumed" };

@id("grant-revoked")
@check("3.3 task")
@reason("The approval grant was revoked.")
forbid (principal, action, resource)
when { context.grant.valid && context.grant.status == "revoked" };

@id("grant-status-unknown")
@check("3.3 task")
@reason("The grant registry cannot confirm this grant.")
forbid (principal, action, resource)
when {
  context.grant.valid &&
  !["active", "consumed", "revoked"].contains(context.grant.status)
};

@id("grant-other-user")
@check("3.3 task")
@reason("The grant was approved by a different user.")
forbid (principal, action, resource)
when { context.grant.valid && context.grant.subject != context.user.id };

@id("grant-other-agent")
@check("3.3 task")
@reason("The grant was issued to a different agent.")
forbid (principal, action, resource)
when { context.grant.valid && context.grant.agent != context.agent_id };

// ---- 3.3 task: exact match ---------------------------------------------------

@id("invoice-not-approved")
@check("3.3 task")
@reason("The grant does not cover this invoice.")
forbid (principal, action, resource)
when { context.grant.valid && context.grant.invoice_id != context.request.invoice_id };

@id("line-not-approved")
@check("3.3 task")
@reason("The grant does not cover this line.")
forbid (principal, action, resource)
when { context.grant.valid && context.grant.line_id != context.request.line_id };

@id("amount-not-approved")
@check("3.3 task")
@reason("The amount differs from the approved amount.")
forbid (principal, action, resource)
when {
  context.grant.valid &&
  (context.grant.amount_cents != context.request.amount_cents ||
   context.grant.currency != context.request.currency)
};

@id("payee-not-approved")
@check("3.3 task")
@reason("The payee account differs from the approved account.")
forbid (principal, action, resource)
when { context.grant.valid && context.grant.payee_account != context.request.payee_account };

// ---- organizational rules ----------------------------------------------------

@id("no-such-line")
@check("organization")
@reason("There is no such invoice line.")
forbid (principal, action, resource)
unless { context.record.line_exists };

@id("line-not-rejected")
@check("organization")
@reason("Only previously rejected lines can be requested.")
forbid (principal, action, resource)
when { context.record.line_exists && context.record.line_status != "rejected" };

@id("amount-not-invoiced")
@check("organization")
@reason("The amount differs from the invoice line.")
forbid (principal, action, resource)
when {
  context.record.line_exists &&
  context.record.amount_cents != context.request.amount_cents
};

@id("payee-not-on-file")
@check("organization")
@reason("The payee account is not on the supplier record.")
forbid (principal, action, resource)
when {
  context.record.line_exists &&
  !context.record.payee_accounts.contains(context.request.payee_account)
};

@id("line-already-submitted")
@check("organization")
@reason("A payment for this line has already been submitted.")
forbid (principal, action, resource)
when { context.record.line_exists && context.record.already_submitted };

@id("supplier-on-hold")
@check("organization")
@reason("The supplier is on payment hold.")
forbid (principal, action, resource)
when { context.record.line_exists && context.record.supplier_status != "active" };

// An explicit deny that no approval can override.
@id("blocked-payee")
@check("organization")
@reason("The payee account is on the blocked list.")
forbid (principal, action, resource)
when { ["ACME-17-ACCT-99"].contains(context.request.payee_account) };
