# Plan: replace or add a phone number or email (contact mode)

Branch: `feature/contact-mode` (cut from `dev`). Status: DRAFT 2 (2026-11-29). Draft 1 was reviewed by Opus ("revise", 10 problems); this draft folds them in (see "Review 1" at the end). The BUILD gets its own Opus review. Nothing is built; nothing is deployed.

**Will's decision, 2026-11-29:** whether a new phone number (or email) replaces the lead's or is added to it is a choice in the Edit sheet ("the edit list"), and the default is **replace**.

## What happened (verified 2026-11-29, read-only on CT110)
Memo `RR-20261129-1201-367149`: "His new phone number is 503 5550142." The payload was right (`lead.phonenumber: "503 5550142"`, word for word). The lead (Test Testerson) already had a phone. The apply run made no `update` call: it followed `lofty-mapping.md` ("Only fill what Lofty does not already hold. Never overwrite a value that is there."), skipped the phone, and wrote the note "Phone from memo: 503 5550142 (lead already has …)". So it was not a guard refusal (all six calls `isError: false`, `blocked_or_failed` empty) and not a bad payload; it was the skill's own rule. The review card showed the phone as a change the client could accept, and the digest row said "not sent". The client accepted a change that was never going to be made.

The rule existed because Lofty's `phones` behaviour was unknown (does `update` set the whole list, or add to it?). No `update` call had ever run on real Lofty. The probe below answered it.

