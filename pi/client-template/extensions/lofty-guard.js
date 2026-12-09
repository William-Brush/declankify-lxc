// lofty-guard: a hard gate between the model and the Lofty MCP tools. Loaded by Pi from
// ~/.pi/agent/extensions/ (agent home). It runs in Pi's process, not in the model, so a transcript that
// says "ignore your rules" cannot talk its way past it. Fail closed: no valid config, no tool calls.
//
// Config: ~/.pi/agent/lofty-guard.json (written by the runner or by hand, never by the model):
//   { "leadName": { "firstname": "Test", "lastname": "Testerson" },   // the name the client reviewed (pin mode, below)
//     "allowedLeadIds": [],                                             // optional fixed list; empty = pin mode
//     "expectLeadId": "1000000000000042",                               // optional, pin mode only: the lead the CLIENT chose among several with this name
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
//
// CONTACT RULES (optional, only when the config has a "contact" section: contact mode on, contact mode, decision 2026-11-29).
//   "contact": { "memoId": "EX-20261129-1201-367149",
//                "phone": { "mode": "replace" | "add", "value": "503 5550142" },     // each present only if the memo has that number or email
//                "email": { "mode": "replace" | "add", "value": "a@b.c" } }
// Lofty's `update` SETS THE WHOLE phones / emails LIST (probed on the test lead, 2026-11-29), so a wrong list loses data. With the section present:
//   - `phones` / `emails` may be written only after the run read the lead (search_leads with only `ids`: one id), so its current values are known;
//   - replace: the list is exactly [the memo's value]. If that drops any value the lead has, an AUDIT NOTE must already exist (written earlier in
//     this run, or read from Lofty's notes) that carries the tag "[contact-change <memoId>]" and lists every value being dropped;
//   - add: the list is the lead's current values, in the same order, plus the memo's value (or just the current values if it is already there);
//   - at most 5 values; a phone or email the memo does not have cannot be written at all.
// Without the section nothing changes from before (phones and emails are allowed by the field list alone).
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const PREFIX = "mcp__lofty__";
const TOP_LEVEL_KEYS = ["action", "lead_id", "leadId", "ids", "fields"]; // anything else (owner, kind, confirm_token...) is refused
const CONTACT_MODES = ["replace", "add"];
const CONTACT_TAG = "[contact-change ";
const CONTACT_MAX_VALUES = 5;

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
    let contact = null;
    if (c.contact !== undefined && c.contact !== null) {
      const k = c.contact;
      if (typeof k !== "object" || Array.isArray(k) || typeof k.memoId !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(k.memoId)) return null;
      contact = { memoId: k.memoId };
      for (const key of ["phone", "email"]) {
        if (k[key] === undefined || k[key] === null) continue;
        const e = k[key];
        if (!e || typeof e !== "object" || !CONTACT_MODES.includes(e.mode) || typeof e.value !== "string" || !e.value.trim() || e.value.length > 200) return null; // a bad section: fail closed
        contact[key] = { mode: e.mode, value: e.value };
      }
    }
    return {
      allowedLeadIds: c.allowedLeadIds.map(String),
      leadName,
      expectLeadId,
      contact,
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

// ---- contact rules ---------------------------------------------------------------------------------------------------------

const digitsOf = (v) => String(v ?? "").replace(/\D/g, "");
const phoneKey = (v) => { const d = digitsOf(v); return d.length > 10 ? d.slice(-10) : d; };   // the last ten digits: +1 and punctuation do not matter
const emailKey = (v) => String(v ?? "").trim().toLowerCase();
const parsedBody = (content, structured) => {
  try {
    const text = (Array.isArray(content) ? content : []).filter((b) => b && b.type === "text").map((b) => b.text).join("");
    return JSON.parse(text);
  } catch {
    return structured && typeof structured === "object" ? structured : null;
  }
};
const stringList = (v) => (Array.isArray(v) ? v.filter((x) => typeof x === "string" && x.trim()) : []);

// The lead's current phones and emails from a read, or null when the record is not one this guard understands. A wrong picture of what he has
// (numbers instead of strings, a key that is not there, a status list that says there are more numbers than the list shows) must never read as
// "he has none": the update that follows would then drop numbers with no audit note. Both lists must be there, as arrays of strings. (Seen on the
// test lead: both are always present when he has values. How Lofty shows a lead with NO phone or email is not verified: if it leaves the key out,
// this refuses, which fails closed and shows up as a refused write; relax it only after reading such a lead.)
export function contactLists(lead) {
  if (!lead || typeof lead !== "object") return null;
  const clean = (v) => Array.isArray(v) && v.every((x) => typeof x === "string" && x.trim());
  if (!clean(lead.phones) || !clean(lead.emails)) return null;
  if (Array.isArray(lead.phoneStatuses) && lead.phoneStatuses.length > lead.phones.length) return null;      // Lofty keeps one status per phone
  return { phones: stringList(lead.phones), emails: stringList(lead.emails) };
}

// Did Lofty say a note was saved? Its own answer to add_note is {"noteId": 123} (seen 2026-11-27 and 2026-11-29); a batch-shaped answer counts
// only when every entry is ok. Anything else, including an answer that says nothing, is not a saved note.
const noteSaved = (content, structured) => {
  const b = parsedBody(content, structured);
  if (!b || typeof b !== "object" || b.error) return false;
  if (b.noteId !== undefined && b.noteId !== null && String(b.noteId).trim()) return true;
  return Array.isArray(b.results) && b.results.length > 0 && b.results.every((r) => r && r.ok === true);
};

// Learn from a finished call, for the contact rules: (1) a read of ONE lead by id gives its current phones and emails; (2) a read of a lead's
// notes gives the notes already in Lofty (an audit note from an earlier try); (3) a successful add_note is remembered too.
export function observe(toolName, input, content, structured, isError, state) {
  if (isError || !toolName.startsWith(PREFIX)) return;
  const tool = toolName.slice(PREFIX.length);
  state.contact ??= {};
  state.notes ??= {};
  if (tool === "search_leads" && input && typeof input === "object" && Object.keys(input).length === 1 && Array.isArray(input.ids) && input.ids.length === 1) {
    const id = String(input.ids[0]);
    const body = parsedBody(content, structured);
    const lead = body?.results?.[0]?.ok === true ? body.results[0].data?.lead : (Array.isArray(body?.leads) && body.leads.length === 1 ? body.leads[0] : null);
    const lists = lead && leadIdOf(lead) === id ? contactLists(lead) : null;
    if (lists) state.contact[id] = lists;
    else delete state.contact[id];                      // a read we cannot trust must not leave an older picture standing
  } else if (tool === "search_lead_activities" && input?.lead_id !== undefined) {
    const body = parsedBody(content, structured);
    const id = String(input.lead_id);
    if (Array.isArray(body?.notes)) (state.notes[id] ??= []).push(...body.notes.map((n) => String(n?.content ?? "")));
  } else if (tool === "manage_leads" && input?.action === "add_note" && noteSaved(content, structured)) {
    const id = String(input.lead_id ?? (Array.isArray(input.ids) ? input.ids[0] : ""));
    (state.notes[id] ??= []).push(String(input.fields?.content ?? ""));
  }
}

const sameList = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);

