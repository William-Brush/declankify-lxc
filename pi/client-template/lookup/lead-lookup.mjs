// lead-lookup: ask Lofty, read-only and without a model, whether a memo's lead name will be accepted at Send.
//
//   node lead-lookup.mjs <memo-id>        (run in the agent container: see lookup-batch.sh; Node 22+, no dependencies)
//
// Reads the lead's name from /out/<memo-id>/payload.json (the runner wrote it), makes ONE `search_leads` call with
// filters.key = "<firstname> <lastname>" (the same search the apply step makes), and prints one JSON line:
//   {"status": "matched" | "not_found" | "several" | "unavailable", "searched": {"firstname", "lastname"}, "n": <leads returned>}
// Nothing else leaves this script: no lead ids, no other lead's name, no phone or email. It never writes to Lofty and it never
// takes a tool name from outside (TOOL is a constant). Decision D13.
//
// "matched" means exactly what the Send-time guard means: the guard's own `consider` is run on the search result, with the
// same config shape the runner gives the guard, and the answer is whether it pinned a lead (exactly ONE lead in the whole result,
// same first name, same last name unless none was given). It is a hint for the client, never a lock: the guard decides again at Send.
//
// Lofty's MCP server is reached over Streamable HTTP with a small client written here (Pi has no command to call a tool without
// a model, and its own client is not importable): initialize, notifications/initialized, one tools/call. Replies may be JSON or an
// SSE stream; both are read. URL and headers come from ~/.pi/agent/mcp.json (server "lofty"), the same file Pi reads.
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { consider } from "../extensions/lofty-guard.js";

export const TOOL = "search_leads";
const GUARD_TOOL_NAME = "mcp__lofty__" + TOOL;         // the name the guard recognises
const PROTOCOL = "2025-06-18";
const NAME_MAX = 30;                                   // what Lofty keeps of a name; payload.py NAME_MAX
const DEADLINE_MS = 8000;
const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$/;       // the same rule as review.py, run_memos.py and lookup-batch.sh
const CONTROL = new RegExp("[\\u0000-\\u001f\\u007f-\\u009f\\u2028\\u2029]");   // control characters and line separators

export class LookupError extends Error {}

// ---- the server (mcp.json) ------------------------------------------------------------------------------------------
export function readServer(path) {
  let raw;
  try {
    raw = JSON.parse(readFileSync(path, "utf8"))?.mcpServers?.lofty;
  } catch {
    throw new LookupError("mcp.json unreadable");
  }
  if (!raw || typeof raw.url !== "string") throw new LookupError("no lofty server in mcp.json");
  let url;
  try {
    url = new URL(raw.url);
  } catch {
    throw new LookupError("bad url");
  }
  if (url.protocol !== "https:") throw new LookupError("lofty url must be https");
  const headers = {};
  for (const [k, v] of Object.entries(raw.headers && typeof raw.headers === "object" ? raw.headers : {})) {
    if (typeof v === "string" && /^[A-Za-z0-9-]+$/.test(k)) headers[k] = v;
  }
  return { url: url.href, headers };
}

// ---- reading one reply: JSON, a batch, or an SSE stream -------------------------------------------------------------------
export function messagesIn(text, contentType) {
  const out = [];
  const push = (v) => (Array.isArray(v) ? v : [v]).forEach((m) => m && typeof m === "object" && out.push(m));
  if (/text\/event-stream/i.test(contentType || "")) {
    for (const ev of text.split(/\r?\n\r?\n/)) {
      const data = ev.split(/\r?\n/).filter((l) => l.startsWith("data:")).map((l) => l.slice(5).replace(/^ /, "")).join("\n");
      if (!data.trim()) continue;
      try {
        push(JSON.parse(data));
      } catch { /* a keep-alive or comment */ }
    }
  } else {
    try {
      push(JSON.parse(text));
    } catch {
      throw new LookupError("reply is not JSON");
    }
  }
  return out;
}

// ---- a minimal MCP client ---------------------------------------------------------------------------------------------------
export class McpClient {
  constructor(server, { fetchFn = fetch, deadlineMs = DEADLINE_MS } = {}) {
    this.server = server;
    this.fetch = fetchFn;
    this.ac = new AbortController();
    this.timer = setTimeout(() => this.ac.abort(), deadlineMs);
    this.sessionId = null;
    this.protocol = PROTOCOL;
    this.nextId = 1;
    this.seen = {};                                    // what the server did, for the spike: booleans and names only
  }

  close() {
    clearTimeout(this.timer);
  }

  headers() {
    const h = { ...this.server.headers, "Content-Type": "application/json", Accept: "application/json, text/event-stream" };
    if (this.sessionId) h["Mcp-Session-Id"] = this.sessionId;
    if (this.initialised) h["MCP-Protocol-Version"] = this.protocol;
    return h;
  }

  async post(body) {
    let res;
    try {
      res = await this.fetch(this.server.url, { method: "POST", headers: this.headers(), body: JSON.stringify(body), signal: this.ac.signal, redirect: "error" });
    } catch {
      throw new LookupError("request failed or timed out");
    }
    const sid = res.headers.get("mcp-session-id");
    if (sid) this.sessionId = sid;
    return res;
  }

