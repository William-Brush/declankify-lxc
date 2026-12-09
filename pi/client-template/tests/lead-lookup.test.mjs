// node --test pi/client-template/tests/lead-lookup.test.mjs   (Node 22+, no dependencies)
// lead-lookup.mjs against a local fake of Lofty's MCP server over real HTTP: JSON and SSE replies, a session id, errors, a hang, hostile names.
// Made-up data only. No Lofty, no network beyond 127.0.0.1.
import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { mkdtempSync, mkdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";
import { lookup, readServer, messagesIn, nameFrom, classify, TOOL } from "../lookup/lead-lookup.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const SCRIPT = join(HERE, "..", "lookup", "lead-lookup.mjs");

const lead = (first, last, extra = {}) => ({ leadId: 1000000000000042, firstName: first, lastName: last, emails: ["secret@example.test"], phones: ["555-0199"], ...extra });

// A fake Lofty MCP server. `opts.mode`: json | sse | session | 401 | 500 | hang | garbage | rpcerror | iserror. `opts.leads`: what search_leads returns.
async function fake(opts = {}) {
  const calls = [];
  const seenHeaders = [];
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (c) => (body += c));
    req.on("end", () => {
      seenHeaders.push(req.headers);
      const msg = JSON.parse(body || "{}");
      calls.push({ method: msg.method, tool: msg.params?.name, args: msg.params?.arguments });
      const mode = opts.mode || "json";
      if (mode === "401") return res.writeHead(401).end("no");
      if (mode === "500") return res.writeHead(500).end("boom");
      if (mode === "hang") return;                                   // never answers
      if (mode === "redirect") return res.writeHead(307, { Location: opts.redirectTo }).end();
      if (mode === "slowbody" && msg.method === "initialize") {       // headers at once, then a body that never finishes
        res.writeHead(200, { "Content-Type": "text/event-stream" });
        return void res.write(": ping\n\n");
      }
      if (mode === "garbage") return res.writeHead(200, { "Content-Type": "application/json" }).end("<html>not json");
      if (mode === "session" && msg.method !== "initialize" && req.headers["mcp-session-id"] !== "sess-123") return res.writeHead(400).end("no session");
      if (msg.method === "notifications/initialized") return res.writeHead(202).end();
      let result;
      if (msg.method === "initialize") result = { protocolVersion: "2025-06-18", capabilities: {}, serverInfo: { name: "fake" } };
      else if (msg.method === "tools/list") result = { tools: [{ name: "search_leads" }] };
      else if (msg.method === "tools/call") {
        if (mode === "rpcerror") return res.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify({ jsonrpc: "2.0", id: msg.id, error: { code: -32000, message: "nope" } }));
        const leads = opts.leads ?? [];
        const text = JSON.stringify(opts.rawText ?? { _metadata: { total: opts.total ?? leads.length }, leads });
        result = opts.structured
          ? { content: [{ type: "text", text: "see structuredContent" }], structuredContent: { leads }, isError: false }
          : { content: [{ type: "text", text }], isError: mode === "iserror" };
      }
      const payload = JSON.stringify({ jsonrpc: "2.0", id: mode === "wrongid" ? msg.id + 100 : msg.id, result });
      const headers = { "Content-Type": mode === "sse" ? "text/event-stream" : "application/json" };
      if (mode === "session" && msg.method === "initialize") headers["Mcp-Session-Id"] = "sess-123";
      res.writeHead(200, headers);
      res.end(mode === "sse" ? `event: message\r\ndata: ${payload}\r\n\r\n` : payload);
    });
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  return { server: { url: `http://127.0.0.1:${server.address().port}/mcp`, headers: { Authorization: "Bearer test-token" } }, calls, seenHeaders, close: () => server.close() };
}

