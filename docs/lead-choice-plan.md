# Plan: choose the right lead by address when a name matches several, plus two safety fixes

Branch `feature/lead-choice` (stacked on `docs/service-guide`, which stacks on `feature/apply-speedup`). Draft 1, 2026-11-29. Asked by Will, 2026-11-29: "if there are multiple same names the best
way to identify them for the end user will be the address associated with the client... The initial lead search should return the found lead's address along with their name as a
nullable field... If multiple found then the user can correctly choose which is the correct lead." Plus the two gaps the fact-check found in the service guide.

## Facts (read live 2026-11-29, test lead only, key names and the test lead's own fields)
- A `search_leads` lead record has top-level `leadId` (a NUMBER), `firstName`, `lastName`, `streetAddress`, `city`, `state`, `zipCode` (strings), plus `leadPropertyList[]` with the same address fields and `mailAddress: true`.
  The record's own address is the top-level one. A lead with no address presumably has empty or missing values (unverified: the test lead has one).
- `search_leads` takes `filters`, `ids`, `limit`, `cursor`, `sort`, `scope`, `group_by`, `metric`, `lead_id`. The real model passed only `filters.key` in all six name searches seen.
- Today: the guard pins a lead only when a name search returns exactly one lead named like the reviewed name; the name check (D13) stores status, name, count and no ids or other leads' details; with several leads the page can only say "sending will be refused".

## Part 1. Pin gap (guard)
`consider()` pins only if the call's top-level keys are exactly `["filters"]` and `filters` has exactly the one key `key` (a string). Anything else (`limit`, `cursor`, `sort`, `scope`, `group_by`, `ids`, `lead_id`, another filter) pins nothing, so the writes block. Same rule used by the name check (it only ever sends `{filters:{key}}`). The skill says: pass only `filters.key`. Tests for each extra argument.

## Part 2. A timeout must stop the agent container
`agent-batch.sh` takes an optional `DECLANKIFY_CONTAINER` (validated `declankify-agent-[A-Za-z0-9_-]{1,100}`), removes a leftover container of that name, and starts with `--name`. The runner sets it to `declankify-agent-<memo>-<phase>`, and on a timeout runs `docker rm -f <name>` (as the name check already does). `state.json` error says the run timed out and was stopped; check the lead in Lofty before `--retry`.

## Part 3. Candidates in the name check
`lead-lookup.mjs` also returns `candidates`: up to 10 leads of the search, each `{id, firstname, lastname, address}`. `id` is the number as a digit string, kept only if a safe integer; `address` is `"street, city, state zip"` from the non-empty parts (control characters removed, each part cut at 80 characters), or `null`. The runner's `clean_lookup` re-validates every field (digits-only id, lengths, count) and writes them to `derived/<memo>/lead-check.json`. `n` stays the real count. Candidates are returned for `matched` (one) and `several`; never for `not_found`.
This reverses a D13 rule: ids and other leads' names/addresses are now stored in `derived/` (client data, same custody) and shown on the client's own page, which is behind Access. The page still never renders an id.

## Part 4. The pick
- A new mark row `<memo>:pick:0` (like `name:0`): `change` carries `{cand: <index>, fp: sha256(candidate id)[:16]}`; `old` carries the check it was made from (`searched`, `checked_at`); `clear` undoes it. Stored in the client's marks file, so `marks_sha` covers it and a Send refuses if it changed afterwards.
- A pick is **valid** only while the card's lead check is current for the effective name (same rule as the "Found in Lofty" line: after a name fix the check is outdated, so the pick is ignored) AND `checked_at` matches AND the candidate at that index still has that id fingerprint. Otherwise ignored, and the card shows the chooser again.
- **Readiness:** a held memo whose current check is `several` with candidates and no valid pick is not ready (`why = "choose the lead"`), like "needs a name". The Run bar says "Choose the right lead to unlock" / "N recordings still need a lead chosen". With no current check (unavailable, outdated, off) there is no gate; the guard decides at Send as today.
- **Page:** for `several`, a list under the card's name: each candidate as "<name> · <address>" or "<name> · no address on file" with a "This one" button (a normal `/mark` form with `cand=<index>` and a fingerprint of the check + current pick; no ids on the page). After picking: "Chosen: <name> · <address>" with Undo. For `matched` the single candidate's address shows beside "Found in Lofty". Everything escaped; the existing CSP and no-JS behaviour hold.
- **At Send** (`push_one`), after the existing hash and readiness checks:
  1. If a valid pick exists: apply with that lead. The guard config gets `allowedLeadIds: [<id>]` (the guard's existing fixed-list mode, already tested) and the run header gets `CONFIRMED LEAD ID: <id>`. The skill: use that id, do not search by name, still read before writing and still do the `[memo <id>]` check. The guard allows writes to that id only.
  2. Otherwise, **preflight**: with `lead_lookup` on and no fixed list, run the name check for the FINAL name (reviewed payload) before the apply run, and write `lead-check.json` for it. `not_found` -> back to the queue at once, no apply run (saves a 40 to 60 s run), with the named message. `several` -> back to the queue with "More than one lead is named X: choose the right one, then send again", and the card now shows the chooser (the check is current for the fixed name). `matched` or `unavailable` -> apply in pin mode as today.
  The script reads the final name from `payload.apply.json` (fixed file name, selected by a second argument `final`), never from the command line.

## Not changed
`decide()` rules other than the pin; `payload.json` immutability; hashes; D8; who holds the key.

## Tests
Guard (each extra argument; fixed list unchanged); lookup script (address built, null address, caps, control characters, unsafe id dropped, `final` input, never for not_found); runner (`clean_lookup` rejects bad candidates; preflight not_found/several/matched/unavailable; pick -> guard file has the id and header has the line; stale pick refused; container name and timeout removal); review (pick mark validity, outdated after name fix, stale after re-check, readiness gate, no id in HTML, escaping, Run bar text); skill text test.

## Open for Will
1. Candidates cap 10; with more, the card shows the first 10 and says how many there are. OK?
2. For `matched`, show the address beside "Found in Lofty" (I plan to).
3. D13's "no ids, no other leads' details stored" is reversed for `matched` and `several`. Recorded in a new decision entry (D14).