  async request(method, params) {
    const id = this.nextId++;
    const res = await this.post({ jsonrpc: "2.0", id, method, params });
    this.seen[method] = { status: res.status, type: (res.headers.get("content-type") || "").split(";")[0] };
    if (!res.ok) throw new LookupError(`${method}: HTTP ${res.status}`);
    let text;
    try {
      text = await res.text();
    } catch {
      throw new LookupError("reply cut off or timed out");
    }
    const msg = messagesIn(text, res.headers.get("content-type")).find((m) => m.id === id && ("result" in m || "error" in m));
    if (!msg) throw new LookupError(`${method}: no answer`);
    if (msg.error) throw new LookupError(`${method}: server error`);
    return msg.result;
  }

  async initialize() {
    const r = await this.request("initialize", { protocolVersion: PROTOCOL, capabilities: {}, clientInfo: { name: "declankify-lead-lookup", version: "1" } });
    if (typeof r?.protocolVersion === "string") this.protocol = r.protocolVersion;
    this.initialised = true;
    const res = await this.post({ jsonrpc: "2.0", method: "notifications/initialized" });
    this.seen.initialized = { status: res.status };
    if (res.status !== 202 && res.status !== 200) throw new LookupError(`notifications/initialized: HTTP ${res.status}`);
    await res.text().catch(() => "");
  }

  async listTools() {
    return this.request("tools/list", {});
  }

  // The only tool this script can ever call is the constant TOOL.
  async searchLeads(key) {
    return this.request("tools/call", { name: TOOL, arguments: { filters: { key } } });
  }
}

// ---- deciding ---------------------------------------------------------------------------------------------------------------
export function nameFrom(payload) {
  const lead = payload && typeof payload === "object" ? payload.lead : null;
  const one = (v) => (typeof v === "string" ? v.trim() : "");
  const firstname = one(lead?.firstname);
  const lastname = one(lead?.lastname);
  for (const v of [firstname, lastname]) {
    if (v.length > NAME_MAX || CONTROL.test(v)) throw new LookupError("name not searchable");   // fail, never clean: the guard compares the raw text
  }
  if (!firstname) throw new LookupError("no first name");
  return { firstname, lastname };
}

function leadsIn(result) {
  if (Array.isArray(result?.structuredContent?.leads)) return result.structuredContent.leads;
  try {
    const text = (Array.isArray(result?.content) ? result.content : []).filter((b) => b && b.type === "text").map((b) => b.text).join("");
    const leads = JSON.parse(text)?.leads;
    return Array.isArray(leads) ? leads : null;
  } catch {
    return null;
  }
}

// result: the tools/call result. Returns {status, n}; "matched" only if the guard's own rule pins a lead.
export function classify(result, name) {
  if (!result || result.isError) return { status: "unavailable", n: 0 };
  const leads = leadsIn(result);
  if (!leads) return { status: "unavailable", n: 0 };
  const state = { writes: 0, pinned: null };
  const cfg = { allowedLeadIds: [], leadName: { firstname: name.firstname, lastname: name.lastname || null } };
  const key = [name.firstname, name.lastname].filter(Boolean).join(" ");
  consider(GUARD_TOOL_NAME, { filters: { key } }, result.content, result.structuredContent, false, cfg, state);
  if (state.pinned) return { status: "matched", n: leads.length };
  if (leads.length === 1) {
    // The guard also refuses a single lead whose id is missing or cannot be held exactly. Do not call that "no such lead".
    const id = leads[0]?.leadId ?? leads[0]?.id;
    const idOk = (typeof id === "string" || typeof id === "number") && String(id).trim() !== "" && !(typeof id === "number" && !Number.isSafeInteger(id));
    if (!idOk) return { status: "unavailable", n: 1 };
  }
  return { status: leads.length > 1 ? "several" : "not_found", n: leads.length };
}

export async function lookup({ payload, server, fetchFn, deadlineMs }) {
  let name;
  try {
    name = nameFrom(payload);
  } catch {
    return { status: "unavailable", searched: null, n: 0 };
  }
  const client = new McpClient(server, { fetchFn, deadlineMs });
  try {
    await client.initialize();
    const result = await client.searchLeads([name.firstname, name.lastname].filter(Boolean).join(" "));
    return { ...classify(result, name), searched: name };
  } catch {
    return { status: "unavailable", searched: name, n: 0 };
  } finally {
    client.close();
  }
}

// ---- command line -----------------------------------------------------------------------------------------------------------
async function main(argv) {
  const memoId = argv[2];
  const out = (o) => console.log(JSON.stringify(o));
  if (!SAFE_ID.test(memoId || "")) return out({ status: "unavailable", searched: null, n: 0 });
  let payload, server;
  try {
    payload = JSON.parse(readFileSync(join(process.env.LOOKUP_OUT_DIR || "/out", memoId, "payload.json"), "utf8"));
    server = readServer(process.env.LOOKUP_MCP_CONFIG || join(process.env.HOME || homedir(), ".pi", "agent", "mcp.json"));
  } catch {
    return out({ status: "unavailable", searched: null, n: 0 });
  }
  out(await lookup({ payload, server }));
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  main(process.argv).catch(() => console.log(JSON.stringify({ status: "unavailable", searched: null, n: 0 }))).finally(() => process.exit(0));
}
