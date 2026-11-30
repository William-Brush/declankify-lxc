# Plan: Send without the model (Phase B), type changes and add-or-replace on the card

Branch: `feature/send-script` (cut from `dev`). Status: BUILT on `feature/send-script` (2026-11-30), behind `apply_engine` (default `model`); not merged, not deployed. Draft 2 of the plan: draft 1 reviewed by Opus; its findings and a read-only probe of the test lead are folded in ("Review 1" at the end). Built as planned except: replacing a mailing address or an existing property is not offered (needs a probe, Part 4c); shadow mode dropped (Review 1, item 4). Decision entry when built: D17.

**Will's words, 2026-11-30:** "I thought we changed the send to be programmatic rather than via llm calls to speed up the process even faster so where the LLM is only handling the reasoning and logic to process voice memos into the JSON payload." Then "Yes, plan and build", and, while it was being planned: "make sure to build in the user's ability to change the payload send field type like from reminder task to note, or note to another. Give the user the ability to overwrite or append new lead data information if that's an option like a second phone number or another property to the lead." Earlier (2026-11-29, apply-speedup plan): direction away from LLM writes at Send; the payload was verified by the client; nothing incorrect may slip past.

## What changes, in one paragraph
The model keeps one job: turning the transcript into the payload (extraction). At Send, a fixed Node script (`lofty-apply.mjs`, the `lead-lookup.mjs` pattern: same container, same Lofty key, no model) writes the reviewed payload to Lofty. Every call it makes goes through the guard's own `decide()`, and the pin comes from the guard's own `consider()` on the script's name search, so the guard is exactly as strong as today. The words written are composed by code from the reviewed payload, and the card shows that exact text before Send. On the card the client can also turn a reminder into a note, a note into a reminder, and a property into a note line, and choose whether a new mailing address, or a property, is added or replaces what the lead has (phone and email already have this, contact mode).