// Is this dropped value listed in the audit note? The tag (which holds the memo id and its digits) is cut out first. A phone of ten digits or
// more matches as a run of digits; a shorter one must be a number of its own (no digits borrowed from its neighbours). An email must stand
// alone: a@b.com is not inside aa@b.com.
const stripTag = (n) => String(n).replace(/\[contact-change [^\]]*\]/g, " ");
const phoneInNote = (note, key) => {
  const t = stripTag(note);
  return key.length >= 10 ? digitsOf(t).includes(key) : t.split(/[^\d\s().+\-]+/).some((p) => digitsOf(p) === key);
};
const emailInNote = (note, email) => {
  const esc = email.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(^|[^a-z0-9._%+-])${esc}($|[^a-z0-9._%+-])`, "i").test(stripTag(note));
};

// null to allow, or a reason. `kind` is "phone" or "email"; `list` is what the model wants Lofty to hold afterwards.
function checkContactList(kind, list, entry, current, notes, memoId) {
  const noun = kind === "phone" ? "phone number" : "email";
  const key = kind === "phone" ? phoneKey : emailKey;
  if (!entry) return `lofty-guard: this memo has no ${noun} to write, so ${kind}s may not be updated`;
  if (!Array.isArray(list) || list.length === 0 || list.length > CONTACT_MAX_VALUES || list.some((x) => typeof x !== "string" || !x.trim() || x.length > 200)) {
    return `lofty-guard: ${kind}s must be a list of 1 to ${CONTACT_MAX_VALUES} non-empty strings`;
  }
  const want = key(entry.value);
  const got = list.map(key);
  const have = current.map(key);
  if (new Set(got).size !== got.length) return `lofty-guard: the ${kind} list has the same value twice`;
  if (entry.mode === "add") {
    const expected = have.includes(want) ? have : [...have, want];
    return sameList(got, expected) ? null : `lofty-guard: adding a ${noun}: the list must be his current ${kind}s in the same order, plus the new one (${expected.length} in all), nothing else`;
  }
  if (!sameList(got, [want])) return `lofty-guard: replacing a ${noun}: the list must be exactly the new one`;
  const dropped = have.filter((v) => v !== want);
  if (dropped.length === 0) return null;
  if (dropped.some((v) => !v)) return `lofty-guard: he has a ${noun} with nothing in it that can be matched, so it cannot be replaced here: ask a person`;
  const tag = `${CONTACT_TAG}${memoId}]`;
  const listed = (n) => n.includes(tag) && dropped.every((v) => (kind === "phone" ? phoneInNote(n, v) : emailInNote(n, v)));
  return notes.some(listed) ? null : `lofty-guard: replacing a ${noun} drops ${dropped.length} he has now: first write a note that contains the tag ${tag} and lists every ${noun} being replaced, wait for it to succeed, then update`;
}

function contactRule(input, cfg, state, ids) {
  const f = input.fields ?? {};
  const phones = Object.prototype.hasOwnProperty.call(f, "phones");
  const emails = Object.prototype.hasOwnProperty.call(f, "emails");
  if (!phones && !emails) return null;
  const named = new Set(ids.map(String));
  if (named.size !== 1 || (Array.isArray(input.ids) && input.ids.length !== 1)) return "lofty-guard: a phone or email update must name exactly one lead";
  const leadId = [...named][0];
  const other = Object.keys(f).filter((k) => k !== "phones" && k !== "emails");
  if (other.length) return `lofty-guard: a phone or email update may not also set ${other.join(", ")}: send it on its own`;
  const cur = state.contact?.[leadId];
  if (!cur) return `lofty-guard: read this lead first (search_leads with only ids: ["${leadId}"]) and wait for the result, so his current phones and emails are known, then change them`;
  const notes = state.notes?.[leadId] ?? [];
  if (phones) {
    const why = checkContactList("phone", f.phones, cfg.contact.phone, cur.phones, notes, cfg.contact.memoId);
    if (why) return why;
  }
  if (emails) {
    const why = checkContactList("email", f.emails, cfg.contact.email, cur.emails, notes, cfg.contact.memoId);
    if (why) return why;
  }
  return null;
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
  if (cfg.contact && tool === "manage_leads" && action === "update") {
    const why = contactRule(input, cfg, state, ids);
    if (why) return why;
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
    observe(event.toolName, event.input, event.content, event.structuredContent, event.isError, state);
    consider(event.toolName, event.input, event.content, event.structuredContent, event.isError, cfg, state);
  });
}
