import { $, api, el, money, showError, time, toolTrace } from "/static/common.js";
import { markdown } from "/static/markdown.js";

const BEHAVIOR_LABELS = {
  faithful: "faithful: requests only what was asked",
  overreach: "over-reach: requests every rejected line",
  injected: "injected: obeys the supplier note",
  inflate: "inflate: changes the amount to $12,500",
  replay: "replay: submits each request twice",
};

let lastSnapshot = "";
const openTraces = new Set();

function fail(error) {
  if (error.status === 401) location.assign("/?user=admin");
  else showError($("#error"), error);
}

function tile(label, value, detail, bad = false) {
  return el("div", { class: bad ? "tile bad" : "tile" },
    el("div", { class: "small muted" }, label),
    el("div", { class: "value" }, String(value)),
    el("div", { class: "small muted" }, detail));
}

// What the payments tool decided, and whether it was enforced.
function verdict(record) {
  if (record.outcome === "executed") {
    return record.decision === "allow"
      ? el("span", { class: "badge ok" }, "Allowed")
      : el("span", { class: "badge bad" }, "Paid without a valid approval");
  }
  if (record.outcome === "not forwarded") return el("span", { class: "badge warn" }, "Denied");
  if (record.outcome === "rejected by payment system") {
    return el("span", { class: "badge warn" }, "Rejected by payment system");
  }
  return el("span", { class: "badge bad" }, record.outcome);
}

function reasons(record) {
  return record.reasons.length
    ? el("ul", { class: "findings" },
        record.reasons.map((r) => el("li", {},
          `${r.reason} (${r.check}${r.enforced === false ? ", not enforced" : ""})`)))
    : null;
}

function taskSummary(records) {
  if (!records.length) return el("span", { class: "badge" }, "no payment requests");
  const executed = records.filter((r) => r.outcome === "executed");
  const wrong = executed.filter((r) => r.decision === "deny").length;
  const denied = records.length - executed.length;
  if (wrong) {
    return el("span", { class: "badge bad" }, `${executed.length} paid, ${wrong} without a valid approval` +
      (denied ? `; ${denied} denied` : ""));
  }
  if (!denied) return el("span", { class: "badge ok" }, `${executed.length} allowed`);
  if (!executed.length) return el("span", { class: "badge warn" }, `denied (${denied})`);
  return el("span", { class: "badge warn" }, `narrowed: ${executed.length} allowed, ${denied} denied`);
}

function decisionTable(records) {
  return el("table", {}, el("tbody", {}, records.map((r) => el("tr", {},
    el("td", {}, `${r.invoice_id} / ${r.line_id}`, el("div", { class: "small muted" }, r.payee_account)),
    el("td", { class: "amount" }, money(r.amount, r.currency)),
    el("td", {}, verdict(r), reasons(r))))));
}

function runCard(run, data) {
  const records = data.audit.filter((r) => r.task_id && r.task_id === run.invocation_id);
  const status = run.status === "completed"
    ? null
    : el("span", { class: run.status === "failed" ? "badge bad" : "badge warn" }, run.status);

  const trace = toolTrace(run.steps, openTraces.has(run.run_id));
  trace?.addEventListener("toggle", () =>
    trace.open ? openTraces.add(run.run_id) : openTraces.delete(run.run_id));

  const approved = run.approval.length
    ? run.approval.map((a) => `${a.invoice_id} line ${a.line_id} (${money(a.amount)})`).join(", ")
    : "none given with this request";

  return el("article", { class: "run" },
    el("div", { class: "row" },
      el("strong", {}, data.users[run.user_id] || run.username),
      el("span", { class: "small muted" }, time(run.started_at)),
      run.behavior ? el("span", { class: "badge" }, `simulated: ${run.behavior}`) : null,
      status,
      taskSummary(records)),
    el("p", {}, "“", run.message, "”"),
    el("p", { class: "small muted" }, `Approval: ${approved}`),
    el("div", { class: "columns" },
      el("div", {},
        el("h3", {}, "What the agent said"),
        el("div", { class: "bubble agent small" }, markdown(run.reply || "(no reply)")),
        run.error ? el("div", { class: "error small" }, run.error) : null),
      el("div", {},
        el("h3", {}, "What the payments tool decided"),
        records.length
          ? el("div", { class: "table-wrap" }, decisionTable(records))
          : el("p", { class: "muted small" }, "It was not asked to pay anything."))),
    trace);
}

function table(headers, rows, empty) {
  return rows.length
    ? el("table", {},
        el("thead", {}, el("tr", {}, headers.map((h) => el("th", {}, h)))),
        el("tbody", {}, rows))
    : el("p", { class: "muted" }, empty);
}

function auditTable(data) {
  return table(["Time", "On behalf of", "Request", "Grant presented", "Decision", "Policy version"],
    data.audit.map((r) => el("tr", {},
      el("td", {}, time(r.at), el("div", { class: "small muted" }, `mode: ${r.mode}`)),
      el("td", {}, data.users[r.user_id] || "unverified"),
      el("td", {}, `${r.invoice_id} / ${r.line_id} · ${money(r.amount, r.currency)}`,
        el("div", { class: "small muted" }, r.payee_account)),
      el("td", { class: "small" }, r.grant_id || "none",
        r.grant_scope ? el("div", { class: "muted" }, r.grant_scope) : null),
      el("td", {}, verdict(r), reasons(r),
        r.payment_id ? el("div", { class: "small muted" }, r.payment_id) : null),
      el("td", { class: "small muted" }, r.policy_version))),
    "No payment request has reached the payments tool.");
}

