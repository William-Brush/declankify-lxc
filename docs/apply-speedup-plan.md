# Plan: make Send land in Lofty fast (apply speed-up)

Branch: `feature/apply-speedup` (cut from `dev`). Status: DRAFT 2, revised after an independent Opus review (2026-11-29); waiting for Will's go. Nothing here is built.
Will, 2026-11-29: parallel applies (his suggestion 3, "A3.2" in draft 1) are not possible. They are out. The review also dropped "A3.1" (two services); see the queue fix below.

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

Model time was 207.8 s of 216.5 s wall (96 percent). Lofty calls take well under a second. The memos ran one after the other, as the code does today (one flock; `push()` is a plain loop).

## Verified facts (code, live schema, and two tests on CT110)
- **Why the first write fails.** Lofty's `manage_tasks` schema (read live, 2026-11-29, shape only): `kind` is OPTIONAL (enum `task` | `showing`, default `task`); `required` is only `action`. The model passes `kind: "task"`. `lofty-guard.js` refuses any top-level key outside `TOP_LEVEL_KEYS = ["action","lead_id","leadId","ids","fields"]` (line 30, checked at 110). `lofty-mapping.md` never mentions `kind`.
- **What reads the model's final report.** `Runner.apply`: `already_applied` (only when nothing was written and the report says `nothing_applied` with "already applied"), `lead_id_from(report, calls)` for `leads.log`, and `review/review.py:362` (the page groups cards by the report's `lead_id`, falling back to the calls). The digest comes from the call log. Nothing reads `applied`, `skipped` or `notes_for_review`. `apply()` never deletes an old `apply-report.json`, so an unparsable reply leaves the previous run's report in place.
- **Pi 1.6.0 cannot end a run after the last write without another model turn.** `terminate` applies only to a blocked call or a tool's own result and needs every result in the batch to terminate; `tool_result` cannot terminate; `ctx.abort()` works but yields `stopReason: aborted`, which the runner maps to `apply_failed` (`extensions.md`, `run_memos.py:388`).
- **Order inside one runner run.** `main()` calls `push()` first, then `run_pending()`, which lists memos AFTER the sends finish. So a memo that lands during a Send is extracted right after it, in the same run (my draft-1 claim that it would wait for a sweep was wrong).
- **The real gap: a Send pressed during extraction.** `push()` runs only at the start of a run. **Tested on CT110 with throwaway units** (2026-11-29, real units untouched): a `PathChanged=` path unit (what `declankify-send@.path` uses) LOSES a change that happens while its oneshot service is running (1 start for 2 changes); a `DirectoryNotEmpty=` path unit starts the service again right after it ends (2 starts, the second run saw the new file). So a Send pressed while a memo is being extracted waits for the whole extraction and then for the 5-minute sweep timer (`OnUnitInactiveSec=5min`, counted from the end of the run).
- **Why two services would be unsafe (the review's blocking issues).** `pending()` treats any memo in phase `applying` as a crashed run and `process()` marks it `apply_failed` (`run_memos.py:262-263, 286-288`): an extraction running under its own lock would overwrite a live Send's state. `--approve` also runs an apply and writes the one shared `lofty-guard.json`. Splitting locks needs more care than it is worth.
- **vLLM scales almost linearly, for the record:** 1 stream 42.6 tok/s; 2 streams 38.3 each; 4 streams about 35.5 each. Not used, because parallel applies are ruled out.
- The skill's source is `projects/DeClankify/memo-to-json-flow/lofty-mapping.md`; `./sync-skill.sh` copies it into `pi/client-template/skills/memo-to-lead/`; `install-agent-home.sh` puts it in the agent home. A skill change reaches the live client's next Send at once: deploy when the queue is empty.
- Will pinned thinking to medium for both runs. This plan does not touch it.

## Phase A: remove waste, keep the model

### A1. Stop the refused first write (do first)
1. `lofty-mapping.md`: "Do not pass `kind` to `manage_tasks`; it defaults to a task."
2. Guard: an exact-value allow, not stripping: `kind` is accepted only when `tool === "manage_tasks" && action === "create" && input.kind === "task"` (strict `===`). Everything else stays refused: `"showing"`, `"Task"`, `"task "`, arrays, objects, null, numbers, `kind` on `manage_leads`, `kind` inside `fields` (already refused by the fields allow-list). Allowing keeps `applied.json` honest (stripping an input may or may not be logged before the change).
3. Guard tests (Node): `kind:"task"` on `manage_tasks.create` passes; on `manage_leads` refused; next to `confirm_token` refused; a write to the wrong lead carrying `kind:"task"` still refused on the lead; `null`, a number and `"Task"` refused; `kind:"task"` with no lead id still refused. The existing 41 stay green.
Expected saving: 21 to 39 s per memo with a reminder (about 60 s on the measured pair, so 216 s becomes about 2.6 min).

### A2. The last turn: a bench-only experiment, not a build
Skill text only: when something was written, reply with just `{"result":"applied"}`; the full report only for `nothing_applied`. A one-word reply may not shorten the reasoning (medium thinking is not driven by reply length). Measure it on the bench; keep it only if the numbers show a gain. No early-stop (abort) logic: Phase B makes it unnecessary. If kept: `apply()` deletes any old `apply-report.json` first, and the page's lead grouping and `log_lead` are tested with the short report.

### A3. The queue fix (replaces two services and parallel sends)
One lock, as today. Two changes:
1. `run_pending()` calls `push()` before each memo and once more at the end, looping until the outbox is empty. A Send pressed during extraction then waits for at most one memo's extraction, not the whole backlog.
2. `declankify-send@.path` uses `DirectoryNotEmpty=` (tested above) so a press during a run re-triggers the service when the run ends. First guard the case where `push()` cannot drain the outbox (`RV is None`, `run_memos.py:499-502`: files stay forever, which would re-trigger until systemd's start limit trips): fail loudly instead, and set `StartLimit*` deliberately. The sweep timer stays as a fallback.
Expected: a Send pressed while a memo is being extracted starts within about one memo's extraction (50 to 90 s) instead of the extraction plus up to 5 minutes. Send time itself does not change.

### Also
- The apply timeout (`run_agent`, `run_memos.py:159-160`) kills the docker client and leaves the container running. Give the apply container a fixed name and remove it on timeout, as the name check does.
- Log timings per memo (turns, output tokens, model seconds, Lofty seconds) in `state.json` or the journal, so the next slowdown is read, not reconstructed.

## The test bench (needed for A1 and A2 numbers)
`runner/tests/mock_lofty_mcp.py` is loose (`additionalProperties: true`, one-line descriptions, a lead named "Test Lead"): it cannot reproduce the `kind` failure. Extend it to serve Lofty's real tool names, schemas and descriptions (the shape is readable from the live `tools/list`; no lead data), realistic result shapes and pin mode. Run it with `agent_local.py` and a local Pi binary pointed at the real vLLM (no docker, no CT110); if it runs on CT110 it needs its own agent home whose `mcp.json` points at the mock (the live one reaches real Lofty). Turn times vary a lot (15 to 46 s), so run at least 5 memos per variant (before / A1 / A1+A2) before trusting a number. A last confirmation on the real Lofty needs Will's OK (one labelled synthetic memo about the test lead; it sits in the live queue until sent).

## Phase B: no model at Send (the only large win left)
After A1 the Send of two memos is about 2.6 min; with B it is about 10 to 20 s (container start plus about 8 Lofty calls per memo). A fixed script in the agent container (the `lead-lookup.mjs` pattern, same MCP endpoint and token) would make the writes from the reviewed `payload.apply.json`, reusing the guard's `decide()` and `consider()` for every call. It needs a D7 amendment for WRITES (D13 covered one read).
What `lofty-mapping.md` asks of the model, and the points the first draft missed:
- Mechanical: lead search (done), task content format, property field mapping and the `propertyType` allow-list, `isPin: false`, `assignedRole: "Agent"`.
- Underspecified or judgement: the 2,000-character limit must include the ` [memo <id>]` tag and the skill gives no rule for where to cut; a note is assembled from several sources (buy-side lines, `daysonmarket`, a style outside the list, a second phone number); "retry once with `ids` when the error names the argument" means reading error text; "use the schema's name if the filter is named differently"; "only fill what Lofty does not hold, never overwrite" for phone, email, address needs a deterministic rule; whether `phones` replaces or adds is unconfirmed.
- Step 3 (is this memo already applied?) must read tasks too (`search_tasks`), though step 2 lists only activities.
- An idempotency hole that exists today: the tag check is all-or-nothing. If the note lands and a task fails, a rerun sees the tag and skips the task forever. Per-item tag checks would close it.
Validation: SHADOW mode that writes nothing. On every real Send the script computes its call list as a dry run and diffs it against the model's `applied.json`. Do not run both paths against Lofty. Cut over per item type only after the diffs are clean on real memos.
Order: start the dry-run work alongside A1, not after A2 (A2 only if Phase B is rejected).

## Risks
- A1 loosens the guard by one value-pinned key. Mitigation: exact `===` match, the tests above, the guard stays the lock.
- A3 changes how the runner is triggered on a live client's machine. Mitigation: tested on CT110 with throwaway units first; the sweep timer remains; a hot-loop guard.
- Phase B moves writes from the model to code: a mapping bug writes wrong data to a real CRM. Mitigation: guard on every call, shadow mode first, test lead first, a config switch per client back to the model path.
- A skill change reaches the live client's next Send at once.

## Tests
- Guard: the A1 cases. Runner: a Send arriving mid-extraction is pushed before the next memo; the loop drains the outbox; `RV is None` fails loudly; an unparsable reply leaves no stale `apply-report.json`; the page groups by lead correctly with the short report; the apply container is removed on timeout; timings are recorded. Systemd: the `DirectoryNotEmpty=` unit verified (`systemd-analyze verify`) and a real overlap test on CT110. Bench numbers before and after, recorded here.

## Order
Bench (confirm the numbers and the `kind` failure) -> A1 -> A3 queue fix -> Opus review of the build -> deploy (tag, rollback tag, queue empty) -> Phase B dry-run shadow (started alongside A1) -> A2 only if Phase B is rejected -> decision entry D14.

## Decisions for Will
1. A1: the exact-value guard allow for `kind: "task"` plus the skill text. (Reviewer and I: yes.)
2. The queue fix (push between memos; `DirectoryNotEmpty=`). (Yes.)
3. Phase B in principle: a fixed script, no model, writes to Lofty at Send, the guard on every call, starting with a dry run that writes nothing. This amends D7 for writes.
4. One labelled synthetic memo on the real test lead for the final check, after the bench and A1.
