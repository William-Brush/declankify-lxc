// lofty-apply: write a reviewed memo to Lofty WITHOUT a model (decision D17, docs/send-without-model-plan.md).
//
//   node lofty-apply.mjs <memo-id> <plan-sha256> [--prior] [--dry-run]     (in the agent container: see apply-batch.sh; Node 22+, no dependencies)
//
// Reads /out/<memo-id>/apply-plan.json, the plan runner/compose.py made from the payload the client reviewed (the card showed the same
// words), and refuses to run unless the file's sha256 is the one the runner passed. Then: one plain name search (the guard's own consider()
// pins the lead, or nothing is written), one read of that lead by id, and the writes, in the order lofty-mapping.md gives: phone and email,
// mailing address, properties, the memo note, the reminders. EVERY call, read or write, is first passed to the guard's own decide(); a refusal
// is recorded and the call is never made. After every answer observe() and consider() run exactly as in the Pi extension, so the guard here is
// the guard there. The tool names are constants; nothing from outside chooses one.
//
// With --prior (the runner saw an earlier apply attempt for this memo) it first reads the lead's notes and tasks: the model path's whole-memo
// tag `[memo <id>]` means "already applied" (nothing written), and an item whose own content tag and text are already there is skipped.
// A first Send skips that read. After writing it reads each written item back BY ID and marks it confirmed or not; a "not confirmed" item is
// never written again here (search lag would make a duplicate).
//
// Prints ONE JSON line: {result, lead_id, calls, report, lookup, unconfirmed, dry_run, seconds}. `calls` has the shape applied.json has always
// had ({tool, args, isError, text (600 characters), read_contact?, confirmed?}), so the runner, the page and the digest read it as before.
import { readFileSync, realpathSync } from "node:fs";
import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { decide, consider, observe, loadConfig, leadIdOf, contactLists, nameMatches } from "../extensions/lofty-guard.js";
import { readServer, McpClient, classify } from "../lookup/lead-lookup.mjs";

const PREFIX = "mcp__lofty__";
const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$/;
const SHA = /^[0-9a-f]{64}$/;
const PLAN_VERSION = 1;
const TEXT_MAX = 600;
const DEADLINE_MS = 60000;
const PAGES_MAX = 10;
const TASK_PAGE = 100;
export const CONTACT_TAG = "[contact-change ";

class Stop extends Error {}

const squash = (v) => String(v ?? "").split(/\s+/).filter(Boolean).join(" ");
const digits = (v) => String(v ?? "").replace(/\D/g, "");
const phoneKey = (v) => { const d = digits(v); return d.length > 10 ? d.slice(-10) : d; };
const emailKey = (v) => String(v ?? "").trim().toLowerCase();
const addrKey = (v) => String(v ?? "").normalize("NFKC").toLowerCase().replace(/[^a-z0-9]/g, "");
const textOf = (res) => (Array.isArray(res?.content) ? res.content : []).filter((b) => b && b.type === "text").map((b) => b.text).join("");
const parse = (text) => { try { return JSON.parse(text); } catch { return null; } };
const sameInstant = (a, b) => { const x = Date.parse(a), y = Date.parse(b); return Number.isFinite(x) && x === y; };

// The lead record from a read by id: {results:[{ok, data:{lead}}]} (seen live) or {leads:[lead]}.
export function leadFromRead(body, id) {
  const lead = body?.results?.[0]?.ok === true ? body.results[0].data?.lead : (Array.isArray(body?.leads) && body.leads.length === 1 ? body.leads[0] : null);
  return lead && typeof lead === "object" && leadIdOf(lead) === String(id) ? lead : null;
}