## Facts this rests on (read 2026-11-30)
- Today's Send: `push_one` → `revalidate` → `payload.apply.json` → `apply()` starts a Pi run with the five Lofty tools behind `lofty-guard.js`; the model follows `lofty-mapping.md` (search by name, read by id, read notes, check `[memo <id>]`, write lead details, properties, note, reminders, report). 5 to 6 model turns; on Qwen 68 to 140 s per memo.
- Downstream reads the run's calls only through `applied.json` (`[{tool, args, isError, text[:600], read_contact?}]`), `apply-report.json` (`lead_id`, `result`, `applied`, `skipped`, `blocked_or_failed`), `state.json` (`writes_ok`, `writes_failed`, `already_applied`), `digest.md`, `leads.log.jsonl`, `sent/<id>.json`. `review.build_rows`, `payload.lead_status`, `write_digest`, `check_writes.py`, `runs_report.py` all read those. So if the script writes the same files in the same shapes, nothing downstream changes.
- Real Lofty answers (from CT110's `applied.json` files, shapes only): name search `{_metadata:{total,limit,...}, leads:[{leadId, firstName, lastName, phones[], emails[], streetAddress, city, state, zipCode, ...}]}`; read by id `{results:[{ok:true, data:{lead:{...}}}]}`; notes `search_lead_activities {lead_id, channel:"note"}` → `{notes:[{noteId, content, createTime, ...}]}`; tasks `search_tasks {lead_id}` → `{total, page, pageSize, items:[{id, content, endAt, ...}]}` (also seen wrapped in `data`); `add_note` → `{noteId}`; `manage_tasks create` → `{data:{id, type, message}}`; `update` / `update_property` with `ids:[id]` → `{results:[{ok:true, data:{...}}]}`. A refused call comes back as text `The Lofty API returned HTTP 403: ...` with `isError`.
- Lofty's schema (`runner/tests/fixtures/lofty-tools.json`): `search_lead_activities` and `search_tasks` page with `limit` / `cursor`; `search_tasks` with `lead_id` has no time window.
- `update` with `phones`/`emails` sets the whole list (probe 2026-11-29). `update_property`: the skill says "Lofty merges a property with the same address"; whether a DIFFERENT address adds a second property or overwrites the first is **not known** (never probed).
- The guard exports `decide`, `consider`, `observe`, `loadConfig`, `nameMatches`, `leadIdOf`; `lead-lookup.mjs` has a small MCP client (`McpClient`, `readServer`, `messagesIn`) and is run by `lookup-batch.sh` in the agent container with `node` as entrypoint.

## Part 1. The writer (`pi/client-template/apply/lofty-apply.mjs`)

**Where and how it runs.** Installed by `install-agent-home.sh` into the agent home's `apply/` folder (never `extensions/`, where Pi would load it), beside `lookup/`. Started by a new `apply-batch.sh <slug> <memo-id> <plan-sha256> [--dry-run]`: same container, mounts and limits as `lookup-batch.sh`, fixed container name `declankify-apply-<slug>_<memo>` so the runner can remove it. Prints ONE JSON line. Node 22+, no dependencies. Imports from `../extensions/lofty-guard.js` and reuses `McpClient` from `../lookup/lead-lookup.mjs` (moved to a shared `../lib/mcp-client.mjs` if the import is awkward).

**Input.** `/out/<memo>/apply-plan.json`, written by the runner just before (Part 2). The script refuses (no Lofty call) unless the file's sha256 equals the argument the runner passed, so the plan that runs is the plan the runner composed. Guard config: the same `lofty-guard.json` the runner writes today (`loadConfig`; no valid config, no calls). Lofty URL and key: `mcp.json`, as the lookup.

**The tool names are constants.** It can call only: `search_leads`, `search_lead_activities`, `search_tasks`, `manage_leads` (`update`, `update_property`, `add_note`), `manage_tasks` (`create`). Every call, read or write, is first passed to `decide("mcp__lofty__" + tool, args, cfg, state)`; a refusal is recorded as a refused call (`isError`, the guard's words) and the call is not made. After every answer it runs `observe()` and `consider()` exactly as the Pi extension does. Max writes per run stays 25 (the guard counts).

**Steps.**
1. Name search `{filters:{key:"<first> <last>"}}` (one name: that name). `consider()` pins or not. With `expectLeadId` (the client chose a lead) the pin needs that id in the answer. No pin → result `no_lead` with the count, nothing written.
2. Read the lead by id `{ids:[id]}` (contact lists via `observe`, mailing address from `streetAddress/city/state/zipCode`).
3. **Only when this memo had an earlier apply attempt** (the runner says so: an `applied.json` or `apply-plan.json` from before, or a `push.log` line with `applied`, `apply_failed` or `runner_error`; `--retry` removes only `state.json`, so these survive it): read the lead's notes (`search_lead_activities {lead_id, channel:"note"}`; the probe saw all 7 notes come back with no paging marker even with `limit: 1`; a `cursor`/`next` key, if one ever appears, is followed up to 10 pages) and tasks (`search_tasks {lead_id, limit:100}` → `{total, page, pageSize, items}`; while `total` is more than what was read, ask the next `filters.page`, up to 10 pages). If the read cannot be completed, items of that kind are held back (`could not check for an earlier copy`), the rest go on. A first Send skips this read: nothing of this memo can be in Lofty yet.
4. **Already applied?** Any note or task containing the OLD whole-memo tag `[memo <id>]` (the model path's) → result `already_applied`, nothing written (today's behaviour). Each item has a CONTENT tag: `[memo <id> n-<h>]` / `[memo <id> t-<h>]`, `<h>` = the first 6 hex of the sha256 of its normalised text (a task: text plus `endAt`). An item counts as already in Lofty only if an entry has its tag AND its text: deleting or reordering items between two Sends can never make one item's copy stand in for another.
5. **Writes, in order:** contact details, mailing address, properties, memo note part(s), tasks. Each is one call built from the plan plus what step 2 read:
   - phone / email, contact mode on, mode `add`: `update {ids:[id], fields:{phones:[...current, new]}}`, nothing if he already has it (`already on the lead`). Mode `replace` and he has others: first the audit note `Contact changed from <old, comma separated> to <new>. [contact-change <memo>]` (`add_note`), wait for `{noteId}`, then `update {phones:[new]}`. A cut-short earlier run (audit note present, old numbers still there) → only the update. Contact mode off (the old rule): written only if the lead has none; otherwise not written, `skipped: he already has a phone`, shown on the card (the model path put it in the note instead; the script never writes words the card did not show).
   - mailing address: written only if the lead has no property with `mailAddress: true` (Lofty keeps the mailing address as a property with that flag; probe below). Replacing one is not offered yet (Part 4c).
   - sell property: `update_property {ids:[id], fields:{streetAddress, price, bedrooms, bathrooms, squareFeet, propertyType (only the 8 Lofty values), note}}`, only the fields the payload has. An address the lead already has is left as it is (build review: what Lofty does with a known address was never seen).
   - memo note: `add_note {lead_id, fields:{content, isPin:false}}` per part.
   - reminder: `manage_tasks create {fields:{type:"Other", content, leadId, endAt, assignedRole:"Agent"}}` (no `kind`).
   - A refused or failed call stops only that item (a failed audit note stops its update). No automatic retry, except the one the skill allowed: none (the script uses the schema's argument names, so the model's "retry with `ids`" is not needed).
6. **Read-back, by id (no searching, no paging).** A note: `search_lead_activities {id:<noteId>, channel:"note"}` → `{note:{content}}`; a task: `search_tasks {id:<the id create returned>}` → `{data:{content, endAt}}` (both checked on the test lead 2026-11-30); a phone/email or property: one read of the lead by id (`phones`, `emails`, `leadPropertyList[].streetAddress`). Matching text (whitespace-normalised) and `endAt` → `confirmed`; otherwise `not confirmed`, never rewritten.
7. **Output** (one line; every answer's text cut to 600 characters inside the script, and `read_contact` computed there from the full read by id): `{result: applied | partial | nothing_applied | already_applied | no_lead | error, lead_id, calls:[{tool, args, isError, text, read_contact?, confirmed?}], report:{memo_id, lead_id, result, applied[], skipped[], blocked_or_failed[], notes_for_review[]}, seconds}`. `calls` has the same shape `applied.json` has today, so the runner stores it as is. Also `lookup`: the name check's own classification of the script's name search (`classify` from `lead-lookup.mjs`: matched / not_found / several with candidates), so the runner needs no separate pre-Send lookup (about 2 s and one container saved per Send).

**Dry run** (`--dry-run`): steps 1 to 4 and the guard check of every write, no write. Prints the calls it WOULD make. Used for the first check against real Lofty on the test lead, and later for a shadow comparison if wanted.

**Deadlines.** 10 s per Lofty call, 60 s for the whole run; the runner gives up at 90 s and removes the container. A run cut short is `apply_failed` with "check the lead in Lofty before sending again" (as a timeout is today); a re-send is safe item by item because of the per-item tags.

## Part 2. Composing the exact text (`runner/compose.py`)

One Python module decides every word and field the script will write. The runner calls it at Send (writes `apply-plan.json`), and the review page calls it to show the preview, so the two cannot drift.
- `compose(final_payload, memo_id, contact_mode) -> plan`: `{lead:{name, phone:{value, mode}|None, email:..., address:{value, mode}|None}, properties:[{address, fields, mode}], notes:[content, ...], tasks:[{content, endAt}], skipped_to_note:[...]}`.
- **Memo note:** the payload's `notes`; then one line per buy-side property (`<address>: <description>`, or one of them alone), then sell-property values that have no Lofty field (`daysonmarket`, a style outside the 8), as `<address>: <n> days on market`. Each part ends with ` [memo <id> n<k>]`. Lofty keeps 2,000 characters: a longer note is split at the last whitespace before `2000 - len(tag) - 1`, never inside a word; each part has its own tag.
- **Task content:** `<title>` + blank line + `From the memo: "<message>"` + ` [memo <id> t<k>]`, `endAt` = `timedueby` exactly.
- **Version:** `COMPOSE_VERSION`; the plan file carries it. Deploy with the outbox empty, so a Send never uses a composer newer than the card the client looked at.

## Part 3. The runner

- New client-config key `apply_engine`: `"script"` (new) or `"model"` (today's path, kept whole for a switch back). Default in the code: `"model"` until Will's go to switch rosse-realty; the plan is to set `"script"` for rosse-realty after the live test.
- `apply()` branches: script path = `write_guard()` (unchanged) → `compose` → write `apply-plan.json` → `apply-batch.sh` → parse the line → write `applied.json`, `apply-report.json`, `state.json` (`writes_ok`, `writes_failed`, `already_applied`, plus `unconfirmed`), `log_lead`, `write_digest` → same return values as today. `push_one` is unchanged: its "nothing written → back to the queue" and "every write refused → needs a look" rules read the same files.
- Usage: no model, so `usage.apply.json` records only wall seconds and Lofty seconds (`runs_report` shows them).
- `digest.md` and the page: a sent item that was not confirmed says "sent, not yet seen in Lofty" (a new `Row.lofty` value `unconfirmed`, worded on the card). It is not an error.
- The skill's old-tag check gains the new tags, so a switch back to the model path after script Sends still finds "already applied": `lofty-mapping.md` step 3 also matches `[memo <memo_id> ` (with the space).

## Part 4. On the card: exact text, type changes, add or replace

**4a. Exact text.** Each held row shows "Will be written as" (a `<details>` element, no script needed): the note part(s) with their tag, the task content and due time, the property fields, and for contact details what will happen ("replaces his 2 numbers; a note records the old ones first"). Built from `compose(final_payload(mv))`, so it follows every edit.

**4b. Change an item's type.** A new mark `move` with `to`:
- reminder → note: its text goes into the memo note as `<title>: <message>` (one line); the reminder is not sent.
- note → reminder: "Make it a reminder" opens the reminder form pre-filled (title = the note's first sentence, cut at 80 characters; message = the note text; due = the day after the recording at the default time). The move is made only when the client saves that form, so the due date is always one he confirmed (`fix_timedueby` checks it as for any reminder).
- property (buy or sell) → note: `<address>: <description and details>` into the memo note; nothing written as a property.
- note → (nothing else): a note can become a reminder only. A moved item can be moved back (undo is `clear`, as today).
- `move` joins `MARKS`; `_closed`, readiness, the fingerprint, `orphaned_marks`, both the script and no-script form paths handle it; tested with a name fix and with a stale mark. `final_payload` applies moves (the ONE place deciding what is sent); `build_rows` shows a moved row as "Will be sent as a note/reminder"; readiness counts a moved row as decided; the fingerprint covers the mark. `revalidate` sees only the resulting payload, so a moved reminder's due date is checked like any other.

**4c. Add or replace lead data.**
- Phone, email: already there (contact mode, replace or add, default replace). Unchanged.
- Property: **a new address is ADDED as another property.** Seen on real data (read-only, 2026-11-30): Test Testerson holds 12 Oak Lane and 256 North Oak Street from two different memos, plus the mailing address as a third property with `mailAddress: true`. So "append another property" is what already happens; the card says so ("Added as another property; he has N").
- Replacing an existing property, or replacing the mailing address: **not built yet, needs a probe** (Will's go, test lead): (a) `update_property` with `mailAddress: true` and a new street: does the old one lose the flag or do both keep it; (b) `update_property` with an existing property's `id` (the skill forbids `id` today): does it overwrite that property. Removing a property again is not in the allow-list (a person does it in Lofty). Until then: a mailing address is written only when he has none, and a property is always added.
- The guard enforces the audit note for phones and emails only; an address change, when built, needs its own guard rule.

**Review image.** The page now imports `runner/compose.py`: `Dockerfile.review` copies it beside `payload.py`, and a test imports the page from ONLY the files the Dockerfile copies (so a missing COPY fails a test, not the deploy).

## Part 5. Tests
- `compose.py`: note parts and split at 2,000 with the tag inside the limit; buy lines; values with no field; task content; tags numbered by position; nothing to write; a moved reminder or property.
- `lofty-apply.mjs` with a fake fetch: pin, none, several, chosen lead (in answer / not in answer); the plan sha mismatch; guard refusal recorded and the call never made; Lofty error on one item, the rest go on; failed audit note stops the update; add / replace / already there / old rule; old whole tag → already applied; per-item tag → that item skipped; paging and the page limit; read-back confirmed / not confirmed; the 25-write cap; deadline; dry run makes no write call (asserted on the fake server's log).
- Runner: the script path with a fake writer (all results map to the same phases, digest and page rows as the model path); `apply_engine: model` unchanged (the existing tests); `push_one` back-to-queue cases.
- End to end: the real script against `mock_lofty_mcp.py` (extended to answer `search_tasks`, notes paging, `update_property`, `manage_tasks create` in Lofty's shapes), through the runner.
- Page: the preview text (escaped), the three moves and their undo, the address choice, readiness and fingerprints with moves.

## Part 6. Order of work
1. This plan, Opus review, fold in.
2. Build Parts 1 to 3 and 4a, 4b, 4c (address), with `apply_engine` default `model`. Tests.
3. Opus review of the build; fix; merge to `dev`.
4. Will's go: dry run against real Lofty on the test lead (reads only), then ONE labelled synthetic memo on Test Testerson through the script (writes), read back by hand.
5. Will's go: deploy (page and runner together; outbox empty), set `apply_engine: "script"` for rosse-realty. Rollback is one line (`"model"`).
6. Will's go: the probe for replacing a mailing address or an existing property, then those two choices.

## Risks
- The script writes wrong words to a real CRM: the words come from one composer the client sees on the card; the guard checks tool, action, fields and lead on every call; test lead first; switch back is one line.
- A partial run then a re-send: per-item tags make it skip what landed; read-back reports what it could not see instead of rewriting.
- Lofty's search lag makes read-back say "not confirmed" for something that landed: shown as "not yet seen", never rewritten.
- Paging limits on leads with very many notes or tasks: that item kind is held back with a reason rather than risking a duplicate.
- The plan file sits in `derived/` (an agent container can write there): the runner passes its sha256, the script refuses a different file; and the guard still checks every call.
- D7 said Lofty is reached by model tool calls; D13 made a read-only exception; this makes the writes code too (D17).

## Review 1 (Opus, draft 1) and what changed
1. Tags by position could make a re-reviewed memo skip the wrong item (delete reminder 1 after a partial Send, and reminder 2 becomes "t1" and is skipped). Now: content tags, and text must match too.
2. The paging was a guess (no real answer had a cursor). Probed read-only on the test lead: notes come back whole with no paging marker; tasks page with `total/page/pageSize`; a note and a task can be fetched by id. Now: the duplicate check runs only on a re-send, and read-back fetches each written item by its id.
3. The review container must be able to import the composer: COPY in `Dockerfile.review` plus a test that imports the page from only what the Dockerfile copies.
4. Shadow mode: dropped, said plainly to Will. On text it would differ on every Send (the model words things its own way), so it cannot be an acceptance test; the dry run against real Lofty plus one labelled test memo replaces it, and the contact rules are the guard's, identical on both paths.
5. Properties: the add-or-overwrite question was answered from real data (a different address adds); replacing is a later probe. Mailing address = the property with `mailAddress: true` (seen), so "he already has one" reads that, not the top-level address.
6. The script cuts answers to 600 characters and computes `read_contact` itself; it returns the name classification so the pre-Send lookup is skipped.
7. A move to a reminder is made only by saving the reminder form, so the client always confirms the due date.
Also seen while probing: the first real Send on Inkling (memo 1623, 2026-11-30 00:39 UTC) took 50 s for 6 model turns and 4 writes, of which Lofty itself was 1.0 s.

## Dry run against real Lofty (2026-11-30, Will: "Yes, dry run it"; reads only, nothing written)
Run from a temporary copy of `dev` on CT110 with the live agent container and Lofty key; its guard config, plan file and output lived in a temp folder (the live guard config was checked unchanged by sha256), then removed. Two memos already sent on the model path, each as a first Send and as a re-send:
- `RR-20261129-1201-367149` (Test Testerson; phone, 12 Oak Lane, a reminder): lead pinned by the plain name search; it WOULD write the reminder; the phone was not written (that reviewed payload predates contact mode, so it has no replace-or-add choice: the old rule, he already has one); 12 Oak Lane left as it is (already his). As a re-send: the model's old `[memo <id>]` tag found, `already_applied`, nothing would be written.
- `RR-20261128-2200-718089` (one name, "Testerson"): pinned by last name; it WOULD write the note and the reminder. As a re-send: `already_applied`.
- About 0.3 s inside the script for each (plus the container start), against 50 s for the model's Send of memo 1623.

## Mailing-address probe (2026-11-30, Will: "Yes, run the probe"; test lead only, 2 writes)
Run through the guard's own `decide()` with a one-off config (the test lead's id only, only `update_property` with `streetAddress` and `mailAddress`), the runner's lock held. Written: a labelled test mailing address, then the original address (1234 Test ave) again. Lofty answered ok both times; a read straight after showed NO change, the same read seconds later showed both writes:
1. **A new mailing address is ADDED as a property and the mailing flag moves to it**; the old one stays as an ordinary property. So "replace the mailing address" loses nothing. Built: `address_mode` (`replace` default, or `keep`) on the lead row's Edit sheet; the writer writes it with the flag, or skips it on `keep` when he has one.
2. **An address the lead already has is NOT merged: Lofty adds a duplicate.** The skill said the opposite ("Lofty merges a property with the same address"); corrected in `lofty-mapping.md` for the model path (look at `leadPropertyList` first; never write an address he has). The writer never writes a property or mailing address he already has.
3. **Reads lag a few seconds behind writes.** The writer's read-back now looks again after 2 s and 4 s before it says "not seen".
Left on the test lead (no delete is allowed through our tools): the property "99 Probe Lane DeClankify Test", and a second "1234 Test ave" (created 2026-11-30, no city) that now holds the mailing flag; the original 1234 Test ave (2026-11-27, Albany) lost it. To tidy up in Lofty by hand: delete the probe property and the new duplicate, and mark the original as the mailing address.
Still not probed: changing an existing property by its `id` (not offered).
