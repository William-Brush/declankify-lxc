// lead-lookup: ask Lofty, read-only and without a model, whether a memo's lead name will be accepted at Send.
//
//   node lead-lookup.mjs <memo-id> [final]    (run in the agent container: see lookup-batch.sh; Node 22+, no dependencies)
//
// Reads the lead's name from /out/<memo-id>/payload.json (the runner wrote it; with the second argument `final`, from payload.apply.json,
// the reviewed payload a Send is about to apply, so a name the client fixed is the one searched), makes ONE `search_leads` call with
// filters.key = "<firstname> <lastname>" (the same search the apply step makes), and prints one JSON line:
//   {"status": "matched" | "not_found" | "several" | "unavailable", "searched": {"firstname", "lastname"}, "n": <leads returned>,
//    "named": <leads on the page with exactly the reviewed name>, "candidates": [{"id", "firstname", "lastname", "address"}, ...]}
//                                                                             (D14: matched and several only; `n` is Lofty's own total when it gives one)
// `candidates` are only leads whose name matches the reviewed name by the guard's own rule (nameMatches), at most 10. `address` is
// "street, city, state zip" from the lead's own record, or null when the lead has none. `id` is the lead's Lofty id as digits
// (the runner uses it only if the client picks that lead). Nothing else leaves this script: no phone, no email, no notes. It never writes
// to Lofty and it never takes a tool name from outside (TOOL is a constant). Decisions D13 and D14.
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
import { consider, nameMatches, leadIdOf } from "../extensions/lofty-guard.js";

export const TOOL = "search_leads";
const GUARD_TOOL_NAME = "mcp__lofty__" + TOOL;         // the name the guard recognises
const PROTOCOL = "2025-06-18";
const NAME_MAX = 30;                                   // what Lofty keeps of a name; payload.py NAME_MAX
const DEADLINE_MS = 8000;
const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$/;       // the same rule as review.py, run_memos.py and lookup-batch.sh
const CONTROL = new RegExp("[\\u0000-\\u001f\\u007f-\\u009f\\u2028\\u2029]");   // control characters and line separators
const CONTROL_ALL = new RegExp(CONTROL.source, "g");
const FORMAT_CHARS = /\p{Cf}/gu;                        // bidi overrides, zero-width characters: could make one lead's text look like another's
export const CANDIDATES_MAX = 10;                       // how many leads the page may be shown to choose from
const NAME_SHOWN_MAX = 60;                              // display text only: cut, never trusted
const ADDRESS_PART_MAX = 80;
const ID_DIGITS = /^[0-9]{1,16}$/;                      // Lofty lead ids are numbers; a safe integer has at most 16 digits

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

// ---- what the client may be shown to tell leads apart (D14) ---------------------------------------------------------------
const shown = (v, max) => (typeof v === "string" ? v.replace(FORMAT_CHARS, "").replace(CONTROL_ALL, " ").replace(/\s+/g, " ").trim().slice(0, max) : "");

// "street, city, state zip" from the lead's own record (top-level fields), or null when it has none. Display text only.
export function addressOf(lead) {
  const street = shown(lead?.streetAddress, ADDRESS_PART_MAX);
  const city = shown(lead?.city, ADDRESS_PART_MAX);
  const region = [shown(lead?.state, ADDRESS_PART_MAX), shown(lead?.zipCode, ADDRESS_PART_MAX)].filter(Boolean).join(" ");
  return [street, city, region].filter(Boolean).join(", ") || null;
}

// Up to CANDIDATES_MAX leads, each with a usable id (digits, a safe integer); a lead without one cannot be chosen, so it is left out.
export function candidatesOf(leads) {
  const out = [];
  for (const l of Array.isArray(leads) ? leads : []) {
    if (out.length >= CANDIDATES_MAX) break;
    const id = leadIdOf(l);
    if (id === null || !ID_DIGITS.test(id.trim())) continue;
    out.push({ id: id.trim(), firstname: shown(l?.firstName, NAME_SHOWN_MAX), lastname: shown(l?.lastName, NAME_SHOWN_MAX), address: addressOf(l) });
  }
  return out;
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

// {leads, total}: the page of leads and Lofty's own count of matches (_metadata.total) when it gives a whole number.
function parsed(result) {
  let body = result?.structuredContent;
  if (!body || !Array.isArray(body.leads)) {
    try {
      const text = (Array.isArray(result?.content) ? result.content : []).filter((b) => b && b.type === "text").map((b) => b.text).join("");
      body = JSON.parse(text);
    } catch {
      return null;
    }
  }
  if (!body || !Array.isArray(body.leads)) return null;
  const meta = body._metadata;
  if (meta && typeof meta === "object" && "total" in meta) {     // a total that is there but not a whole number: do not guess (the guard would refuse it too)
    if (!Number.isInteger(meta.total) || meta.total < 0) return null;
    return { leads: body.leads, total: meta.total };
  }
  return { leads: body.leads, total: null };
}

// result: the tools/call result. Returns {status, n, ...}; "matched" only if the guard's own rule pins a lead. `n` is the total number
// of leads Lofty says match (the page length when it gives no total). For matched and several, `candidates` are the leads on the page that
// carry exactly the reviewed name (never more than ten), and `named` is how many there were before the cap.
export function classify(result, name) {
  if (!result || result.isError) return { status: "unavailable", n: 0 };
  const p = parsed(result);
  if (!p) return { status: "unavailable", n: 0 };
  const { leads } = p;
  const n = p.total ?? leads.length;
  const state = { writes: 0, pinned: null };
  const cfg = { allowedLeadIds: [], leadName: { firstname: name.firstname, lastname: name.lastname || null } };
  const key = [name.firstname, name.lastname].filter(Boolean).join(" ");
  consider(GUARD_TOOL_NAME, { filters: { key } }, result.content, result.structuredContent, false, cfg, state);
  const same = leads.filter((l) => nameMatches(l, cfg.leadName));
  const withLeads = { n, named: same.length, candidates: candidatesOf(same) };
  if (state.pinned) return { status: "matched", ...withLeads };
  if (leads.length === 1 && n <= 1) {
    // The guard also refuses a single lead whose id is missing or cannot be held exactly. Do not call that "no such lead".
    if (leadIdOf(leads[0]) === null) return { status: "unavailable", n: 1 };
  }
  if (n > 1 || leads.length > 1) return { status: "several", ...withLeads };
  return { status: "not_found", n };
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
  if (argv[3] !== undefined && argv[3] !== "final") return out({ status: "unavailable", searched: null, n: 0 });
  const file = argv[3] === "final" ? "payload.apply.json" : "payload.json";   // a fixed choice of two files, never a path from outside
  let payload, server;
  try {
    payload = JSON.parse(readFileSync(join(process.env.LOOKUP_OUT_DIR || "/out", memoId, file), "utf8"));
    server = readServer(process.env.LOOKUP_MCP_CONFIG || join(process.env.HOME || homedir(), ".pi", "agent", "mcp.json"));
  } catch {
    return out({ status: "unavailable", searched: null, n: 0 });
  }
  out(await lookup({ payload, server }));
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  main(process.argv).catch(() => console.log(JSON.stringify({ status: "unavailable", searched: null, n: 0 }))).finally(() => process.exit(0));
}
