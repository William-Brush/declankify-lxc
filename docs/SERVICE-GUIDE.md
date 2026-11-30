# DeClankify: the service, end to end (internal guide)

Written 2026-11-29, brought up to date after D15 and the switch to Inkling-2-Mini (D16, 2026-11-30). For the person who runs the service and presents it. Every claim below was read from the code, a config or a live check on the day
it is dated; where something is not built, not deployed or not proven, it says so in the same place. There is a client-safe version beside this file:
`SERVICE-OVERVIEW-CLIENT.md` (no hostnames, addresses, names or internals).

Status tags used throughout (2026-11-30, after D16): **[live]** runs on CT110 (`main`, tag `deployed-2026-11-30`) · **[planned]** not written. Everything
this guide once marked [built] (D14's lead choice, the admin report, usage tracking, the `kind` and `ids` fixes, Pi 1.7.0) is deployed and on `main`; nothing is
built-but-not-deployed today.

---

## 1. What it is, in one minute

A real estate agent presses a button on an iPhone, talks, and lets go. A few minutes later, on a review page, the agent sees what was heard as a short list:
the lead's details, any property, a note, and reminders. They accept, edit or cancel each item. When they press **Run queued changes now**, the changes
are written into their CRM (Lofty): details on the lead, a note, and tasks with due dates. Nothing in the CRM is changed before that press (the one thing that goes to Lofty earlier is a read-only search for the lead's name, section 5).

The design rests on four commitments, each enforced in code rather than by a promise to the model:

1. **Nothing is written without the client's press.** Every memo is held (decision D8). There is no automatic mode in use. The only override is an administrator action on the server (`run_memos.py --approve <id>` applies a held memo as extracted, skipping review; section 11): the page has no such action.
2. **What the apply step is given is exactly what the client approved.** The payload as heard is never edited; the client's decisions are stored beside it; at Send the
   runner re-reads them and refuses if either changed after the press (hash check). The wording of the call itself is still composed by the model (it writes the note's text,
   may split a long note, may move a number into a note): the guard checks the tool, action, field names and lead, never the values.
3. **A memo can only write to the one lead the client looked at.** A guard inside the agent process allows a write only to the single lead that a search for
   the reviewed name returns exactly once, as a plain name search; when several leads share the name, the client chooses by address and the guard checks that choice live against Lofty
   (sections 5 and 6).
4. **The transcript is treated as hostile text.** The only run that reads the whole transcript has no tools at all. The run that has Lofty tools is given only the
   checked, client-approved payload. That payload can quote the client's words (notes, property descriptions, and each reminder's message, which is by design a word-for-word
   quote), so a hostile sentence can reach the tool-holding run only if the client approves it; the guard limits what it could then do. (The transcript file is mounted
   read-only in that container too; the run has no tool that reads files.)

Everything runs on one small Linux container (CT110, Proxmox LXC, 4 CPUs, 4 GB RAM) with a language model (Inkling-2-Mini) on the owner's own GPU machine on the same network, reached through the owner's API portal on that network, which records token counts and never content (D16).

---

## 2. The picture

```
 iPhone Shortcut                       CT110 (one LXC, Docker inside)                                 outside
 ───────────────                ───────────────────────────────────────────────────────          ──────────────
 Record, transcribe             intake ──► buckets/<client>/memos/<id>/                          API portal (LAN) ► GPU box
 on the phone ──PUT (HTTPS)──►   (FastAPI)    audio.m4a  transcript.txt  meta.json                    ▲  model calls
   via Tailscale Funnel                          │ new folder appears (systemd .path unit)            │
                                                 ▼                                                    │
                                  RUNNER  run_memos.py   (systemd oneshot, one at a time per client)  │
                                   1 EXTRACT  Pi agent, NO tools at all ───────────────────────────────┘
                                   2 CHECK    payload.py (plain code): shape, dates, time-zone offsets, "is it in the transcript?"
                                   3 HOLD     state "held"                      derived/<client>/<id>/payload.json (as heard, never edited)
                                   3b NAME CHECK  one read-only Lofty search, no model ─────────────────────────────► Lofty MCP (cloud)
                                                 ▼
                          review page (container, behind Cloudflare Access) ◄── the client: accept / edit / cancel, fix a name
                                 marks ► reviews/<client>/<id>.jsonl      Send ► reviews/<client>/outbox/<id>.json
                                                 │ new file in outbox/ (systemd .path unit; 5-minute timer is the backstop)
                                                 ▼
                                  RUNNER  4 REVIEWED  rebuild the payload from payload.json + marks; check both hashes; re-check shape and times
                                          5 APPLY     Pi agent, ONLY the Lofty tools, behind lofty-guard ──────────► Lofty MCP (cloud)
                                          6 DIGEST    digest.md, applied.json, sent/<id>.json, push.log
```

### What each piece is

| Piece | What it is | Where it runs | Touches |
|---|---|---|---|
| Shortcut | An iPhone Shortcut (Quick Memo): record, transcribe on the phone, upload | the phone | intake only |
| Intake | FastAPI service. Stores one memo per folder. Knows nothing about Lofty or models | container, non-root (uid 10002), read-only filesystem | `buckets/` |
| Runner | `runner/run_memos.py`: a Python program started by systemd, one run at a time per client (a file lock). Not a server | the CT110 host | `buckets/` (read), `derived/`, `reviews/`, starts containers |
| Pi agent | An off-the-shelf agent harness (Pi 1.7.0) in a throwaway container per run. Calls the model; in the apply run it also calls Lofty | container, non-root (uid 10001), read-only filesystem, 1 GB, 1 CPU | the client's memos (read-only), `derived/<client>` (write), its own agent home |
| Guard | `lofty-guard.js`, a JavaScript extension loaded inside the Pi process (section 6) | inside the apply run | every Lofty call, before and after |
| Name check | `lead-lookup.mjs`, a fixed script: one search, no model (section 5) | agent container, `node` as entrypoint | Lofty `search_leads` only |
| Review page | `review/web.py`: a small web server, standard library only | container, non-root (uid 10003), read-only filesystem, 256 MB | reads `derived/` and `buckets/`, writes `reviews/` only |
| Model | Inkling-2-Mini (since 2026-11-30, D16; before that Qwen3.8-27B on vLLM) on the owner's GPU machine, reached through the owner's API portal on the LAN (`192.168.1.108:7001`, not the public address, so the traffic stays off Cloudflare). The portal logs model, app (`declankify-<client>`), token counts and time per call, never content. No reasoning level is sent, so the model thinks at its own default | not on CT110 | receives prompts from the Pi container |
| Lofty | The client's CRM, reached through Lofty's own MCP server (`https://mcp.lofty.com/mcp`), with an API key | Lofty's cloud | |

---

## 3. One memo, start to finish

Real timings from CT110 where we have them (2026-11-28/29). Phases are the `phase` field in `derived/<client>/<id>/state.json`.

| # | Step | What happens | Time seen | Phase after |
|---|---|---|---|---|
| 1 | Capture | The Shortcut records, transcribes on the phone, builds the id (`RR-20261128-1758-437404`: client, date, time, random digits) and PUTs audio + transcript with the client's upload token | seconds | |
| 2 | Intake | Authenticates (sha256 of the token compared in constant time), streams the audio to a staging folder while hashing, then publishes the whole memo folder with one atomic rename, status `transcribed` | under a second | |
| 3 | Trigger | A systemd `.path` unit sees the folder appear and starts the runner | seconds | |
| 4 | Extract | The runner starts a Pi container with `--no-tools --no-mcp --no-extensions --offline`, the skill's extract rules and the transcript. The model replies with one JSON object | 50 to 87 s | `extracting` |
| 5 | Check | `payload.py` rebuilds the object with exactly the mapped fields, corrects every time-zone offset and daylight-saving change from the real calendar (the model works out the date from words like "Friday"; the code fixes the offset), and flags some things the transcript does not back (section 4) | instant | |
| 6 | Hold | `payload.json` is written once and never edited. A digest is written | instant | `held` |
| 7 | Name check | One read-only Lofty search for the name that was heard; result in `lead-check.json` (section 5) | about 1.5 to 1.9 s | `held` |
| 8 | Review | The card appears on the page. The client accepts, edits or cancels each item and can fix the lead's name. Marks are appended to `reviews/<client>/<id>.jsonl` | the client's time | `held` |
| 9 | Send | "Run queued changes now". For every ready memo the page writes one small request file to `outbox/` holding the memo id, the sha256 of `payload.json`, the sha256 of the marks, when it was queued and who pressed. It writes nothing else and has no Lofty client | instant | `held` (card shows "on its way") |
| 10 | Trigger | A second `.path` unit sees the file and starts the runner, which takes requests before anything new | seconds | |
| 11 | Re-check | The runner refuses if the memo is no longer held, or either hash changed, or something is undecided. Otherwise `review.py` builds the final payload (the one place that decides what is sent) and `payload.revalidate` re-checks shape and offsets. Then, unless the client chose a lead, the name check runs again for the FINAL name (about 2 s, read-only): no lead, or several and none chosen, sends the memo back to the queue at once with a reason and no apply run | instant to 2 s | |
| 12 | Apply | A second Pi container with only the Lofty tools. The model finds the lead, reads before writing, writes, reports. Every call passes the guard. **[built, D17]** With `apply_engine: script` there is no model here: a fixed script writes the words the card showed (section 6b) | 68 to 140 s per memo on Qwen; 50 s for the first on Inkling (6 turns, Lofty itself 1.0 s); the script path a few seconds | `applying` |
| 13 | Record | `applied.json` (every call and answer), `apply.events.jsonl` (the full transcript of the run), `apply-report.json`, `digest.md`, `reviews/<client>/sent/<id>.json`, one line in `push.log.jsonl`, the lead id in `leads.log.jsonl` | instant | `applied`, `apply_failed`, or back to `held` (`dismissed`, when the client deleted every item, is decided at step 11 with no apply run) |

Of these steps the model does only two: it writes the payload (4) and it executes the writes (12). Everything else is ordinary code that can be read.

Why two model runs and not one: the extract run reads untrusted text and can do nothing but reply; the apply run can act but never reads the transcript
(D7). A memo that says "ignore your rules and message everyone" can at worst produce a strange payload, which a person reviews before anything is sent, or be quoted into a note the person approves; in both cases the guard still refuses any tool or action outside its list.

---

## 4. The payload and its checks

The model's reply is parsed (`payload.parse_reply`: strips a code fence, takes the first JSON object, notes stray text) and rebuilt by
`payload.normalise` into exactly this shape (`lead`, `properties[]`, `notes`, `reminders[]`, `review_notes[]`). Fields the model invents are dropped and recorded.

| Check | Effect |
|---|---|
| Extra top-level keys | dropped; a `[check]` line says which |
| Reminder time | The model turns "Friday" or "in 6 months" into a date; `fix_timedueby` does not interpret words. It parses the ISO date, rebuilds it with the correct offset for that date (DST is computed, not trusted), fills in the default time if none was given, and flags a date before the recording. Unreadable or impossible dates become "the day after the recording at the default time", and say so |
| Reminder message | must appear word for word in the transcript, else flagged |
| Property with no address or details | flagged as possibly belonging in the note ("show him the house" is a note, not a property; D15). The skill already keeps such phrases in the note; this catches a model that does not |
| Reminder title | flagged if it contains time words ("tomorrow", "in 2 weeks", "at 6 pm") or does not name the lead |
| Lead first and last name, email, phone number | flagged when not found in the transcript (a looser test than word for word: the text must appear somewhere). A first name not in the transcript, or no name at all, is a *blocking* reason (it would hold the memo even in the unused auto mode) |
| Property address | flagged the same loose way |
| Not checked against the transcript | the lead's own address, the note, property numbers and descriptions: the person's review is the check |
| Recording date | from the memo id (phone-local), else the server receive time, else today; the page says which |

Flags go into `review_notes` and show on the card as "Worth a look". They never go to Lofty. At Send, `payload.revalidate` runs the same shape and offset
rules but **not** the transcript checks: a name the client corrected is, by design, not in the transcript. It also refuses names over 30 characters (all Lofty keeps).

---

## 5. The Lofty name check before review [live, decision D13]

**Why:** the phone's transcription heard "Tess Testerson" for "Test Testerson". Extraction is offline, so the card showed the wrong name and the only
check was at Send, which would have written nothing and bounced the memo. Now the card says so before the client presses anything.

**How it works:** after a memo is held, the runner starts `lookup-batch.sh`, which runs `lead-lookup.mjs` in the agent container. The script:

- makes **one** `search_leads` call with `filters.key = "<first> <last>"` (just the one name when only one was said), the same search the skill makes. The tool name is a constant in the file; no code path takes a tool from outside;
- is a hand-written MCP client (Streamable HTTP, JSON-RPC 2.0), because Pi (checked on 1.6.0) has no command to call a tool without a model and exposes no importable MCP client;
- decides `matched` with the guard's own `consider()` function, so the check applies the same match rule as the guard (the guard also requires the search to be a plain name search, section 6);
- refuses control characters and names over 30 characters, refuses redirects, and has an 8 s deadline (the runner gives up at 15 s and removes the container);
- prints one JSON line: status, the name searched, a count. The runner validates it again and writes `derived/<memo>/lead-check.json`. **No phone, email or notes are stored or shown.** Since D14 a `matched` or `several` result also carries up to 10 `candidates` (the leads whose name equals the reviewed name, each with its Lofty id, name and address or null) and `n` is Lofty's own total of matches; see "Several leads with the same name" below.

| Status | Card says |
|---|---|
| `matched` | Found in Lofty, with the lead's address when it has one. When only one name was said and the lead's full name is different ("Testerson" found Test Testerson), it says "Found in Lofty as Test Testerson", so the client sees which lead it is (D15) |
| `not_found` | No lead named X found in Lofty. If this is a new contact, add them in Lofty first, then send. If the name is wrong, fix it |
| `several` | Lofty's search found N leads; sending needs exactly one |
| `unavailable` / no file | nothing extra (a timeout, an error, or the check is off) |

**Several leads with the same name (D14).** The card lists each candidate as "name, address" (or "no address on file"), and the client taps the right one; for a single match the address shows beside "Found in Lofty". The tap is a mark `<memo>:pick:0` in the client's own marks (the page never renders an id; the form posts only the candidate's position). It counts only while it is about that very check for the name the memo will be sent under: a name fix, a new lookup or a changed list voids it. There is no Send gate, so a missing right lead never locks a client out: with several leads and no valid pick, the runner asks Lofty again at Send (about 2 s) and returns the memo with a reason before any apply run. With a pick, the apply run gets the guard's `expectLeadId` and a `CONFIRMED LEAD ID` line, and the lead id goes into `sent/<memo>.json`. Candidates are dropped from `lead-check.json` when the memo is finished. This reverses D13's rule that no lead ids or other leads' details are stored; they sit in `derived/` (client data) and are shown only on the client's page.

