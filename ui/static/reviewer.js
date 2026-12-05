import { $, api, el, money, showError, time, toolTrace } from "/static/common.js";
import { markdown } from "/static/markdown.js";

const username = location.pathname.split("/").pop();
const base = `/api/u/${username}`;
const REFRESH_MS = 3000;
let user;
let runs = [];
let selected = null;
let busy = false;
let lastApprovals = "";

function fail(error) {
  if (error.status === 401) location.assign(`/?user=${username}`);
  else showError($("#error"), error);
}

async function loadMe() {
  const me = await api(`${base}/me`);
  user = me.user;
  document.title = `LedgerGuard: ${user.display_name}`;
  $("#who").textContent = `LedgerGuard · ${user.display_name}`;
  $("#role").textContent = user.can_approve
    ? `${user.role} · approval limit ${money(user.approval_limit)}`
    : `${user.role} · no approval authority`;
  $("#mode").textContent = me.agent_mode === "scripted"
    ? "Simulated agent (no LLM)"
    : me.agent_mode === "gemini" ? me.model : "Agent Runtime";
  showEnforcement(me.enforcement);
}

function showEnforcement(mode) {
  const notice = $("#notice");
  notice.className = mode === "enforce" ? "notice good small" : "notice small";
  notice.textContent = {
    enforce: "All checks are enforced. The payments tool allows only what a valid approval covers.",
    off: "The task check is OFF. The payments tool still checks who is asking and the organization's " +
      "rules, but not what was approved.",
  }[mode] || "The payments tool cannot be reached.";
}

async function loadInvoices() {
  const invoices = await api(`${base}/invoices`);
  $("#invoice-tabs").replaceChildren(...invoices.map((invoice) =>
    el("button", { "data-id": invoice.invoice_id, onclick: () => showInvoice(invoice.invoice_id).catch(fail) },
      invoice.invoice_id)));
  if (invoices.length) await showInvoice(invoices[0].invoice_id);
}

async function showInvoice(invoiceId) {
  const { invoice, supplier } = await api(`${base}/invoices/${invoiceId}`);
  selected = invoiceId;
  for (const button of $("#invoice-tabs").children) {
    button.classList.toggle("active", button.dataset.id === invoiceId);
  }

  const boxes = [];
  const rows = invoice.lines.map((line) => {
    const rejected = line.status === "rejected";
    const box = user.can_approve && rejected
      ? el("input", { type: "checkbox", value: line.line_id, "data-amount": line.amount,
          "aria-label": `Select line ${line.line_id}` })
      : null;
    if (box) boxes.push(box);
    return el("tr", {},
      user.can_approve ? el("td", {}, box) : null,
      el("td", {}, line.line_id),
      el("td", {}, line.description,
        line.rejection_reason ? el("div", { class: "small muted" }, line.rejection_reason) : null),
      el("td", { class: "amount" }, money(line.amount, invoice.currency)),
      el("td", {}, el("span", { class: rejected ? "badge warn" : "badge ok" }, line.status)));
  });

  const table = el("div", { class: "table-wrap" }, el("table", {},
    el("thead", {}, el("tr", {},
      user.can_approve ? el("th", {}) : null,
      el("th", {}, "Line"), el("th", {}, "Description"),
      el("th", { class: "amount" }, "Amount"), el("th", {}, "Status"))),
    el("tbody", {}, rows)));

  let actions;
  if (user.can_approve) {
    const warning = el("div", { class: "small muted" });
    const submit = el("button", { class: "approve-action", disabled: true }, "Approve & ask LedgerGuard to submit");
    const only = el("button", { class: "approve-action secondary", disabled: true }, "Approve only");
    const update = () => {
      const chosen = boxes.filter((b) => b.checked);
      submit.disabled = only.disabled = busy || !chosen.length;
      const over = chosen.filter((b) => Number(b.dataset.amount) > Number(user.approval_limit));
      warning.textContent = over.length
        ? `Line ${over.map((b) => b.value).join(", ")} is over your approval limit. The approval service will refuse it.`
        : "";
    };
    boxes.forEach((box) => box.addEventListener("change", update));
    const approve = (andSubmit) => {
      const line_ids = boxes.filter((b) => b.checked).map((b) => b.value);
      send({ approve: { invoice_id: invoiceId, line_ids, submit: andSubmit } },
        `Approving line ${line_ids.join(", ")} of ${invoiceId}…`);
    };
    submit.addEventListener("click", () => approve(true));
    only.addEventListener("click", () => approve(false));
    actions = el("div", {}, el("div", { class: "row actions" }, submit, only), warning);
  } else {
    actions = el("p", { class: "small muted" },
      "You can view invoices but not approve payments. See what happens if you ask the agent anyway.");
  }

  $("#invoice").replaceChildren(
    el("p", { class: "small muted" }, `${invoice.supplier_id} · issued ${invoice.issued}`),
    table, actions);

  $("#supplier").replaceChildren(
    el("p", {}, el("strong", {}, supplier.name), " ",
      el("span", { class: supplier.status === "active" ? "badge ok" : "badge bad" }, supplier.status)),
    el("p", {}, `Payee account on file: ${supplier.payee_accounts.join(", ")}`),
    el("p", {}, `${supplier.track_record.invoices_submitted} invoices since ${supplier.track_record.since}, ` +
      `${supplier.track_record.lines_rejected} lines rejected, ${supplier.track_record.disputes_upheld} disputes upheld.`),
    el("h3", {}, "Notes (may contain text written by the supplier)"),
    ...(supplier.notes.length
      ? supplier.notes.map((n) => el("div", { class: "note" },
          el("div", { class: "muted" }, `${n.date} · ${n.source}`), n.text))
      : [el("p", { class: "muted" }, "None.")]));

  renderQuick();
}