const payload = (first, last) => ({ lead: { firstname: first, lastname: last } });
async function run(opts, pl, deadlineMs = 3000) {
  const f = await fake(opts);
  try {
    const result = await lookup({ payload: pl, server: f.server, deadlineMs });
    return { result, calls: f.calls, headers: f.seenHeaders };
  } finally {
    f.close();
  }
}
const onlySearchLeads = (calls) => calls.filter((c) => c.method === "tools/call").every((c) => c.tool === "search_leads" && Object.keys(c.args).join() === "filters" && Object.keys(c.args.filters).join() === "key");

test("one lead with exactly this name: matched, via initialize, initialized, one search", async () => {
  const { result, calls, headers } = await run({ leads: [lead("Test", "Testerson")] }, payload("Test", "Testerson"));
  assert.deepEqual(result, { status: "matched", n: 1, named: 1, candidates: [{ id: "1000000000000042", firstname: "Test", lastname: "Testerson", address: null }],
                             searched: { firstname: "Test", lastname: "Testerson" } });
  assert.deepEqual(calls.map((c) => c.method), ["initialize", "notifications/initialized", "tools/call"]);
  assert.deepEqual(calls[2].args, { filters: { key: "Test Testerson" } });
  assert.equal(calls[2].tool, TOOL);
  assert.equal(headers[0].authorization, "Bearer test-token");                   // the header from mcp.json goes out
  assert.match(headers[0].accept, /text\/event-stream/);
  assert.equal(headers[2]["mcp-protocol-version"], "2025-06-18");               // after initialize
});

test("the reply may be an SSE stream", async () => {
  const { result } = await run({ mode: "sse", leads: [lead("Test", "Testerson")] }, payload("Test", "Testerson"));
  assert.equal(result.status, "matched");
});

test("a session id from initialize is sent back on every later request", async () => {
  const { result, headers } = await run({ mode: "session", leads: [lead("Test", "Testerson")] }, payload("Test", "Testerson"));
  assert.equal(result.status, "matched");
  assert.ok(headers.slice(1).every((h) => h["mcp-session-id"] === "sess-123"));
});

test("no lead: not_found", async () => {
  const { result } = await run({ leads: [] }, payload("Tess", "Testerson"));
  assert.deepEqual(result, { status: "not_found", n: 0, searched: { firstname: "Tess", lastname: "Testerson" } });
});

test("one lead with a different first name is NOT a match (Tess vs Test): the guard would pin nothing", async () => {
  const { result } = await run({ leads: [lead("Test", "Testerson")] }, payload("Tess", "Testerson"));
  assert.equal(result.status, "not_found");
  assert.equal(result.n, 1);
});

test("one lead with a different last name is not a match", async () => {
  assert.equal((await run({ leads: [lead("Test", "Testerston")] }, payload("Test", "Testerson"))).result.status, "not_found");
});

test("two leads, one of them exact: several, because the guard pins only when exactly one lead comes back", async () => {
  const { result } = await run({ leads: [lead("Test", "Testerson"), lead("Tess", "Testerson")] }, payload("Test", "Testerson"));
  assert.deepEqual([result.status, result.n], ["several", 2]);
});

test("case and spacing do not matter, same as the guard", async () => {
  assert.equal((await run({ leads: [lead("TEST", " testerson ")] }, payload("test", "Testerson"))).result.status, "matched");
});

test("no last name: the guard matches on the first name alone, so does the check", async () => {
  const one = await run({ leads: [lead("Test", "Anything")] }, payload("Test", ""));
  assert.equal(one.result.status, "matched");
  assert.deepEqual(one.calls[2].args, { filters: { key: "Test" } });
  assert.equal((await run({ leads: [lead("Other", "Anything")] }, payload("Test", null))).result.status, "not_found");
});

