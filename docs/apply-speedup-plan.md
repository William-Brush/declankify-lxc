# Plan: make Send land in Lofty fast (apply speed-up)

Branch: `feature/apply-speedup` (cut from `dev`). Status: DRAFT 1, waiting for an Opus review, then Will's go. Nothing here is built.
**Will, 2026-11-29: "number 3 is not possible"** (his suggestion 3, applying memos in parallel = A3.2 below). A3.2 is therefore OUT of scope; it stays in the text only as the record of what was proposed. Whether A3.1 (Send and extraction overlapping) is also affected depends on why 3 is impossible: not yet answered.

## Problem (measured 2026-11-28, Will's two memos)
Will pressed "Run queued changes now" at about 6:00:20 PM Pacific with two memos waiting. The tasks landed in Lofty at 6:02:00 and 6:03:43 PM; the runner finished at 6:03:59. Total 3 min 36 s.
The runner journal and the two `apply.events.jsonl` files show where it went (UTC, `derived/rosse-realty/<memo>/`):

| | Memo 1 (5 model turns) | Memo 2 (6 model turns) |
|---|---|---|
| Reading (search lead, notes, tasks) | 20 s | 20 s |
| First `manage_tasks create`, REJECTED by the guard, then redone | 39 s lost | 21 s lost |
| The task write that worked | 35 s | 12 s |
| Final report message | 46 s | 15 s |
| Model time, total | 139.7 s | 68.1 s |

Model time was 207.8 s of 216.5 s wall: 96 percent. Lofty calls take well under a second; the rest is container start. The two memos ran one after the other.

## Verified facts
- **Why the first write fails.** Lofty's `manage_tasks` tool schema (read live, 2026-11-29, shape only) has an OPTIONAL `kind` property (enum `task` | `showing`, default `task`; `required` is only `action`). The model passes `kind: "task"`. `lofty-guard.js` refuses any top-level key outside `TOP_LEVEL_KEYS = ["action","lead_id","leadId","ids","fields"]` (line 30, checked at line 110), so the call returns "manage_tasks.create may not use: kind"; the model redoes it without. `lofty-mapping.md` never mentions `kind`. `manage_leads` has no `kind`.
- **The final report is mostly not needed.** In `Runner.apply` (`run_memos.py`) what reached Lofty is judged from the tool-call log. The report is read for: `already_applied` (only when NO write happened and the report says `nothing_applied` with "already applied"), `lead_id_from(report, calls)` (falls back to the first successful write), and the wording of the digest. The last turn costs 15 to 46 s, mostly reasoning tokens (1,558 of 1,852 output tokens in memo 1).
- **One runner at a time.** `declankify-runner@.service` is a oneshot started by three triggers (memo-landed path unit, Send path unit, 5-minute sweep timer). `main()` takes a `flock` on `derived/<client>/.runner.lock`, then `push()` (sends, oldest first, one agent run per memo, in a plain loop) and then `run_pending()` (extraction). So a memo that lands during a 3.5-minute Send waits for it; whether systemd re-triggers the path unit when the service finishes, or the memo waits for the next 5-minute sweep, has NOT been measured.
- **A shared guard config.** `write_guard()` writes ONE file, `pi/agent-<client>/lofty-guard.json`, per apply (the reviewed name, the allowed tools and fields). The guard reads it once at session start (`loadConfig`, default path, or the env var `LOFTY_GUARD_CONFIG`, `lofty-guard.js:138`). Two applies at once would overwrite each other's name: a lead-pinning mix-up. This is the main reason "just use threads" is unsafe.
- **The model server scales almost linearly.** Measured 2026-11-29 on the real vLLM box with a generic prompt (300 tokens): 1 stream 42.6 tok/s; 2 streams 38.3 and 38.1 each (76.2 total); 4 streams about 35.5 each (141.8 total). So two memos at once cost each only about 10 percent more time.
- **CT110 is small.** 4 CPUs, 4 GB RAM (456 MB used, 3.6 GB available). The agent service is limited to 1 GB and 1 CPU per container; review 256 MB, tailscale 256 MB.
- The skill's source of truth is `projects/DeClankify/memo-to-json-flow/lofty-mapping.md`; `./sync-skill.sh` copies it into `pi/client-template/skills/memo-to-lead/` (`--check` fails if stale); `install-agent-home.sh` puts it in the agent home.
- Will pinned thinking to medium for both runs and said less thinking caused errors. This plan does not touch it.

## Phase A: remove waste, keep the model (low risk)

### A1. Stop the rejected first write
Two parts, both small:
1. `lofty-mapping.md`: say "Do not pass `kind` to `manage_tasks`; it defaults to a task."
2. The guard tolerates exactly one thing: `kind: "task"` on `manage_tasks` (any action it already allows, i.e. `create`). `kind: "showing"`, any other value, and `kind` on any other tool stay refused. The model keeps seeing `kind` in the tool schema, so the skill text alone may not hold; the narrow, value-pinned tolerance removes the failed turn for good. New guard tests for both directions.
Expected saving: 21 to 39 s per memo that has a reminder.

### A2. Make the last turn cheap
- `lofty-mapping.md`: when the apply wrote at least one thing, the last message is the single JSON `{"result":"applied"}` (or `partial`); the full report is only asked for when nothing was written (`nothing_applied`, with the reason: this feeds `already_applied` and the digest).
- Runner: `applied` / `blocked_or_failed` lists for the digest come from the call log, not the report; `lead_id` from the successful writes (already the fallback).
- Whether the model then thinks less in that turn is unknown: measure it (see the bench). If it does not, A2 is dropped rather than forced.
Expected saving: 15 to 45 s per memo, if it works.

