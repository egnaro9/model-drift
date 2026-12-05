// Runs the dashboard's own <script> from dashboard/index.html under a minimal DOM
// stub and prints the rendered accuracy table as JSON rows. Used by
// tests/test_dashboard_agrees.py. Usage: node dashboard_rows.js <index.html> <data-dir> [metric]
"use strict";
const fs = require("fs");
const path = require("path");
const [, , HTML, DATA, METRIC] = process.argv;
const html = fs.readFileSync(HTML, "utf8");
const m = html.match(/<script>([\s\S]*?)<\/script>/);
if (!m) { console.error("no inline script in " + HTML); process.exit(3); }
const els = {};
function mk(id) {
  return els[id] || (els[id] = {
    id, innerHTML: "", textContent: "", hidden: false, value: "", dataset: {},
    classList: { toggle() {} }, addEventListener() {}, append() {}, replaceChildren() {},
    childNodes: [], style: {}, scrollIntoView() {},
  });
}
global.document = {
  getElementById: mk, querySelector: (s) => mk("q:" + s), querySelectorAll: () => [],
  createElement: () => mk("el" + Math.random()),
};
const store = METRIC ? { "md-metric": METRIC } : {};
global.localStorage = { getItem: (k) => (k in store ? store[k] : null), setItem() {} };
// Only same-origin relative files are served, from DATA. Every remote URL fails,
// so the test can never depend on the network.
global.fetch = async (u) => {
  const s = String(u);
  if (!s.startsWith("./")) return { ok: false };
  const f = path.join(DATA, s.slice(2));
  if (!fs.existsSync(f)) return { ok: false };
  const txt = fs.readFileSync(f, "utf8");
  return { ok: true, json: async () => JSON.parse(txt) };
};
const cell = (s) => s.replace(/<[^>]+>/g, " ").replace(/&amp;/g, "&").replace(/&lt;/g, "<")
  .replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/\s+/g, " ").trim();
eval(m[1]);
setTimeout(() => {
  const body = document.getElementById("tbody").innerHTML;
  const rows = body.split("<tr>").slice(1).map((r) =>
    r.split(/<\/td>/).slice(0, -1).map(cell));
  process.stdout.write(JSON.stringify(rows));
}, 200);
