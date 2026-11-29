// lofty-guard: a hard gate between the model and the Lofty MCP tools. Loaded by Pi from
// ~/.pi/agent/extensions/ (agent home). It runs in Pi's process, not in the model, so a transcript that
// says "ignore your rules" cannot talk its way past it. Fail closed: no valid config, no tool calls.
//
// Config: ~/.pi/agent/lofty-guard.json (written by the runner or by hand, never by the model):
//   { "leadName": { "firstname": "Test", "lastname": "Testerson" },   // the name the client reviewed (pin mode, below)
//     "allowedLeadIds": [],                                             // optional fixed list; empty = pin mode
//     "expectLeadId": "1150334621352974",                               // optional, pin mode only: the lead the CLIENT chose among several with this name
//     "allowedWrites": { "manage_leads": ["update","update_property","add_note"], "manage_tasks": ["create"] },
//     "allowedFields": { "manage_leads.add_note": ["content","isPin"], "manage_tasks.create": ["type","content","leadId","endAt","assignedRole"], ... },
//     "readTools": ["search_leads","search_lead_activities","search_tasks"],
//     "maxWritesPerRun": 25 }
// A write is allowed only if its tool and action are listed, every lead id it names is the allowed one, and
// every key in its `fields` is in allowedFields["<tool>.<action>"] (so `update` can set a name or a phone but not
// tags, stage, owner or visibility). A tool.action with no field list is blocked.
//
// Which lead is "the allowed one":
//   - allowedLeadIds non-empty: a fixed list (the old mode).
//   - allowedLeadIds empty, PIN MODE (the default since 2026-11-28, D8): the one lead that a NAME search for the reviewed
//     name returns exactly once. A search_leads call with filters.key (never `ids`) whose result holds exactly one lead,
//     named like leadName (nameMatches: with one name only, that name as the first OR the last name), pins that lead for the rest of the run; the first pin stands. The search must be exactly {filters:{key}}: any
//     other argument (limit, cursor, sort, scope, ...) pins nothing (isNameSearch). Until then every write is blocked.
//     So the model cannot be talked, or mistaken, into writing to any other lead, and nobody maintains a list.
//     (A search and a write in the same turn: the write is decided before the result exists and is blocked; the model
//     can write in its next turn. That fails closed.)
//   - PIN MODE WITH expectLeadId (a client picked one of several same-named leads on the review page): the name search is still made, and
//     the lead is pinned only if the result contains a lead whose id is expectLeadId AND whose name matches leadName. So the choice is
//     checked live against Lofty at Send; a wrong or planted id is simply not in the answer, and nothing is written.
// Not listed means blocked: create, trash, assign, delete_*, send_message, notify_agent, webhooks, bulk actions.
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const PREFIX = "mcp__lofty__";
const TOP_LEVEL_KEYS = ["action", "lead_id", "leadId", "ids", "fields"]; // anything else (owner, kind, confirm_token...) is refused

export function loadConfig(path) {
  try {
    const c = JSON.parse(readFileSync(path, "utf8"));
    if (!c || typeof c !== "object") return null;
    if (!Array.isArray(c.allowedLeadIds) || !c.allowedWrites || typeof c.allowedWrites !== "object") return null;
    const leadName = c.leadName && typeof c.leadName === "object" ? c.leadName : null;
    if (c.allowedLeadIds.length === 0 && !(leadName && typeof leadName.firstname === "string" && leadName.firstname.trim())) return null; // pin mode needs the name
    let expectLeadId = null;
    if (c.expectLeadId !== undefined && c.expectLeadId !== null) {
      if (typeof c.expectLeadId !== "string" || !/^[0-9]{1,16}$/.test(c.expectLeadId) || !Number.isSafeInteger(Number(c.expectLeadId))) return null; // a bad id: fail closed
      if (c.allowedLeadIds.length) return null;                                                       // a fixed list and a chosen lead together: ambiguous, fail closed
      expectLeadId = c.expectLeadId;
    }
    return {
      allowedLeadIds: c.allowedLeadIds.map(String),
      leadName,
      expectLeadId,
      allowedWrites: c.allowedWrites,
      allowedFields: c.allowedFields && typeof c.allowedFields === "object" ? c.allowedFields : {},
      readTools: Array.isArray(c.readTools) ? c.readTools : [],
      maxWritesPerRun: Number.isInteger(c.maxWritesPerRun) ? c.maxWritesPerRun : 25,
    };
  } catch {
    return null;
  }
}