### A3. Stop waiting in line (A3.2 dropped by Will; A3.1 pending his answer)
1. **Split Send from extraction.** New unit `declankify-send@.service` runs `run_memos.py --client X --push` under its own lock `.send.lock`; `declankify-runner@.service` runs extraction only (new flag), under `.runner.lock`. The send path unit starts the send service; the memo-landed path and the sweep start the runner service. A Send no longer blocks a new memo and the other way round. Plain `run_memos.py --client X` (no flags) keeps doing both, for manual use. `--retry`, `--approve`, `--lookup` need a decision on which lock they take.
2. **[DROPPED by Will, 2026-11-29] Parallel sends, bounded.** `push()` uses a small worker pool (default 2, a client-config key `send_workers`), one apply per memo. This needs a PER-RUN guard config: `write_guard` writes `guards/<memo_id>.json` in the agent home and the run gets `LOFTY_GUARD_CONFIG=/home/pi/.pi/agent/guards/<memo_id>.json` (env pass-through in `agent-batch.sh`, `-e`, validated like the memo id). Per-memo state files are already separate; `leads.log.jsonl` and `push.log.jsonl` are appended one short line at a time. Old guard files are deleted after the run.
Expected: two memos take about as long as the slower one (about 1 min after A1 and A2 instead of 3.6 min), and a memo recorded during a Send is extracted at once.

### The test bench
A real-model, fake-Lofty bench so these changes are measured without touching the client's Lofty or the live queue: the existing `runner/tests/mock_lofty_mcp.py` (extended to mirror the real `manage_tasks` schema including `kind`) as the MCP server, the real model on the vLLM box, the real Pi image, the same prompt files, the same payload. Measure turns, tokens and seconds per memo before and after A1/A2, and two memos at once. A final confirmation on the real Lofty needs Will's OK (one synthetic memo about the test lead, clearly labelled, which appears in the live queue until sent).

## Phase B: no model at Send (decide after Phase A is measured)
The runner's code (the `lead-lookup.mjs` pattern: a fixed script in the agent container speaking MCP to the same server with the same token) would make the writes itself from the reviewed `payload.apply.json`: find the lead with the guard's own rule, read the lead and its notes/tasks, skip if a `[memo <id>]` tag exists, then add the note, properties and tasks. About 8 HTTP calls, so seconds, not minutes. What `lofty-mapping.md` asks of the model and how mechanical it is:
- Mechanical: lead search (done), the idempotency tag check, task content format, property field mapping and the `propertyType` allow-list, note content and the 2,000-character split, `isPin: false`, `assignedRole: "Agent"`, retry-once-with-`ids` for a rejected lead id.
- Judgement or unconfirmed: "only fill what Lofty does not hold, never overwrite" for phone, email and address (needs a deterministic rule), what to put in the note for buy-side properties and fields with no Lofty home ("the agent's own words only"), and whether `phones` replaces or adds (unconfirmed in the skill).
- It reverses D7 for writes (not only reads). The guard would still run its `decide()` on every call.
- Rough size: a few hundred lines plus tests, a shadow mode that runs the model path and the script on the test lead and compares what each would write, and a real-Lofty verification.
Recommendation: do Phase A first. After A1 to A3 the wait for two memos is about a minute; Phase B would make it seconds, at the cost of owning the mapping rules in code. Revisit with the measured numbers.

## Risks
- A1 loosens the guard by one value-pinned key. Mitigation: narrow rule, tests for every other `kind` use, the guard stays the lock.
- A3.2 concurrency touches the safety-critical path (the guard config per run) and shared files. A bug here could pin the wrong lead. Mitigation: per-run config files, a test that two concurrent runs never see each other's name, default workers 2, `send_workers: 1` restores today's behaviour.
- CT110 memory: 2 agent containers at 1 GB each on a 4 GB machine that already runs review, intake and tailscale.
- A2 may not shorten the reasoning; it is measured before it is kept.
- The systemd behaviour of path units while the service runs is assumed, not measured.

## Tests
- Guard (Node): `kind: "task"` allowed on `manage_tasks.create` only; `kind: "showing"`, a non-string, an array, `kind` on `manage_leads`, and extra keys next to `kind` all refused; the existing 41 stay green.
- Runner (Python): per-memo guard files; two concurrent applies with different names each get their own config and pin their own lead; one failing memo does not stop the other; `send_workers: 1` is sequential; the digest is the same with and without the model's report; `already_applied` still works when the model reports it; old guard files removed; lock behaviour of the two services.
- Systemd: unit files checked with `systemd-analyze verify`; a manual test on CT110 that a Send and an extraction really overlap.
- Bench numbers before and after, recorded in this file.

## Order
0. Bench on the mock Lofty and the real model: confirm the 'before' numbers and the `kind` failure.
1. A1 (skill + guard + tests). 2. A2 (measure; keep only if it helps). 3. A3.1 (split services). 4. A3.2 (per-run guard config, then the worker pool). 5. Real confirmation with Will's OK. 6. Decision log entry (D14), docs, merge to `dev`, deploy only on Will's go.

## Decisions for Will
1. Allow the guard to accept `kind: "task"` on `manage_tasks` (narrow), as well as the skill text?
2. Two workers by default for parallel sends (your model box measured about 10 percent slower per stream at two)?
3. OK to run ONE synthetic, labelled test memo on the real Lofty test lead at the end to confirm?
4. Phase B: wait and decide after seeing Phase A's numbers.
