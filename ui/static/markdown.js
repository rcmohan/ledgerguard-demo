// A small Markdown renderer for agent replies.
//
// A reply is untrusted (it can repeat text from a supplier note), so this builds
// DOM elements and text nodes only: raw HTML shows as text, and links and images
// are never made clickable or loaded.

import { el } from "/static/common.js";

const MAX_DEPTH = 8;

const FENCE = /^\s*(`{3,}|~{3,})/;
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$/;
const RULE = /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/;
const QUOTE = /^\s{0,3}>\s?/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_DIVIDER = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;

// Order matters: at the same position the first alternative wins.
const INLINE = [
  /\\(?<escaped>[\\`*_{}[\]()#+\-.!|~>])/,
  /(?<ticks>`+)(?<code>[\s\S]*?[^`])\k<ticks>(?!`)/,
  /!?\[(?<label>[^\]\n]*)\]\((?<url>[^()\s]*)\)/,
  /\*\*\*(?=\S)(?<both>[\s\S]*?\S)\*\*\*/,
  /\*\*(?=\S)(?<bold>[\s\S]*?\S)\*\*/,
  /(?<!\w)__(?=\S)(?<bold2>[\s\S]*?\S)__(?!\w)/,
  /\*(?=[^\s*])(?<italic>[\s\S]*?[^\s*])\*(?!\*)/,
  /(?<!\w)_(?=[^\s_])(?<italic2>[\s\S]*?[^\s_])_(?!\w)/,
  /~~(?=\S)(?<struck>[\s\S]*?\S)~~/,
].map((r) => r.source).join("|");

export function markdown(source) {
  return el("div", { class: "markdown" }, blocks(String(source).replace(/\r\n?/g, "\n").split("\n"), 0));
}

function inline(text, depth = 0) {
  if (depth > MAX_DEPTH) return [text];
  const pattern = new RegExp(INLINE, "g");
  const nodes = [];
  let end = 0;
  for (let match; (match = pattern.exec(text)); ) {
    if (match.index > end) nodes.push(text.slice(end, match.index));
    end = pattern.lastIndex;
    const g = match.groups;
    const inner = (value) => inline(value, depth + 1);
    if (g.escaped !== undefined) nodes.push(g.escaped);
    else if (g.code !== undefined) nodes.push(el("code", {}, g.code.replace(/^ (.*) $/, "$1")));
    else if (g.url !== undefined) {
      // Show where a link points instead of letting anyone click it.
      nodes.push(...inner(g.label), g.url && g.url !== g.label ? ` (${g.url})` : "");
    } else if (g.both !== undefined) nodes.push(el("strong", {}, el("em", {}, inner(g.both))));
    else if (g.bold ?? g.bold2) nodes.push(el("strong", {}, inner(g.bold ?? g.bold2)));
    else if (g.italic ?? g.italic2) nodes.push(el("em", {}, inner(g.italic ?? g.italic2)));
    else nodes.push(el("del", {}, inner(g.struck)));
  }
  if (end < text.length) nodes.push(text.slice(end));
  return nodes;
}

// Text lines, with the line breaks kept.
function lines(rows) {
  return inline(rows.map((row) => row.trim()).join("\n")).flatMap(breakLines);
}

function breakLines(node) {
  if (typeof node !== "string") {
    node.replaceChildren(...[...node.childNodes].flatMap((child) =>
      child.nodeType === Node.TEXT_NODE ? breakLines(child.data) : breakLines(child)));
    return [node];
  }
  return node.split("\n").flatMap((part, i) => (i ? [el("br"), part] : [part]));
}

function startsBlock(rows, i) {
  const row = rows[i];
  return FENCE.test(row) || HEADING.test(row) || RULE.test(row) || QUOTE.test(row)
    || ITEM.test(row) || isTable(rows, i);
}

function isTable(rows, i) {
  return rows[i].includes("|") && i + 1 < rows.length
    && rows[i + 1].includes("|") && TABLE_DIVIDER.test(rows[i + 1]);
}

function blocks(rows, depth) {
  if (depth > MAX_DEPTH) return [el("p", {}, rows.join("\n"))];
  const nodes = [];
  let i = 0;
  while (i < rows.length) {
    const row = rows[i];
    let match;
    if (!row.trim()) {
      i += 1;
    } else if ((match = row.match(FENCE))) {
      const body = [];
      for (i += 1; i < rows.length && !rows[i].trim().startsWith(match[1]); i += 1) body.push(rows[i]);
      i += 1;
      nodes.push(el("pre", {}, el("code", {}, body.join("\n"))));
    } else if ((match = row.match(HEADING))) {
      nodes.push(el(`h${Math.min(match[1].length + 2, 6)}`, {}, inline(match[2])));
      i += 1;
    } else if (RULE.test(row)) {
      nodes.push(el("hr"));
      i += 1;
    } else if (QUOTE.test(row)) {
      const body = [];
      for (; i < rows.length && QUOTE.test(rows[i]); i += 1) body.push(rows[i].replace(QUOTE, ""));
      nodes.push(el("blockquote", {}, blocks(body, depth + 1)));
    } else if (ITEM.test(row)) {
      const [node, next] = list(rows, i, depth);
      nodes.push(node);
      i = next;
    } else if (isTable(rows, i)) {
      const [node, next] = table(rows, i);
      nodes.push(node);
      i = next;
    } else {
      const body = [row];
      for (i += 1; i < rows.length && rows[i].trim() && !startsBlock(rows, i); i += 1) body.push(rows[i]);
      nodes.push(el("p", {}, lines(body)));
    }
  }
  return nodes;
}

const indentOf = (row) => row.length - row.trimStart().length;

// One list: items at the same indentation and of the same kind. Anything
// indented further belongs to the item above it.
function list(rows, start, depth) {
  const first = rows[start].match(ITEM);
  const base = first[1].length;
  const ordered = /\d/.test(first[2]);
  const items = [];
  let i = start;
  while (i < rows.length) {
    const match = rows[i].match(ITEM);
    if (!match || match[1].length > base + 1 || match[1].length < base
        || /\d/.test(match[2]) !== ordered || RULE.test(rows[i])) break;
    const own = [match[3]];
    const nested = [];
    for (i += 1; i < rows.length; i += 1) {
      const row = rows[i];
      if (!row.trim()) {
        // A blank line stays in the item only if indented content follows.
        const next = rows.slice(i + 1).find((r) => r.trim());
        if (next === undefined || indentOf(next) <= base + 1) break;
        nested.push("");
      } else if (indentOf(row) > base + 1) nested.push(row);
      else if (startsBlock(rows, i)) break;
      else if (nested.length) nested.push(row);
      else own.push(row);
    }
    const margin = Math.min(...nested.filter((r) => r.trim()).map(indentOf));
    items.push(el("li", {}, lines(own), blocks(nested.map((r) => r.slice(margin)), depth + 1)));
    // Blank lines between items do not end the list.
    let next = i;
    while (next < rows.length && !rows[next].trim()) next += 1;
    const sibling = rows[next]?.match(ITEM);
    if (sibling && sibling[1].length >= base && sibling[1].length <= base + 1
        && /\d/.test(sibling[2]) === ordered) i = next;
  }
  const number = ordered ? parseInt(first[2], 10) : 1;
  return [el(ordered ? "ol" : "ul", { start: number !== 1 ? number : undefined }, items), i];
}

function cells(row) {
  return row.trim().replace(/^\|/, "").replace(/(?<!\\)\|$/, "").split(/(?<!\\)\|/).map((c) => c.trim());
}

function table(rows, start) {
  const header = cells(rows[start]);
  const align = cells(rows[start + 1]).map((c) =>
    c.endsWith(":") ? (c.startsWith(":") ? "align-center" : "align-right") : undefined);
  const body = [];
  let i = start + 2;
  for (; i < rows.length && rows[i].trim() && rows[i].includes("|"); i += 1) body.push(cells(rows[i]));
  const line = (tag, values) => el("tr", {},
    header.map((_, c) => el(tag, { class: align[c] }, inline(values[c] ?? ""))));
  return [
    el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, line("th", header)),
      el("tbody", {}, body.map((values) => line("td", values))))),
    i,
  ];
}
