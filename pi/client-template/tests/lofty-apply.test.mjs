// node --test pi/client-template/tests/lofty-apply.test.mjs   (Node 22+, no dependencies)
// lofty-apply.mjs (D17): the no-model writer against an in-memory fake of Lofty that answers in Lofty's own shapes (read from real answers,
// 2026-11-30). Made-up data only: the test lead.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { applyPlan, checkPlan } from "../apply/lofty-apply.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const SCRIPT = join(HERE, "..", "apply", "lofty-apply.mjs");
const MEMO = "EX-20261130-0900-111111";
const ID = "1000000000000042";

const FIELDS = {
  "manage_leads.update": ["firstName", "lastName", "phones", "emails"],
  "manage_leads.update_property": ["streetAddress", "mailAddress", "price", "bedrooms", "bathrooms", "squareFeet", "propertyType", "note"],
  "manage_leads.add_note": ["content", "isPin"],
  "manage_tasks.create": ["type", "content", "leadId", "endAt", "assignedRole"],
};
const cfg = (extra = {}) => ({
  allowedLeadIds: [], leadName: { firstname: "Test", lastname: "Testerson" }, expectLeadId: null, contact: null,
  allowedWrites: { manage_leads: ["update", "update_property", "add_note"], manage_tasks: ["create"] }, allowedFields: FIELDS,
  readTools: ["search_leads", "search_lead_activities", "search_tasks"], maxWritesPerRun: 25, ...extra,
});
const note = (body, h = "aaaaaa") => ({ body, tag: `[memo ${MEMO} n-${h}]`, content: `${body} [memo ${MEMO} n-${h}]` });
const task = (body, endAt, h = "bbbbbb") => ({ body, endAt, tag: `[memo ${MEMO} t-${h}]`, content: `${body} [memo ${MEMO} t-${h}]` });
const plan = (extra = {}) => ({ version: 1, memo_id: MEMO, lead: { firstname: "Test", lastname: "Testerson" }, contact: {}, mailing_address: null,
  properties: [], notes: [], tasks: [], ...extra });

// An in-memory Lofty. `leads`: the leads a name search finds. Records every call; answers like the real server.
function fakeLofty({ leads, phones = ["5550001111"], emails = ["test@example.test"], props = [], notes = [], tasks = [], fail = {}, lag = false, lagReads = 0, throwOn = null } = {}) {
  const st = { lagLeft: lagReads, phones: [...phones], emails: [...emails], props: props.map((p) => ({ ...p })), notes: notes.map((c, i) => ({ noteId: 900 + i, content: c })),
    tasks: tasks.map((t, i) => ({ id: `${800 + i}-task`, ...t })), log: [] };
  const all = leads ?? [{ leadId: Number(ID), firstName: "Test", lastName: "Testerson" }];
  const ok = (obj) => ({ content: [{ type: "text", text: JSON.stringify(obj) }], isError: false });
  const err = (text) => ({ content: [{ type: "text", text }], isError: true });
  const callTool = async (tool, args) => {
    st.log.push({ tool, args });
    if (throwOn && throwOn(tool, args)) throw new Error("request failed or timed out");
    const k = `${tool}.${args.action ?? ""}`;
    if (fail[k]) return err(fail[k]);
    if (tool === "search_leads" && args.filters) return ok({ _metadata: { total: all.length, limit: 25 }, leads: all });
    if (tool === "search_leads" && args.ids) {
      const lead = { leadId: Number(ID), firstName: "Test", lastName: "Testerson", phones: [...st.phones], emails: [...st.emails], leadPropertyList: st.props.map((p) => ({ ...p })) };
      return ok({ results: [{ id: ID, ok: true, data: { lead } }] });
    }
    if (tool === "search_lead_activities" && args.id) {
      const n = st.notes.find((x) => String(x.noteId) === args.id);
      if (n && st.lagLeft > 0) { st.lagLeft -= 1; return ok({ note: { noteId: n.noteId, content: "" } }); }
      return n ? ok({ note: { noteId: n.noteId, content: lag === true ? "" : n.content } }) : err("not found");
    }
    if (tool === "search_lead_activities") return ok({ notes: st.notes.map((n) => ({ noteId: n.noteId, content: n.content })) });
    if (tool === "search_tasks" && args.id) {
      const t = st.tasks.find((x) => x.id === args.id);
      return t ? ok({ data: { id: t.id, content: t.content, endAt: t.endAt } }) : err("not found");
    }
    if (tool === "search_tasks") return ok({ total: st.tasks.length, page: 0, pageSize: st.tasks.length, items: st.tasks.map((t) => ({ ...t })) });
    if (tool === "manage_leads" && args.action === "add_note") {
      const n = { noteId: 900 + st.notes.length, content: args.fields.content };
      st.notes.push(n);
      return ok({ noteId: n.noteId });
    }
    if (tool === "manage_leads" && args.action === "update") {
      if (args.fields.phones) st.phones = [...args.fields.phones];
      if (args.fields.emails) st.emails = [...args.fields.emails];
      return ok({ results: [{ id: ID, ok: true, data: {} }] });
    }
    if (tool === "manage_leads" && args.action === "update_property") {
      // as real Lofty (probed on the test lead, 2026-11-30): every call ADDS a property, even for an address he has; the mailing flag moves to it
      if (args.fields.mailAddress === true) st.props.forEach((p) => { p.mailAddress = false; });
      st.props.push({ ...args.fields, mailAddress: args.fields.mailAddress === true });
      return ok({ results: [{ id: ID, ok: true, data: { leadId: Number(ID) } }] });
    }
    if (tool === "manage_tasks" && args.action === "create") {
      const t = { id: `${800 + st.tasks.length}-task`, content: args.fields.content, endAt: args.fields.endAt };
      st.tasks.push(t);
      return ok({ data: { id: t.id, type: "TASK", message: "Calendar created successfully" } });
    }
    return err("unexpected call");
  };
  return { st, callTool };
}
const writes = (st) => st.log.filter((c) => c.tool.startsWith("manage_"));
const noSleep = async () => {};