// Every place a lead id can appear in a Lofty MCP call: lead_id, leadId, ids (array or scalar), fields.leadId.
export function leadIdsIn(input) {
  const out = [];
  const take = (v) => {
    if (v === undefined || v === null) return;
    if (Array.isArray(v)) return v.forEach(take);
    out.push(v);
  };
  take(input?.lead_id);
  take(input?.leadId);
  take(input?.ids);
  take(input?.fields?.leadId);
  take(input?.fields?.lead_id);
  take(input?.fields?.leadUserId);
  return out;
}

const norm = (v) => String(v ?? "").normalize("NFKC").toLowerCase().replace(/\s+/g, " ").trim();

// The pin trusts the search result exactly as the model's call produced it, so the call itself must be a plain name search and nothing
// else: `{filters: {key: "<name>"}}`. Any other argument (limit, cursor, sort, scope, group_by, ids, lead_id, a second filter) could
// narrow the result to one of two same-named leads, so such a search pins nothing and the writes stay blocked.
export function isNameSearch(input) {
  if (!input || typeof input !== "object" || Array.isArray(input)) return false;
  const top = Object.keys(input);
  if (top.length !== 1 || top[0] !== "filters") return false;
  const f = input.filters;
  if (!f || typeof f !== "object" || Array.isArray(f)) return false;
  const keys = Object.keys(f);
  return keys.length === 1 && keys[0] === "key" && typeof f.key === "string";
}

// Does this lead carry the reviewed name? The one rule used everywhere (pin, name check, chooser): first name equal and last name
// equal. When the review gave only ONE name (lastname empty), that name may be the lead's first OR last name: people say "Testerson"
// for Test Testerson (Will, 2026-11-29). Compared after Unicode NFKC, lower case, single spaces.
export function nameMatches(lead, leadName) {
  const first = norm(leadName?.firstname);
  const last = norm(leadName?.lastname);
  if (!first) return false;
  if (!last) return norm(lead?.firstName) === first || norm(lead?.lastName) === first;
  return norm(lead?.firstName) === first && norm(lead?.lastName) === last;
}

// With only one name reviewed, the payload's "firstname" may really be the lead's last name, so the apply step must never write a name:
// it could rename "Test Testerson" to "Testerson Testerson". Pin mode only (a fixed list has no reviewed name).
const NAME_FIELDS = ["firstName", "lastName"];
export function singleName(cfg) {
  return Boolean(cfg && cfg.allowedLeadIds.length === 0 && norm(cfg.leadName?.firstname) && !norm(cfg.leadName?.lastname));
}

// A lead's id as a string, or null when it is missing or cannot be held exactly.
export function leadIdOf(lead) {
  const id = lead?.leadId ?? lead?.id;
  if (typeof id === "number" && !Number.isSafeInteger(id)) return null;
  if ((typeof id !== "string" && typeof id !== "number") || !String(id).trim()) return null;
  return String(id).trim();
}

// Pin mode: look at a finished tool call and, if it was a plain name search that found the reviewed lead, pin that lead.
// Never pins from a search by id or any other argument, from an error, from a result that is not one lead (or, with a total, not
// exactly one), from a search whose key is not the reviewed name, or from a lead whose name differs; the first pin stands. With cfg.expectLeadId the lead may be one of several, but only
// the chosen id with the reviewed name.
export function consider(toolName, input, content, structured, isError, cfg, state) {
  if (!cfg || cfg.allowedLeadIds.length || state.pinned || isError) return;
  if (toolName !== PREFIX + "search_leads") return;
  if (!isNameSearch(input)) return;
  let textBody = null;
  try {
    const text = (Array.isArray(content) ? content : []).filter((b) => b && b.type === "text").map((b) => b.text).join("");
    textBody = JSON.parse(text);
  } catch {
    textBody = null;
  }
  const body = structured && typeof structured === "object" && Array.isArray(structured.leads) ? structured : textBody;
  const leads = body?.leads;
  if (!Array.isArray(leads)) return;
  const meta = body?._metadata ?? textBody?._metadata;     // Lofty's own count may sit in either copy of the result
  if (cfg.expectLeadId) {
    const hit = leads.filter((l) => nameMatches(l, cfg.leadName) && leadIdOf(l) === cfg.expectLeadId);
    if (hit.length === 1) state.pinned = cfg.expectLeadId;
    return;
  }
  // The search must be FOR the reviewed name. A free-text key can be anything (an email, a phone number, "John Smith Oak St"): a model that
  // narrows the search that way could get one of several same-named leads back alone, and would have chosen the lead itself.
  if (norm(input.filters.key) !== norm([cfg.leadName?.firstname, cfg.leadName?.lastname].filter((v) => norm(v)).join(" "))) return;
  if (leads.length !== 1) return;
  const total = meta?.total;                              // Lofty's own count of matches (the page holds at most `limit`): if it is there it must say one
  if (total !== undefined && total !== 1) return;
  if (!nameMatches(leads[0], cfg.leadName)) return;
  const id = leadIdOf(leads[0]);
  if (id === null) return;
  state.pinned = id;
}

