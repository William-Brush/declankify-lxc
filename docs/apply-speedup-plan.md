# Plan: make Send land in Lofty fast (apply speed-up)

Branch: `feature/apply-speedup` (cut from `dev`). Status: DRAFT 3 (2026-11-29). Draft 2 was reviewed by Opus and approved by Will; draft 3 adds what Will decided afterwards (marked "NEW") and needs its own Opus review before those parts are built. Nothing here is built yet.

**Will's decisions, 2026-11-29**
1. Approved draft 2 as a whole, including Phase B's dry run.
2. Parallel applies and sends are allowed again ("good to go"); he is also spinning up a different model endpoint with a faster serve. (NEW: A3.2 is back.)
3. Track how many tokens each model call uses. (NEW)
4. The direction is away from LLM writes at Send. The payload was already verified by the client before it joined the send queue; nothing incorrect may slip past. (NEW wording for Phase B.)
5. There must be a way to remove a payload from the send queue. (NEW)

## Problem (measured 2026-11-28, Will's two memos)
Will pressed "Run queued changes now" at about 6:00:20 PM Pacific with two memos waiting. The tasks landed in Lofty at 6:02:00 and 6:03:43 PM; the runner finished at 6:03:59. Total 3 min 36 s.
From the runner journal and the two `apply.events.jsonl` files (`derived/rosse-realty/<memo>/`):

| | Memo 1 (5 model turns) | Memo 2 (6 model turns) |
|---|---|---|
| Reading (search lead, notes, tasks) | 20 s | 20 s |
| First `manage_tasks create`, REFUSED by the guard, then redone | 39 s lost | 21 s lost |
| The task write that worked | 35 s | 12 s |
| Final report message | 46 s | 15 s |
| Model time, total | 139.7 s | 68.1 s |

Model time was 207.8 s of 216.5 s wall (96 percent). Lofty calls take well under a second. The memos ran one after the other (one flock; `push()` is a plain loop).

## Verified facts (code, live schema, tests on CT110)
- **Why the first write fails.** Lofty's `manage_tasks` schema (read live, 2026-11-29, shape only): `kind` is OPTIONAL (enum `task` | `showing`, default `task`); `required` is only `action`. The model passes `kind: "task"`. `lofty-guard.js` refuses any top-level key outside `TOP_LEVEL_KEYS = ["action","lead_id","leadId","ids","fields"]` (line 30, checked at 110). `lofty-mapping.md` never mentions `kind`.
- **What reads the model's final report.** `Runner.apply`: `already_applied` (only when nothing was written and the report says `nothing_applied` with "already applied"), `lead_id_from(report, calls)` for `leads.log`, and `review/review.py:362` (the page groups cards by the report's `lead_id`, falling back to the calls). The digest comes from the call log. `apply()` never deletes an old `apply-report.json`.
- **Pi 1.6.0 cannot end a run after the last write without another model turn** (`terminate` rules, `ctx.abort()` yields `aborted` which the runner maps to `apply_failed`). So the final-report turn only goes away when the model does (Phase B).
- **Order inside one runner run.** `main()` calls `push()` first, then `run_pending()`, which lists memos AFTER the sends. A memo that lands during a Send is extracted right after it.
- **The real queue gap: a Send pressed during extraction.** Tested on CT110 with throwaway units (real units untouched): a `PathChanged=` path unit (what `declankify-send@.path` uses) LOSES a change made while its oneshot service runs; a `DirectoryNotEmpty=` path unit starts the service again right after it ends. So today such a Send waits for the whole extraction and then up to 5 minutes for the sweep timer.
- **Two SERVICES would be unsafe** (review, blocking): `pending()` treats any memo in phase `applying` as a crashed run and `process()` marks it `apply_failed` (`run_memos.py:262-263, 286-288`); `--approve` also writes the one shared `lofty-guard.json`. So the plan keeps ONE service and ONE lock, and does the concurrency INSIDE the send step (workers), under that lock.
- **The send queue today** is one file per memo, `reviews/<client>/outbox/<memo>.json`, written atomically by the page (`review.py:540-543`, `os.replace`). The page shows a memo as "on its way" while that file exists (`review.py:380`). The runner reads it in `push()`, applies, and only then deletes it in `finish_request`. So an outbox file means both "waiting" and "being applied": the page cannot tell them apart and nothing lets the client take it back.
- **Token data is already in the event log.** Each assistant `message_end` event carries `usage` (input, output, reasoning, cacheRead, cacheWrite, totalTokens), `durationMs`, `model`, `provider` and `stopReason` (seen in `extract.events.jsonl` and `apply.events.jsonl`); the runner just does not record it.
- **The model server scales almost linearly** (measured 2026-11-29, generic prompt): 1 stream 42.6 tok/s; 2 streams 38.3 each; 4 streams about 35.5 each. Will is adding a faster endpoint.
- **CT110**: 4 CPUs, 4 GB RAM (456 MB used, 3.6 GB free); agent containers are limited to 1 GB and 1 CPU each.
- The skill's source is `projects/DeClankify/memo-to-json-flow/lofty-mapping.md`; `./sync-skill.sh` copies it into the repo. A skill change reaches the live client's next Send at once: deploy when the queue is empty.
- Will pinned thinking to medium for both runs. This plan does not touch it.