test("a first Send: name search pins, one read, then note and task; read back by id and confirmed", async () => {
  const f = fakeLofty();
  const out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("She liked the kitchen.")], tasks: [task("Call Test Testerson\n\nFrom the memo: \"call him\"", "2026-12-01T09:00:00-08:00")] }), cfg: cfg(), callTool: f.callTool });
  assert.equal(out.result, "applied");
  assert.equal(out.lead_id, ID);
  assert.deepEqual(f.st.log.slice(0, 2).map((c) => c.tool), ["search_leads", "search_leads"]);
  assert.deepEqual(f.st.log[0].args, { filters: { key: "Test Testerson" } });
  assert.ok(!f.st.log.some((c) => c.tool === "search_lead_activities" && c.args.lead_id), "a first Send does not read the notes");
  assert.deepEqual(writes(f.st).map((c) => `${c.tool}.${c.args.action}`), ["manage_leads.add_note", "manage_tasks.create"]);
  const t = writes(f.st)[1].args;
  assert.deepEqual(Object.keys(t), ["action", "fields"]);            // no `kind`
  assert.equal(t.fields.leadId, ID);
  assert.equal(t.fields.type, "Other");
  assert.equal(out.unconfirmed, 0);
  assert.ok(out.calls.filter((c) => c.tool.startsWith("manage_")).every((c) => c.confirmed === true));
  assert.equal(out.calls.filter((c) => c.tool === "search_leads" && c.read_contact).length, 1);
  assert.equal(out.lookup.status, "matched");
});

test("no lead, or two with the name: nothing written, and the name check's own answer comes back", async () => {
  for (const leads of [[], [{ leadId: 1, firstName: "Test", lastName: "Testerson" }, { leadId: 2, firstName: "Test", lastName: "Testerson" }]]) {
    const f = fakeLofty({ leads });
    const out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("x")] }), cfg: cfg(), callTool: f.callTool });
    assert.equal(out.result, "no_lead");
    assert.equal(writes(f.st).length, 0);
    assert.equal(out.lookup.status, leads.length ? "several" : "not_found");
  }
});

test("a chosen lead: pinned only if Lofty's answer holds it", async () => {
  const two = [{ leadId: 1111, firstName: "Test", lastName: "Testerson" }, { leadId: Number(ID), firstName: "Test", lastName: "Testerson" }];
  let f = fakeLofty({ leads: two });
  let out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("x")] }), cfg: cfg({ expectLeadId: ID }), callTool: f.callTool });
  assert.equal(out.result, "applied");
  assert.equal(writes(f.st)[0].args.lead_id, ID);
  f = fakeLofty({ leads: two });
  out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("x")] }), cfg: cfg({ expectLeadId: "9999" }), callTool: f.callTool });
  assert.equal(out.result, "no_lead");
  assert.equal(writes(f.st).length, 0);
});