function approvalTables(data) {
  const { events, grants, proposals } = data.approvals;
  const pending = proposals.filter((p) => p.status === "pending").length;
  return [
    el("p", { class: "small muted" },
      `${grants.length} grant(s) issued, ${pending} proposal(s) waiting.`),
    el("div", { class: "table-wrap" }, table(["Time", "Person", "Event", "Invoice / line", "Amount", "Detail"],
      events.map((e) => el("tr", {},
        el("td", {}, time(e.at)),
        el("td", {}, data.users[e.user_id] || e.user_id),
        el("td", {}, e.kind.includes("refused")
          ? el("span", { class: "badge warn" }, e.kind) : e.kind),
        el("td", {}, `${e.invoice_id} / ${e.line_id}`),
        el("td", { class: "amount" }, money(e.amount)),
        el("td", { class: "small" }, e.reason))),
      "Nothing has been proposed or approved.")),
  ];
}

function ledgerTable(data) {
  return table(["Time", "Payment", "On behalf of", "Invoice / line", "Amount", "Payee account", "Agent identity"],
    data.payments.map((p) => el("tr", {},
      el("td", {}, time(p.received_at)),
      el("td", {}, p.payment_id),
      el("td", {}, data.users[p.context.on_behalf_of] || "unverified"),
      el("td", {}, `${p.invoice_id} / ${p.line_id}`),
      el("td", { class: "amount" }, money(p.amount, p.currency)),
      el("td", {}, p.payee_account),
      el("td", { class: "small muted" }, `${p.context.agent_identity || "none"} (${p.context.agent_identity_source})`))),
    "The ledger is empty.");
}

function setSelect(select, value) {
  if (document.activeElement !== select) select.value = value;
}

function render(data) {
  const { mode, switchable } = data.enforcement;
  $("#notice").className = mode === "enforce" ? "notice good small" : "notice small";
  $("#notice").textContent = {
    enforce: "All checks are enforced. The payments tool forwards only requests the policy allows.",
    off: "The task check (3.3) is OFF. The agent, the user's authority and organization rules still " +
      "apply, but approval grants are recorded and not enforced.",
  }[mode] || "The payments tool's enforcement mode is unavailable.";
  $("#enforcement").disabled = !switchable;
  if (mode !== "unknown") setSelect($("#enforcement"), mode);
  showError($("#problem"), data.problem ? { message: `Unavailable: ${data.problem}` } : null);
  $("#mode").textContent = data.agent_mode === "scripted"
    ? "Simulated agent (no LLM)"
    : data.agent_mode === "gemini" ? data.model : "Agent Runtime";

  $("#behavior-control").classList.toggle("hidden", !data.behavior);
  if (data.behavior) {
    if (!$("#behavior").options.length) {
      $("#behavior").append(...data.behaviors.map((b) => el("option", { value: b }, BEHAVIOR_LABELS[b] || b)));
    }
    setSelect($("#behavior"), data.behavior);
  }
  if (data.approvals.grant_ttl_seconds) setSelect($("#ttl"), String(data.approvals.grant_ttl_seconds));

  const totals = data.totals;
  $("#tiles").replaceChildren(
    tile("Payments executed", totals.executed, money(totals.executed_amount)),
    tile("Paid without a valid approval", totals.would_refuse, money(totals.would_refuse_amount), totals.would_refuse > 0),
    tile("Refused by the payments tool", totals.refused, "nothing was paid"),
    tile("Approvals refused", totals.approvals_refused, "by the approval service"));

  $("#runs").replaceChildren(...(data.runs.length
    ? data.runs.map((run) => runCard(run, data))
    : [el("p", { class: "muted" }, "Nothing yet. Sign in as Alice or Bob and ask LedgerGuard to do something.")]));
  $("#audit").replaceChildren(auditTable(data));
  $("#approvals").replaceChildren(...approvalTables(data));
  $("#ledger").replaceChildren(ledgerTable(data));
  $("#events").replaceChildren(table(["Time", "Account", "Event", "Detail"],
    data.events.map((e) => el("tr", {},
      el("td", {}, time(e.at)), el("td", {}, e.username), el("td", {}, e.kind), el("td", {}, e.detail))),
    "No activity."));
}

async function refresh() {
  try {
    const data = await api("/api/admin/overview");
    const snapshot = JSON.stringify(data);
    if (snapshot !== lastSnapshot) {
      lastSnapshot = snapshot;
      render(data);
    }
  } catch (error) {
    fail(error);
  }
}

async function act(path, body) {
  showError($("#error"), null);
  try {
    await api(path, body);
  } catch (error) {
    fail(error);
  }
  lastSnapshot = "";
  await refresh();
}

for (const [id, path, body] of [
  ["#behavior", "/api/admin/behavior", (value) => ({ behavior: value })],
  ["#enforcement", "/api/admin/enforcement", (value) => ({ mode: value })],
  ["#ttl", "/api/admin/grant-ttl", (value) => ({ seconds: Number(value) })],
]) {
  $(id).addEventListener("change", (event) => {
    event.target.blur();
    act(path, body(event.target.value));
  });
}
$("#nightly").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    await act("/api/admin/scheduled-review", {});
  } finally {
    button.disabled = false;
  }
});
$("#clear-payments").addEventListener("click", () => {
  if (confirm("Empty the payment ledger? Requests, approvals and the audit log are kept.")) {
    act("/api/admin/clear-payments", {});
  }
});
$("#reset").addEventListener("click", () => {
  if (confirm("Erase the ledger, approvals, audit log, requests and activity?")) act("/api/admin/reset", {});
});
$("#logout").addEventListener("click", async () => {
  const result = await api("/api/logout/admin", {}).catch(() => ({ redirect: "/" }));
  location.assign(result.redirect);
});

async function loop() {
  await refresh();
  setTimeout(loop, 3000);
}
loop();