## Phase A: remove waste while the model still writes

### A0. Token and timing tracking (NEW; do first, it measures everything else)
Per model call, from the event log the runner already reads: `usage.input`, `output`, `reasoning`, `cacheRead`, `cacheWrite`, `totalTokens`, `durationMs`, `stopReason`, `model`, `provider`.
- `derived/<memo>/usage.json` per run (written for extract and apply): a list of calls `{phase, turn, at, model, provider, input, output, reasoning, cache_read, cache_write, total, model_s, tokens_per_s, tools: [names]}` plus totals and wall seconds (Lofty tool seconds from the tool start/end events).
- One line per run appended to `derived/<client>/usage.log.jsonl` (append-only; ids, phase, model, endpoint name, totals; NO names or text), so cost and speed can be compared across endpoints and days.
- `runner/usage_report.py`: prints per phase / model / day: runs, turns, tokens in, out, reasoning, seconds, tokens per second, and the slowest turns. Standard library only.
- `model` stays one setting; add optional `extract_model` and `apply_model` (default: `model`) so Will's faster endpoint can take one phase or both: a provider entry in `models.json` (his job) and a model id in the client config.

### A1. Stop the refused first write
1. `lofty-mapping.md`: "Do not pass `kind` to `manage_tasks`; it defaults to a task."
2. Guard: an exact-value allow, not stripping: `kind` is accepted only when `tool === "manage_tasks" && action === "create" && input.kind === "task"` (strict `===`). Everything else stays refused: `"showing"`, `"Task"`, `"task "`, arrays, objects, null, numbers, `kind` on `manage_leads`, `kind` inside `fields`.
3. Guard tests (Node): `kind:"task"` on `manage_tasks.create` passes; on `manage_leads` refused; next to `confirm_token` refused; a write to the wrong lead carrying `kind:"task"` still refused; `null`, a number, `"Task"` refused; no lead id still refused. The existing 41 stay green.
Saving: 21 to 39 s per memo with a reminder.

### A2 (dropped): a cheaper last turn
Dropped. Phase B removes the model from Send, so the final-report turn goes away entirely. Kept only as a fallback if Phase B is rejected.