test("the plan and the guard naming different leads: nothing at all is called", async () => {
  const f = fakeLofty();
  const out = await applyPlan({ sleep: noSleep, plan: plan({ lead: { firstname: "Other", lastname: "Person" }, notes: [note("x")] }), cfg: cfg(), callTool: f.callTool });
  assert.equal(out.result, "error");
  assert.equal(f.st.log.length, 0);
});

test("the guard refuses a write: recorded with its words, never sent; the other items go on", async () => {
  const f = fakeLofty();
  const c = cfg();
  c.allowedFields = { ...FIELDS, "manage_tasks.create": ["type", "content", "leadId", "endAt"] };      // assignedRole not allowed
  const out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("n")], tasks: [task("t", "2026-12-01T09:00:00-08:00")] }), cfg: c, callTool: f.callTool });
  assert.equal(out.result, "partial");
  assert.deepEqual(writes(f.st).map((x) => x.args.action), ["add_note"]);
  const refused = out.calls.find((x) => x.tool === "manage_tasks");
  assert.equal(refused.isError, true);
  assert.match(refused.text, /^lofty-guard: manage_tasks.create may not set: assignedRole/);
});

test("Lofty refuses one item: the rest still go", async () => {
  const f = fakeLofty({ fail: { "manage_leads.add_note": "The Lofty API returned HTTP 403: no permission" } });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("n")], tasks: [task("t", "2026-12-01T09:00:00-08:00")] }), cfg: cfg(), callTool: f.callTool });
  assert.equal(out.result, "partial");
  assert.ok(out.report.blocked_or_failed.some((x) => x.includes("HTTP 403")));
  assert.equal(writes(f.st).filter((x) => x.tool === "manage_tasks").length, 1);
});

test("a request that fails mid-run stops the run (state unknown)", async () => {
  const f = fakeLofty({ throwOn: (tool) => tool === "manage_tasks" });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("n")], tasks: [task("t1", "2026-12-01T09:00:00-08:00", "111111"), task("t2", "2026-12-02T09:00:00-08:00", "222222")] }), cfg: cfg(), callTool: f.callTool });
  assert.equal(out.result, "partial");
  assert.equal(f.st.log.filter((c) => c.tool === "manage_tasks").length, 1);
});

const contactCfg = (phone) => cfg({ contact: { memoId: MEMO, phone } });

test("add a phone: his numbers in order plus the new one; already there: nothing", async () => {
  let f = fakeLofty({ phones: ["5550001111"] });
  let out = await applyPlan({ sleep: noSleep, plan: plan({ contact: { phone: { value: "503 555 0142", mode: "add" } } }), cfg: contactCfg({ mode: "add", value: "503 555 0142" }), callTool: f.callTool });
  assert.equal(out.result, "applied");
  assert.deepEqual(f.st.phones, ["5550001111", "5035550142"]);
  f = fakeLofty({ phones: ["(503) 555-0142"] });
  out = await applyPlan({ sleep: noSleep, plan: plan({ contact: { phone: { value: "503 555 0142", mode: "add" } } }), cfg: contactCfg({ mode: "add", value: "503 555 0142" }), callTool: f.callTool });
  assert.equal(writes(f.st).length, 0);
  assert.ok(out.report.skipped.includes("phone: already on the lead"));
});

test("replace a phone: the audit note naming the old numbers first, then the update", async () => {
  const f = fakeLofty({ phones: ["5550001111", "5550002222"] });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ contact: { phone: { value: "5035550142", mode: "replace" } } }), cfg: contactCfg({ mode: "replace", value: "5035550142" }), callTool: f.callTool });
  assert.equal(out.result, "applied");
  const w = writes(f.st);
  assert.deepEqual(w.map((x) => x.args.action), ["add_note", "update"]);
  assert.equal(w[0].args.fields.content, `Contact changed from 5550001111, 5550002222 to 5035550142. [contact-change ${MEMO}]`);
  assert.deepEqual(f.st.phones, ["5035550142"]);
});