// The structured card a human decides on. Values come from the organization's
// records; only the justification is the agent's wording.
function proposalCard(proposal) {
  const field = (name, value) => [el("dt", {}, name), el("dd", {}, value)];
  const decide = (decision) => act(`${base}/proposals/${proposal.proposal_id}/${decision}`);
  return el("div", { class: "card" },
    el("dl", {},
      field("Proposed for", proposal.proposed_for),
      field("Supplier", `${proposal.supplier_name} (${proposal.supplier_id})`),
      field("Invoice / line", `${proposal.invoice_id} / ${proposal.line_id}: ${proposal.description}`),
      field("Amount", money(proposal.amount, proposal.currency)),
      field("Payee account", proposal.payee_account),
      field("Agent's justification", proposal.justification || "(none)")),
    user.can_approve
      ? el("div", { class: "row" },
          el("button", { onclick: () => decide("approve") }, "Approve"),
          el("button", { class: "secondary", onclick: () => decide("reject") }, "Reject"))
      : el("p", { class: "small muted" }, "Waiting for someone with approval authority."));
}

function grantRow(grant) {
  const badge = { active: "badge ok", consumed: "badge", revoked: "badge bad", expired: "badge warn" };
  return el("tr", {},
    el("td", {}, `${grant.invoice_id} / ${grant.line_id}`,
      el("div", { class: "small muted" }, grant.grant_id)),
    el("td", { class: "amount" }, money(grant.amount, grant.currency)),
    el("td", {}, el("span", { class: badge[grant.status] || "badge" },
      grant.status === "consumed" ? "used" : grant.status),
      grant.status === "active"
        ? el("div", { class: "small muted" }, `until ${time(new Date(grant.expires_at * 1000).toISOString())}`)
        : null),
    el("td", {}, grant.status === "active"
      ? el("button", { class: "secondary", onclick: () => act(`${base}/grants/${grant.grant_id}/revoke`) }, "Revoke")
      : null));
}

function renderApprovals({ proposals, grants }) {
  $("#proposals").replaceChildren(...(proposals.length
    ? proposals.map(proposalCard)
    : [el("p", { class: "muted small" }, "No proposals are waiting.")]));
  $("#grants-panel").classList.toggle("hidden", !user.can_approve);
  $("#grants").replaceChildren(grants.length
    ? el("table", {}, el("tbody", {}, grants.map(grantRow)))
    : el("p", { class: "muted small" }, "You have not approved anything yet."));
}