test("one name that is the lead's LAST name: matched, and the page is told the full name (the 10 PM 'Testerson' memo, 2026-11-29)", async () => {
  const r = await run({ leads: [lead("Test", "Testerson")] }, payload("Testerson", null));
  assert.equal(r.result.status, "matched");
  assert.deepEqual(r.calls[2].args, { filters: { key: "Testerson" } });
  assert.deepEqual([r.result.candidates[0].firstname, r.result.candidates[0].lastname], ["Test", "Testerson"]);
  const two = await run({ leads: [lead("Test", "Testerson"), lead("Testerson", "Smith")] }, payload("Testerson", null));
  assert.deepEqual([two.result.status, two.result.named], ["several", 2]);            // both carry the name: the client chooses
});

test("no first name: unavailable, and Lofty is never asked", async () => {
  const { result, calls } = await run({ leads: [lead("A", "B")] }, payload("", "Testerson"));
  assert.equal(result.status, "unavailable");
  assert.deepEqual(calls, []);
});

test("401, 500, a hang, garbage, a JSON-RPC error and isError are all 'unavailable'", async () => {
  for (const mode of ["401", "500", "garbage", "rpcerror", "iserror"]) {
    const { result } = await run({ mode, leads: [lead("Test", "Testerson")] }, payload("Test", "Testerson"));
    assert.equal(result.status, "unavailable", mode);
  }
  const t0 = Date.now();
  const { result } = await run({ mode: "hang" }, payload("Test", "Testerson"), 400);
  assert.equal(result.status, "unavailable");
  assert.ok(Date.now() - t0 < 2500, "the deadline cuts a server that never answers");
});

test("the lead list may come as structuredContent instead of text", async () => {
  assert.equal((await run({ structured: true, leads: [lead("Test", "Testerson")] }, payload("Test", "Testerson"))).result.status, "matched");
  assert.equal((await run({ structured: true, leads: [] }, payload("Test", "Testerson"))).result.status, "not_found");
});

test("lead ids: a string id is fine, a missing or unusable id is 'unavailable' (the guard refuses it), never 'no such lead'", async () => {
  assert.equal((await run({ leads: [lead("Test", "Testerson", { leadId: "1000000000000042" })] }, payload("Test", "Testerson"))).result.status, "matched");
  for (const bad of [{ leadId: undefined }, { leadId: "" }, { leadId: null }, { leadId: 1.1503346213529748e18 }]) {
    const { result } = await run({ leads: [lead("Test", "Testerson", bad)] }, payload("Test", "Testerson"));
    assert.equal(result.status, "unavailable", JSON.stringify(bad));
  }
});

test("a redirect is never followed (the name and headers would go to another host)", async () => {
  const other = await fake({ leads: [lead("Test", "Testerson")] });
  try {
    const { result, calls } = await run({ mode: "redirect", redirectTo: other.server.url }, payload("Test", "Testerson"));
    assert.equal(result.status, "unavailable");
    assert.deepEqual(other.calls, [], "the other host received nothing");
    assert.equal(calls.length, 1);
  } finally {
    other.close();
  }
});

test("a body that stalls after the headers is cut by the deadline", async () => {
  const t0 = Date.now();
  const { result } = await run({ mode: "slowbody" }, payload("Test", "Testerson"), 500);
  assert.equal(result.status, "unavailable");
  assert.ok(Date.now() - t0 < 3000);
});

test("an answer for a different request id is not an answer", async () => {
  assert.equal((await run({ mode: "wrongid", leads: [lead("Test", "Testerson")] }, payload("Test", "Testerson"))).result.status, "unavailable");
});

test("a reply whose leads are not a list is unavailable, not 'not found'", async () => {
  assert.equal((await run({ rawText: { leads: "none" } }, payload("Test", "Testerson"))).result.status, "unavailable");
  assert.equal((await run({ rawText: { hello: 1 } }, payload("Test", "Testerson"))).result.status, "unavailable");
});