### A3. The queue: one lock, workers inside
1. **Claim before applying (NEW; also what makes "take back" safe).** In `push()`, the runner CLAIMS a request by an atomic `os.rename` of `outbox/<memo>.json` to `sending/<memo>.json` (a SIBLING of `outbox/`, so the `DirectoryNotEmpty=` watch on `outbox/` never sees it) before it starts the apply; whoever renames or unlinks first wins. The page treats the memo as "being sent" while the file is in `sending/`, and as "waiting" while it is in `outbox/`. `finish_request` deletes the claimed file. A file left in `sending/` by a dead runner is recovered at the start of the next `push()`: the memo is in phase `applying` or `held`; the existing "runner stopped during apply" handling covers `applying`, and a `held` memo's claim is returned to `outbox/` (re-sent).
2. **Push between memos, and drain.** `run_pending()` calls `push()` before each memo and once more at the end, looping until the outbox is empty. A Send pressed during extraction waits for at most one memo's extraction.
3. **A re-triggering send path.** `declankify-send@.path` uses `DirectoryNotEmpty=` on `outbox/` (tested). First guard the case where `push()` cannot drain it (`RV is None`, `run_memos.py:499-502`): fail loudly and set `StartLimit*` deliberately. The sweep timer stays as a fallback.
4. **Parallel sends (NEW: back in, as Will decided).** A small worker pool inside the send step, under the same lock (default 2, client-config `send_workers`; `1` restores today's behaviour). One apply per memo, never one run over several. Requirements: a PER-RUN guard config (`write_guard` writes `guards/<memo>.json`; the run gets `LOFTY_GUARD_CONFIG=/home/pi/.pi/agent/guards/<memo>.json` through an env pass-through in `agent-batch.sh`, validated like the memo id; old files deleted after the run); two memos for the SAME lead name run one after the other (the pin is by name; notes and tasks must not interleave or duplicate); a request is claimed by exactly one worker (rename, above); a failing worker marks its own memo and never stops the others; per-worker timeout; the apply container gets a fixed name and is removed on timeout (today `run_agent` kills the docker client and leaves the container running, `run_memos.py:159-160`); CT110 RAM: 2 containers at 1 GB are fine, more than 3 are not on 4 GB.
Expected: two memos take about as long as the slower one; with A1 about 1.5 min for the measured pair instead of 3.6, and less with the faster endpoint.

### A5. Take a payload back out of the send queue (NEW)
The client can remove a memo from the send queue until the runner has claimed it.
- Page: on a card that is waiting (request in `outbox/`), a "Take back" button (POST `/unqueue`, same CSRF and Access identity rules as every other action; the card swap works with and without JavaScript). On success the card returns to the normal held state with every decision (marks, name fix) intact, with a plain banner "Taken back. Nothing was sent." If the runner had already claimed it: "It has already started sending, so it can't be taken back." (the page cannot stop a run in progress; that stays true).
- Server (`review.py`): `unqueue(memo_id)` = `os.unlink(outbox/<id>.json)`; success means the runner never got it; `FileNotFoundError` means it was claimed. No race window other than the atomic rename vs unlink.
- Audit: a `push.log` line `{result: "withdrawn", memo_id}` (no client words) and an `auth.log`-style record of who did it.
- The Run bar: "queued" counts only memos still in `outbox/`; ones in `sending/` show "on the way".
- Tests: unlink-vs-rename race (exactly one winner, repeated), take back then change a mark then send again, double press, take back for a memo not queued, hostile ids, the page with `sending/` present.

## The test bench (for A0/A1/A3 numbers)
`runner/tests/mock_lofty_mcp.py` is loose (`additionalProperties: true`, one-line descriptions, a lead named "Test Lead") and cannot reproduce the `kind` failure. Extend it to serve Lofty's real tool names, schemas and descriptions (readable from the live `tools/list`; no lead data), realistic result shapes, and pin mode. Run it with `agent_local.py` and a local Pi binary pointed at a real model endpoint (no docker, no CT110); on CT110 it needs its own agent home whose `mcp.json` points at the mock. Turn times vary (15 to 46 s): at least 5 memos per variant. A last check on the real Lofty needs Will's OK (one labelled synthetic memo about the test lead).

## Phase B: no model at Send (the only large win left)
After A1 and A3 the measured pair is about 1.5 min; with B about 10 to 20 s total (container start plus about 8 Lofty calls per memo), and the final-report turn disappears. A fixed script in the agent container (the `lead-lookup.mjs` pattern: same MCP endpoint and token) makes the writes from the reviewed `payload.apply.json`, reusing the guard's `decide()` and `consider()` on every call. It needs a D7 amendment for WRITES (D13 covered one read).
**Why it is acceptable, and how nothing incorrect slips past (Will's condition).** The client has already verified exactly this payload (every item accepted, edited or removed; the name fixed; `payload.apply.json` is the result), so the script adds no content of its own: fixed mapping, no model-written text. On top of that: (1) the guard checks every call; (2) after writing, the script reads the lead's notes and tasks back and checks that each item and its `[memo <id>]` tag is really there, and reports exactly what landed and what did not; (3) shadow mode first (below); (4) a per-client switch back to the model path; (5) `applied.json` keeps recording every call.
What `lofty-mapping.md` asks of the model, and the points the first draft missed:
- Mechanical: lead search (done), task content format, property field mapping and the `propertyType` allow-list, `isPin: false`, `assignedRole: "Agent"`.
- Underspecified or judgement: the 2,000-character limit must include the ` [memo <id>]` tag and the skill gives no rule for where to cut; a note is assembled from several sources (buy-side lines, `daysonmarket`, a style outside the list, a second phone number); "retry once with `ids` when the error names the argument" means reading error text; "use the schema's name if the filter is named differently"; "only fill what Lofty does not hold, never overwrite" for phone, email, address needs a deterministic rule; whether `phones` replaces or adds is unconfirmed.
- Step 3 (is this memo already applied?) must read tasks too (`search_tasks`).
- An idempotency hole that exists today: the tag check is all-or-nothing (note lands, a task fails, a rerun skips the task forever). Per-item tags close it.
Validation: SHADOW mode that writes nothing: on every real Send the script computes its call list as a dry run and diffs it against the model's `applied.json`. Do not run both paths against Lofty. Cut over per item type only after the diffs are clean on real memos.

## Risks
- A1 loosens the guard by one value-pinned key (exact `===`, tests, the guard stays the lock).
- A3.4 parallel sends touch the safety-critical path (per-run guard config, same-lead ordering) and shared files; a bug could pin the wrong lead. Mitigation: per-run files, a test that two concurrent runs never see each other's name, `send_workers: 1` as the switch back.
- A3.1 claim/recovery logic: a dead runner must never lose or double-send a request. Needs thorough crash tests.
- A5: "taken back" must be true: a request that was claimed must refuse the take-back, and a taken-back request must never reach Lofty.
- A3.3 changes how the runner is triggered on a live client's machine (tested with throwaway units first).
- Phase B moves writes from the model to code; a mapping bug writes wrong data to a real CRM (guard, read-back, shadow mode, test lead first, per-client switch).
- Token logs must hold no client words (ids, counts, model names only).

## Order
A0 token tracking -> bench -> A1 -> A3.1 to A3.3 (claim, push between memos, DirectoryNotEmpty) and A5 take-back together (they share the claim) -> A3.4 parallel sends -> Opus review of the build -> deploy (tag, rollback tag, queue empty) -> Phase B dry-run shadow (started alongside A1) -> decision entry D14.

## Decisions still open for Will
1. Take-back semantics: possible until the runner claims the request (seconds after Run if nothing else is running; later if a memo is ahead of it), never while it is being sent. OK?
2. Workers: default 2 until the faster endpoint is measured.
3. One labelled synthetic memo on the real test lead for a final check, after the bench and A1.
