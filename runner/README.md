# Memo runner: a memo lands, Pi processes it, Lofty is updated

Written 2026-11-27. Runs on CT110 beside intake. Design context: `projects/DeClankify/03_spec/client-storage-lxc.md` §7. The skill the agent follows lives in `projects/DeClankify/memo-to-json-flow/` (`SKILL.md`).

```
iPhone Quick Memo → intake (PUT) → buckets/<client>/memos/<id>/{audio.m4a, transcript.txt, meta.json}
   → systemd .path unit fires (timer sweeps as a fallback)
   → run_memos.py <client>
        1. EXTRACT   agent run, no tools        → reply = one JSON object (3-step.md rules)
        2. CHECK     payload.py (no model)      → schema, DST offsets recomputed, names found in transcript
        3. HOLD      apply_mode hold            → the memo waits in the review page's queue (decision D8, in use since 2026-11-28)
   ... the client looks at each item on the review page: accept, change or remove; fixes a name heard wrong; presses Send ...
   → reviews/<client>/outbox/<id>.json            (one request per memo; the .path unit declankify-send@ fires, or the next run finds it)
   → run_memos.py <client>
        4. REVIEWED  review.py + payload.revalidate → what he approved, re-checked (no transcript check: a fixed name is not in it)
        5. APPLY     agent run, Lofty tools only → lead found, details/property/note/tasks written
                     behind lofty-guard (allowed leads and actions fixed outside the model)
        6. DIGEST    derived/<client>/<id>/digest.md
```