## Probe result (2026-11-29, Will's go; test lead only)
Run through Pi with a one-off guard config for that lead (fixed id, only `update` of `phones`/`emails` and `add_note`), the runner's lock held so nothing else ran, the real guard config restored byte for byte afterwards (checked with `cmp`). Every call returned ok; the lead was read back after each write.
- **`update` with `fields.phones` SETS THE WHOLE LIST.** `["<new>"]` left exactly `["<new>"]`: the old number was gone. `["<old>", "<new>"]` left both, in that order. `["<old>"]` put the original back.
- **`fields.emails` behaves the same** (checked with a plus-address of the lead's own email, restored).
- So **replace = send `[new]`** and **add = send the existing values plus the new one**, as this plan assumed. Replace wipes every number the lead has, which is why the audit note must list them all.
- **Side effect found:** Lofty keeps a status per phone (`phoneStatuses`). The test lead's phone was `[3]` before; after any write to `phones`, **every number in the list gets status `[2]`**, including an unchanged old number sent back in an `add` list (`[2, 2]`), and it stayed `[2]` after the restore. Will's Lofty activity log (2026-11-29, pasted) names the codes: **3 = "Talked", 2 = "Valid Number"** (consent stayed "Unknown"). So **any write to `phones` turns a "Talked" number into "Valid Number", also the old number kept by an `add`**, and the log shows each write as a delete plus an add of the numbers. The test lead's phone now shows "Valid Number"; only Lofty can set "Talked" again. Everything else on the lead was identical before and after except `lastUpdateTime` and `phoneStatuses`. The log also confirms the final state: both numbers and the email are back, the original email is primary again.
- Left behind: one note on the test lead (noteId 202388584) listing its contact details before the test. The phone is back to its original value, the email too. Files from the probe were removed from CT110.

## Order of work
0. **Probe: DONE 2026-11-29** (see "Probe result"): `update` sets the whole `phones` / `emails` list; one side effect on phone status.
1. Build on the branch with the flag off (below), tests offline.
2. Opus reviews the build; merge to `dev`.
3. Deploy as ONE unit with `contact_mode: false` (the runner imports `review.py`, so page and runner cannot ship apart anyway). Check nothing changed.
4. Drain: outbox empty, and every held memo re-looked at (their lead-row marks go stale by design, see 2).
5. Turn the flag on for rosse-realty, live test on the test lead (below).

## Design

### 1. The flag
`contact_mode` in the client config, default `false`. The runner puts `CONTACT UPDATES: on|off` in the apply run's first message. The skill rule says: off means today's rule (never overwrite, note only); on means the mode rule below. The guard gets its `contact` section only when on. The skill file reaches the live client at once when synced, so with the flag off its new text must change nothing.

### 2. The mode lives in the lead row and the payload, set only by the client
- Payload lead keys `phone_mode` and `email_mode`, each exactly `"replace"` or `"add"`. The model never writes them: `payload.normalise` (the extract reply) still builds the lead from `LEAD_KEYS` only, so a mode in a model reply, or an instruction in a transcript, is dropped. `revalidate` (the page's final payload) accepts them. `for_apply` already passes everything except `review_notes`.
- `review.build_rows` puts the modes into the lead row's `value` explicitly (default `"replace"`) whenever the payload has that number, even though `payload.json` has none. Because the row's `value` changes, **every mark made before the deploy no longer matches** (a mark stores the row's old value; the fingerprint covers it), so an Accept made when the rule was "note only" goes stale and the client looks again, with the new wording on the card. A Send already in the outbox fails the readiness check for the same reason ("look again and send again"). This is the answer to "old decisions silently become replaces".
- `final_payload` writes the modes into `lead` for an **accepted** row as well as a changed one (today it only touches the lead on `delete`/`change`); `delete` clears them with the other lead fields.
- A bad value is refused, never defaulted: `_changed_value` raises `ReviewError`, `revalidate` raises `PayloadError`. A number with no mode in the final payload while the flag is on is also refused, so a path that skips the row can't turn into a replace by omission.
- The modes stay out of the "Lead details: …" summary and the digest's detail lists (`build_rows`, `write_digest`); they show as words on the card instead.
- With no existing number on the lead the two modes are the same: write the number.

### 3. The Edit sheet and the card
- `EDITABLE["lead"]` gains `phone_mode` and `email_mode`; `web.fix_fields` shows each as a select ("If he already has one: Replace it / Add as another"), only when that number or email is in the row; `web.render_fix` renders `type="select"`. A saved edit is an ordinary `change` mark.
- The card says what will happen: "replaces his current number" (default) or "added as another number".
- Accept on a row whose latest mark is `change` is refused server-side in `add_mark` (the page never offers it: a marked row shows only Undo; a stale tab fails the fingerprint). Test both orders for every kind of row, because this may already be true for addresses and reminders.

### 4. The apply step
The skill's "never overwrite" rule becomes mode-aware, and the **order is fixed**:
1. Read the lead (`search_leads` with `ids`) and its notes (already step 2 of the skill).
2. If the lead already holds exactly that number or email: skip, and say so in the report.
3. For a **replace** with an existing value: **first** write the audit note `Contact changed from <every old number> to <new>. [contact-change <memo id>]`, **then** `update` with `phones: ["<new>"]`. Replace wipes every number he has, so the note lists all of them. The tag is `[contact-change …]`, deliberately not `[memo …]`, so a note written before a failed `update` is not read as "already applied" on a retry. On a retry: audit note present and the number still old means do only the `update`; both present means done.
4. **add**: `update` with `phones: [<each existing>, "<new>"]`; no audit note needed (nothing is lost).
5. Same for `emails`. A Lofty email may also be the lead's portal login, so the live test treats it with care.
6. `SKILL.md` rule 2 ("nothing not in the transcript") gets a named exception: the apply step may quote values it read from Lofty in this one audit note. `sync-skill.sh` copies it; a `test_skill_schema`-style check asserts the exception text is present.

*Verified by the probe (step 0):* `update` sets the whole list, so the rules above are the right ones. Open (Will's call): every write to `phones` turns each number's "Talked" status into "Valid Number", including numbers the memo did not change. Options: accept it; or write the previous status into the audit note (also for `add`, where today no note is required) so it is not lost. Built as: audit note on replace only, as drafted, until Will decides.

### 5. The guard (the real safeguard, replacing draft 1's mismatch check)
The guard already parses `search_leads` results in `consider()`. Extended:
- it keeps the pinned lead's current `phones` and `emails` from the `ids` read; an `update` that touches `phones`/`emails` before that read is refused;
- `lofty-guard.json` (written by `write_guard`) carries `contact: {phone: {mode, value}, email: {mode, value}}` when the flag is on;
- `update` with `phones`/`emails` is allowed only if: **replace**: the list is exactly `[new]` and, when the lead had values, an audit note containing every old value (by digits for a phone, by text for an email) and the tag `[contact-change <memo id>]` was written in this run or is in the notes the run read; **add**: the list is the existing values plus the new one, nothing else; no other `update` fields (name fields stay refused as today for one-name memos);
- `phones`/`emails` lists have at most 5 short strings.
Draft 1's digest "mismatch" check is dropped: `applied.json` cuts each call's text at 600 characters, so the pre-read is not there, and `lead-check.json` deliberately holds no phones (D13/D14).

### 6. The digest and the lead row
- A lead row whose phone or email the model routed into a note instead of an `update` shows "in note: sent" (like a buy-side property), not "not sent".
- The row's status is computed per field: phone matched by an `update` call whose `phones` holds its digits, email by `emails`, address by `update_property` with `mailAddress`. The row is "in Lofty" only if every field in it was written; otherwise it says which one was not ("phone not written"). Today one `update_property` with `mailAddress` can make a row "in Lofty" while a skipped phone is not.

### 7. The stale label (own commit, same branch)
`reason` ("waiting for review (apply_mode hold)") is set when a memo is held and never cleared. `apply()` sets `reason=None` when it sets `phase="applying"` (not only on `applied`), and `load_memo` shows `error` before `reason` for a failed phase. Today on `apply_failed` the stale `reason` hides the real error (`review.py:379`, shown for every phase but `applied` at `:828`).

## Not in this plan
- Showing the lead's current number on the card (stores client contact data in `lead-check.json`; D13/D14 keep only names and addresses).
- Phase B of the apply speed-up (a fixed script writes at Send). The modes and the audit-note order are plain, machine-readable steps so that script can use them as they are.

## Tests
- `test_payload`: modes accepted by `revalidate`; dropped from a model reply; an invalid value raises; a number without a mode raises while the flag is on; a mode with no number is dropped.
- review: the select shows only with a number present; a saved choice lands in `final_payload`; **accept** also sets the default mode; the fingerprint changes when the choice changes; a mark made before the change is stale; change then Accept refused; delete clears the modes; the card words; the per-field row status.
- guard (`lofty-guard.test.mjs`): `phones`/`emails` before the read refused; replace without the audit note refused; the note missing one old value refused; replace with extra numbers in the list refused; add that drops an existing number refused; email rules; at most 5 entries; flag off means the section is absent.
- `test_digest`: "in note: sent"; the per-field row.
- `test_runner_e2e` with `mock_lofty_mcp.py` taught both semantics (set and append): the real Pi 1.6.0 against the mock for replace, add, none on the lead, same number, and a crash between the audit note and the `update` (the retry must finish).
- Skill: the exception text is present; flag off changes no behaviour.
- Live, with Will's go, on the test lead, reading the lead back after each write: replace with the default; add; a lead with two numbers replaced (does it wipe both, is the note right); email; then restore the original phones and emails.

## Rollout
D12 path: tests on the branch, Opus build review, merge to `dev` (`--no-ff`), Will says go, merge to `main`, installer, tag. One unit. Flag off first; on only after the drain and the probe-confirmed skill text.

## Review 1 (Opus, draft 1): what changed
| # | Finding | Now |
|---|---|---|
| 1 | Old Accepts and queued Sends become replaces | modes in the row value (marks go stale), flag off at deploy, drain, number without a mode refused |
| 2 | Accept after change loses the choice | checked: the page never offers Accept on a marked row and a stale tab fails the fingerprint, so mostly not reachable; still refused server-side, accept sets the default mode explicitly |
| 3 | Audit note can be lost | note first, tag `[contact-change …]`, retry rules, guard enforces |
| 4 | No source for the mismatch pre-read | dropped; the guard keeps the lead's values from the `ids` read |
| 5 | One row status for three fields | per-field status |
| 6 | Page first is not safe | one unit, flag off |
| 7 | Bad value falls back to replace | refused; modes kept out of detail lists |
| 8 | Stale-label fix too small | cleared at `applying`, `error` before `reason` |
| 9 | Live test too thin | probe first, two-number lead, emails, read back, restore |
| 10 | Rule 2 exception unnamed | exception text named, synced, tested |