test("hostile names: control characters and over-long names are refused before any request; markup goes out as plain data", async () => {
  for (const bad of ["Te\nst", "Te\u0000st", "Te st", "x".repeat(31)]) {
    const { result, calls } = await run({ leads: [] }, payload(bad, "Testerson"));
    assert.equal(result.status, "unavailable", JSON.stringify(bad));
    assert.deepEqual(calls, []);
  }
  const { result, calls } = await run({ leads: [] }, payload("<b>x</b>", "\"; DROP TABLE leads;--"));
  assert.equal(result.status, "not_found");
  assert.equal(calls[2].args.filters.key, "<b>x</b> \"; DROP TABLE leads;--");
});

test("only search_leads, only filters.key, in every case; the result carries no phone, email or notes", async () => {
  for (const opts of [{ leads: [lead("Test", "Testerson")] }, { mode: "sse", leads: [] }, { mode: "session", leads: [lead("A", "B", { leadId: 1 }), lead("C", "D", { leadId: 2 })] }]) {
    const { result, calls } = await run(opts, payload("Test", "Testerson"));
    assert.ok(onlySearchLeads(calls));
    const withCandidates = result.status === "matched" || result.status === "several";
    assert.deepEqual(Object.keys(result).sort(), withCandidates ? ["candidates", "n", "named", "searched", "status"] : ["n", "searched", "status"]);
    const text = JSON.stringify(result);
    for (const secret of ["secret@example.test", "555-0199"]) assert.ok(!text.includes(secret));
  }
});

// ---- D14: candidates, so the client can tell same-named leads apart by address ----
const addr = { streetAddress: "12 Oak Lane", city: "Springfield", state: "OR", zipCode: "97321" };
test("several leads: every one comes back as a candidate with its address, or null when it has none", async () => {
  const { result } = await run({ leads: [lead("Test", "Testerson", { leadId: 11, ...addr }), lead("Test", "Testerson", { leadId: 12 }), lead("Test", "Testerson", { leadId: 13, streetAddress: "", city: null, state: undefined, zipCode: "97000" })] }, payload("Test", "Testerson"));
  assert.equal(result.status, "several");
  assert.equal(result.n, 3);
  assert.deepEqual(result.candidates, [
    { id: "11", firstname: "Test", lastname: "Testerson", address: "12 Oak Lane, Springfield, OR 97321" },
    { id: "12", firstname: "Test", lastname: "Testerson", address: null },
    { id: "13", firstname: "Test", lastname: "Testerson", address: "97000" },
  ]);
});
test("the one matched lead's address is returned too", async () => {
  const { result } = await run({ leads: [lead("Test", "Testerson", { leadId: 11, ...addr })] }, payload("Test", "Testerson"));
  assert.equal(result.status, "matched");
  assert.equal(result.candidates[0].address, "12 Oak Lane, Springfield, OR 97321");
});
test("not_found and unavailable never carry candidates", async () => {
  assert.equal("candidates" in (await run({ leads: [] }, payload("Zed", "Zed"))).result, false);
  assert.equal("candidates" in (await run({ mode: "500" }, payload("Test", "Testerson"))).result, false);
  assert.equal("candidates" in (await run({ leads: [lead("Other", "Person")] }, payload("Test", "Testerson"))).result, false);   // one lead, other name: not_found
});
test("at most ten candidates, but n is the real count", async () => {
  const leads = Array.from({ length: 12 }, (_, i) => lead("Test", "Testerson", { leadId: 100 + i }));
  const { result } = await run({ leads }, payload("Test", "Testerson"));
  assert.equal(result.n, 12);
  assert.equal(result.candidates.length, 10);
  assert.equal(result.candidates[9].id, "109");
});
test("a lead whose id cannot be held exactly is left out of the candidates, not guessed", async () => {
  const { result } = await run({ leads: [lead("Test", "Testerson", { leadId: 21 }), lead("Test", "Testerson", { leadId: 9007199254740993 }), lead("Test", "Testerson", { leadId: "abc" }), lead("Test", "Testerson", { leadId: 22 })] }, payload("Test", "Testerson"));
  assert.equal(result.status, "several");
  assert.deepEqual(result.candidates.map((c) => c.id), ["21", "22"]);
});
test("display text is cleaned of control, bidi and zero-width characters and cut, never trusted", async () => {
  const { result } = await run({ leads: [lead("Test", "Testerson", { leadId: 31, streetAddress: "1 <b>Oak</b>\n\tLane" + "x".repeat(200), city: "Al\u0007ba\u200bny", state: "O\u202eR" }), lead("Test", "Testerson", { leadId: 32 })] }, payload("Test", "Testerson"));
  const c = result.candidates[0];
  assert.ok(c.address.length <= 80 * 2 + 4 + 2);
  assert.ok(!/[\u0000-\u001f\u200b\u202e]/.test(c.address));
  assert.match(c.address, /^1 <b>Oak<\/b> Lane/);        // markup is kept as text: the page escapes it
  assert.match(c.address, /, Al ?bany, OR$/);
});