// ---- the plan ---------------------------------------------------------------------------------------------------------------
export function checkPlan(plan, memoId) {
  const str = (v) => typeof v === "string" && v.length > 0;
  if (!plan || typeof plan !== "object" || plan.version !== PLAN_VERSION || plan.memo_id !== memoId) return "plan is not for this memo";
  if (!Array.isArray(plan.notes) || !plan.notes.every((n) => str(n?.content) && str(n?.body) && str(n?.tag) && n.content.endsWith(n.tag))) return "bad notes";
  if (!Array.isArray(plan.tasks) || !plan.tasks.every((t) => str(t?.content) && str(t?.endAt) && str(t?.tag) && t.content.endsWith(t.tag))) return "bad tasks";
  if (!Array.isArray(plan.properties) || !plan.properties.every((p) => p && typeof p.fields === "object" && !Array.isArray(p.fields))) return "bad properties";
  if (!plan.contact || typeof plan.contact !== "object") return "bad contact";
  for (const k of Object.keys(plan.contact)) {
    const e = plan.contact[k];
    if (!["phone", "email"].includes(k) || !str(e?.value) || ![null, "add", "replace"].includes(e.mode ?? null)) return "bad contact";
  }
  if (plan.mailing_address !== null && plan.mailing_address !== undefined && !str(plan.mailing_address)) return "bad address";
  if (![null, undefined, "replace", "keep"].includes(plan.address_mode)) return "bad address choice";
  return null;
}

// ---- the run ----------------------------------------------------------------------------------------------------------------
// callTool(name, args) -> the MCP tools/call result ({content, structuredContent, isError}); throws when the request itself fails.
// Lofty's reads lag a few seconds behind its writes (probed on the test lead, 2026-11-30: a read straight after update_property showed the old
// record, the same read seconds later the new one). So a read-back that does not see an item yet waits and asks again before it says "not seen".
export const READBACK_WAITS_MS = [2000, 4000];
const pause = (ms) => new Promise((r) => setTimeout(r, ms));