test("replace: a failed audit note means no update", async () => {
  const f = fakeLofty({ phones: ["5550001111"], fail: { "manage_leads.add_note": "The Lofty API returned HTTP 500" } });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ contact: { phone: { value: "5035550142", mode: "replace" } } }), cfg: contactCfg({ mode: "replace", value: "5035550142" }), callTool: f.callTool });
  assert.deepEqual(writes(f.st).map((x) => x.args.action), ["add_note"]);
  assert.deepEqual(f.st.phones, ["5550001111"]);
  assert.ok(out.report.blocked_or_failed.some((x) => x.includes("not replaced")));
});

test("replace after a cut-short run (the audit note is there): only the update", async () => {
  const f = fakeLofty({ phones: ["5550001111"], notes: [`Contact changed from 5550001111 to 5035550142. [contact-change ${MEMO}]`] });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ contact: { phone: { value: "5035550142", mode: "replace" } } }), cfg: contactCfg({ mode: "replace", value: "5035550142" }), callTool: f.callTool, prior: true });
  assert.deepEqual(writes(f.st).map((x) => x.args.action), ["update"]);
  assert.equal(out.result, "applied");
});

test("contact mode off (the old rule): written only when he has none", async () => {
  let f = fakeLofty({ phones: [] });
  await applyPlan({ sleep: noSleep, plan: plan({ contact: { phone: { value: "5035550142", mode: null } } }), cfg: cfg(), callTool: f.callTool });
  assert.deepEqual(f.st.phones, ["5035550142"]);
  f = fakeLofty({ phones: ["5550001111"] });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ contact: { phone: { value: "5035550142", mode: null } } }), cfg: cfg(), callTool: f.callTool });
  assert.equal(writes(f.st).length, 0);
  assert.ok(out.report.skipped.some((x) => x.startsWith("phone: he already has one")));
});

test("two identical reminders, one already in Lofty: the other is still written", async () => {
  const t1 = task("Call him", "2026-12-01T09:00:00-08:00", "222222");
  const f = fakeLofty({ tasks: [{ content: t1.content, endAt: t1.endAt }] });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ tasks: [t1, { ...t1 }] }), cfg: cfg(), callTool: f.callTool, prior: true });
  assert.equal(writes(f.st).length, 1);
  assert.equal(out.report.skipped.filter((x) => x === "reminder: already in Lofty").length, 1);
});

test("a property whose address he already has is left as it is (updating one is not confirmed)", async () => {
  const f = fakeLofty({ props: [{ streetAddress: "12 Oak Lane", mailAddress: false }] });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ properties: [{ address: "12 oak lane", fields: { streetAddress: "12 oak lane", bedrooms: 4 } }] }), cfg: cfg(), callTool: f.callTool });
  assert.equal(writes(f.st).length, 0);
  assert.ok(out.report.skipped[0].includes("left as it is"));
});

test("mailing address only when he has none; a new property address is added", async () => {
  let f = fakeLofty({ props: [{ streetAddress: "1234 Test ave", mailAddress: true }] });
  let out = await applyPlan({ sleep: noSleep, plan: plan({ mailing_address: "9 New St", properties: [{ address: "12 Oak Lane", fields: { streetAddress: "12 Oak Lane", bedrooms: 3 } }] }), cfg: cfg(), callTool: f.callTool });
  assert.deepEqual(writes(f.st).map((x) => x.args.fields.streetAddress), ["12 Oak Lane"]);
  assert.ok(out.report.skipped.includes("mailing address: he already has one"));
  assert.equal(f.st.props.length, 2);
  assert.ok(out.calls.find((c) => c.args?.fields?.streetAddress === "12 Oak Lane").confirmed);
  f = fakeLofty({ props: [] });
  out = await applyPlan({ sleep: noSleep, plan: plan({ mailing_address: "9 New St" }), cfg: cfg(), callTool: f.callTool });
  assert.deepEqual(writes(f.st)[0].args.fields, { streetAddress: "9 New St", mailAddress: true });
});

test("a re-send: the old whole-memo tag means already applied, nothing written", async () => {
  const f = fakeLofty({ notes: [`Met him. [memo ${MEMO}]`] });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("Met him.")] }), cfg: cfg(), callTool: f.callTool, prior: true });
  assert.equal(out.result, "already_applied");
  assert.equal(writes(f.st).length, 0);
});