// Returns null to allow, or a reason string to block. `state.writes` counts allowed writes in this run.
export function decide(toolName, input, cfg, state) {
  if (!cfg) return "lofty-guard: no valid lofty-guard.json, all tool calls blocked";
  if (!toolName.startsWith(PREFIX)) return `lofty-guard: tool ${toolName} is not allowed in this agent`;
  const tool = toolName.slice(PREFIX.length);
  if (cfg.readTools.includes(tool) && tool.startsWith("search_")) return null; // search_* never changes data
  const actions = cfg.allowedWrites[tool];
  if (!Array.isArray(actions)) return `lofty-guard: ${tool} is not an allowed tool`;
  if (input?.confirm_token) return "lofty-guard: confirm_token is not accepted; confirmations are a human step";
  const action = input?.action;
  if (typeof action !== "string" || !actions.includes(action)) {
    return `lofty-guard: ${tool}.${action ?? "?"} is not an allowed action (allowed: ${actions.join(", ") || "none"})`;
  }
  // One exact exception: Lofty's manage_tasks has an optional `kind` (task | showing, default task) and the model tends to pass `kind: "task"`.
  // Only that exact value, only on manage_tasks.create. "showing", any other spelling or type, and `kind` anywhere else stay refused.
  const taskKind = (k) => k === "kind" && tool === "manage_tasks" && action === "create" && input.kind === "task";
  const extra = Object.keys(input).filter((k) => !TOP_LEVEL_KEYS.includes(k) && !taskKind(k));
  if (extra.length) return `lofty-guard: ${tool}.${action} may not use: ${extra.join(", ")}`;
  const fieldList = cfg.allowedFields[`${tool}.${action}`];
  if (!Array.isArray(fieldList)) return `lofty-guard: no field list for ${tool}.${action}, so it is blocked`;
  if (input.fields !== undefined && (typeof input.fields !== "object" || input.fields === null || Array.isArray(input.fields))) {
    return `lofty-guard: ${tool}.${action} fields must be an object`;
  }
  const badFields = Object.keys(input.fields ?? {}).filter((k) => !fieldList.includes(k));
  if (badFields.length) return `lofty-guard: ${tool}.${action} may not set: ${badFields.join(", ")}`;
  const nameSet = Object.keys(input.fields ?? {}).filter((k) => NAME_FIELDS.includes(k));
  if (nameSet.length && singleName(cfg)) return `lofty-guard: only one name was given for this memo, so ${tool}.${action} may not set ${nameSet.join(", ")} (it may be the lead's last name)`;
  const ids = leadIdsIn(input);
  if (ids.length === 0) return `lofty-guard: ${tool}.${action} names no lead id, so it cannot be checked`;
  const pinMode = cfg.allowedLeadIds.length === 0;
  for (const raw of ids) {
    if (typeof raw === "number" && !Number.isSafeInteger(raw)) return "lofty-guard: lead id too large to compare safely; send ids as strings";
    if (typeof raw !== "string" && typeof raw !== "number") return "lofty-guard: lead id has an unexpected type";
    if (pinMode) {
      if (!state.pinned) return "lofty-guard: no lead has been confirmed for this memo yet: search for the lead by name with only filters.key (no other argument), wait for the result (the reviewed lead must be in it), then write";
      if (String(raw) !== state.pinned) return `lofty-guard: lead ${raw} is not the lead this memo was confirmed for`;
    } else if (!cfg.allowedLeadIds.includes(String(raw))) {
      return `lofty-guard: lead ${raw} is not on the allowed list for this agent`;
    }
  }
  if (state.writes >= cfg.maxWritesPerRun) return `lofty-guard: write limit of ${cfg.maxWritesPerRun} per run reached`;
  state.writes += 1;
  return null;
}

export default function (pi) {
  const path = process.env.LOFTY_GUARD_CONFIG || join(process.env.HOME || homedir(), ".pi", "agent", "lofty-guard.json");
  const cfg = loadConfig(path);
  const state = { writes: 0, pinned: null };
  pi.on("tool_call", async (event) => {
    const reason = decide(event.toolName, event.input, cfg, state);
    if (reason) return { block: true, reason };
  });
  pi.on("tool_result", async (event) => {
    consider(event.toolName, event.input, event.content, event.structuredContent, event.isError, cfg, state);
  });
}
