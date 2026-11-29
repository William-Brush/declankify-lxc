# Plan: check the lead's name in Lofty before a memo reaches the review page

Branch: `feature/name-check` (cut from `dev`). Status: BUILT and DEPLOYED to CT110 on 2026-11-29 (tag `deployed-2026-11-29`). Draft 2 was revised after an independent Opus review; the build was then reviewed by Opus again. See D13 for the decision, and "Changes made during the build" at the end.
Review summary: the idea is sound and additive; four mechanisms in draft 1 were wrong or unproven and are fixed below (marked "R").

## Problem (seen 2026-11-28)
A real memo said "Test Testerson"; the phone's transcription heard "Tess Testerson". Extraction is offline by design (no CRM access), kept the heard name,
and the card landed on the page as "Tess Testerson". The only check is at Send: `lofty-guard` pins a lead only if the name search returns exactly one lead
(`lofty-guard.js:86`) whose first AND last name equal the reviewed name (`:88-90`), else every write is blocked and the memo returns to the queue
(`MSG_NOTHING`, `run_memos.py:81`). That is safe (fail closed, nothing written) but late: a whole apply run is spent to learn there is no match, then a
bounce, a name fix and a second Send. The bounce message does not even say which name failed.

## Goal
Tell the client on the card, before they press Send, whether Lofty will accept this name. The Send-time guard stays exactly as it is: the early check is a hint,
never a lock.

## Verified facts (checked against the code or the live image on 2026-11-29)
- Extraction runs with `--no-tools --no-mcp --no-extensions` (`run_memos.py:237`); apply is the only run with Lofty tools, behind the guard. Key custody: only the agent
  container has the Lofty token (`mcp.json`, a literal `Authorization` header, verified shape only); the host runner and the review container never read it.
- Pi 1.6.0 (the pinned image) has `pi mcp add|remove|list|login|logout` but NO call-a-tool command. Its package `exports` hides its MCP client (only `.` and `./rpc-entry`)
  and no `@modelcontextprotocol` SDK is bundled. So a script that reads Lofty without a model needs its own small MCP-over-HTTP client. (R3)
- The skill searches with `filters: {key: "<firstname> <lastname>"}` (`lofty-mapping.md:18`). A misspelled last name returned no lead on 2026-11-28; that is the only
  data point on how Lofty's `key` search matches (substring, token or prefix is unknown).
- `payload_sha` hashes `payload.json` only (`review.py:492`); Send refuses if it changed. Name limit is 30 characters (`payload.py:285`, `NAME_MAX`).
- D7 says Lofty is reached "with LLM tool calls, not ... a script". This plan adds a script-driven READ before review, so it needs its own decision entry (D13). (R5)

## Design (v1: one full-name search, a status, nothing else)

### 1. `lead-lookup.mjs` (new, no model, no dependencies), installed into the agent home beside the guard
- Run: `lookup-batch.sh <client> <memo_id>`: like `agent-batch.sh` but with `--entrypoint node`. The memo id (a SAFE_ID) is the only argument; the script reads the name from
  `/out/<memo_id>/payload.json`, which already exists when the runner gets there. No stdin, no name on a command line. (R2)
- Calls ONLY `search_leads` with `filters.key = "<firstname> <lastname>"` (or the one name alone), exactly as the skill does. The tool name is a constant.
- Decides with the guard's own function: it imports `consider` from the agent home's `extensions/lofty-guard.js`, calls it with a throwaway state and
  `{allowedLeadIds: [], leadName}`, and reports `matched` only if the state ends up pinned. This is literally the guard's rule (exactly one lead in the whole result,
  same first name, same last name unless none was given), not a re-implementation. The 41 guard tests stay untouched. (R1)
- Output (stdout, one JSON line, no names of other leads, no ids): `{"status": "matched" | "not_found" | "several" | "unavailable", "searched": "<first> <last>", "n": <count>}`.
  `not_found` = 0 leads, or exactly one lead that the guard would not pin (a different name). `several` = more than one lead. `unavailable` = timeout, HTTP or protocol error, or a name the
  guard's normaliser and ours could disagree on (control characters): the script fails to `unavailable` instead of cleaning the text. (R corrections)
- The MCP client is hand-written (Streamable HTTP): `initialize`, `notifications/initialized` (expect 202), one `tools/call`; sends `Accept: application/json, text/event-stream`,
  `MCP-Protocol-Version`, echoes `Mcp-Session-Id`; parses a JSON or an SSE reply; 8 s overall timeout. (R3)
- Hard-coded read-only: no code path takes a tool name from outside. Prefer a VIEW-only Lofty key for this script (decision 1 below).

### 2. Runner step (`run_memos.py`), inside the `held` branch only
`Runner.process()` deletes any old `lead-check.json` at its start, and after the payload is written and the memo is going to `held` (hold mode or blocking) it calls
`lookup_lead(memo_id)` (injectable like `agent=`, so tests use a fake) and writes `derived/<memo>/lead-check.json`. A failure, a non-zero exit or a 10 s timeout writes `unavailable`;
the memo is held exactly as before. On timeout the container is removed explicitly (`timeout -k` plus `docker rm -f` of its name). `auto` and `off` modes are untouched.
`run_memos.py --lookup <memo_id>` re-runs it by hand: takes the runner lock, requires phase `held`. Names never go into `state.json`, `push.log` or logs. (R)

