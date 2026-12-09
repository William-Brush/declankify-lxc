// node --test pi/client-template/tests/lofty-guard.test.mjs   (Node 22+, no dependencies)
import test from "node:test";
import assert from "node:assert/strict";
import { decide, leadIdsIn, consider, observe, loadConfig, isNameSearch, nameMatches, leadIdOf, singleName } from "../extensions/lofty-guard.js";
import { writeFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const cfg = () => ({
  allowedLeadIds: ["100001"],
  allowedWrites: { manage_leads: ["update", "update_property", "add_note"], manage_tasks: ["create"] },
  allowedFields: {
    "manage_leads.update": ["firstName", "lastName", "phones", "emails"],
    "manage_leads.update_property": ["streetAddress", "mailAddress", "price", "bedrooms", "bathrooms", "squareFeet", "propertyType", "note"],
    "manage_leads.add_note": ["content", "isPin"],
    "manage_tasks.create": ["type", "content", "leadId", "endAt", "assignedRole"],
  },
  readTools: ["search_leads", "search_lead_activities", "search_tasks"],
  maxWritesPerRun: 3,
});
const run = (tool, input, c = cfg(), s = { writes: 0 }) => decide(`mcp__lofty__${tool}`, input, c, s);

test("no config blocks everything", () => assert.match(decide("mcp__lofty__search_leads", {}, null, { writes: 0 }), /no valid/));
test("non-lofty tools are blocked", () => assert.match(decide("bash", { command: "ls" }, cfg(), { writes: 0 }), /not allowed/));
test("search tools pass", () => assert.equal(run("search_leads", { filters: { key: "anyone" } }), null));
test("unlisted search tool is blocked", () => assert.match(run("search_team_config", {}), /not an allowed tool/));
test("note on the test lead passes", () => assert.equal(run("manage_leads", { action: "add_note", lead_id: "100001", fields: { content: "x", isPin: false } }), null));
test("note on another lead is blocked", () => assert.match(run("manage_leads", { action: "add_note", lead_id: "100002", fields: {} }), /not on the allowed list/));
test("numeric id equal to allowed id passes", () => assert.equal(run("manage_leads", { action: "update", ids: [100001], fields: {} }), null));
test("mixed ids block if any is foreign", () => assert.match(run("manage_leads", { action: "update", ids: ["100001", "100002"] }), /100002/));
test("task create uses fields.leadId", () => assert.equal(run("manage_tasks", { action: "create", fields: { leadId: 100001, type: "Other" } }), null));
test("task create for another lead is blocked", () => assert.match(run("manage_tasks", { action: "create", fields: { leadId: 100002 } }), /not on the allowed list/));
test("create lead is blocked", () => assert.match(run("manage_leads", { action: "create", fields: { firstName: "A" } }), /not an allowed action/));
test("trash is blocked", () => assert.match(run("manage_leads", { action: "trash", ids: ["100001"], fields: { reason: "x" } }), /not an allowed action/));
test("task delete is blocked", () => assert.match(run("manage_tasks", { action: "delete", ids: ["1-task"] }), /not an allowed action/));
test("send_message is blocked", () => assert.match(run("send_message", { lead_id: "100001", channel: "sms", body: "hi" }), /not an allowed tool/));
test("confirm_token is refused", () => assert.match(run("manage_leads", { action: "add_note", lead_id: "100001", confirm_token: "abc" }), /confirm_token/));
test("write with no lead id is blocked", () => assert.match(run("manage_leads", { action: "update", fields: { firstName: "A" } }), /names no lead id/));
test("unsafe big number id is blocked", () => assert.match(run("manage_leads", { action: "add_note", lead_id: 9007199254740993 }), /too large/));
test("update cannot set tags, stage, owner or visibility", () => {
  for (const f of ["tags", "stage", "assignedUserId", "isHidden", "cannotCall", "tagsAdd"]) {
    assert.match(run("manage_leads", { action: "update", lead_id: "100001", fields: { [f]: "x" } }), /may not set/, f);
  }
});
test("update may set a name, phone and email", () => assert.equal(run("manage_leads", { action: "update", lead_id: "100001", fields: { firstName: "A", phones: ["1"], emails: ["a@b.c"] } }), null));
test("update_property may not set an id (it would edit an existing record)", () => assert.match(run("manage_leads", { action: "update_property", lead_id: "100001", fields: { id: 5, streetAddress: "x" } }), /may not set: id/));
test("task create may not set an owner or participants", () => assert.match(run("manage_tasks", { action: "create", fields: { leadId: "100001", type: "Appointment", ownerUserId: 7 } }), /may not set: ownerUserId/));
test("unknown top-level argument is refused", () => assert.match(run("manage_leads", { action: "add_note", lead_id: "100001", owner: "x@y.z" }), /may not use: owner/));
// ---- `kind` on manage_tasks.create: exactly "task", nowhere else (the model passes it by habit; Lofty defaults to a task) ----
const TASK = { action: "create", fields: { leadId: "100001", type: "Other", content: "x", endAt: "2026-12-04T09:00:00-08:00", assignedRole: "Agent" } };
test('kind:"task" on manage_tasks.create is allowed', () => assert.equal(run("manage_tasks", { ...TASK, kind: "task" }), null));
test("manage_tasks.create without kind is still allowed", () => assert.equal(run("manage_tasks", TASK), null));
test("every other kind value is refused", () => {
  for (const k of ["showing", "Task", "task ", " task", "TASK", "tasks", "", null, 0, 1, true, ["task"], { v: "task" }, undefined]) {
    assert.match(run("manage_tasks", { ...TASK, kind: k }), /may not use: kind/, JSON.stringify(k));
  }
});
test("kind inside fields is refused (not on the field list)", () => assert.match(run("manage_tasks", { action: "create", fields: { ...TASK.fields, kind: "task" } }), /may not set: kind/));
test("kind on manage_leads is refused even as task", () => assert.match(run("manage_leads", { action: "add_note", lead_id: "100001", kind: "task", fields: { content: "x" } }), /may not use: kind/));
test("kind:task does not excuse another extra key", () => assert.match(run("manage_tasks", { ...TASK, kind: "task", owner: "x@y.z" }), /may not use: owner/));
test("kind:task does not bypass confirm_token", () => assert.match(run("manage_tasks", { ...TASK, kind: "task", confirm_token: "abc" }), /confirm_token/));
test("kind:task does not make another action allowed", () => {
  for (const action of ["update", "delete", "complete", "cancel", "add_feedback"]) {
    assert.match(run("manage_tasks", { action, ids: ["1-task"], kind: "task" }), /not an allowed action/, action);
  }
});
test("a task for the wrong lead is still refused with kind:task", () => assert.match(run("manage_tasks", { ...TASK, fields: { ...TASK.fields, leadId: "100002" }, kind: "task" }), /not on the allowed list/));
test("a task with no lead id is still refused with kind:task", () => assert.match(run("manage_tasks", { action: "create", fields: { content: "x" }, kind: "task" }), /names no lead id/));
test("pin mode: kind:task before the lead is confirmed is refused on the lead", () =>
  assert.match(run("manage_tasks", { ...TASK, kind: "task" }, { ...cfg(), allowedLeadIds: [], leadName: { firstname: "Test", lastname: "Testerson" } }), /no lead has been confirmed/));

test("an action with no field list is blocked", () => {
  const c = cfg();
  delete c.allowedFields["manage_leads.add_note"];
  assert.match(run("manage_leads", { action: "add_note", lead_id: "100001" }, c), /no field list/);
});
test("fields must be an object", () => assert.match(run("manage_leads", { action: "add_note", lead_id: "100001", fields: "content" }), /must be an object/));
test("write limit applies", () => {
  const s = { writes: 0 };
  const c = cfg();
  for (let i = 0; i < 3; i++) assert.equal(run("manage_leads", { action: "add_note", lead_id: "100001" }, c, s), null);
  assert.match(run("manage_leads", { action: "add_note", lead_id: "100001" }, c, s), /write limit/);
});
test("empty allow-list and no pin blocks all writes", () => assert.match(run("manage_leads", { action: "add_note", lead_id: "100001" }, { ...cfg(), allowedLeadIds: [] }), /no lead has been confirmed/));
test("leadIdsIn finds every spot", () => assert.deepEqual(leadIdsIn({ lead_id: 1, leadId: 2, ids: [3, 4], fields: { leadId: 5 } }), [1, 2, 3, 4, 5]));

// ---- pin mode (allowedLeadIds empty): the lead is the one a name search for the reviewed name returns exactly once ----
const pinCfg = () => ({ ...cfg(), allowedLeadIds: [], leadName: { firstname: "Test", lastname: "Testerson" } });
const text = (o) => [{ type: "text", text: JSON.stringify(o) }];
const lead = (id, first, last) => ({ leadId: id, firstName: first, lastName: last });
const nameSearch = { filters: { key: "Test Testerson" } };
const see = (input, leads, { isError = false, c = pinCfg(), s = { writes: 0, pinned: null }, structured } = {}) => {
  consider("mcp__lofty__search_leads", input, structured ? [] : text({ _metadata: { total: leads.length }, leads }), structured, isError, c, s);
  return s;
};
const note = (id) => ({ action: "add_note", lead_id: id, fields: { content: "x" } });

test("pin: exactly one lead with the reviewed name is pinned, and only that lead can be written to", () => {
  const s = see(nameSearch, [lead(5001, "Test", "Testerson")]);
  assert.equal(s.pinned, "5001");
  assert.equal(run("manage_leads", note("5001"), pinCfg(), s), null);
  assert.match(run("manage_leads", note("5002"), pinCfg(), s), /not the lead this memo was confirmed for/);
  assert.match(run("manage_tasks", { action: "create", fields: { leadId: "5002" } }, pinCfg(), s), /not the lead this memo was confirmed for/);
  assert.match(run("manage_leads", { action: "update", ids: ["5001", "5002"] }, pinCfg(), s), /5002/);
});
test("pin: before any search, a write is blocked and the reason tells the model what to do", () => {
  assert.match(run("manage_leads", note("5001"), pinCfg(), { writes: 0, pinned: null }), /search for the lead by name/);
});
test("pin: two leads with that name pin nothing (a duplicate is for a person to resolve)", () => {
  const s = see(nameSearch, [lead(5001, "Test", "Testerson"), lead(5002, "Test", "Testerson")]);
  assert.equal(s.pinned, null);
});
test("pin: one lead with a different name pins nothing", () => assert.equal(see(nameSearch, [lead(5003, "Tess", "Testerson")]).pinned, null));
test("pin: a search by id never pins, even for a lead with the reviewed name", () => {
  assert.equal(see({ ids: ["5001"] }, [lead(5001, "Test", "Testerson")]).pinned, null);
  assert.equal(see({ filters: { key: "Test Testerson" }, ids: ["5001"] }, [lead(5001, "Test", "Testerson")]).pinned, null);
});
test("pin: an error result never pins", () => assert.equal(see(nameSearch, [lead(5001, "Test", "Testerson")], { isError: true }).pinned, null));
test("pin: no results, or a result that is not JSON, pins nothing", () => {
  assert.equal(see(nameSearch, []).pinned, null);
  const s = { writes: 0, pinned: null };
  consider("mcp__lofty__search_leads", nameSearch, [{ type: "text", text: "not json" }], undefined, false, pinCfg(), s);
  assert.equal(s.pinned, null);
});
test("pin: the first pin stands; a later search cannot move it", () => {
  const s = see(nameSearch, [lead(5001, "Test", "Testerson")]);
  see(nameSearch, [lead(5009, "Test", "Testerson")], { s });
  assert.equal(s.pinned, "5001");
});
test("pin: case and spacing do not matter, and a missing last name matches on the first name", () => {
  assert.equal(see(nameSearch, [lead(5001, "  test ", "TESTERSON")]).pinned, "5001");
  assert.equal(see({ filters: { key: "Test" } }, [lead(5004, "Test", "Anything")], { c: { ...pinCfg(), leadName: { firstname: "Test", lastname: null } } }).pinned, "5004");
});
test("pin: structured content works too", () => assert.equal(see(nameSearch, null, { structured: { leads: [lead(7, "Test", "Testerson")] } }).pinned, "7"));
test("pin: only search_leads can pin", () => {
  const s = { writes: 0, pinned: null };
  consider("mcp__lofty__search_lead_activities", nameSearch, text({ leads: [lead(5001, "Test", "Testerson")] }), undefined, false, pinCfg(), s);
  assert.equal(s.pinned, null);
});
test("pin: a fixed allowed list still works as before and never pins", () => {
  const s = see(nameSearch, [lead(5001, "Test", "Testerson")], { c: cfg() });
  assert.equal(s.pinned, null);
  assert.equal(run("manage_leads", note("100001"), cfg(), s), null);
  assert.match(run("manage_leads", note("5001"), cfg(), s), /not on the allowed list/);
});
test("pin: an unsafe big id is not pinned", () => assert.equal(see(nameSearch, [lead(9007199254740993, "Test", "Testerson")]).pinned, null));
test("config: pin mode needs the reviewed name, or the config is invalid and everything is blocked", () => {
  const dir = mkdtempSync(join(tmpdir(), "guard-"));
  const write = (o) => { const f = join(dir, "g.json"); writeFileSync(f, JSON.stringify(o)); return f; };
  const base = { allowedLeadIds: [], allowedWrites: { manage_leads: ["add_note"] } };
  assert.equal(loadConfig(write(base)), null);
  assert.equal(loadConfig(write({ ...base, leadName: { firstname: "  " } })), null);
  assert.equal(loadConfig(write({ ...base, leadName: { firstname: "Test", lastname: "Testerson" } })).leadName.firstname, "Test");
  assert.notEqual(loadConfig(write({ ...base, allowedLeadIds: ["1"] })), null);        // a fixed list needs no name
});

// ---- the pin trusts only a plain name search ----
const one = [lead(5001, "Test", "Testerson")];
test("pin gap: a search with any extra argument pins nothing, even when it returns one lead with the reviewed name", () => {
  for (const extra of [{ limit: 1 }, { cursor: "abc" }, { sort: "A2Z" }, { scope: "leads" }, { group_by: "stage" }, { metric: "count" }, { lead_id: "5001" }, { ids: null }]) {
    assert.equal(see({ ...nameSearch, ...extra }, one).pinned, null, JSON.stringify(extra));
  }
});
test("pin gap: a second filter, or no key, pins nothing", () => {
  assert.equal(see({ filters: { key: "Test Testerson", stage: "Active" } }, one).pinned, null);
  assert.equal(see({ filters: { stage: "Active" } }, one).pinned, null);
  assert.equal(see({ filters: {} }, one).pinned, null);
  assert.equal(see({}, one).pinned, null);
});
test("pin gap: filters must be an object and key a string", () => {
  assert.equal(see({ filters: "Test Testerson" }, one).pinned, null);
  assert.equal(see({ filters: ["Test Testerson"] }, one).pinned, null);
  assert.equal(see({ filters: { key: 5 } }, one).pinned, null);
  assert.equal(see(null, one).pinned, null);
});
test("pin gap: the plain name search still pins", () => assert.equal(see(nameSearch, one).pinned, "5001"));
test("isNameSearch is exact", () => {
  assert.equal(isNameSearch({ filters: { key: "x" } }), true);
  assert.equal(isNameSearch({ filters: { key: "x" }, limit: 5 }), false);
  assert.equal(isNameSearch(undefined), false);
});

// ---- Lofty's own total: a partial page is never a single lead ----
const seeTotal = (leads, total, c = pinCfg()) => {
  const s = { writes: 0, pinned: null };
  consider("mcp__lofty__search_leads", nameSearch, text({ _metadata: { total }, leads }), undefined, false, c, s);
  return s;
};
test("total: one lead on the page but a total of two pins nothing (a narrowed or partial result)", () => {
  assert.equal(seeTotal(one, 2).pinned, null);
  assert.equal(seeTotal(one, 0).pinned, null);
  assert.equal(seeTotal(one, "1").pinned, null);
  assert.equal(seeTotal(one, null).pinned, null);
});
test("total: a total of one pins; a result with no _metadata at all still works as before", () => {
  assert.equal(seeTotal(one, 1).pinned, "5001");
  const s = { writes: 0, pinned: null };
  consider("mcp__lofty__search_leads", nameSearch, text({ leads: one }), undefined, false, pinCfg(), s);
  assert.equal(s.pinned, "5001");
});
test("total also read from structured content", () => {
  const s = { writes: 0, pinned: null };
  consider("mcp__lofty__search_leads", nameSearch, [], { leads: one, _metadata: { total: 3 } }, false, pinCfg(), s);
  assert.equal(s.pinned, null);
});

// ---- expectLeadId: the client chose one of several same-named leads; the choice is checked live ----
const expectCfg = (id = "5002") => ({ ...pinCfg(), expectLeadId: id });
const several = [lead(5001, "Test", "Testerson"), lead(5002, "Test", "Testerson"), lead(5003, "Test", "Testerson")];
test("expectLeadId: the chosen lead is pinned even though the result holds several", () => {
  assert.equal(seeTotal(several, 3, expectCfg()).pinned, "5002");
  assert.equal(see(nameSearch, several, { c: expectCfg("5003") }).pinned, "5003");
});
test("expectLeadId: a chosen id that is not in Lofty's answer pins nothing (a stale or planted id is harmless)", () => {
  assert.equal(seeTotal(several, 3, expectCfg("9999")).pinned, null);
  assert.equal(seeTotal([], 0, expectCfg()).pinned, null);
});
test("expectLeadId: the chosen id must also carry the reviewed name", () => {
  assert.equal(seeTotal([lead(5001, "Test", "Testerson"), lead(5002, "Someone", "Else")], 2, expectCfg("5002")).pinned, null);
});
test("expectLeadId: the id twice in a result pins nothing (ambiguous)", () => {
  assert.equal(seeTotal([lead(5002, "Test", "Testerson"), lead(5002, "Test", "Testerson")], 2, expectCfg()).pinned, null);
});
test("expectLeadId: still only a plain name search, still an error never pins, the first pin stands", () => {
  const s1 = { writes: 0, pinned: null };
  consider("mcp__lofty__search_leads", { ...nameSearch, limit: 1 }, text({ leads: several }), undefined, false, expectCfg(), s1);
  assert.equal(s1.pinned, null);
  assert.equal(see(nameSearch, several, { c: expectCfg(), isError: true }).pinned, null);
  const s2 = see(nameSearch, several, { c: expectCfg("5002") });
  consider("mcp__lofty__search_leads", nameSearch, text({ leads: several }), undefined, false, expectCfg("5003"), s2);
  assert.equal(s2.pinned, "5002");
});
test("expectLeadId: writes go only to the chosen lead, and only after the search found it", () => {
  const c = expectCfg("5002");
  const s = { writes: 0, pinned: null };
  assert.match(run("manage_leads", note("5002"), c, s), /no lead has been confirmed/);          // nothing chosen is trusted before the live search
  consider("mcp__lofty__search_leads", nameSearch, text({ leads: several }), undefined, false, c, s);
  assert.equal(run("manage_leads", note("5002"), c, s), null);
  assert.match(run("manage_leads", note("5001"), c, s), /not the lead this memo was confirmed for/);
  assert.equal(run("manage_tasks", { action: "create", fields: { leadId: "5002", type: "Other" } }, c, s), null);
  assert.match(run("manage_tasks", { action: "create", fields: { leadId: "5003", type: "Other" } }, c, s), /not the lead this memo was confirmed for/);
});
test("the refusal before a lead is confirmed tells the model how to search", () => {
  assert.match(run("manage_leads", note("5001"), pinCfg(), { writes: 0, pinned: null }), /only filters\.key/);
});
test("config: expectLeadId must be digits, and cannot be combined with a fixed list", () => {
  const dir = mkdtempSync(join(tmpdir(), "guard-"));
  const write = (o) => { const f = join(dir, "g.json"); writeFileSync(f, JSON.stringify(o)); return f; };
  const base = { allowedLeadIds: [], leadName: { firstname: "Test", lastname: "Testerson" }, allowedWrites: { manage_leads: ["add_note"] } };
  assert.equal(loadConfig(write({ ...base, expectLeadId: "5002" })).expectLeadId, "5002");
  assert.equal(loadConfig(write(base)).expectLeadId, null);
  for (const bad of ["abc", "", "12 34", 5002, "9007199254740993", "-1", ["5002"]]) assert.equal(loadConfig(write({ ...base, expectLeadId: bad })), null, JSON.stringify(bad));
  assert.equal(loadConfig(write({ ...base, allowedLeadIds: ["1"], expectLeadId: "5002" })), null);
});
test("nameMatches and leadIdOf: the one rule", () => {
  const n = { firstname: "Test", lastname: "Testerson" };
  assert.equal(nameMatches(lead(1, "TEST", " testerson "), n), true);
  assert.equal(nameMatches(lead(1, "Test", "Other"), n), false);
  assert.equal(nameMatches(lead(1, "Test", "Anything"), { firstname: "Test", lastname: null }), true);
  assert.equal(nameMatches(lead(1, "Test", "Testerson"), { firstname: "" }), false);
  // one name only: it may be the first OR the last name ("Testerson" for Test Testerson, Will 2026-11-29)
  assert.equal(nameMatches(lead(1, "Test", "Testerson"), { firstname: "Testerson", lastname: null }), true);
  assert.equal(nameMatches(lead(1, "Test", "Testerson"), { firstname: " TESTERSON ", lastname: "" }), true);
  assert.equal(nameMatches(lead(1, "Test", "Testerson"), { firstname: "Testers", lastname: null }), false);
  assert.equal(nameMatches(lead(1, "Test", "Testerson"), { firstname: "Testerson", lastname: "Test" }), false);   // two names: still in order
  assert.equal(leadIdOf({ leadId: 5 }), "5");
  assert.equal(leadIdOf({ id: "7" }), "7");
  assert.equal(leadIdOf({ leadId: 9007199254740993 }), null);
  assert.equal(leadIdOf({}), null);
});

// ---- the search must be for the reviewed name (a narrowing key would let the model choose among same-named leads) ----
test("narrowing: a key that is not the reviewed name pins nothing, even when it returns one lead with that name", () => {
  for (const key of ["john@example.test", "555-0100", "Test Testerson Oak Street", "Test", "Testerson", "Test Testerson Jr", "someone else", ""]) {
    assert.equal(see({ filters: { key } }, one).pinned, null, JSON.stringify(key));
  }
});
test("narrowing: case, spacing and Unicode form of the reviewed name still pin", () => {
  assert.equal(see({ filters: { key: "  TEST   testerson " } }, one).pinned, "5001");
  assert.equal(see({ filters: { key: "Test Testerson" } }, one).pinned, "5001");
});
test("narrowing: with only a first name reviewed the key is that first name", () => {
  const c = { ...pinCfg(), leadName: { firstname: "Test", lastname: null } };
  assert.equal(see({ filters: { key: "Test" } }, one, { c }).pinned, "5001");
  assert.equal(see({ filters: { key: "Test Testerson" } }, one, { c }).pinned, null);
});
test("narrowing: expectLeadId still pins on a plain name search for the reviewed name only", () => {
  assert.equal(see({ filters: { key: "Test Testerson" } }, several, { c: expectCfg("5002") }).pinned, "5002");
});
test("total is read from the text copy when the structured copy has none", () => {
  const s = { writes: 0, pinned: null };
  consider("mcp__lofty__search_leads", nameSearch, text({ _metadata: { total: 2 }, leads: one }), { leads: one }, false, pinCfg(), s);
  assert.equal(s.pinned, null);
});
test("leadIdOf trims, so a padded id compares like the plain one", () => assert.equal(leadIdOf({ leadId: " 7002 " }), "7002"));

// ---- one name only (Will, 2026-11-29: the memo said "Testerson" and the lead is Test Testerson) ----
const oneNameCfg = () => ({ ...pinCfg(), leadName: { firstname: "Testerson", lastname: null } });
test("one name: a plain search for it pins the one lead whose LAST name it is", () => {
  assert.equal(see({ filters: { key: "Testerson" } }, [lead(5001, "Test", "Testerson")], { c: oneNameCfg() }).pinned, "5001");
});
test("one name: two leads carrying it (first or last) pin nothing", () => {
  assert.equal(see({ filters: { key: "Testerson" } }, [lead(5001, "Test", "Testerson"), lead(5002, "Testerson", "Smith")], { c: oneNameCfg() }).pinned, null);
});
test("one name: a lead where it is neither first nor last name pins nothing", () => {
  assert.equal(see({ filters: { key: "Testerson" } }, [lead(5001, "Test", "Testersonn")], { c: oneNameCfg() }).pinned, null);
});
test("one name: the apply step may never write firstName or lastName (it would rename the lead)", () => {
  const c = oneNameCfg(), s = see({ filters: { key: "Testerson" } }, [lead(5001, "Test", "Testerson")], { c });
  assert.equal(singleName(c), true);
  for (const f of [{ firstName: "Testerson" }, { lastName: "X" }, { firstName: "A", phones: ["1"] }]) {
    assert.match(decide("mcp__lofty__manage_leads", { action: "update", ids: ["5001"], fields: f }, c, s), /only one name was given/, JSON.stringify(f));
  }
  assert.equal(decide("mcp__lofty__manage_leads", { action: "update", ids: ["5001"], fields: { phones: ["1"] } }, c, s), null);   // a phone is still fine
  assert.equal(decide("mcp__lofty__manage_leads", note("5001"), c, s), null);
});
test("two names, or a fixed list: name fields stay allowed as before", () => {
  assert.equal(singleName(pinCfg()), false);
  assert.equal(singleName(cfg()), false);
  assert.equal(run("manage_leads", { action: "update", lead_id: "100001", fields: { firstName: "A" } }), null);
});


// ---- contact rules: replace or add a phone number or email (contact mode, decision 2026-11-29; Lofty's `update` sets the WHOLE list) ----
const MEMO = "EX-20261129-1201-367149";
const ccfg = (contact) => ({ ...cfg(), maxWritesPerRun: 10, contact: { memoId: MEMO, ...contact } });
const readLead = (s, id, phones, emails) => observe("mcp__lofty__search_leads", { ids: [id] },
  [{ type: "text", text: JSON.stringify({ results: [{ id, ok: true, data: { lead: { leadId: Number(id), firstName: "Test", lastName: "Testerson", phones, emails } } }] }) }], undefined, false, s);
const upd = (fields, id = "100001") => ({ action: "update", ids: [id], fields });
const SAVED = [{ type: "text", text: JSON.stringify({ noteId: 202388584 }) }];       // Lofty's own answer to a saved note
const wrote = (s, content, id = "100001", answer = SAVED) => observe("mcp__lofty__manage_leads", { action: "add_note", lead_id: id, fields: { content, isPin: false } }, answer, undefined, false, s);
const U = (input, c, s) => decide("mcp__lofty__manage_leads", input, c, s);

test("contact: a config with a bad contact section fails closed", () => {
  const dir = mkdtempSync(join(tmpdir(), "guard-"));
  const write = (contact) => { const f = join(dir, "g.json"); writeFileSync(f, JSON.stringify({ ...cfg(), contact })); return loadConfig(f); };
  assert.equal(write({ memoId: MEMO, phone: { mode: "replace", value: "503 5550142" } }).contact.phone.mode, "replace");
  for (const bad of [{ phone: { mode: "replace", value: "1" } }, { memoId: "bad id!", phone: { mode: "add", value: "1" } }, { memoId: MEMO, phone: { mode: "overwrite", value: "1" } },
                     { memoId: MEMO, phone: { mode: "add", value: "" } }, { memoId: MEMO, email: "a@b.c" }, "x", []]) {
    assert.equal(write(bad), null, JSON.stringify(bad));
  }
  assert.equal(loadConfig(join(dir, "g.json")), null);                        // the last write was a bad one
});
test("contact: without the section nothing changes (phones and emails by the field list alone)", () => {
  assert.equal(run("manage_leads", upd({ phones: ["1", "2"], emails: ["a@b.c"] })), null);
});
test("contact: phones or emails cannot be written before the lead was read", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } });
  assert.match(U(upd({ phones: ["5035550142"] }), c, { writes: 0 }), /read this lead first/);
});
test("contact: only a read of ONE lead by id, that returned that lead, counts", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } });
  const body = (id) => [{ type: "text", text: JSON.stringify({ results: [{ id, ok: true, data: { lead: { leadId: Number(id), phones: [], emails: [] } } }] }) }];
  for (const [input, id, err] of [[{ ids: ["100001", "100002"] }, "100001", false], [{ ids: ["100001"], limit: 5 }, "100001", false], [{ filters: { key: "x" } }, "100001", false],
                                  [{ ids: ["100001"] }, "100002", false], [{ ids: ["100001"] }, "100001", true]]) {
    const s = { writes: 0 };
    observe("mcp__lofty__search_leads", input, body(id), undefined, err, s);
    assert.match(U(upd({ phones: ["5035550142"] }), c, s), /read this lead first/, JSON.stringify([input, id, err]));
  }
});
test("contact: replace, lead has none: exactly the new number, no note needed", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100001", [], []);
  assert.equal(U(upd({ phones: ["5035550142"] }), c, s), null);
});
test("contact: replace, lead already has exactly that number: allowed, nothing is dropped", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100001", ["+1 (503) 555-0142"], []);
  assert.equal(U(upd({ phones: ["5035550142"] }), c, s), null);
});
test("contact: replace that drops a number needs the audit note first", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100001", ["5035550188"], []);
  assert.match(U(upd({ phones: ["5035550142"] }), c, s), /first write a note that contains the tag \[contact-change EX-20261129-1201-367149\]/);
  wrote(s, "Phone from memo: 503 5550142 (lead already has 5035550188). [memo EX-20261129-1201-367149]");   // the old rule's note: wrong tag
  assert.match(U(upd({ phones: ["5035550142"] }), c, s), /first write a note/);
  wrote(s, "Contact changed from 503 555 0188 to 503 5550142. [contact-change EX-20261129-1201-367149]");
  assert.equal(U(upd({ phones: ["5035550142"] }), c, s), null);
});
test("contact: the audit note must list EVERY number that is dropped, and be for this memo", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100001", ["5035550188", "5035559999"], []);
  wrote(s, "Contact changed from 503 555 0188 to 503 5550142. [contact-change EX-20261129-1201-367149]");   // misses the second number
  assert.match(U(upd({ phones: ["5035550142"] }), c, s), /first write a note/);
  wrote(s, "Contact changed from 5035559999 and 503-555-0188. [contact-change EX-OTHER-MEMO]");             // another memo's tag
  assert.match(U(upd({ phones: ["5035550142"] }), c, s), /first write a note/);
  wrote(s, "Was: 5035559999, 5035550188. [contact-change EX-20261129-1201-367149]");
  assert.equal(U(upd({ phones: ["5035550142"] }), c, s), null);
});
test("contact: an audit note that is already in Lofty (an earlier try) counts when the run READ it", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100001", ["5035550188"], []);
  observe("mcp__lofty__search_lead_activities", { scope: "lead", lead_id: "100001", channel: "note" },
    [{ type: "text", text: JSON.stringify({ notes: [{ content: "Contact changed from 5035550188 to 5035550142. [contact-change EX-20261129-1201-367149]" }] }) }], undefined, false, s);
  assert.equal(U(upd({ phones: ["5035550142"] }), c, s), null);
});
test("contact: a note that failed to save does not count", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100001", ["5035550188"], []);
  observe("mcp__lofty__manage_leads", { action: "add_note", lead_id: "100001", fields: { content: "5035550188 [contact-change EX-20261129-1201-367149]" } }, [], undefined, true, s);
  assert.match(U(upd({ phones: ["5035550142"] }), c, s), /first write a note/);
});
test("contact: replace must be exactly the new number: extra, old, wrong or duplicate values are refused", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100001", [], []);
  for (const list of [["5035550142", "5035550188"], ["5035550188"], ["5035550143"], ["5035550142", "5035550142"], [], "5035550142", [5035550142], ["x".repeat(201)], ["1", "2", "3", "4", "5", "6"]]) {
    assert.match(U(upd({ phones: list }), c, s), /lofty-guard/, JSON.stringify(list));
  }
});
test("contact: add is the current numbers in the same order plus the new one", () => {
  const c = ccfg({ phone: { mode: "add", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100001", ["5035550188", "5035559999"], []);
  assert.equal(U(upd({ phones: ["5035550188", "5035559999", "5035550142"] }), c, s), null);
  for (const list of [["5035550142"], ["5035550142", "5035550188", "5035559999"], ["5035550188", "5035550142"], ["5035550188", "5035559999"], ["5035550188", "5035559999", "5035550142", "1"]]) {
    assert.match(U(upd({ phones: list }), c, s), /adding a phone number/, JSON.stringify(list));
  }
});
test("contact: add when he already has the number leaves the list as it is", () => {
  const c = ccfg({ phone: { mode: "add", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100001", ["5035550188", "503-555-0142"], []);
  assert.equal(U(upd({ phones: ["5035550188", "503-555-0142"] }), c, s), null);
  assert.match(U(upd({ phones: ["5035550188"] }), c, s), /adding a phone number/);
});
test("contact: emails follow the same rules, compared without case", () => {
  const c = ccfg({ email: { mode: "replace", value: "New@Example.test" } }), s = { writes: 0 };
  readLead(s, "100001", [], ["old@example.test"]);
  assert.match(U(upd({ emails: ["new@example.test"] }), c, s), /first write a note/);
  wrote(s, "Contact changed from OLD@example.test to new@example.test. [contact-change EX-20261129-1201-367149]");
  assert.equal(U(upd({ emails: ["NEW@example.test"] }), c, s), null);
  assert.match(U(upd({ emails: ["new@example.test", "old@example.test"] }), c, s), /exactly the new one/);
  const a = ccfg({ email: { mode: "add", value: "new@example.test" } });
  assert.equal(U(upd({ emails: ["old@example.test", "new@example.test"] }), a, s), null);
  assert.match(U(upd({ emails: ["new@example.test", "old@example.test"] }), a, s), /adding a email/);
});
test("contact: a number or email the memo does not have cannot be written at all", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100001", [], []);
  assert.match(U(upd({ emails: ["a@b.c"] }), c, s), /this memo has no email to write/);
  const none = ccfg({});
  assert.match(U(upd({ phones: ["5035550142"] }), none, s), /this memo has no phone number to write/);
});
test("contact: phones and emails in one call are both checked", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" }, email: { mode: "add", value: "n@example.test" } }), s = { writes: 0 };
  readLead(s, "100001", [], ["o@example.test"]);
  assert.equal(U(upd({ phones: ["5035550142"], emails: ["o@example.test", "n@example.test"] }), c, s), null);
  assert.match(U(upd({ phones: ["5035550142"], emails: ["n@example.test"] }), c, s), /adding a email/);
});
test("contact: a note write or a name write is not held up by the contact rules", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } }), s = { writes: 0 };
  assert.equal(U({ action: "add_note", lead_id: "100001", fields: { content: "x" } }, c, s), null);
  assert.equal(U(upd({ firstName: "Test" }), c, s), null);
});
test("contact: the rules still require the right lead (fixed list)", () => {
  const c = ccfg({ phone: { mode: "replace", value: "503 5550142" } }), s = { writes: 0 };
  readLead(s, "100002", [], []);
  assert.match(U(upd({ phones: ["5035550142"] }, "100002"), c, s), /not on the allowed list/);
});
test("contact: pin mode carries the same rules", () => {
  const c = { ...pinCfg(), contact: { memoId: MEMO, phone: { mode: "replace", value: "503 5550142" } } }, s = { writes: 0, pinned: "5001" };
  assert.match(U(upd({ phones: ["5035550142"] }, "5001"), c, s), /read this lead first/);
  readLead(s, "5001", ["5035550188"], []);
  assert.match(U(upd({ phones: ["5035550142"] }, "5001"), c, s), /first write a note/);
});


