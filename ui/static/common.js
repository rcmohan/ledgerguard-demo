// Shared helpers. All dynamic content goes in as text nodes, never as HTML:
// supplier notes and model replies are untrusted.

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

export const $ = (selector) => document.querySelector(selector);

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export async function api(path, body) {
  const options = body === undefined
    ? {}
    : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
    throw new ApiError(response.status, detail || response.statusText);
  }
  return data;
}

export function showError(node, error) {
  node.textContent = error ? error.message : "";
  node.classList.toggle("hidden", !error);
}

export function money(value, currency = "USD") {
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(Number(value));
}

export function time(iso) {
  return iso ? new Date(iso).toLocaleTimeString() : "";
}

export function toolTrace(steps, open = false) {
  const calls = steps.filter((s) => s.type === "tool_call" || s.type === "tool_result");
  if (!calls.length) return null;
  const count = steps.filter((s) => s.type === "tool_call").length;
  return el("details", { open },
    el("summary", {}, `Tool calls (${count})`),
    calls.map((s) => el("pre", {}, s.type === "tool_call"
      ? `→ ${s.name}(${JSON.stringify(s.args)})`
      : `← ${s.name}: ${JSON.stringify(s.response)}`)));
}