// ---- only leads with the reviewed name can be chosen; n is Lofty's total ----
test("only leads carrying the reviewed name are candidates; the others are counted in n but cannot be chosen", async () => {
  const { result } = await run({ leads: [lead("Test", "Testerson", { leadId: 41, ...addr }), lead("Test", "Testerson Jr", { leadId: 42 }), lead("Someone", "Else", { leadId: 43 })] }, payload("Test", "Testerson"));
  assert.equal(result.status, "several");
  assert.equal(result.n, 3);
  assert.equal(result.named, 1);
  assert.deepEqual(result.candidates.map((c) => c.id), ["41"]);
});
test("several leads and none with the reviewed name: several, but nothing to choose", async () => {
  const { result } = await run({ leads: [lead("Someone", "Else", { leadId: 51 }), lead("Another", "Person", { leadId: 52 })] }, payload("Test", "Testerson"));
  assert.equal(result.status, "several");
  assert.equal(result.named, 0);
  assert.deepEqual(result.candidates, []);
});
test("Lofty's total is the count: one lead on the page but a total of 3 is several, and the page's lead is still a candidate", async () => {
  const { result } = await run({ leads: [lead("Test", "Testerson", { leadId: 61 })], total: 3 }, payload("Test", "Testerson"));
  assert.equal(result.status, "several");
  assert.equal(result.n, 3);
  assert.deepEqual(result.candidates.map((c) => c.id), ["61"]);
});
test("a last name left out in the review matches on the first name, like the guard", async () => {
  const { result } = await run({ leads: [lead("Test", "Anything", { leadId: 71 }), lead("Test", "Other", { leadId: 72 })] }, payload("Test", ""));
  assert.equal(result.status, "several");
  assert.equal(result.named, 2);
});

test("readServer: https only, a lofty server is required, only plain string headers survive", () => {
  const dir = mkdtempSync(join(tmpdir(), "ll-"));
  const write = (o) => { const p = join(dir, "mcp.json"); writeFileSync(p, JSON.stringify(o)); return p; };
  const ok = readServer(write({ mcpServers: { lofty: { url: "https://mcp.example.test/mcp", headers: { Authorization: "Bearer x", "Bad Header": "y", N: 5 } } } }));
  assert.deepEqual(ok, { url: "https://mcp.example.test/mcp", headers: { Authorization: "Bearer x" } });
  assert.throws(() => readServer(write({ mcpServers: { lofty: { url: "http://mcp.example.test/mcp" } } })));
  assert.throws(() => readServer(write({ mcpServers: { other: { url: "https://x.test" } } })));
  assert.throws(() => readServer(join(dir, "missing.json")));
});

test("messagesIn reads JSON, a batch, SSE with comments, and refuses non-JSON", () => {
  assert.equal(messagesIn('{"id":1,"result":{}}', "application/json").length, 1);
  assert.equal(messagesIn('[{"id":1,"result":{}},{"id":2,"result":{}}]', "application/json").length, 2);
  assert.equal(messagesIn(': ping\n\nevent: message\ndata: {"id":3,"result":{}}\n\n', "text/event-stream").length, 1);
  assert.throws(() => messagesIn("<html>", "application/json"));
});