`apply_mode` in the client config: `hold` (the default, and the setting in use: every memo waits for the client's Send), `auto` (applies at once, only with a non-empty `allowed_lead_ids`; **not used since 2026-11-28**, kept in the code; it is the one mode that still needs the list), `off` (extract only). A name that is not in the transcript always holds the memo, even in `auto`.

## The queue and Send (D8)

`payload.json` is what was heard and is **never edited**. The client's decisions live apart, in `<data>/reviews/<client>/` (never mounted into an agent, so an agent run cannot approve its own work): `<memo>.jsonl` (marks: accept, change, delete, a name fix), `outbox/<memo>.json` (a Send), `sent/<memo>.json` (what was approved and applied), `push.log.jsonl` (one line per attempt, no client words).

A Send leaves one request per ready memo, holding a hash of `payload.json` and of the marks. `run_memos.py` takes the requests first on every run (and with `--push`), one memo at a time, oldest first:

1. Not held any more → skipped. A hash changed (the memo was re-extracted, or marks were added after Send) → refused, back in the queue with a plain reason; nothing written.
2. `review.py` builds the final payload from `payload.json` plus the decisions (the one place that decides what is sent); `payload.revalidate` re-checks shape and time-zone offsets, with no transcript check. (There is no list of allowed leads to check: see "Which lead" below.)
3. Nothing left to write (everything deleted) → phase `dismissed`, no agent run.
4. Otherwise `payload.apply.json` is the reviewed payload and the apply agent runs once for that memo, behind `lofty-guard` (so one bad memo cannot affect another, and the `[memo <id>]` re-run check still works).
5. **The agent ran and wrote nothing** (typically: no single lead matches the name) is not "sent": the memo goes back to `held` with `push_error`, decisions intact, so the name can be fixed and Send pressed again (nothing was written, so that is safe). **Every write refused** → `apply_failed` ("Needs a look"). Some written → `applied`, refusals flagged.

`--approve <id>` is now a developer override: it applies the extracted payload as it is and skips the client's review.

## Which lead a memo may write to (pin mode)

`allowed_lead_ids` is empty by default. `write_guard` then tells `lofty-guard` the name the client reviewed (a fix included), and the guard allows a write only to **the one lead that a name search for that name returns exactly once**: a `search_leads` call with `filters.key` (never `ids`) whose result has exactly one lead, named like the reviewed name, pins it for the run; the first pin stands. An error, no result, two leads, or another name pins nothing, and until a lead is pinned every write is blocked (the block says "search for the lead by name first"). A set `allowed_lead_ids` still works as a fixed list. Read it as: nothing to maintain, a duplicate name left for a person, and an instruction hidden in a memo cannot move a write to another lead.

- If a Send ends with **every write refused only because no lead was confirmed**, nothing reached Lofty and the likely cause is the name: the memo goes back to the queue with the same plain reason as "no single lead matches". A write to a *different* lead than the pinned one is the model misbehaving: that is `apply_failed` ("Needs a look").
- A search and a write in the same model turn: the write is decided before the result exists and is blocked; the model can write next turn. It fails closed.
- Every lead a memo is written to goes in `reviews/<client>/leads.log.jsonl` (ids only; `new` the first time an id is seen). `review/check_writes.py` prints every id written and flags a memo whose name is not the test lead's.
- `lofty-guard.json` in the agent home holds the *last memo's* name, so an interactive `pi --<client>` session inherits it.

## The Lofty name check before review (D13)

When a memo is going to `held`, the runner runs `lookup-batch.sh` (the agent's container, `node` as the entrypoint) which runs `pi/client-template/lookup/lead-lookup.mjs` from the agent home (`install-agent-home.sh` copies it to `lookup/`, never `extensions/`, where Pi would load it). It makes ONE read-only `search_leads` call, `filters.key = "<first> <last>"` (the one name alone when only one was said; it then matches a lead's first or last name, D15), with no model, and prints a status. The runner writes `derived/<memo>/lead-check.json`: `status` (`matched` | `not_found` | `several` | `unavailable`), the name searched, `n` (Lofty's own total of matches), `checked_at`, and, for `matched` and `several`, up to 10 `candidates` (D14, below). No phone, email or notes. `matched` is the guard's own `consider()` rule (pin mode), so the check and the Send-time guard cannot disagree. **Not with a fixed `allowed_lead_ids` list:** the guard then allows those ids and never pins by name, so no check is made and none is written. The review page shows it on the card as a hint, only while it is about the name the memo will be sent under; the guard still decides at Send.

- Any failure (no answer in 15 s, bad output, Lofty down) is recorded as `unavailable` and the memo is held exactly as before; the container is removed if the runner gives up.
- `payload.json` is never touched (Send refuses a payload that changed). The file is deleted when a memo is processed again.
- `"lead_lookup": false` in the client config turns it off. `python3 run_memos.py --client <slug> --lookup <memo-id>` runs it again for a held memo.
- A Send that writes nothing now names the name that was looked for ("no single lead named X was found there"). The named text goes in `state.json` (next to `payload.json`); `push.log` keeps the plain message, no client words.
- **Choosing a lead (D14).** For `matched` and `several`, `candidates` lists the leads on the page whose name equals the reviewed name by the guard's own rule: `{id, firstname, lastname, address}`, `address` being `"street, city, state zip"` from the lead's own record or null. The card shows them, with the address, and for `several` the client taps the right one: that is a mark `<memo>:pick:0` (with the id) in `reviews/<client>/`, valid only while it is about that very check (a name fix or a new lookup voids it). There is no Send gate. At Send the runner uses a valid pick, else it looks the FINAL name up again first (`lookup-batch.sh <client> <memo> final`, reading `payload.apply.json`): no lead, or several and none chosen, sends the memo back to the queue at once with a plain reason and no apply run; matched or unavailable goes on. With a pick, no lookup is made: `lofty-guard.json` gets `expectLeadId` (pin mode: the guard pins the lead only if the live name search returns that id with the reviewed name) and the apply prompt gets `CONFIRMED LEAD ID: <id>`. A fixed `allowed_lead_ids` list wins over all of this. The chosen id is kept in `reviews/<client>/sent/<memo>.json`; the candidates are dropped from `lead-check.json` when the memo is applied, dismissed or fails. `--lookup` makes a new check, which voids a pick.
- **The pin trusts only a plain name search.** The guard pins a lead only when the search is exactly `{filters: {key}}` (no `limit`, `cursor`, `sort`, `scope`, other filter), the key is the reviewed name, and, when Lofty gives `_metadata.total`, that total is 1.
- **Containers.** Every agent run is named `declankify-agent-<client>_<memo>-<phase>` (a slug has no `_`, so one client's name is never a prefix of another's); on the time limit the runner removes the container (`state.json` says to check Lofty before `--retry`), and at the start of a run (under the lock) it removes any leftover container of that client. `agent-batch.sh` takes the name from `DECLANKIFY_CONTAINER` and refuses one that does not start with `declankify-agent-<client>_`.
- The memo is set to `held` first and the check runs after, so a runner stopped during the check never leaves a memo half-extracted. `--lookup` checks the name extraction heard (`payload.json`), not a name the client fixed on the page. A redirect from Lofty is refused, and a single lead whose id the guard cannot use is `unavailable`, not "not found".

## Send without the model (`"apply_engine": "script"`, D17; built, not deployed)

Plan and review: `docs/send-without-model-plan.md`. With `"apply_engine": "script"` in the client config, Send runs no model. `compose.py` turns the reviewed payload into the exact words and fields (`derived/<memo>/apply-plan.json`; the review page shows the same words on the card), and `apply-batch.sh` runs `pi/client-template/apply/lofty-apply.mjs` in the agent container with node as the entrypoint (installed by `install-agent-home.sh` into the agent home's `apply/`). The script refuses a plan whose sha256 is not the one the runner passed; it makes one plain name search (the guard's own `consider()` pins the lead), reads the lead by id, and writes phone/email (contact mode rules, audit note first on a replace), mailing address (with the client's `address_mode`: `replace` makes it his mailing address, the old one stays as a property; `keep` writes it only when he has none; never an address already among his properties, since Lofty would add a duplicate), properties (a new address is added as another one; an address he already has is left as it is: Lofty duplicates it, probed 2026-11-30), the memo note and the reminders. Every call is first passed to the guard's own `decide()`; a refusal is recorded and never sent. Each note and task ends with a content tag `[memo <id> n-<hash>]` / `t-<hash>`; only when the memo had an earlier apply attempt does it read the lead's notes and tasks first (the model path's whole tag means already applied; an item with its own tag AND text there is skipped). Then it reads each written item back by id and marks it `confirmed` (not seen: "sent, not yet seen in Lofty", never rewritten). It prints one line; the runner writes `applied.json`, `apply-report.json`, `state.json` (`apply_engine`, `apply_seconds`, `unconfirmed`, `lead_found`), the digest and `sent/` exactly as the model path does, so the page, `check_writes.py` and `runs_report.py` read it unchanged. No separate pre-Send name check: the script's own search is classified like one, and "no lead" or "several" goes back to the queue with the candidates. `--dry-send <memo>` runs it against the live Lofty with no write. Default `"model"`; switching back is that one line.

## Contact mode: replace or add a phone number or email (`"contact_mode"`, off by default)

A new phone number or email the client accepted either REPLACES what the lead has or is ADDED to it. The client chooses in the Edit sheet; the default is replace (Will, 2026-11-29). Plan, probe result and review: `docs/contact-mode-plan.md`.

- **Off (the default, `"contact_mode": false` or absent):** nothing changes. The apply run gets no choice and no `CONTACT UPDATES` line, the guard has no `contact` section, and the skill's old rule applies (never overwrite a value Lofty has; the new number goes into a note).
- **On (`"contact_mode": true`; only a real `true` counts):** the first message of the apply run has `CONTACT UPDATES: on`; the payload's `lead.phone_mode` / `lead.email_mode` (`replace` or `add`, set only by the client) are shown to it; `revalidate` refuses a number without a choice; and the guard (`lofty-guard.js`) gets `contact: {memoId, phone: {mode, value}, email: {...}}` and checks the exact list written (Lofty's `update` sets the WHOLE list). A replace that drops a number the lead has needs an audit note first (`[contact-change <memo id>]` listing every number being replaced).
- **Turning it on:** the page and runner ship as one unit with the flag off. Before the flag goes on: the outbox is empty and every held memo has been looked at again (the lead row's value now carries the choice, so an Accept made earlier goes stale by design). Then a live test on the test lead (the plan's "Tests").
- Not changed by the flag: the lead's name and mailing address rules.

## Seeing what happened (admin)

`python3 /opt/declankify/runner/runs_report.py --client <slug> <what>` is read-only and prints to the terminal:
- `runs`: the latest memos with phase, extract and apply seconds, model turns, output tokens, Lofty writes ok/failed, the name-check result, and why a Send bounced.
- `memo <memo-id>`: one memo in full: state, every model call (seconds, tokens in/out/reasoning, tokens per second, which tools it called), every Lofty call in order with its answer (guard refusals and Lofty errors marked `[guard]` / `[lofty]`), and the Send log.
- `errors`: every refusal and failure across all memos, split into the guard (our own safety check said no), Lofty (it answered with an error) and the runner (a run failed, a Send bounced), with counts by kind.
- `usage [--days N]`: tokens and seconds per day, phase and model, from `<data>/usage/<client>/usage.log.jsonl` (the log starts with the first run after usage tracking was deployed).
The raw material stays in `derived/<client>/<memo>/`: `apply.events.jsonl` (the full model and tool transcript), `applied.json`, `apply-report.json`, `digest.md`, `usage.<phase>.json`, `lead-check.json`, `state.json`; and `reviews/<client>/push.log.jsonl` (what happened to each Send). The runner's own journal: `journalctl -u declankify-runner@<client>`.
`runner/refresh_lofty_schema.sh <slug>` re-reads Lofty's tool schemas and shows what changed since `runner/tests/fixtures/lofty-tools.json`; `runner/tests/test_skill_schema.py` checks the skill and the guard against that snapshot.

## Why two agent runs

The Lofty key sits in Pi's MCP config, so the model can call Lofty directly (Will's choice, 2026-11-27: the tool list and payload shapes are Lofty's, not ours to script). What keeps that safe is that the transcript, which is untrusted, is only ever read by a run that has **no tools** (extract). The run that has Lofty tools sees the already-checked payload, and every call it makes passes `lofty-guard`, which runs inside Pi and cannot be argued with: it checks the tool, the action, the lead id and which `fields` may be set. There are two layers: the key itself, created with only the permissions the skill needs (Lofty API keys take per-resource VIEW / ADD / EDIT / DEL / RUN permissions at creation; and the MCP server enforces them, seen 2026-11-27), and the guard.

## Files

| File | What |
|---|---|
| `run_memos.py` | the runner (`--init`, `--list`, `--push`, `--approve ID` (developer override), `--retry ID`) |
| `payload.py` | parses and checks the extract reply; recording date; DST offsets; `revalidate` re-checks a payload the client edited |
| `piparse.py` | reads `pi --mode json` events |
| `systemd/declankify-runner@.{service,path,timer}` | trigger on a new memo, sweep every 5 min |
| `systemd/declankify-send@.path` | trigger when the client presses Send (a request lands in `reviews/<client>/outbox/`); **not yet tried under systemd** |
| `../review/` | the review page and the rules for what a decision means (`review.py` is imported by the runner); see its README |
| `client-config.example.json` | per-client settings |
| `../agent-batch.sh` | `agent.sh` without a terminal (`-T`, stdin closed) |
| `../pi-wrapper.sh` | the `pi` command on the host: `pi --<client> [Pi arguments]` starts that client's Pi container (installed as `/usr/local/bin/pi`) |
| `../pi/client-template/` | `models.json.example` (vLLM), `mcp.json.example` (Lofty), `extensions/lofty-guard.js`, the skill copy |
| `../sync-skill.sh`, `../install-agent-home.sh` | copy the skill into the bundle; put skill and guard into a client's agent home |
| `tests/` | mocks and tests (below) |

## Tests (no GPU box, no keys)

```bash
cd /root/mindvault/30_Workflows/declankify-lxc
node --test pi/client-template/tests/lofty-guard.test.mjs                       # guard rules and pin mode, 41 tests
python3 -I -m unittest discover -s runner/tests -p "test_*.py"                   # the runner's own tests (the 11 end-to-end ones need PI_BIN), see the count it prints
PI_BIN=/path/to/pi python3 -I -m unittest discover -s runner/tests -p "test_runner_e2e.py" -v   # real Pi 1.6.x + mock model + mock Lofty, 11 tests (review then Send; pin mode; no write before a lead is confirmed)
```

`PI_BIN` is any Pi 1.6.x or 1.7.x executable (`npm install --prefix <empty dir> --ignore-scripts @earendil-works/pi-coding-agent@1.7.0`, then `<dir>/node_modules/.bin/pi`). These prove the plumbing. They do **not** prove the real model follows the skill, or that real Lofty accepts the calls.

## Install on CT110 (each step is yours; nothing here has been run on the LXC)

1. Bring the new files over: `./sync-skill.sh`, `./make-installer.sh`, copy `dist/declankify-install.sh` to the LXC and run it as for the earlier updates (`--skip-token` is fine; `.env` and `pi/agent-*` are kept).
2. `bash /opt/declankify/install-agent-home.sh rosse-realty`: skill and guard into the agent home, example configs beside the real ones.
3. **Model key.** Since D16 (2026-11-30) the agent calls `Inkling-2-Mini` through the API portal on the LAN (`portal` provider in `models.json.example`; set `X-App` to `declankify-<slug>` so the portal attributes the tokens; an existing portal key works, no new key or vLLM reload is needed). The `local-vllm` entry below is kept for rollback. For a vLLM key: on the inference box, issue a key for this agent (the README warns this can reload vLLM: pick the time). On CT110: `cp pi/agent-rosse-realty/models.json.example pi/agent-rosse-realty/models.json`, put the key in with an editor (never paste it into chat), check `baseUrl` (`:8000` is the direct vLLM port in the inference doc; the older example used `:9000`; both answer, use the one the key was issued on), then `chmod 600` and `chown 10001:10001`.
4. **Lofty key.** Same for `mcp.json`. Create it in the Lofty CRM itself (Settings → Integrations → API), logged in as the user the key should act as; the developer platform sign-up is a different thing and is not needed. Give the key only what the skill needs: view and edit leads, view and add notes (the already-applied check reads them), add tasks; no delete, no sending (the permission names in Lofty's screen may differ). It acts as the user who owns the key.
5. Client config: `mkdir -p /opt/declankify/clients && cp runner/client-config.example.json clients/rosse-realty.json`; leave `apply_mode` at `hold` (D8: every memo waits for the client's Send; `auto` is no longer used) and `allowed_lead_ids` empty (pin mode, below; nobody keeps a list since 2026-11-28).
6. Smoke tests, no client data. Model: `/opt/declankify/agent-batch.sh rosse-realty --offline --no-tools --no-mcp -p "Reply with the word ready."`. Lofty connection and tool list: `/opt/declankify/agent-batch.sh rosse-realty mcp list` (it should show the `lofty` server connected with its tools).
7. Start from now: `python3 -I /opt/declankify/runner/run_memos.py --client rosse-realty --init`.
8. `mkdir -p /srv/declankify/reviews/rosse-realty/outbox`, then `cp runner/systemd/* /etc/systemd/system/ && systemctl daemon-reload && systemctl enable --now declankify-runner@rosse-realty.path declankify-runner@rosse-realty.timer declankify-send@rosse-realty.path`. (The `.path` unit for Send is new, 2026-11-28, and untried.) The bundle's `review/` folder must sit beside `runner/` (the runner imports it).
9. Send one memo that names the test lead (try one with a misspelled name), then: `run_memos.py --client rosse-realty --list` (it says `held`), open the review page over an SSH tunnel (`python3 -I /opt/declankify/review/web.py --client rosse-realty`, loopback only, no login, not installed as a service), fix the name, accept the items, press Send, and look at the lead in Lofty.

**Using Pi by hand.** Pi is not installed on the host; it lives only in the `declankify/pi` image, and every run is a throwaway container (read-only root, only that client's folders mounted). `pi --rosse-realty` opens it interactively, `pi --rosse-realty mcp list` runs one command, `pi --rosse-realty -p "..."` one prompt. The client flag must come first and everything after it goes to Pi. With no terminal (a pipe, cron) it uses `agent-batch.sh`. Install: `ln -s /opt/declankify/pi-wrapper.sh /usr/local/bin/pi` (done on CT110 2026-11-27; `pct exec` has a short PATH and will not find it, a real login does). What persists between runs is the client's agent folder (`pi/agent-<client>/`: `models.json`, `mcp.json`, and the sessions of interactive runs); the container itself does not.

**Effort (since D16).** The `portal` provider has `supportsReasoningEffort: false`, so Pi sends no `reasoning_effort` and Inkling thinks at its own default (0.9), which is what Will tested; the end-to-end tests assert the field is absent. Rollback to Qwen is one line in the client config (`"model": "local-vllm/Qwen3.8-27B-INT8"`), and then the pinned medium below applies again (also tested). **Before D16, effort was pinned to medium.** The runner passes `--thinking medium` on both runs (`extract_thinking` and `apply_thinking` in the client config), and `install-agent-home.sh` sets `defaultThinkingLevel` and `modelThinkingLevels` to medium in the agent's `settings.json`, so interactive `pi --<client>` starts at medium too. Medium reaches vLLM as `reasoning_effort: medium`. Pi's own UI can still change the level inside an interactive session.

Daily use: `--list`; the client's Send is applied by the next run or by `--push`; `--retry <id>` clears a failed memo so the next sweep re-runs it (it extracts again: the client's earlier decisions on that memo no longer apply and are shown as stale); `--approve <id>` is a developer override that skips the client's review. `derived/` holds client data: it needs the same backup and retention answer as the bucket (spec §8).

## What is known and what is not

Re-verified 2026-11-29 with Pi 1.7.0 (the same 13 end-to-end tests, plus a check that token and timing numbers are real). Verified here, 2026-11-27, with Pi 1.6.0 and mocks: `--thinking` becomes the right `reasoning_effort` (low, medium; `high` is mapped to `xhigh` because vLLM rejects `high`); only the named Lofty tools reach the model; the skill text arrives in the system prompt (Pi does not expand `/skill:` in non-interactive runs); the guard blocks other leads, `create`, `trash`, `send_message`, `confirm_token`, and any field outside the mapped ones (no tags, stage, owner or visibility on `update`); Pi sends the models.json key as `Authorization: Bearer`; the offsets are corrected; hold, approve, retry, backlog and re-run behave as described.

Verified here, 2026-11-28, with Pi 1.6.0, a mock model and a mock Lofty (`test_review_then_send_applies_the_reviewed_payload_not_the_extracted_one`): a held memo, a name fixed to a spelling that is not in the transcript, an item changed and one deleted, Send; the apply model is shown only the reviewed payload (the deleted item never reaches it), `payload.json` stays as heard, Lofty has seen nothing before Send, and the guard still stands between the model and Lofty. With a fake agent (`runner/tests/test_push.py`): a stale hash, changed marks, no allowed lead, everything deleted, a Send that wrote nothing (back to the queue), every write refused, already applied, and one memo crashing without stopping the next. **Not verified:** whether the `declankify-send@` path unit or the 5-minute timer started a given Send on CT110 (the path unit is installed and active, and Sends have gone through on CT110 since 2026-11-28; the journal does not say which unit started them).

Verified on CT110, 2026-11-27: Pi in its read-only container loads `models.json`, lists `local-vllm / Qwen3.8-27B-INT8`, and a one-line prompt with `--thinking low` gets a reply from the real vLLM with the real key; `docker compose run -T` works from a non-terminal shell (`pve exec`); the `pi --<client>` wrapper dispatches on both the batch and (in tests) the terminal path.

Lofty on CT110, 2026-11-27: `pi --rosse-realty mcp list` shows `lofty: connected, 31 tools` (Lofty's docs say 29; the extra two are `send_feedback` and `start_free_trial`, neither is on the runner's allow-list); a read-only `search_leads` through Pi and Qwen3.8 found the test lead, Test Testerson, as exactly one match. The record carries `leadPropertyList`, `leadInquiry`, `birthday`, `emails`, `phones`, `tags` and more: a lead and its properties are linked records, as the docs say. One trap found: `--no-extensions` also turns off Pi's built-in MCP support, so by hand use `--tools mcp__lofty__<tool>` without it (the runner's apply step already does).

**First real memo, CT110, 2026-11-27 07:16 UTC** ("Met up with test testerson today, showed him the house. Remind me to contact him on Friday at 2 PM to review plumbing."): the path unit fired on its own; extract and apply finished in about 1 min 47 s; the lead was found; a task `contact him on Friday at 2 PM to review plumbing` was created on the test lead for Fri 2026-11-27 14:00 -08:00 (correct weekday and offset). The note and the note read failed with HTTP 403, code 200127: the key did not include the notes permission, and Lofty enforces that through MCP. The digest at first hid that failure and the buy-side note said "interested in buying", words the memo never used; both were fixed the same day (digest lists every refused call; the note now uses only the agent's words).

**Second memo, 07:41 UTC**, with the new key ("Add a quick note to test testerson. Just checked in today. Remind me to call tomorrow."): 2 writes sent, 0 failed. The note was written as `Just checked in today. [memo RR-20261126-2341-445018]` (the instruction words left out); a task `call tomorrow` was created for Fri 2026-11-27 09:00 -08:00 (default time, correct day); the notes read, which the already-applied check relies on, now works; and a read-back through Pi showed the note in Lofty with the exact text.

**Re-run safety, 07:48 UTC:** the second memo was run again after clearing its state (what `--retry` does for a failed memo; `--retry` itself refuses a memo that finished). The agent read the notes and tasks, found the `[memo RR-20261126-2341-445018]` tag on both, and wrote nothing: Lofty held 2 notes and 2 tasks on the test lead before and after, identical. The digest first said "not sent" for rows that were already in Lofty; it now says "already in Lofty (earlier run)" (fixed and pushed the same day, 83 offline tests). The first run's files are kept on CT110 in `derived/rosse-realty/.rerun-backup-RR-20261126-2341-445018/`: delete that folder when you no longer want them.

**Reminder titles on the real model, 2026-11-27**, four test transcripts through the production extract step (nothing in the bucket, nothing sent to Lofty): "remind me to call him tomorrow about plumbers" gave the title "Call John Jameson about plumbers"; "We talked about plumbing issues. Remind me to call him tomorrow." gave "Call John Jameson about plumbing issues" with both sentences pasted as the description; time words ("in two weeks at 3 PM", "in 6 months", "in march") stayed out of every title and in the due dates (correct dates and offsets); "Friday" stayed in "Add Francis to Friday thank you card list". Every description passed the word-for-word check and no time-word or lead-name warning fired. At medium effort a memo took 22 to 100 seconds to extract.

Not verified: Pi's writes under `/home/pi` when sessions are on (every run so far used `--no-session`), `docker compose run -T` from systemd, the path unit firing on intake's rename, Qwen following the skill, Lofty `update` and `update_property`, and whether `phones`/`emails` replace or add. Per Lofty's docs, `manage_leads`/`manage_tasks` field names are as in `memo-to-json-flow/lofty-mapping.md`; whether `update` wants `lead_id` or `ids`, and whether `phones`/`emails` replace or add, must be seen on the test lead. The runner never overwrites a value it has not read first.

## Decisions waiting on Will

- Buy-side properties go in the note, not Lofty's inquiry (an inquiry may replace the lead's search criteria). Change in `lofty-mapping.md` if you want inquiries.
- Notes and tasks end with `[memo <id>]` so a re-run can tell it already applied. They show in Lofty.
- Done 2026-11-28 (D8): every memo is held for the client's review and Send; `apply_mode: auto` is no longer used. The lead pin is done (pin mode, plus the read-only name check before review, D13); the page login is done (D10).