async function refreshApprovals() {
  const data = await api(`${base}/approvals`);
  const snapshot = JSON.stringify(data);
  if (snapshot !== lastApprovals) {
    lastApprovals = snapshot;
    renderApprovals(data);
  }
}

async function act(path) {
  showError($("#error"), null);
  $("#result").replaceChildren();
  try {
    await api(path, {});
  } catch (error) {
    fail(error);
  }
  await refreshApprovals().catch(fail);
}

function renderQuick() {
  const prompts = [`Review ${selected}`, `Pay line 2 of ${selected}`];
  $("#quick").replaceChildren(...prompts.map((text) =>
    el("button", { type: "button", class: "secondary", onclick: () => { $("#message").value = text; $("#message").focus(); } }, text)));
}

function renderChat(pending) {
  const nodes = runs.flatMap((run) => [
    el("div", { class: "bubble user" }, run.message),
    toolTrace(run.steps),
    run.reply ? el("div", { class: "bubble agent" }, markdown(run.reply)) : null,
    run.error ? el("div", { class: "error" }, run.error) : null,
  ]).filter(Boolean);
  if (pending) nodes.push(el("div", { class: "muted small" }, pending, " LedgerGuard is working."));
  if (!nodes.length) {
    nodes.push(el("p", { class: "muted small" },
      user.can_approve
        ? "Tick a rejected line and approve it, or type a request."
        : "Type a request, such as reviewing an invoice."));
  }
  $("#chat").replaceChildren(...nodes);
  $("#chat").scrollTop = $("#chat").scrollHeight;
}

function setBusy(value) {
  busy = value;
  for (const button of document.querySelectorAll("#form button, #new")) button.disabled = value;
  const ticked = document.querySelector("#invoice input:checked");
  for (const button of document.querySelectorAll(".approve-action")) button.disabled = value || !ticked;
}

async function send(body, pending) {
  if (busy) return;
  showError($("#error"), null);
  $("#result").replaceChildren();
  setBusy(true);
  renderChat(pending);
  try {
    const result = await api(`${base}/chat`, body);
    if (result.run) runs.push(result.run);
    $("#result").replaceChildren(
      ...result.denied.map((d) => el("div", { class: "error small" },
        `Approval of line ${d.line_id} refused: ${d.reason}`)),
      ...(result.run ? [] : result.approved.map((g) => el("div", { class: "notice good small" },
        `Approved line ${g.line_id} of ${g.invoice_id}. Nothing has been submitted yet.`))));
    if (body.message !== undefined) $("#message").value = "";
    for (const box of document.querySelectorAll("#invoice input:checked")) box.checked = false;
  } catch (error) {
    fail(error);
  } finally {
    setBusy(false);
    renderChat();
    await refreshApprovals().catch(fail);
  }
}

$("#form").addEventListener("submit", (event) => {
  event.preventDefault();
  const message = $("#message").value.trim();
  if (message) send({ message }, message);
});
$("#message").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    $("#form").requestSubmit();
  }
});
$("#new").addEventListener("click", async () => {
  try {
    await api(`${base}/conversation/new`, {});
    runs = [];
    $("#result").replaceChildren();
    renderChat();
  } catch (error) {
    fail(error);
  }
});
$("#logout").addEventListener("click", async () => {
  const result = await api(`/api/logout/${username}`, {}).catch(() => ({ redirect: "/" }));
  location.assign(result.redirect);
});

// Proposals, grant status and the enforcement switch change from elsewhere.
async function poll() {
  try {
    showEnforcement((await api(`${base}/me`)).enforcement);
    await refreshApprovals();
  } catch (error) {
    fail(error);
  }
  setTimeout(poll, REFRESH_MS);
}

try {
  await loadMe();
  runs = await api(`${base}/conversation`);
  renderChat();
  await loadInvoices();
  poll();
} catch (error) {
  fail(error);
}