export async function applyPlan({ plan, cfg, callTool, prior = false, dryRun = false, now = () => Date.now(), sleep = pause, waits = READBACK_WAITS_MS }) {
  const t0 = now();
  const state = { writes: 0, pinned: null };
  const calls = [];
  const memo = plan.memo_id;
  const report = { memo_id: memo, lead_id: null, result: null, applied: [], skipped: [], blocked_or_failed: [], notes_for_review: [] };
  const written = [];                 // {rec, kind, item} for read-back
  let lookup = null;
  const done = (result, extra = {}) => {
    report.result = result;
    const unconfirmed = calls.filter((c) => c.confirmed === false).length;
    return { result, lead_id: report.lead_id, calls, report, lookup, unconfirmed, dry_run: dryRun, seconds: Math.round((now() - t0) / 100) / 10, ...extra };
  };

  // One call through the guard. Returns {refused} | {dry} | {res, text, body, isError, rec}. A failed request stops the run (state unknown).
  async function run(tool, args, write = false, record = true) {
    const name = PREFIX + tool;
    const why = decide(name, args, cfg, state);
    if (why) {
      const rec = { tool, args, isError: true, text: why.slice(0, TEXT_MAX) };
      if (record) calls.push(rec);
      return { refused: true, why, rec };
    }
    if (write && dryRun) {
      const rec = { tool, args, isError: false, text: "(dry run: not sent)", dry_run: true };
      calls.push(rec);
      return { dry: true, rec };
    }
    let res;
    try {
      res = await callTool(tool, args);
    } catch (e) {
      const rec = { tool, args, isError: true, text: `request failed: ${String(e?.message || e).slice(0, 200)}` };
      if (record) calls.push(rec);
      throw new Stop(rec.text);
    }
    const text = textOf(res);
    const isError = Boolean(res?.isError);
    observe(name, args, res?.content, res?.structuredContent, isError, state);
    consider(name, args, res?.content, res?.structuredContent, isError, cfg, state);
    const rec = { tool, args, isError, text: text.slice(0, TEXT_MAX) };
    if (record) calls.push(rec);
    return { res, text, body: parse(text), isError, rec };
  }
  const failed = (label, r) => report.blocked_or_failed.push(`${label}: ${(r.why || r.text || "").slice(0, 220)}`);

  try {
    // 1. Find the lead: the plain name search the guard pins from.
    const name = { firstname: String(cfg.leadName?.firstname ?? "").trim(), lastname: String(cfg.leadName?.lastname ?? "").trim() };
    if (squash(plan.lead?.firstname) !== squash(name.firstname) || squash(plan.lead?.lastname) !== squash(name.lastname)) {
      report.blocked_or_failed.push("the plan and the guard config name different leads");
      return done("error");
    }
    const key = [name.firstname, name.lastname].filter(Boolean).join(" ");
    const s = await run("search_leads", { filters: { key } });
    if (s.res) lookup = classify(s.res, { firstname: name.firstname, lastname: name.lastname || null });
    let id = state.pinned;
    if (!id && cfg.allowedLeadIds.length && s.body && Array.isArray(s.body.leads)) {
      // A fixed list in the client config (the older mode): the guard allows those ids and never pins. The lead is the ONE lead of this
      // name search that carries the reviewed name and is on the list; decide() still checks every write against the list.
      const hits = s.body.leads.filter((l) => nameMatches(l, cfg.leadName) && cfg.allowedLeadIds.includes(String(leadIdOf(l))));
      if (hits.length === 1) id = String(leadIdOf(hits[0]));
    }
    if (!id) {
      report.blocked_or_failed.push(`no unique lead match for "${key}" (${lookup?.n ?? 0} found)`);
      return done("no_lead");
    }
    report.lead_id = id;

    // 2. Read the lead by id: his phones, emails and properties as Lofty has them now.
    const r = await run("search_leads", { ids: [id] });
    const lead = r.body ? leadFromRead(r.body, id) : null;
    if (!lead) {
      report.blocked_or_failed.push("could not read the lead by id");
      return done("error");
    }
    const lists = contactLists(lead);
    if (lists) r.rec.read_contact = { phones: lists.phones, emails: lists.emails };
    const props = Array.isArray(lead.leadPropertyList) ? lead.leadPropertyList : [];

    // 3. Only after an earlier attempt: what of this memo is in Lofty already.
    let notesThere = [], tasksThere = [], holdNotes = false, holdTasks = false;
    if (prior) {
      const n = await run("search_lead_activities", { lead_id: id, channel: "note" });
      if (n.isError || !Array.isArray(n.body?.notes)) holdNotes = true;
      else notesThere = n.body.notes.map((x) => String(x?.content ?? ""));
      if (!holdNotes && (n.body?.cursor || n.body?.nextCursor || n.body?.next)) holdNotes = true;     // never seen; do not guess how to follow it
      for (let page = 0; page < PAGES_MAX; page++) {
        const args = page === 0 ? { lead_id: id, limit: TASK_PAGE } : { lead_id: id, limit: TASK_PAGE, filters: { page, pageSize: TASK_PAGE } };
        const t = await run("search_tasks", args);
        const body = t.body?.data && Array.isArray(t.body.data.items) ? t.body.data : t.body;
        if (t.isError || !Array.isArray(body?.items)) { holdTasks = true; break; }
        const before = tasksThere.length;
        tasksThere.push(...body.items.map((x) => ({ content: String(x?.content ?? ""), endAt: x?.endAt })));
        if (!Number.isInteger(body.total) || tasksThere.length >= body.total) break;
        if (tasksThere.length === before || page === PAGES_MAX - 1) { holdTasks = true; break; }
      }
      const whole = `[memo ${memo}]`;
      if (notesThere.some((c) => c.includes(whole)) || tasksThere.some((t) => t.content.includes(whole))) {
        report.skipped.push("already applied: an earlier run wrote this memo");
        return done("already_applied");
      }
    }

    // 4a. Phone and email.
    const contact = plan.contact || {};
    const cur = state.contact?.[id];
    const replaceOld = { phone: [], email: [] };
    const toWrite = [];
    for (const kind of ["phone", "email"]) {
      const e = contact[kind];
      if (!e) continue;
      if (!cur) { report.blocked_or_failed.push(`${kind}: could not read his current ${kind}s`); continue; }
      const k = kind === "phone" ? phoneKey : emailKey;
      const have = kind === "phone" ? cur.phones : cur.emails;
      const value = kind === "phone" ? digits(e.value) : e.value.trim();
      const already = have.some((x) => k(x) === k(value));
      if (e.mode === "add") {
        if (already) report.skipped.push(`${kind}: already on the lead`);
        else toWrite.push({ kind, list: [...have, value] });
      } else if (e.mode === "replace") {
        if (already && have.length === 1) report.skipped.push(`${kind}: already his only ${kind}`);
        else {
          replaceOld[kind] = have.filter((x) => k(x) !== k(value));
          toWrite.push({ kind, list: [value] });
        }
      } else if (have.length === 0) toWrite.push({ kind, list: [value] });
      else report.skipped.push(already ? `${kind}: already on the lead` : `${kind}: he already has one, so it was not written (replace or add was not chosen)`);
    }
    let auditOk = true;
    const olds = [...replaceOld.phone, ...replaceOld.email];
    if (olds.length) {
      const tag = `${CONTACT_TAG}${memo}]`;
      const listed = (state.notes?.[id] ?? []).some((n) => n.includes(tag) && olds.every((o) => n.includes(o)));
      if (!listed) {
        const news = toWrite.filter((w) => replaceOld[w.kind].length).map((w) => w.list[0]);
        const content = `Contact changed from ${olds.join(", ")} to ${news.join(", ")}. ${tag}`;
        const a = await run("manage_leads", { action: "add_note", lead_id: id, fields: { content, isPin: false } }, true);
        auditOk = Boolean(a.dry || (a.res && !a.isError && a.body && a.body.noteId !== undefined && a.body.noteId !== null));
        if (a.dry) (state.notes[id] ??= []).push(content);       // a dry run sends nothing, so let the guard see the note it would have saved
        if (auditOk) report.applied.push("add_note (contact change)");
        else failed("manage_leads.add_note (contact change)", a.refused ? a : a.rec);
      }
    }
    for (const w of toWrite) {
      if (replaceOld[w.kind].length && !auditOk) { report.blocked_or_failed.push(`${w.kind}: not replaced, the note listing the old ones was not saved`); continue; }
      const field = w.kind === "phone" ? "phones" : "emails";
      const u = await run("manage_leads", { action: "update", ids: [id], fields: { [field]: w.list } }, true);
      if (u.dry || (u.res && !u.isError)) { report.applied.push(`update ${field}`); if (u.rec) written.push({ rec: u.rec, kind: field, list: w.list }); }
      else failed(`manage_leads.update ${field}`, u.refused ? u : u.rec);
    }

    // 4b. Mailing address. Lofty keeps it as the property flagged mailAddress: true. Writing one ADDS a property with the flag and the flag moves
    // to it; the old one stays as an ordinary property, so nothing is lost. Writing an address he already has ADDS A DUPLICATE (both probed on
    // the test lead, 2026-11-30), so an address that is already one of his properties is never written again.
    if (plan.mailing_address) {
      const hasMail = props.some((p) => p && p.mailAddress === true);
      const known = props.some((p) => addrKey(p?.streetAddress) === addrKey(plan.mailing_address));
      if (known) report.skipped.push(`mailing address: ${plan.mailing_address} is already one of his properties, so it was not written again (mark it as his mailing address in Lofty)`);
      else if (hasMail && plan.address_mode !== "replace") report.skipped.push("mailing address: he already has one");
      else {
        const u = await run("manage_leads", { action: "update_property", ids: [id], fields: { streetAddress: plan.mailing_address, mailAddress: true } }, true);
        if (u.dry || (u.res && !u.isError)) { report.applied.push(`update_property ${plan.mailing_address} (mailing)`); if (u.rec) written.push({ rec: u.rec, kind: "mailing", address: plan.mailing_address }); }
        else failed("manage_leads.update_property (mailing address)", u.refused ? u : u.rec);
      }
    }

    // 4c. Properties. A new address is ADDED as another property (seen on the test lead). What Lofty does with an address the lead already has
    // (update it, or add a second copy) has not been seen, so such a property is left as it is and the report says so (D17 review).
    for (const p of plan.properties) {
      if (p.fields.streetAddress && props.some((x) => addrKey(x?.streetAddress) === addrKey(p.fields.streetAddress))) {
        report.skipped.push(`property ${p.fields.streetAddress}: he already has this address, so it was left as it is (updating an existing property is not confirmed yet)`);
        continue;
      }
      const u = await run("manage_leads", { action: "update_property", ids: [id], fields: p.fields }, true);
      if (u.dry || (u.res && !u.isError)) { report.applied.push(`update_property ${p.fields.streetAddress ?? ""}`.trim()); if (u.rec && p.fields.streetAddress) written.push({ rec: u.rec, kind: "property", address: p.fields.streetAddress }); }
      else failed("manage_leads.update_property", u.refused ? u : u.rec);
    }

    // 4d. The memo note, part by part.
    for (const n of plan.notes) {
      if (holdNotes) { report.blocked_or_failed.push("note: could not check Lofty for an earlier copy, so it was not written"); continue; }
      const seen = notesThere.findIndex((c) => c.includes(n.tag) && squash(c) === squash(n.content));
      if (seen >= 0) { notesThere.splice(seen, 1); report.skipped.push("note: already in Lofty"); continue; }     // one copy in Lofty answers for one item only
      const a = await run("manage_leads", { action: "add_note", lead_id: id, fields: { content: n.content, isPin: false } }, true);
      if (a.dry || (a.res && !a.isError && a.body?.noteId !== undefined && a.body?.noteId !== null)) {
        report.applied.push("add_note");
        if (a.rec && a.body) written.push({ rec: a.rec, kind: "note", noteId: a.body.noteId, content: n.content });
      } else failed("manage_leads.add_note", a.refused ? a : a.rec);
    }

    // 4e. The reminders.
    for (const t of plan.tasks) {
      if (holdTasks) { report.blocked_or_failed.push("reminder: could not check Lofty for an earlier copy, so it was not written"); continue; }
      const seen = tasksThere.findIndex((x) => x.content.includes(t.tag) && squash(x.content) === squash(t.content) && sameInstant(x.endAt, t.endAt));
      if (seen >= 0) { tasksThere.splice(seen, 1); report.skipped.push("reminder: already in Lofty"); continue; }  // two identical reminders need two copies
      const c = await run("manage_tasks", { action: "create", fields: { type: "Other", content: t.content, leadId: id, endAt: t.endAt, assignedRole: "Agent" } }, true);
      const taskId = c.body?.data?.id;
      if (c.dry || (c.res && !c.isError && taskId)) {
        report.applied.push(`create_task ${t.endAt}`);
        if (c.rec && taskId) written.push({ rec: c.rec, kind: "task", taskId: String(taskId), content: t.content, endAt: t.endAt });
      } else failed("manage_tasks.create", c.refused ? c : c.rec);
    }

    // 5. Read-back by id. Not recorded as calls (they are not writes, and a failed read is not a refused change); each write gets `confirmed`.
    if (!dryRun && written.length) {
      let again = null;
      const seen = async (w) => {
        if (w.kind === "note") {
          const b = await run("search_lead_activities", { id: String(w.noteId), channel: "note" }, false, false);
          return Boolean(b.body?.note && squash(b.body.note.content) === squash(w.content));
        }
        if (w.kind === "task") {
          const b = await run("search_tasks", { id: w.taskId }, false, false);
          const d = b.body?.data;
          return Boolean(d && squash(d.content) === squash(w.content) && sameInstant(d.endAt, w.endAt));
        }
        if (!again) {
          const b = await run("search_leads", { ids: [id] }, false, false);
          again = (b.body && leadFromRead(b.body, id)) || {};
        }
        const list = again.leadPropertyList || [];
        if (w.kind === "property") return list.some((p) => addrKey(p?.streetAddress) === addrKey(w.address));
        if (w.kind === "mailing") return list.some((p) => p?.mailAddress === true && addrKey(p?.streetAddress) === addrKey(w.address));
        const k = w.kind === "phones" ? phoneKey : emailKey;
        const have = Array.isArray(again[w.kind]) ? again[w.kind].map(k) : null;
        return Boolean(have) && have.length === w.list.length && have.every((x, i) => x === k(w.list[i]));
      };
      for (const w of written) {
        try {
          w.rec.confirmed = await seen(w);
        } catch {
          w.rec.confirmed = false;
        }
      }
      for (const ms of waits) {                       // the read lag: wait, then look again for what was not seen yet
        const left = written.filter((w) => w.rec.confirmed === false);
        if (!left.length) break;
        await sleep(ms);
        again = null;
        for (const w of left) {
          try { w.rec.confirmed = await seen(w); } catch { w.rec.confirmed = false; }
        }
      }
      for (const w of written) {
        if (w.rec.confirmed === false) report.notes_for_review.push(`${w.kind}: sent, but not yet seen in Lofty when read back`);
      }
    }
  } catch (e) {
    if (!(e instanceof Stop)) throw e;
    report.blocked_or_failed.push(e.message);
    const wrote = calls.some((c) => !c.isError && (c.tool === "manage_leads" || c.tool === "manage_tasks"));
    return done(wrote ? "partial" : "error");
  }
  const writes = calls.filter((c) => c.tool === "manage_leads" || c.tool === "manage_tasks");
  const ok = writes.filter((c) => !c.isError);
  return done(writes.length === 0 ? "nothing_applied" : ok.length === writes.length ? "applied" : ok.length ? "partial" : "nothing_applied");
}