test("a re-send: an item whose tag AND text are in Lofty is skipped; a different item with a similar place is written", async () => {
  const n1 = note("First note.", "111111");
  const t1 = task("Call him", "2026-12-01T09:00:00-08:00", "222222");
  const t2 = task("Text him", "2026-12-02T09:00:00-08:00", "333333");
  const f = fakeLofty({ notes: [n1.content], tasks: [{ content: t1.content, endAt: "2026-12-01T17:00:00Z" }] });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [n1], tasks: [t1, t2] }), cfg: cfg(), callTool: f.callTool, prior: true });
  assert.deepEqual(writes(f.st).map((x) => x.args.fields.content), [t2.content]);
  assert.ok(out.report.skipped.includes("note: already in Lofty"));
  assert.ok(out.report.skipped.includes("reminder: already in Lofty"));
});

test("a re-send: a tag that is there with different text does not count", async () => {
  const n1 = note("New words.", "111111");
  const f = fakeLofty({ notes: [`Old words. [memo ${MEMO} n-111111]`] });
  await applyPlan({ sleep: noSleep, plan: plan({ notes: [n1] }), cfg: cfg(), callTool: f.callTool, prior: true });
  assert.equal(writes(f.st).length, 1);
});

test("a re-send whose notes cannot be read: notes held back, tasks still go", async () => {
  const f = fakeLofty({ fail: { "search_lead_activities.": "The Lofty API returned HTTP 403" } });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("n")], tasks: [task("t", "2026-12-01T09:00:00-08:00")] }), cfg: cfg(), callTool: f.callTool, prior: true });
  assert.deepEqual(writes(f.st).map((x) => x.tool), ["manage_tasks"]);
  assert.ok(out.report.blocked_or_failed.some((x) => x.startsWith("note: could not check")));
});

test("read-back that does not see the note: not confirmed, and never written again", async () => {
  const f = fakeLofty({ lag: true });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("n")] }), cfg: cfg(), callTool: f.callTool });
  assert.equal(out.result, "applied");
  assert.equal(out.unconfirmed, 1);
  assert.equal(writes(f.st).length, 1);
});

test("dry run: reads and guard checks only, no write reaches Lofty (a replace included)", async () => {
  const f = fakeLofty({ phones: ["5550001111"] });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ contact: { phone: { value: "5035550142", mode: "replace" } }, notes: [note("n")], tasks: [task("t", "2026-12-01T09:00:00-08:00")] }),
    cfg: contactCfg({ mode: "replace", value: "5035550142" }), callTool: f.callTool, dryRun: true });
  assert.equal(writes(f.st).length, 0);
  assert.deepEqual(out.calls.filter((c) => c.dry_run).map((c) => c.args.action), ["add_note", "update", "add_note", "create"]);
  assert.ok(out.calls.every((c) => !c.isError), JSON.stringify(out.calls.filter((c) => c.isError)));
});

test("the write cap of the guard holds", async () => {
  const f = fakeLofty();
  const many = Array.from({ length: 30 }, (_, i) => task(`t${i}`, "2026-12-01T09:00:00-08:00", String(100000 + i)));
  const out = await applyPlan({ sleep: noSleep, plan: plan({ tasks: many }), cfg: cfg(), callTool: f.callTool });
  assert.equal(writes(f.st).length, 25);
  assert.equal(out.result, "partial");
});

test("checkPlan refuses a plan for another memo or a malformed item", () => {
  assert.equal(checkPlan(plan(), MEMO), null);
  assert.ok(checkPlan(plan({ memo_id: "EX-20261130-0900-222222" }), MEMO));
  assert.ok(checkPlan(plan({ notes: [{ content: "x", body: "x", tag: "[memo y]" }] }), MEMO));
  assert.ok(checkPlan(plan({ contact: { phone: { value: "1", mode: "overwrite" } } }), MEMO));
});

