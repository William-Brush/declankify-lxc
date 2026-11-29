# Plan: make Send land in Lofty fast (apply speed-up)

Branch: `feature/apply-speedup` (cut from `dev`). Status: DRAFT 4 (2026-11-29). Reviews so far: draft 2 reviewed by Opus and approved by Will; draft 3 (Will's later decisions) reviewed by Opus ("revise"), and draft 4 is draft 3 with that review's fixes and exact protocols folded in. The BUILD gets its own Opus review for conformance to those protocols. Items marked [built] are done; nothing else is.

**Will's decisions, 2026-11-29**
1. Approved the whole plan, including Phase B's dry run.
2. Parallel applies and sends are allowed again; he is adding a faster model endpoint.
3. Track tokens used per model call.
4. Direction: away from LLM writes at Send; the payload was verified by the client before it joined the send queue; nothing incorrect may slip past.
5. There must be a way to remove a payload from the send queue.

## Problem (measured 2026-11-28, Will's two memos)
Run pressed about 6:00:20 PM Pacific with two memos waiting. Tasks landed in Lofty at 6:02:00 and 6:03:43 PM; the runner finished at 6:03:59: 3 min 36 s. From the runner journal and the two `apply.events.jsonl` files:

| | Memo 1 (5 model turns) | Memo 2 (6 model turns) |
|---|---|---|
| Reading (search lead, notes, tasks) | 20 s | 20 s |
| First `manage_tasks create`, REFUSED by the guard, then redone | 39 s lost | 21 s lost |
| The task write that worked | 35 s | 12 s |
| Final report message | 46 s | 15 s |
| Model time, total | 139.7 s | 68.1 s |

Model time was 207.8 s of 216.5 s wall (96 percent); the memos ran one after the other.

## Verified facts
- **The refused write.** Lofty's `manage_tasks` schema (read live, shape only): `kind` is OPTIONAL (enum `task` | `showing`, default `task`). The model passes `kind: "task"`; `lofty-guard.js` refuses any top-level key outside `TOP_LEVEL_KEYS` (line 30, checked at 110). The skill never mentioned `kind`.
- **The final report** is read by `apply()` only for `already_applied` (when nothing was written), by `lead_id_from` (falls back to the calls) and by `review/review.py:362` (groups cards by its `lead_id`, falls back to the calls). `apply()` never deletes an old `apply-report.json`. Pi 1.6.0 cannot end a run after the last write without another model turn (`ctx.abort()` yields `aborted`, which the runner maps to `apply_failed`); only removing the model from Send removes that turn (Phase B).
- **Run order.** `main()` calls `push()` then `run_pending()`, which lists memos AFTER the sends, so a memo that lands during a Send is extracted right after it. The real gap is a Send pressed during extraction.
- **Systemd on CT110 (systemd 259), throwaway units, real units untouched:** a `PathChanged=` unit LOSES a change made while its oneshot service runs; `DirectoryNotEmpty=` starts the service again right after it ends; it IGNORES hidden files (`.x.tmp`, which the page uses for its temp file); a SUB-DIRECTORY inside the watched directory counts as "not empty"; and a request file that nothing removes makes it restart the service in a loop until the start limit (5 starts).
- **Why not two services:** `pending()` treats any memo in phase `applying` as a crashed run and `process()` marks it `apply_failed` (`run_memos.py:262-263, 286-288`), and `--approve` writes the one shared guard file. One service, one flock; concurrency (if any) lives INSIDE the send step.
- **The send queue today:** `reviews/<client>/outbox/<memo>.json`, written atomically by the page (`review.py:540-543`). The page shows "on its way" only while that file exists (`review.py:380`); `queue()` keeps only `held` memos (`review.py:472-474`), so a memo that is `applying` vanishes from the queue and the Run bar. The runner reads the file in `push()`, applies, and deletes it only in `finish_request`. The page cannot tell "waiting" from "being applied".
- **The guard reads its config once**, at extension load: `process.env.LOFTY_GUARD_CONFIG || ~/.pi/agent/lofty-guard.json` (`lofty-guard.js:137-140`). An empty or missing variable silently falls back to the shared file.
- **Runner lock:** a busy lock makes the runner exit 0 (`run_memos.py:666-669`).
- **Token data is in the event log:** every assistant `message_end` carries `usage` (input, output, reasoning, cacheRead, cacheWrite, totalTokens), `durationMs`, `model`, `provider`, `stopReason` (confirmed in the real `*.events.jsonl` of 2026-11-28; Pi's `json.md` documents less than the logs contain). `run_agent` throws away the partial output of a run that times out (`run_memos.py:159-160`).
- **Model server:** 1 stream 42.6 tok/s, 2 streams 38.3 each, 4 about 35.5 each. CT110: 4 CPUs, 4 GB RAM; agent containers limited to 1 GB and 1 CPU.
- `/srv/declankify/reviews/<client>/push.log.jsonl` is owned by the page's uid (10003) on CT110 today, but the runner creates it as root if it does not exist; withdrawals are therefore audited in the page's own `auth.log.jsonl`.
- The skill's source is `projects/DeClankify/memo-to-json-flow/lofty-mapping.md`; `./sync-skill.sh` copies it into the repo. A skill change reaches the live client's next Send at once.
- Will pinned thinking to medium for both runs; this plan does not touch it.

## Order (smallest safe slice first)
A0 -> bench -> A1 -> A4 (page knows `sending/`; deploy FIRST) -> A3.1 + A5 (claim + take-back) -> A3.2 (push between memos) -> A3.3 (re-triggering send path, with the loop protections) -> Phase B dry-run shadow (started alongside A1) -> A3.4 parallel sends LAST -> Opus review of the build -> deploy (page before runner; queue and `sending/` empty) -> decision entry D14.
The smallest slice that delivers most of the value: A0, A1, A4, A3.1 + A5, A3.2. Parallel sends (A3.4) save about 45 s on the measured pair after A1 (about 148 s sequential model time vs about 100 s parallel) from the riskiest piece, and Phase B makes them moot; so they are built last and ship with `send_workers: 1` (today's behaviour) until the crash tests pass and the faster endpoint is measured. Will can turn them on with one config line.

## A0. Token and timing tracking (first)
- Parse every assistant `message_end`: `usage.*`, `durationMs`, `model`, `provider`, `stopReason`, tool names in that turn, and the tool start/end times for Lofty seconds. Missing fields (an errored or aborted call) are recorded as null, never guessed. Tokens per second = output tokens / `durationMs` (it includes prefill; say so in the report).
- Keep partial output when a run times out (`TimeoutExpired.stdout`/`stderr`, bytes) so the slowest runs are not lost.
- `derived/<memo>/usage.json` per run (extract and apply): calls, totals, wall seconds. One line per run in `/srv/declankify/usage/<client>/usage.log.jsonl` (outside every agent mount, root-owned; ids, phase, model, provider, endpoint name, totals; NO names, text or tool arguments). `runner/usage_report.py` (standard library): per phase, model and day: runs, turns, tokens in/out/reasoning, seconds, tokens per second, slowest turns.
- Optional `extract_model` / `apply_model` client-config keys (default `model`) so Will's faster endpoint can take one phase or both; the endpoint itself is a provider entry in `models.json` (his job).
- Tests: usage parsed from real captured events; error, aborted, timeout and missing-usage events; a sentinel string placed in a memo never appears in either usage file; log append is safe.

## A1. Stop the refused first write
1. [built: skill source] `lofty-mapping.md`: "Do not pass `kind` to `manage_tasks`; it defaults to a task." (then `./sync-skill.sh`).
2. Guard: exact-value allow, not stripping: `kind` is accepted only when `tool === "manage_tasks" && action === "create" && input.kind === "task"` (strict `===`). Refused: `"showing"`, `"Task"`, `"task "`, arrays, objects, null, numbers, `kind` on `manage_leads`, `kind` inside `fields`.
3. Guard tests: the accept case; `manage_leads`; next to `confirm_token`; a write to the wrong lead carrying `kind:"task"`; null, number, `"Task"`; no lead id. The existing 41 stay green. Saving: 21 to 39 s per memo with a reminder.

## A4. The page knows about `sending/` (deploy first)
`reviews/<client>/sending/<memo>.json` is where the runner moves a request when it claims it (a SIBLING of `outbox/`, because the `DirectoryNotEmpty=` watch on `outbox/` counts a sub-directory).
- `MemoView.queued` = request in `outbox/` OR `sending/`, plus a separate `sending` flag for the wording ("waiting" vs "on the way"). The "on the way" count and the card come from `sending/` files whatever the memo's phase (`queue()` must include a memo that is `applying`).
- `readiness`, `_closed` (marks), `add_name` and `send()` refuse while a request is in `outbox/` or `sending/` (no second Send, no edits to a memo being sent).
- Deploy this BEFORE the runner change (the old page plus the new runner lets a client re-Send a claimed memo). Rollback of the runner side only when `sending/` is empty and the service is inactive.
- `sending/` is created by the runner (root, 0755) and must NOT be chowned to the page: exclude it in `bootstrap.sh` and `install-review.sh` (both run `chown -R` on `reviews/<client>`). The page only reads it.

## A3. The queue
1. **Claim before applying (exact protocol, from the review).** In `push()`, under the flock:
   1. `mkdir sending/`.
   2. Recovery, once per process, before any work: for each `sending/*.json`: the claim marker shows nothing started -> process it in place; phase `applying` -> `apply_failed` ("the runner stopped during apply; check the lead in Lofty, then --retry"), log `interrupted`, unlink; phase final (`applied`, `apply_failed`, `dismissed`) -> write `sent/` if missing, log `recovered`, unlink; anything else -> `apply_failed`. Then delete stale `guards/*.json`.
   3. Scan `outbox/*.json` (not hidden files) and read each ONLY to order it; quarantine anything unreadable.
   4. Pick the oldest request with no lead conflict and a free slot.
   5. `os.rename(outbox/<id>.json, sending/<id>.json)`; on `ENOENT` skip silently (the client took it back).
   6. Write a claim marker into `state.json` and fsync file and directory. A memo is re-sent only when the marker proves nothing started; anything ambiguous becomes `apply_failed`. Nothing is ever renamed back into `outbox/`.
   7. Read `sending/<id>.json`; that file is the request.
   8. `push_one`: hash checks, write the guard file, fsync the `applying` state, run the agent with a fixed container name.
   9. `mark_sent`, then `finish_request` deletes `sending/<id>.json`.
   10. Join every worker before returning. A dispatcher refuses a claim when `sending/<id>` already exists or the id is in flight.
2. **Push between memos (A3.2).** `run_pending()` calls `push()` before each memo and once more at the end, looping until the outbox is empty, each id at most once per run.
3. **Re-triggering send path (A3.3), only after the protections.** `declankify-send@.path` uses `DirectoryNotEmpty=` on `outbox/` (tested). Required first: a BLOCKING flock with a time limit for systemd-started runs (today a busy lock exits 0, which would restart the service in a loop while the outbox is non-empty), explicit `StartLimit*` and `TriggerLimit*`, the bounded drain loop above, and a loud failure when `push()` cannot drain (`RV is None`, `run_memos.py:499-502`). The sweep timer stays as a fallback.
4. **Parallel sends (A3.4, last, default `send_workers: 1`).** Worker pool INSIDE the one service and lock. Requirements: per-run guard config `guards/<memo>.json` with `LOFTY_GUARD_CONFIG` passed by `agent-batch.sh` as `-e` BEFORE the service name (its `"$@"` arguments go to Pi) and validated by regex; the GUARD FAILS CLOSED when the variable is set but empty, unreadable or outside `guards/`; in pool mode the runner stops writing the shared `lofty-guard.json`; two runs conflict when their NFKC/casefolded first names are equal and their last names are equal or EITHER is empty (the guard matches on the first name alone when the last name is empty, `lofty-guard.js:90`); with `allowed_lead_ids` set, one worker; `log_lead` and the `push.log` appends take a lock; create the `Store` before the pool starts; a worker exception marks only its own memo; per-worker timeout; the apply container has a fixed name and is removed on timeout (today `run_agent` leaves it running); CT110 RAM: 2 containers fine, more than 3 not.

## A5. Take a payload back out of the send queue
Possible until the runner claims the request (step 5 above); never while it is being sent.
- `POST /unqueue` (add it to the path whitelist in `web.py`), CSRF, Access identity, SAFE_ID memo id; the page takes a lock (two page threads share the `.<id>.tmp` of Send). Exact order: (1) take the page lock; (2) `os.unlink(outbox/<id>.json)`; (3) on success audit `withdraw` in `auth.log.jsonl` (the page's own file) and answer 303 with "Taken back. Nothing was sent."; (4) on `ENOENT`: if `sending/<id>` exists or the phase is not `held` say "It has already started sending, so it can't be taken back."; otherwise say it was not queued, and show `push_error` if any. Marks, name fix and hashes stay as they were; the next Send computes new ones.
- The Run bar counts only memos still in `outbox/` as "queued"; those in `sending/` show "on the way".
- Tests: unlink-vs-rename race (exactly one winner, repeated, on a real filesystem, with threads), take back then change a mark then Send again, double press, not queued, hostile ids, page and Run bar with `sending/` present and the memo `applying`.

## The test bench
`runner/tests/mock_lofty_mcp.py` is loose (`additionalProperties: true`, a lead named "Test Lead") and cannot reproduce the `kind` failure. Extend it to serve Lofty's real tool names, schemas and descriptions (readable from the live `tools/list`, no lead data), realistic result shapes and pin mode; run it with `agent_local.py` and a local Pi binary pointed at a real model endpoint (or on CT110 with its own agent home whose `mcp.json` points at the mock; the live one reaches real Lofty). At least 5 memos per variant (turn times vary 15 to 46 s). A last check on the real Lofty needs Will's OK (one labelled synthetic memo about the test lead).

## Phase B: no model at Send
After A1 the pair takes about 2.6 min; with B about 10 to 20 s total, and the final-report turn disappears. A fixed script in the agent container (the `lead-lookup.mjs` pattern) makes the writes from the reviewed payload, running the guard's `decide()` and `consider()` on every call. It needs a D7 amendment for WRITES.
**Making "the client already verified it" true.** Today it is only partly true: the client never sees the assembled note text (buy-side lines folded in), the task content format, the `[memo <id>]` tag, the 2,000-character cut, the `propertyType` mapping, or what "fill only what Lofty lacks" will do, and `revalidate` can rewrite due times. So: show on the card the EXACT note and task text that will be written (what you verify is what is sent), and the script adds nothing the card did not show.
**Read-back:** per-item `[memo <id>]` tags (closing today's all-or-nothing hole where a rerun skips a task whose sibling note landed); after writing, read notes and tasks back and compare tag + normalised text + `endAt`; a miss is reported "not confirmed" and NEVER rewritten automatically (search lag would duplicate).
**Shadow mode:** the script computes its call list as a dry run on every real Send and diffs it against the model's `applied.json`, ignoring the model's refused and retried calls; acceptance criteria fixed in advance (for example, N real memos with zero diffs per item type); cut over per item type. Not run against Lofty in parallel with the model. A per-client switch back to the model path.
Underspecified in the skill and needing a rule in code: the 2,000-character limit includes the tag and the cut point is undefined; retry-with-`ids` on an error text; the filter name when the schema differs; phone, email and address "never overwrite"; whether `phones` replaces or adds (unconfirmed); step 3 must read tasks too.

## Risks
- Crash recovery of claims: a request must never be lost or sent twice (claim marker, fsync, crash tests at every step, recovery run twice in a row, power-loss case).
- The guard fallback to another memo's name (fail closed on a bad variable).
- Trigger loops (blocking flock, limits, bounded drain).
- Deploy order: page before runner; rollback only with `sending/` empty and the service inactive.
- Phase B writes wrong data to a real CRM (guard, preview, read-back, shadow, test lead first, switch back).
- Usage figures in an agent-writable mount are not tamper-proof (the run log is outside it); no client words in any usage file.

## Tests (beyond those listed per item)
A crash injected at each step of the push protocol, with recovery run twice; an outbox file present while the phase is `applying`; page and runner racing on a real filesystem; the guard with the variable empty or missing; two concurrent mock applies with different names each pinning its own lead; an empty last name conflicting with a full name; a busy lock under a path-unit trigger (throwaway units on CT110); a worker exception or timeout with `docker rm -f` run; bench numbers before and after, recorded here.

## Decisions still open for Will
1. Parallel sends: built last and OFF (`send_workers: 1`) until the crash tests pass and the faster endpoint is measured; turn on with one config line. (Recommended by the review; they save about 45 s of 148 s on the measured pair after A1.)
2. Phase B's card preview (exact note and task text) as the way to make "already verified" true.
3. One labelled synthetic memo on the real test lead for a final check, after the bench and A1.