### 3. Review page
`MemoView` reads `lead-check.json` (absent = unknown). It shows a result only when `searched` equals the memo's CURRENT effective name; after a name fix or a retry that
re-extracted a different name it shows nothing, and says "Lofty checks this name when you press Send." (R4)
- `matched`: "Found in Lofty" (only on the guard's pin succeeding).
- `not_found`: "No lead named Tess Testerson found in Lofty. If this is a new contact, add them in Lofty first, then send; or fix the name." with the existing "Wrong name?" button.
- `several`: "More than one lead has this name. Sending will be refused until Lofty has one."
- `unavailable` / absent: nothing extra.
Only the searched name (already on the page) is shown; no text from Lofty is rendered in v1. No new endpoint, no new write path.

### 4. Do now, independent of the rest
`MSG_NOTHING` names the name that failed ("no single lead named X was found in Lofty ..."). One line; helps today's bounce even if the lookup is never built.

### 5. v2 (not in this plan's first build): "Did you mean" candidates
Needs a last-name-only search, edit distance 2, at most 3 candidates, 30-character cap, escaped, a button worded "Use <name> instead" posting the existing name `fix` with `name_fp(mv)`
(`web.py:115-117, 723-731`). It shows other real leads' names on the page and in `derived/`, so it waits for Will's call on privacy.

### 6. Not changed
`lofty-guard.js`, `apply`, `push_one`, readiness, `payload_sha`/`marks_sha`, D8 (nothing is written to Lofty until Send), who holds the key.

## Risks accepted or open
- A new automatic Lofty READ per memo, by a script, for real clients' memos (D13). Mitigations: one fixed tool, one search, status only, no ids or other names.
- The script reads the same Lofty key outside the guard; "only `search_leads`" rests on its own code (hence the view-only key question).
- `not_found` is also the normal answer for a brand-new contact; the wording says so.
- Lofty `key` matching and page size are unknown; v1 only needs "0, 1 or many".
- A check can be stale (lead renamed or deleted in Lofty later); the guard decides at Send.

## Time cost
One container start plus two to three HTTPS exchanges, expected about 3 s after extraction (unverified until step 7 measures it). Observed extraction is 26 to 84 s of model time
(87 s end to end for the 2026-11-28 memo). No model tokens.

## Tests
- Node, mock MCP server extended with: session-id mode, SSE mode, 401, 500, hang (`runner/tests/mock_lofty_mcp.py` is JSON-only today). Assert from the mock's call log that only
  `search_leads` is ever called. Cases: exactly one exact match; one exact plus one other (guard pins nothing, so not `matched`); none; one lead with a different name ("Tess"/"Test");
  empty last name; name over 30 characters; control characters; hostile HTML in the name.
- Runner (Python, fake lookup): file written; failure writes `unavailable`; `payload.json` bytes and `payload_sha` unchanged; phase still `held`; old file deleted on re-extract;
  `--lookup` locking and held-only; no names in state or logs.
- Page: four states; result hidden after a name fix, and after a retry with another name; works with no `lead-check.json`; the searched name is escaped.
- Real (read-only, test lead only): `Test Testerson` matched; `Tess Testerson` not_found; output limited to status and count, so no other lead's name is printed anywhere.

## Order
0. Spike in the image against the real endpoint, read-only: `initialize` and `tools/list` first, then the one `search_leads` for the test lead; confirm header format, session id, SSE or JSON, `consider` importable from a script.
1. D13 (the D7 reversal for reads) plus Will's go. 2. The `MSG_NOTHING` fix. 3. Extend the mock. 4. `lead-lookup.mjs` and `lookup-batch.sh`, installed by `install-agent-home.sh`.
5. Runner step and `--lookup`. 6. Page states. 7. Real test and timing. 8. v2 only if Will wants it.

## Rollout
Build and test on `feature/name-check`; merge to `dev` when green; deploy (merge to `main`, rebuild the installer, `install-agent-home.sh` for the script, tag) only on Will's go.
Rollback: the previous `deployed-*` tag. All changes are additive; memos without `lead-check.json` look as today.

## Decisions for Will
1. Lofty key: can you mint a VIEW-only key for the lookup script (D7: permissions are per key)? If not, the script uses the existing key and relies on its fixed code.
2. D13: allow a script-driven, read-only Lofty search per memo, before review? (v1 shows only the status.)
3. "Found in Lofty" on a match, or warnings only? (Plan: show it, only when the guard's pin rule succeeds.)
4. v2 "Did you mean" candidates later, with the privacy trade-off above?
5. Ship step 2 (name the failed name in the bounce message) now?

## Changes made during the build (after the second Opus review)
- The lookup runs AFTER the memo is set to `held` and its digest written, so a runner stopped during the check cannot leave a memo `extracting`; the file write is inside the same guard as the call.
- With a fixed `allowed_lead_ids` list there is no check (the guard never pins by name in that mode, so a "no such lead" card would contradict Send).
- `several` says what the search found ("found N leads") instead of claiming they are all named alike; a single lead whose id the guard cannot use is `unavailable`, not `not_found`.
- `searched` is stored as `{firstname, lastname}` and compared with the guard's own normalisation (NFKC, lower case, one space), not casefold.
- `redirect: "error"` in the script's fetch; one memo-id rule everywhere; `lookup-batch.sh` removes a leftover container of the same name first.
- The named bounce text is in `state.json` only; `push.log` keeps the plain message. `matched` is hidden on a card whose last Send found no lead.