// ---- contact rules, second round (Opus build review, 2026-11-29): each of these was allowed before the fix ----
const readRaw = (s, id, lead) => observe("mcp__lofty__search_leads", { ids: [id] }, [{ type: "text", text: JSON.stringify({ results: [{ id, ok: true, data: { lead } }] }) }], undefined, false, s);
const REPL = () => ccfg({ phone: { mode: "replace", value: "503 5550142" } });
test("contact: a lead record the guard does not understand is not trusted as 'he has none'", () => {
  const bad = [{ leadId: 100001, phones: [5035550188], emails: [] },                    // numbers, not strings
               { leadId: 100001, emails: [] },                                         // phones missing
               { leadId: 100001, phones: [], emails: [{ v: "a@b.c" }] },               // objects
               { leadId: 100001, phones: [], emails: null },
               { leadId: 100001, phones: [], phoneStatuses: [3], emails: [] },         // a status for a phone the list does not show
               { leadId: 100001, phones: ["5035550188", ""], emails: [] }];            // an empty entry
  for (const lead of bad) {
    const s = { writes: 0 };
    readRaw(s, "100001", lead);
    assert.match(U(upd({ phones: ["5035550142"] }), REPL(), s), /read this lead first/, JSON.stringify(lead));
  }
  const good = { writes: 0 };
  readRaw(good, "100001", { leadId: 100001, phones: [], phoneStatuses: [], emails: [] });
  assert.equal(U(upd({ phones: ["5035550142"] }), REPL(), good), null);
});
test("contact: a second read the guard cannot trust removes the first picture", () => {
  const s = { writes: 0 };
  readLead(s, "100001", [], []);
  readRaw(s, "100001", { leadId: 100001, phones: [5035550142], emails: [] });
  assert.match(U(upd({ phones: ["5035550142"] }), REPL(), s), /read this lead first/);
});
test("contact: an update that names several leads is refused whatever was read", () => {
  const c = { ...REPL(), allowedLeadIds: ["100001", "100002"] }, s = { writes: 0 };
  readLead(s, "100001", [], []);
  readLead(s, "100002", [], []);
  for (const input of [{ action: "update", ids: ["100001", "100002"], fields: { phones: ["5035550142"] } },
                       { action: "update", ids: ["100001"], lead_id: "100002", fields: { phones: ["5035550142"] } },
                       { action: "update", ids: ["100001", "100001"], fields: { phones: ["5035550142"] } }]) {
    assert.match(U(input, c, s), /exactly one lead/, JSON.stringify(input));
  }
  assert.equal(U(upd({ phones: ["5035550142"] }, "100002"), c, s), null);
});
test("contact: a phone or email update may not also set a name or anything else", () => {
  const s = { writes: 0 };
  readLead(s, "100001", [], []);
  assert.match(U(upd({ phones: ["5035550142"], firstName: "X" }), REPL(), s), /send it on its own/);
});
test("contact: a note whose answer does not say it was saved is not the audit note", () => {
  for (const answer of [[], [{ type: "text", text: "{}" }], [{ type: "text", text: JSON.stringify({ results: [{ ok: false }] }) }],
                        [{ type: "text", text: JSON.stringify({ results: [{ ok: true }, { ok: false }] }) }], [{ type: "text", text: JSON.stringify({ error: "denied", noteId: 1 }) }],
                        [{ type: "text", text: "not json" }]]) {
    const s = { writes: 0 };
    readLead(s, "100001", ["5035550188"], []);
    wrote(s, "Contact changed from 5035550188 to 5035550142. [contact-change EX-20261129-1201-367149]", "100001", answer);
    assert.match(U(upd({ phones: ["5035550142"] }), REPL(), s), /first write a note/, JSON.stringify(answer));
  }
  const ok = { writes: 0 };
  readLead(ok, "100001", ["5035550188"], []);
  wrote(ok, "Contact changed from 5035550188 to 5035550142. [contact-change EX-20261129-1201-367149]", "100001", [{ type: "text", text: JSON.stringify({ results: [{ ok: true }] }) }]);
  assert.equal(U(upd({ phones: ["5035550142"] }), REPL(), ok), null);
});
test("contact: a stored value with nothing to match cannot be replaced here", () => {
  const s = { writes: 0 };
  readLead(s, "100001", ["ext. only"], []);
  wrote(s, "Contact changed from ext. only [contact-change EX-20261129-1201-367149]");
  assert.match(U(upd({ phones: ["5035550142"] }), REPL(), s), /nothing in it that can be matched/);
});
test("contact: the memo id's digits in the tag never stand in for a number", () => {
  const s = { writes: 0 };
  readLead(s, "100001", ["3671490"], []);                                  // seven digits that sit inside the memo id EX-20261129-1201-367149 + 0
  wrote(s, "Contact changed from something. [contact-change EX-20261129-1201-367149]");
  assert.match(U(upd({ phones: ["5035550142"] }), REPL(), s), /first write a note/);
});
test("contact: a short number must be a number of its own in the note, not digits borrowed from its neighbours", () => {
  const s = { writes: 0 };
  readLead(s, "100001", ["5550142"], []);
  wrote(s, "Contact changed from 503 5550142 [contact-change EX-20261129-1201-367149]");          // 503 5550142 is a different (ten-digit) number
  assert.match(U(upd({ phones: ["5035550142"] }), REPL(), s), /first write a note/);
  wrote(s, "Contact changed from 555-0142 and 5550142. [contact-change EX-20261129-1201-367149]");
  assert.equal(U(upd({ phones: ["5035550142"] }), REPL(), s), null);
});
test("contact: an email in the audit note must stand alone, not sit inside a longer address", () => {
  const c = ccfg({ email: { mode: "replace", value: "new@example.test" } }), s = { writes: 0 };
  readLead(s, "100001", [], ["a@b.com"]);
  wrote(s, "Contact changed from aa@b.com to new@example.test. [contact-change EX-20261129-1201-367149]");
  assert.match(U(upd({ emails: ["new@example.test"] }), c, s), /first write a note/);
  wrote(s, "Contact changed from (A@B.com) to new@example.test. [contact-change EX-20261129-1201-367149]");
  assert.equal(U(upd({ emails: ["new@example.test"] }), c, s), null);
});
test("contact: an audit note for another lead does not count", () => {
  const s = { writes: 0 };
  readLead(s, "100001", ["5035550188"], []);
  wrote(s, "Contact changed from 5035550188. [contact-change EX-20261129-1201-367149]", "100002");
  assert.match(U(upd({ phones: ["5035550142"] }), REPL(), s), /first write a note/);
});
test("contact: a note and the update in the same model turn is refused (the note has no answer yet), then works next turn", () => {
  const s = { writes: 0 };
  readLead(s, "100001", ["5035550188"], []);
  assert.match(U(upd({ phones: ["5035550142"] }), REPL(), s), /first write a note/);          // decided before the note's answer exists
  wrote(s, "Contact changed from 5035550188. [contact-change EX-20261129-1201-367149]");
  assert.equal(U(upd({ phones: ["5035550142"] }), REPL(), s), null);
});