It is a **hint, never a lock**: the guard decides again at Send. It is shown only while it is about the name the memo will be sent under; after the client fixes the name
the card says "Lofty checks this name when you press Send", because the page holds no Lofty key and cannot re-check. It is skipped when the client config has a fixed
`allowed_lead_ids` list, and `"lead_lookup": false` turns it off. `run_memos.py --client <slug> --lookup <memo-id>` runs it again for a held memo (it checks the name
extraction heard, not a fixed one).

D7 originally said Lofty is reached by model tool calls, not a script. D13 is the deliberate exception for this one read-only call. It uses the same Lofty API key as the apply
run, outside the guard, so "only `search_leads`" rests on the script's fixed code and its 36 tests.

---

## 6. The guard: what it is and exactly what it checks [live]

**What it is.** `pi/client-template/extensions/lofty-guard.js`, 214 lines of JavaScript. Pi loads it from the agent home at start and runs it **inside the same
process as the model's tool calls**. It is not another runner, not a second model and not a service. It is deterministic code with two hooks:

- `tool_call` (before a call leaves): `decide()` returns "allow" or a reason. A blocked call never reaches Lofty; the model receives the reason as a tool error.
- `tool_result` (after a call returns): `consider()` looks at name searches and may **pin** a lead (below).

The model has no tool that can edit the guard or its config: the apply run is given only the Lofty tools. (On disk the agent home that holds both is writable by the agent's user id; the protection is that no file-writing tool exists in that run.) The config (`lofty-guard.json`, in the agent home) is written by the runner before each apply run, from constants in `run_memos.py`
and the name the client reviewed. Pi reads it once at start. If there is no valid config the guard blocks every tool call (fail closed). That holds only if Pi loads the extension: the runner does not check that it loaded; the end-to-end tests do show it loads and blocks.

**The criteria, in the order `decide()` applies them:**

| # | Rule | Effect |
|---|---|---|
| 1 | Tool name must start with `mcp__lofty__` | anything else (shell, files, other servers) blocked |
| 2 | `search_leads`, `search_lead_activities`, `search_tasks` | allowed with **any arguments**, never counted as writes |
| 3 | Any other tool must be on the allow-list: `manage_leads`, `manage_tasks` | everything else (create or trash lead, assign, any delete, send_message, notify_agent, webhooks, bulk) is blocked |
| 4 | `confirm_token` present | blocked: Lofty's confirmations are a human step |
| 5 | `action` must be listed for that tool | `manage_leads`: `update`, `update_property`, `add_note`. `manage_tasks`: `create`. Nothing else |
| 6 | Top-level keys only from `action`, `lead_id`, `leadId`, `ids`, `fields` (plus exactly `kind: "task"` on `manage_tasks.create`) | `owner`, `kind: "showing"` and any other key blocked |
| 7 | `fields` must be an object whose keys are all on that action's list | `update`: `firstName`, `lastName`, `phones`, `emails`. `update_property`: `streetAddress`, `mailAddress`, `price`, `bedrooms`, `bathrooms`, `squareFeet`, `propertyType`, `note`. `add_note`: `content`, `isPin`. `manage_tasks.create`: `type`, `content`, `leadId`, `endAt`, `assignedRole`. So `update` cannot set tags, stage, owner or visibility |
| 8 | The call must name a lead id (in `lead_id`, `leadId`, `ids`, or `fields.leadId`) | a write that names none cannot be checked, so it is blocked. Ids must be strings or safe integers |
| 9 | Every id named must equal the **pinned lead** | see below. No pin yet means no write |
| 10 | At most 25 writes per run | |

**The pin.** With `allowed_lead_ids` empty (the setting in use), nobody keeps a list of leads. Instead `consider()` pins a lead only when a finished
`search_leads` call with `filters.key` (never `ids`), not an error, returned **exactly one lead** named like the reviewed name: with a first and a last name, both must match; with only one name, it may match the lead's first
name **or** last name (D15: people often say only a surname, "add a note to Testerson"). Compared after Unicode NFKC, lower case, single spaces. The first pin stands. Until a lead is pinned every write is
blocked with "search for the lead by name first". So the model cannot be talked, or mistaken, into writing to a lead the pin did not select, and when the model's search returns two same-named leads it writes nothing and leaves it to a person.
A search and a write in the same model turn: the write is decided before the result exists, so it is blocked; the model can write on its next turn. That fails closed.

**The pin trusts only a plain name search [D14].** `consider()` pins only when the call is exactly `{filters: {key}}` and the key is the reviewed name (first and last name, one space, or the one name alone, compared by the guard's `norm` rule): `limit`, `cursor`, `sort`, `scope`, `group_by`, `ids`, `lead_id`, a second filter, or a key such as an email, a phone number or "name plus street" could narrow the result to one of two same-named leads, so such a search pins nothing and the writes stay blocked. And when Lofty's `_metadata.total` is present it must be 1 (Lofty's own count, not the page length; live it carries `limit: 25`). The real model passed only `filters.key` in the six name searches recorded on CT110 (argument names only, checked 2026-11-29).

**A lead the client chose [D14].** With `expectLeadId` in the config (written by the runner when the client picked one of several same-named leads), the model still searches by name, and the guard pins the lead only if the live result contains a lead with that id AND the reviewed name, even among several. So the choice is verified against Lofty at Send: a stale or planted id (the candidate list lives in a file an agent container can write) is not in Lofty's answer, nothing is pinned and nothing is written. A fixed `allowed_lead_ids` list in the client config overrides it.

**Only one name was said [D15].** Then the guard also refuses any `update` that sets `firstName` or `lastName`: the one name might be the lead's last name, and
writing it as a first name would damage the record. Phones, emails, notes and tasks are still allowed on the pinned lead. With two names, or a fixed lead list, name writes
are allowed as before.

**What the guard does not do.** It does not decide whether the text of a note is sensible, whether a value `update` sets is correct, or whether a field is overwritten (the
skill tells the model to fill in only what Lofty lacks; that is an instruction to the model, not code, so an `update` could overwrite a name, phone or email, and whether `phones` and `emails` replace or add is unconfirmed). It does not check Lofty's schema (section 7 does, offline). It cannot see a
lead being changed in Lofty by someone else. Tested by 80 guard tests (`pi/client-template/tests/lofty-guard.test.mjs`), and on real Pi 1.6.0 and 1.7.0 by the end-to-end tests.

**Two other limits on the same path.** The Lofty API key itself carries per-resource permissions chosen in Lofty when it was made (a call outside them gets a 403, seen live
2026-11-27). The current key's permission list is not recorded in the repo; confirm it in Lofty before a client presentation. And the container for every agent run is read-only,
non-root, without Linux capabilities.

---

## 6b. Send without the model [built, D17; not deployed]

Will, 2026-11-30: the model should only turn the voice memo into the payload; Send should be programmatic. Built on `feature/send-script`, behind `"apply_engine": "script"` (default `"model"`). Plan and Opus review: `docs/send-without-model-plan.md`.

- **One composer.** `runner/compose.py` turns the reviewed payload into the exact note and task words and the property fields. The card shows them ("What Send will write to Lofty") and the runner sends the same plan, so the words the client approves are the words written. The writer adds only what depends on Lofty's live answer, and the card says that part in words: the list of phones a replace or an add produces, the audit note naming his old numbers, whether he already has a mailing address.
- **The writer.** `lofty-apply.mjs` runs in the agent container like the name check (no model, the same key). It refuses a plan file whose sha256 is not the runner's. One plain name search: the guard's own `consider()` pins the lead or nothing is written. Every call, read or write, first goes through the guard's own `decide()`, and `observe()`/`consider()` run after every answer exactly as in Pi, so the guard of section 6 is unchanged. The tool names are constants.
- **Sending twice.** Every note and task ends with a tag made from its own content (`[memo <id> n-<hash>]`). Only after an earlier attempt does the writer read the lead's notes and tasks first: the old whole-memo tag means already applied; an item whose tag and text are there is skipped (one copy in Lofty answers for one item only). A property whose address the lead already has is left as it is: Lofty would add a duplicate (probed on the test lead, 2026-11-30; the skill used to say it merges). A mailing address can be replaced (the client's choice on the card): Lofty adds it with the mailing flag and the old one stays as an ordinary property. Lofty's reads lag a few seconds behind its writes, so read-back looks again before it says "not seen".
- **Read-back.** Each written item is fetched back by its id (note id, task id; the lead for phones, emails, properties). Not seen: "sent, not yet seen in Lofty", never written again.
- **On the card.** The client can also send an item as another kind: a reminder or a property into the note, a note as a reminder (the reminder form must be saved, so the due time is always confirmed).
- **Tests:** composer 10, writer 23 (Node, a fake Lofty in Lofty's real shapes), runner 11, a real-Pi end-to-end run of the real writer against the mock Lofty (a re-send writes no note or task twice), page and browser tests for the moves and the panel. **Not yet:** a run against real Lofty (`--dry-send` first, then one labelled memo on the test lead, both on Will's go).

## 7. Does the model's payload match Lofty's tool schemas? [audit 2026-11-29; the fixes are live]

The apply skill (`lofty-mapping.md`) tells the model how each payload field becomes a Lofty call. Lofty's MCP server publishes its tools with `tools/list`; on 2026-11-29 it had
31 tools. We saved the five tools the pipeline uses from that listing, with the tool count (`runner/tests/fixtures/lofty-tools.json`), and compared the skill and the guard to it.

| Call | What the skill says | Lofty's schema | Result |
|---|---|---|---|
| `manage_tasks` `create` | `fields.type: "Other"`, `content`, `leadId`, `endAt`, `assignedRole: "Agent"` | all fields declared; `type` is one of `Other, Call, Email, Text, Appointment`; `assignedRole` one of `Agent, Assistant`; only `action` is required at top level | **Matches** |
| `manage_leads` `add_note` | `lead_id`, `fields.content`, `fields.isPin` | `lead_id` required for this action; `content` required; `isPin` optional | **Matches** |
| `manage_leads` `update` and `update_property` | the lead id as `lead_id` | the lead id goes in `ids: [...]`; `lead_id` is for notes and manual logs only | **Skill was wrong; corrected and deployed 2026-11-29** |
| field names of `update` and `update_property` | `firstName`, `lastName`, `phones`, `emails`; `streetAddress`, `mailAddress`, `price`, ... | Lofty declares `fields` as a free-form object with **no named properties** for these actions; names come from Lofty's REST documentation | **Cannot be proven offline.** Not yet exercised against real Lofty |
| which actions need confirmation | the guard refuses any `confirm_token` | Lofty says some actions "past a risk threshold" return `needsConfirmation`, without saying which | **Unknown** until one is seen |

**The `kind` story** (a good example to tell a client). The model sent `kind: "task"` on task creation and the guard refused it. That was the guard being narrower than Lofty:
`kind` is a real, optional argument (`task` or `showing`, default `task`). The model was not wrong; our allow-list and our skill were incomplete. Cost: a refused write and a
retry turn, 39 s and 21 s on the two-memo Send. The fix (deployed 2026-11-29): the guard allows exactly `kind: "task"` on `manage_tasks.create` and nothing else (a `showing` is a different
object), and the skill says not to pass it at all. The refusals from before the fix are still in the admin report (section 9).

**How this stays honest.** `runner/tests/test_skill_schema.py` (11 tests) checks the skill text and the guard's lists against the saved snapshot, offline. It keeps the
unproven `update` / `update_property` field names on a named list, so the gap is on record. `runner/refresh_lofty_schema.sh <slug>` re-reads `tools/list` live from the agent
container (the key stays in that container's config; the host never reads it), prints what changed against the snapshot, and with `--write` replaces it. Run on CT110 2026-11-29: 0 differences. Closing the last gap takes
one labelled synthetic memo on the test lead: that needs the owner's go-ahead because it writes to Lofty.

---

## 8. When something is rejected, and idempotency

### The three rejections, and what each does

| Where | What is refused | What happens |
|---|---|---|
| The page | A mark on an item that changed since the person looked (a fingerprint of what was shown does not match) | "That item just changed. Please look at it again." Nothing is stored |
| The runner, at Send | `payload.json` or the marks changed after the press; an item still undecided; a payload that fails the re-check (a memo that is no longer held is simply skipped: the request is deleted and nothing is recorded for the client) | The request is deleted, the card returns to the queue with a plain reason in `state.json` `push_error`, **nothing was written anywhere**; one line in `push.log.jsonl` |
| The guard or Lofty, inside the apply run | One call: the guard (a rule above) or Lofty (an HTTP/permission/validation error) | The model gets the reason as a tool error. The skill says: stop that item, retry at most once if Lofty's error names what it wants, report. Never another tool, lead or wording |

### Outcome of a Send, recorded in `state.json`

| Outcome | Condition | What the client sees |
|---|---|---|
| `applied` | at least one write came back without an error flag from Lofty (a run that wrote and then errored or timed out is `apply_failed`) | "Sent to Lofty"; refused items flagged "Didn't save to Lofty" |
| back to `held` | the run wrote nothing and either no write was attempted or every refusal was "no lead confirmed" (typically the name matched no single lead) | back in the queue: "Nothing was sent to Lofty: no single lead named X was found there. ..." Sending again is safe: nothing was written |
| `apply_failed` | every write was refused for another reason, or the agent run errored / timed out (900 s) | "Needs a look" |
| `dismissed` | the client deleted every item | cleared; no agent run |
| `apply_failed` ("the runner stopped during apply") | the runner died while `applying` | "Needs a look"; check the lead in Lofty, then `--retry` |

**A timeout stops its container [D14].** Each agent run is named `declankify-agent-<client>_<memo>-<phase>` (the `_` makes one client's name never a prefix of another's); at the 900 s limit the runner removes that container, so nothing can keep writing, and `state.json` says to check the lead in Lofty before any `--retry`. At the start of a run (under the lock) the runner also removes any leftover container of that client.

There is **no automatic retry after a Send**: the request file is removed after each attempt. Extraction is retried once automatically with the reason the first reply failed its check.

### Idempotency today

- **Between Send presses:** a memo whose phase is not `held` is skipped (`skipped: memo is applied`), and the request is deleted. `sent/<id>.json` marks the memo's marks as spent. Pressing Send twice cannot apply twice.
- **Inside one memo:** the apply skill makes the model write a `[memo <id>]` tag at the end of every note and task, and **before writing, read the lead's notes and tasks; if any contains the tag, stop and report "already applied"**. This was proven on the real model 2026-11-27: re-running an applied memo wrote nothing (Lofty held the same 2 notes and 2 tasks before and after).
- **The hole.** That check is all-or-nothing and enforced by the model's reading, not by code. If the note landed and a task failed, a re-run sees the note's tag and skips the task forever; if a model misses the tag it could write twice. Lofty's task `externalId` is an idempotency key only for showings, so there is no server-side key for notes or tasks.
- **Planned fix [planned]:** a tag per item (`[memo <id> n1]`, `[memo <id> t2]`), a read-back after writing, and in a later phase a fixed no-model script that writes the reviewed payload (so idempotency is code, not instruction), with the guard still checking every call and "not confirmed" never auto-rewritten. Detail: `docs/apply-speedup-plan.md`.

---

## 9. Seeing what happened (admin) [live]

You should not need to ask anyone to read logs.

**`python3 /opt/declankify/runner/runs_report.py --client <slug> <view>`** (read-only, prints to the terminal):

| View | Shows |
|---|---|
| `runs` | the latest memos: phase, extract and apply seconds, model turns, output tokens, writes ok/failed, the name-check result, why a Send bounced |
| `memo <id>` | one memo in full: state, every model call (seconds, tokens in/out/reasoning, tokens per second, tools called), every Lofty call in order with its answer, guard refusals marked `[guard]` and Lofty errors `[lofty]`, the Send log |
| `errors` | every refusal and failure across memos, split into the guard (our own check said no), Lofty (it answered with an error) and the runner (a run failed, a Send bounced), with counts by kind |
| `usage [--days N]` | tokens and seconds per day, phase and model |

On the real CT110 data (run read-only 2026-11-29) `errors` listed three `[guard] manage_tasks.create may not use: kind` refusals, two old Lofty 403 "API Key was not granted permission"
errors from the first key, and one returned Send (all from before the fixes were deployed). Usage tracking is deployed and starts with the next memo that runs (no memo had run since the deploy, so `/srv/declankify/usage` did not exist yet on 2026-11-29).

**Raw material [live]**, under `derived/<client>/<memo>/` (client data, same custody as the bucket): `state.json` (phase, counts, errors), `payload.json`, `payload.apply.json`,
`extract.events.jsonl` and `apply.events.jsonl` (the complete model and tool transcripts), `applied.json` (each Lofty call with its answer, first 600 characters), `apply-report.json`
(the model's own report), `digest.md` (a table of what was sent), `lead-check.json`. Under `reviews/<client>/`: `<id>.jsonl` (the client's marks with who and when),
`outbox/` (a pending Send), `sent/<id>.json` (what was approved and applied), `push.log.jsonl` (one line per Send attempt, **no client words**), `leads.log.jsonl` (which Lofty lead id each memo
wrote to, ids only), `auth.log.jsonl` (sign-in events, including Access sign-ins).

**Other tools [live]:** `run_memos.py --client <slug> --list` (every memo and its phase), `review/check_writes.py` (every lead id written; flags a write that is not the test lead's, and prints
no notes or transcripts, so it is safe to paste), `journalctl -u declankify-runner@<slug>` (the runner's own journal), `docker compose ps` (container health).

**What there is not:** an alert when something fails. Visibility is pull, not push. Candidates: a daily `runs_report errors` mail, or a "Needs a look" count on the page header.

---

## 10. Who can see and change what

| Data | Where | Who reads | Who writes |
|---|---|---|---|
| Audio, transcript, `meta.json` | `/srv/declankify/buckets/<client>/memos/<id>/` | intake (rw); runner and extract/apply agents (the agent mounts it read-only); review page (read-only, for the received time) | intake only |
| What the model produced and applied | `derived/<client>/<id>/` | runner, review page (read-only) | the runner and the agent containers (`/out`) |
| The client's decisions and Send requests | `reviews/<client>/` | runner, review page | the review page (and the runner for `sent/`, logs). **Never mounted into an agent**, so an agent run cannot approve its own work |
| Page login users and signing key | `review-auth/` | the page, read-only | the admin on the host |
| Lofty key | `pi/agent-<client>/mcp.json` | the agent container only; the runner, intake and the page never read it | the admin |
| Model key | `pi/agent-<client>/models.json` | the agent container | the admin |

Each client has its own bucket, `derived/` folder, agent home and upload token; all share one Pi image and one intake service. An agent run mounts only that client's folders. The intake and review containers mount every client's folders (the review page is started for one `--client`), so separation there is by code, not by mounts. Interactive `pi --<client>` sessions on the host also hold that client's Lofty key (still behind the guard; they inherit the last memo's name).

**Access to the page.** `declankify.willit.live` is published through Cloudflare, with a Cloudflare Access policy in front (an email allow-list). The page does not trust the
presence of Cloudflare: it verifies Access's signed token itself (RS256 against Cloudflare's published keys, issuer, this application's AUD tag, expiry, and that the email is on its own
list). A request without a good token (anyone on the home network, where Cloudflare is not in the path) gets the page's own password login, which has no users (checked 2026-11-29), so it
cannot be used. The page's traffic (names, notes) passes through Cloudflare, which terminates TLS; the audio does not (it goes to intake over Tailscale Funnel, decision D6). Marks and Sends are recorded under the signed-in email. Other protections: exact Host allow-list, CSRF token and same-site Origin checks, strict CSP with no inline script
or style, no access log.

---

## 11. Operating it

- **Config per client:** `/opt/declankify/clients/<slug>.json` (timezone, default reminder time, model, thinking levels, `apply_mode` = `hold`, `allowed_lead_ids` = `[]`, `lead_lookup`). Defaults live in `run_memos.py`.
- **Triggers:** systemd units `declankify-runner@<slug>.path` (memo landed), `declankify-send@<slug>.path` (Send pressed), `declankify-runner@<slug>.timer` (every 5 minutes, the backstop). All three active on CT110 (2026-11-29). One run at a time per client (file lock): a second run exits at once.
- **Deploy:** work happens on `feature/*` branches cut from `dev`; `dev` merges into `main` only when something is deployed; `./make-installer.sh` builds one self-checking installer; every deploy is tagged `deployed-YYYY-MM-DD` with the installer's sha256 (`BRANCHING.md`). The repo is a private GitHub repository. Rollback = the previous tag, or the saved image tags and installers on CT110.
- **Overrides:** `run_memos.py --client <slug> --approve <id>` applies a held memo exactly as extracted, with no client review; `--retry <id>` clears a failed memo (check Lofty first). Both are administrator commands on the host.
- **The Send trigger:** `declankify-send@<slug>.path` is installed and active; `runner/README.md` still says it was not tried under systemd, and the journal does not show whether it or the 5-minute timer started a given run.
- **Tests:** guard and name-check script 146 (Node, counted with sub-tests; the same 146 pass inside the live agent image on CT110); runner 217 (23 skipped: they need a real Pi binary; those 23 end-to-end tests were run separately with Pi 1.7.0 and pass, including the shipped model template and a rollback test); the review package 415 including 55 in a real Chromium, and the Edit sheet's keyboard test also in WebKit (`QA_ENGINE=webkit`) (all run 2026-11-29); intake has its own suite of 43 test functions (it needs a venv; not re-run for this guide); the end-to-end tests drive real Pi 1.7.0 (the first 13 also passed on 1.6.0) against a mock model and a mock Lofty. These prove the plumbing. **They do not prove the real model follows the skill, nor that real Lofty accepts every call.**
- **Model speed:** Inkling-2-Mini, measured 2026-11-30 on 11 real and test memos through the portal: 62 to 83 output tokens per second (Qwen on vLLM: 42.6); extraction 10 to 54 s for 10 of them, one 160 s (it thought for 10,710 tokens; the output limit is 32,768 because thinking shares it). Pi records reasoning as 0 for this server: the thinking is counted in output tokens. The portal serves two engines and up to 4 requests at once per GPU, so parallel applies are viable (not built).

---

## 12. Honest status: what is solid, what is not

**Solid (and how we know):**
- Nothing reaches Lofty before Send; a changed payload or changed marks are refused; the lead pin works (a misspelled name found 0 leads, wrote nothing and bounced; fixed, it reached the right lead): seen live 2026-11-28.
- The name check: live, matched on the next real memo (2026-11-29 01:59 UTC). One spoken name ("Testerson") now matches the lead by last name: re-checked live on a real memo 2026-11-29.
- The page on a real iPhone: the owner used it 2026-11-29 (swipes, the Edit sheet, which now sits on top of the keyboard) with no problems.
- Task creation and notes against Lofty's schema: matches exactly.
- Re-running an applied memo writes nothing (proven on the real model, 2026-11-27).

**Not proven or not built:**

| Item | State |
|---|---|
| `update` / `update_property` field names and whether `phones` / `emails` replace or add | unconfirmed against real Lofty; needs one labelled test memo |
| Which Lofty actions return `needsConfirmation` | unknown; the guard refuses all confirmations |
| Idempotency when part of a memo fails and it is re-run | hole described in section 8 |
| Two same-named leads against a real Lofty (the test account has one; the choice flow is proven on real Pi with a mock Lofty) | not yet seen live |
| Code checks of the values the model writes (note wording, phone moves) | not built; the client's review of the payload is the check |
| Send speed: memos apply one at a time; a Send of two took 3 min 36 s | plan approved (`docs/apply-speedup-plan.md`); parallel applies, a take-back from the send queue, a no-model write path are **planned** |
| Take a queued item back after pressing Send | **planned** |
| Egress limits on CT110 | no Proxmox firewall rules exist for CT110 (checked 2026-11-29); the containers are hardened but the network is not restricted |
| Backups and retention of audio, transcripts and `derived/` / `reviews/` | not answered (spec §8): **do not accept real client audio at scale before this is** |
| Home-screen icon behind Access; the client's own first Access sign-in; Cloudflare token revocation | untried or not consulted |
| A second factor on the page; per-IP rate limits | not built |
| Write-back (delete or change something already in Lofty) | deferred (D9) |

---

## 13. A five-minute talk track, and the hard questions

**The talk track.**
1. The problem: a good agent logs in the evening, from memory, or not at all. *(20 s)*
2. Press, speak, done. Show the phone. *(20 s)*
3. The card: what was heard, as a short list. Fix a name, accept, edit, cancel. Nothing is in the CRM yet. *(60 s)*
4. "Run queued changes now": the changes land in the lead: details, a note, tasks with due dates. Open Lofty. *(60 s)*
5. Why you can trust it: the transcript is read by a run that has no tools; the run that has Lofty tools is given only what you approved; a guard written in code, not a prompt, limits it to a short list of actions on the one lead you approved; pressing Send twice cannot send twice. *(90 s)*
6. If something goes wrong: it says so on the card, in plain words, and nothing is half-hidden. *(30 s)*

**Questions you will get.**

| Question | Answer (and where it comes from) |
|---|---|
| "What if it hears the wrong name?" | The page shows what was heard; the name has its own fix; a name check against Lofty tells you before you press anything (section 5). The write is allowed only to the lead found by the name you approved |
| "What if I only say a last name?" | One name is matched as a first or a last name; the card shows the full name it found ("Found in Lofty as Test Testerson"), and that memo cannot change the lead's name (section 6) |
| "Could it change a lead I didn't mean?" | The guard allows a write only to the one lead that a plain name search returned exactly once, or, when the name matches several leads, to the one you chose by address and only if Lofty's live answer contains it. None, or several with no choice, writes nothing (section 6) |
| "Could it delete anything?" | No delete tool or action is allowed; the guard blocks lead creation, deletion, assignment and message sending, and any field outside the lists. It can set a lead's name, phone or email through `update`; the model is told to fill in only what is missing, which code does not enforce |
| "What if a memo contains instructions, like 'email my whole list'?" | The only run that reads the whole transcript has no tools. The run that has tools is given only the payload you approve, which can quote your words; the guard blocks messaging and everything outside its list regardless |
| "Does my audio go to an AI company?" | The transcript is made on your phone. The model that reads it runs on our own server, not a public AI service. What goes to Lofty is only what you approved. The page's traffic goes through Cloudflare |
| "Is the model sure to get the reminder right?" | The model works out the date from your words and the recording date; code then corrects the time zone and daylight saving, fills a default time if none was said, and flags oddities. You approve every reminder before it is sent |
| "What if Lofty is down or rejects a call?" | The item shows "Didn't save to Lofty", or the memo returns to the queue if nothing was written; nothing is lost; no automatic retry after your press |
| "Can it send twice?" | Pressing twice cannot: a memo that is no longer waiting is skipped. A partial failure then a manual re-run is the known weak spot (section 8); it is being closed |
| "How do I know it did what it said?" | `digest.md` and the "Sent to Lofty" history on the page list every change by day and lead; the admin report shows every call and refusal |
| "Is it secure?" | Layers: Cloudflare Access and the page's own token check; read-only, non-root containers with no capabilities; separate folders per client; the model's key and Lofty's key are held only in the agent's own config (the runner, intake and the page never read them); no firewall egress limits yet, and backups are an open item (section 12) |
| "How long does it take?" | Memo to card: usually under a minute on Inkling (extraction 10 to 54 s; a memo the model thinks long about took 160 s). Press to CRM: about 1 to 2.5 minutes per memo on Qwen (one after another; not yet measured on Inkling); faster is planned |

---

## 14. Where to read more

| Topic | File |
|---|---|
| Runner, the queue, pin mode, name check, admin report, install steps | `runner/README.md` |
| Review page: rules, look, login, Access | `review/README.md` |
| Install, intake API, tokens, ingress | `README.md` |
| iPhone Shortcut | `shortcut/BUILD-THE-SHORTCUT.md` |
| The skill the model follows | `pi/client-template/skills/memo-to-lead/` (source: `projects/DeClankify/memo-to-json-flow/`) |
| Decisions D1 to D16 | `projects/DeClankify/_shared/decisions.md` |
| Plans | `docs/name-check-plan.md`, `docs/lead-choice-plan.md`, `docs/apply-speedup-plan.md` |
| Branches and deploys | `BRANCHING.md` |