test("command line: a plan file whose sha256 is not the runner's is refused before Lofty is touched", () => {
  const dir = mkdtempSync(join(tmpdir(), "apply-"));
  mkdirSync(join(dir, MEMO));
  const raw = JSON.stringify(plan());
  writeFileSync(join(dir, MEMO, "apply-plan.json"), raw);
  const wrong = createHash("sha256").update(raw + " ").digest("hex");
  const p = spawnSync(process.execPath, [SCRIPT, MEMO, wrong], { env: { ...process.env, APPLY_OUT_DIR: dir, HOME: dir }, encoding: "utf8" });
  const out = JSON.parse(p.stdout.trim());
  assert.equal(out.result, "error");
  assert.match(out.report.blocked_or_failed[0], /not the one the runner wrote/);
  const right = createHash("sha256").update(raw).digest("hex");
  const q = spawnSync(process.execPath, [SCRIPT, MEMO, right, "--rm"], { env: { ...process.env, APPLY_OUT_DIR: dir, HOME: dir }, encoding: "utf8" });
  assert.match(JSON.parse(q.stdout.trim()).report.blocked_or_failed[0], /bad arguments/);
  const r = spawnSync(process.execPath, [SCRIPT, MEMO, right], { env: { ...process.env, APPLY_OUT_DIR: dir, HOME: dir }, encoding: "utf8" });
  assert.match(JSON.parse(r.stdout.trim()).report.blocked_or_failed[0], /no valid lofty-guard.json/);
});

test("a fixed lead list (the older mode): the one listed lead with the name is used, and nothing else", async () => {
  const two = [{ leadId: 1111, firstName: "Test", lastName: "Testerson" }, { leadId: Number(ID), firstName: "Test", lastName: "Testerson" }];
  let f = fakeLofty({ leads: two });
  let out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("x")] }), cfg: cfg({ allowedLeadIds: [ID] }), callTool: f.callTool });
  assert.equal(out.result, "applied");
  assert.equal(writes(f.st)[0].args.lead_id, ID);
  f = fakeLofty({ leads: two });
  out = await applyPlan({ sleep: noSleep, plan: plan({ notes: [note("x")] }), cfg: cfg({ allowedLeadIds: ["1111", ID] }), callTool: f.callTool });
  assert.equal(out.result, "no_lead");
  assert.equal(writes(f.st).length, 0);
});

test("read-back waits out Lofty's read lag: seen on the second look is confirmed", async () => {
  const f = fakeLofty({ lagReads: 1 });
  const waited = [];
  const out = await applyPlan({ sleep: async (ms) => waited.push(ms), plan: plan({ notes: [note("n")] }), cfg: cfg(), callTool: f.callTool });
  assert.equal(out.unconfirmed, 0);
  assert.deepEqual(waited, [2000]);
  assert.equal(writes(f.st).length, 1);
});

test("replace the mailing address: written with the flag (the old one stays a property), read back with the flag", async () => {
  const f = fakeLofty({ props: [{ streetAddress: "1234 Test ave", mailAddress: true }] });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ mailing_address: "12345 South Avenue West", address_mode: "replace" }), cfg: cfg(), callTool: f.callTool });
  assert.deepEqual(writes(f.st).map((w) => w.args.fields), [{ streetAddress: "12345 South Avenue West", mailAddress: true }]);
  assert.deepEqual(f.st.props.map((p) => [p.streetAddress, p.mailAddress]), [["1234 Test ave", false], ["12345 South Avenue West", true]]);
  assert.equal(out.unconfirmed, 0);
});

test("keep (or no choice) with a mailing address on file: nothing written", async () => {
  for (const mode of ["keep", null]) {
    const f = fakeLofty({ props: [{ streetAddress: "1234 Test ave", mailAddress: true }] });
    const out = await applyPlan({ sleep: noSleep, plan: plan({ mailing_address: "12345 South Avenue West", address_mode: mode }), cfg: cfg(), callTool: f.callTool });
    assert.equal(writes(f.st).length, 0);
    assert.ok(out.report.skipped.includes("mailing address: he already has one"));
  }
});

test("a mailing address that is already one of his properties is never written again (Lofty would add a duplicate)", async () => {
  const f = fakeLofty({ props: [{ streetAddress: "1234 Test ave", mailAddress: true }, { streetAddress: "12 Oak Lane", mailAddress: false }] });
  const out = await applyPlan({ sleep: noSleep, plan: plan({ mailing_address: "12 oak lane", address_mode: "replace" }), cfg: cfg(), callTool: f.callTool });
  assert.equal(writes(f.st).length, 0);
  assert.match(out.report.skipped[0], /already one of his properties/);
  assert.ok(checkPlan(plan({ address_mode: "overwrite" }), MEMO));
});