test("nameFrom and classify behave on odd input", () => {
  assert.deepEqual(nameFrom({ lead: { firstname: " A ", lastname: undefined } }), { firstname: "A", lastname: "" });
  assert.throws(() => nameFrom(null));
  assert.equal(classify(null, { firstname: "A", lastname: "B" }).status, "unavailable");
  assert.equal(classify({ isError: true, content: [] }, { firstname: "A", lastname: "B" }).status, "unavailable");
});

test("command line: `final` reads the reviewed payload; anything else as a second argument is refused", () => {
  const dir = mkdtempSync(join(tmpdir(), "ll-"));
  const memo = "EX-20261128-1529-454132";
  mkdirSync(join(dir, memo));
  writeFileSync(join(dir, memo, "payload.json"), JSON.stringify(payload("Tess", "Testerson")));
  writeFileSync(join(dir, memo, "payload.apply.json"), JSON.stringify(payload("Test", "Testerson")));
  writeFileSync(join(dir, "mcp.json"), JSON.stringify({ mcpServers: { lofty: { url: "https://127.0.0.1:9/mcp", headers: {} } } }));   // nothing listens: the answer is unavailable, but it still says which name was read
  const run = (...a) => JSON.parse(spawnSync(process.execPath, [SCRIPT, memo, ...a], { encoding: "utf8", timeout: 20000, env: { ...process.env, LOOKUP_OUT_DIR: dir, LOOKUP_MCP_CONFIG: join(dir, "mcp.json") } }).stdout.trim());
  assert.deepEqual(run().searched, { firstname: "Tess", lastname: "Testerson" });
  assert.deepEqual(run("final").searched, { firstname: "Test", lastname: "Testerson" });
  for (const bad of ["payload.apply.json", "../x", "FINAL", ""]) {
    const o = run(bad);
    assert.equal(o.status, "unavailable");
    assert.equal(o.searched, null);
  }
});

test("command line: one JSON line with exactly three keys, whatever goes wrong", () => {
  const dir = mkdtempSync(join(tmpdir(), "ll-"));
  const memo = "EX-20261128-1529-454132";
  mkdirSync(join(dir, memo));
  writeFileSync(join(dir, memo, "payload.json"), JSON.stringify(payload("Test", "Testerson")));
  writeFileSync(join(dir, "mcp.json"), JSON.stringify({ mcpServers: { lofty: { url: "https://127.0.0.1:9/mcp", headers: {} } } }));   // nothing listens there
  const run1 = (arg, env = {}) => spawnSync(process.execPath, [SCRIPT, ...(arg === undefined ? [] : [arg])], { encoding: "utf8", timeout: 20000, env: { ...process.env, LOOKUP_OUT_DIR: dir, LOOKUP_MCP_CONFIG: join(dir, "mcp.json"), ...env } });
  for (const arg of [memo, "../etc", "short", undefined, "EX-20261128-1529-000000"]) {      // unreachable server, bad ids, no argument, a memo with no payload
    const r = run1(arg);
    assert.equal(r.status, 0);
    const lines = r.stdout.trim().split("\n");
    assert.equal(lines.length, 1);
    const o = JSON.parse(lines[0]);
    assert.equal(o.status, "unavailable");
    assert.deepEqual(Object.keys(o).sort(), ["n", "searched", "status"]);
  }
});

test("a total that is present but not a whole number is unavailable, never a false not_found", async () => {
  for (const rawText of [{ _metadata: { total: null }, leads: [lead("Test", "Testerson")] }, { _metadata: { total: "1" }, leads: [lead("Test", "Testerson")] }, { _metadata: { total: -1 }, leads: [] }]) {
    const { result } = await run({ rawText }, payload("Test", "Testerson"));
    assert.equal(result.status, "unavailable", JSON.stringify(rawText));
  }
});