// ---- command line -----------------------------------------------------------------------------------------------------------
// Lofty's URL must be https (readServer). Only the offline end-to-end tests may point it at a plain-http server, and only on this machine's own
// loopback address, with LOFTY_APPLY_LOOPBACK_OK=1 set by the test (the agent container never sets it).
function serverFor(path) {
  try {
    return readServer(path);
  } catch (e) {
    if (process.env.LOFTY_APPLY_LOOPBACK_OK !== "1") throw e;
    const raw = JSON.parse(readFileSync(path, "utf8"))?.mcpServers?.lofty;
    const u = new URL(raw.url);
    if (u.protocol !== "http:" || !["127.0.0.1", "localhost"].includes(u.hostname)) throw e;
    const headers = {};
    for (const [k, v] of Object.entries(raw.headers && typeof raw.headers === "object" ? raw.headers : {})) if (typeof v === "string" && /^[A-Za-z0-9-]+$/.test(k)) headers[k] = v;
    return { url: u.href, headers };
  }
}

async function main(argv) {
  const out = (o) => console.log(JSON.stringify(o));
  const [memoId, sha, ...flags] = argv.slice(2);
  const bad = (why) => out({ result: "error", lead_id: null, calls: [], report: { blocked_or_failed: [why] }, lookup: null, unconfirmed: 0 });
  if (!SAFE_ID.test(memoId || "") || !SHA.test(sha || "") || flags.some((f) => f !== "--prior" && f !== "--dry-run")) return bad("bad arguments");
  let raw, plan, cfg, server;
  try {
    raw = readFileSync(join(process.env.APPLY_OUT_DIR || "/out", memoId, "apply-plan.json"));
  } catch {
    return bad("no plan file");
  }
  if (createHash("sha256").update(raw).digest("hex") !== sha) return bad("the plan file is not the one the runner wrote");
  plan = parse(raw.toString("utf8"));
  const why = checkPlan(plan, memoId);
  if (why) return bad(why);
  const home = join(process.env.HOME || homedir(), ".pi", "agent");
  cfg = loadConfig(process.env.LOFTY_GUARD_CONFIG || join(home, "lofty-guard.json"));
  if (!cfg) return bad("no valid lofty-guard.json");
  try {
    server = serverFor(process.env.APPLY_MCP_CONFIG || join(home, "mcp.json"));
  } catch {
    return bad("mcp.json unreadable");
  }
  const client = new McpClient(server, { deadlineMs: DEADLINE_MS });
  try {
    await client.initialize();
    const callTool = (name, args) => client.request("tools/call", { name, arguments: args });
    out(await applyPlan({ plan, cfg, callTool, prior: flags.includes("--prior"), dryRun: flags.includes("--dry-run") }));
  } catch (e) {
    bad(`could not reach Lofty: ${String(e?.message || e).slice(0, 120)}`);
  } finally {
    client.close();
  }
}

const isMain = () => { try { return Boolean(process.argv[1]) && realpathSync(fileURLToPath(import.meta.url)) === realpathSync(process.argv[1]); } catch { return false; } };
if (isMain()) {
  main(process.argv).catch(() => console.log(JSON.stringify({ result: "error", lead_id: null, calls: [], report: { blocked_or_failed: ["writer crashed"] }, lookup: null, unconfirmed: 0 }))).finally(() => process.exit(0));
}
