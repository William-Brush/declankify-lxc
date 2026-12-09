# Memo runner: a memo lands, it is checked and held, Send writes it to Lofty

`run_memos.py` runs on the LXC host (not in a container, because it starts the agent containers), one run at a time per client (a file lock). Standard library only. The skill the model follows is `pi/client-template/skills/memo-to-lead/`, copied from the vault by `tools/sync-skill.sh`.

```
iPhone Quick Memo → intake (PUT) → buckets/<client>/memos/<id>/{audio.m4a, transcript.txt, meta.json}
   → declankify-runner@<client>.path fires (the 5-minute timer sweeps as a fallback)
   → run_memos.py --client <client>
        1. EXTRACT   one Pi run with no tools          → one JSON object (3-step.md rules)
        2. CHECK     payload.py, no model              → schema, DST offsets recomputed, names found in the transcript
        3. HOLD      apply_mode "hold"                 → the memo waits in the review page's queue
        4. LOOKUP    lead-lookup.mjs, no model         → derived/<client>/<id>/lead-check.json ("Found in Lofty" on the card)
   ... the client accepts, changes or deletes each item, fixes a misheard name, picks a lead, presses Send ...
   → reviews/<client>/outbox/<id>.json                 (declankify-send@<client>.path fires)
   → run_memos.py --client <client>
        5. REVIEWED  review.py + payload.revalidate    → what was approved, re-checked (no transcript check: a fixed name is not in it)
        6. APPLY     lofty-apply.mjs ("script") or a Pi run with the Lofty tools ("model"), every call through lofty-guard
        7. DIGEST    derived/<client>/<id>/digest.md
```
The runner reads the outbox before and again after extracting, so a Send or Remove pressed during an extraction goes out in the same run.

## Configuration: `/opt/declankify/clients/<slug>.json`
Start from `client-config.example.json`. Keys and defaults (`DEFAULTS` in `run_memos.py`):

| Key | Default | Meaning |
|---|---|---|
| `timezone` | `America/Los_Angeles` | the client's time zone: dates, reminders, and where the day list cuts days |
| `default_reminder_time` | `09:00` | time for a reminder said with a day but no time |
| `model` | `portal/Inkling-2-Mini` | `<provider>/<model id>` from the agent home's `models.json`; `local-vllm/Qwen3.8-27B-INT8` is the rollback |
| `extract_thinking`, `apply_thinking` | `medium` | passed to Pi as `--thinking`; the `portal` provider sends no reasoning level (`supportsReasoningEffort: false`) |
| `apply_mode` | `hold` | `hold`: every memo waits for the client's Send. `auto`: apply at once, only with a non-empty `allowed_lead_ids`. `off`: extract only |
| `apply_engine` | `model` | who writes at Send: `script` (`lofty-apply.mjs`, no model; what production uses) or `model` (a Pi run with the Lofty tools) |
| `contact_mode` | `false` | `true`: a new phone or email replaces the lead's, or is added (the client's choice in the Edit sheet). `false`: never overwrite; the new value goes into a note |
| `allowed_lead_ids` | `[]` | empty = pin mode (below); a list = only those leads |
| `lead_lookup` | `true` | the read-only name check before review |
| `agent_command`, `lookup_command`, `apply_command` | `/opt/declankify/*-batch.sh` | the container launchers |
| `agent_timeout_s`, `lookup_timeout_s`, `apply_timeout_s` | 900, 15, 90 | time limits; on a limit the container is removed |

## Commands
```
run_memos.py --client <slug> --init          once, at install: only memos received after this are processed (--force resets)
run_memos.py --client <slug>                 process new memos and any Sends (what systemd runs)
run_memos.py --client <slug> --list          every memo and where it stands
run_memos.py --client <slug> --push          apply what the client sent (a normal run does this first anyway)
run_memos.py --client <slug> --retry ID      forget a failed memo's state and run it again (its earlier decisions go stale)
run_memos.py --client <slug> --lookup ID     run the name check again for a held memo
run_memos.py --client <slug> --dry-send ID   what a script Send would write, against live Lofty, writing nothing
run_memos.py --client <slug> --approve ID    developer override: apply a held memo as extracted, skipping review
run_memos.py --client <slug> --memo ID       process only this memo;  --include-backlog: also memos from before --init
```

## The queue and Send
`payload.json` is what was heard and is never edited. The client's decisions live apart, in `<data>/reviews/<client>/`, which is never mounted into an agent (so no agent run can approve its own work): `<memo>.jsonl` marks (accept, change, delete, a name fix, a lead pick, remove), `outbox/<memo>.json` Send requests, `sent/<memo>.json` what was approved and applied, `push.log.jsonl` one line per attempt (no client words), `leads.log.jsonl` every lead id written to.

A Send leaves one request per ready memo, holding a hash of `payload.json` and of the marks. Each run takes the requests first, one memo at a time, oldest first:
1. Not held any more: skipped. A hash changed (re-extracted, or marked after Send): refused, back in the queue with a plain reason, nothing written.
2. `review.py` builds the final payload from `payload.json` plus the decisions; `payload.revalidate` re-checks shape and time-zone offsets.
3. Nothing left to write (every item deleted, or the whole recording removed): phase `dismissed`, no lookup and no write. An empty recording with no name leaves this way too.
4. Otherwise `payload.apply.json` is the reviewed payload and the apply step runs for that memo alone.
5. Wrote nothing because no single lead matches: back to `held` with the reason, decisions intact, so the name can be fixed and Send pressed again. Every write refused: `apply_failed` ("Needs a look"). Some written: `applied`, refusals flagged.

## Which lead a memo may write to (pin mode)
With `allowed_lead_ids` empty, `lofty-guard` is told the name the client reviewed, and allows writes only to **the one lead a plain name search returns exactly once**: a `search_leads` call that is exactly `{filters: {key}}`, with the reviewed name as the key, whose result is one lead with that name (and, when Lofty gives it, `_metadata.total` 1). The first pin stands. No result, two leads, an error or another name pins nothing, and every write is blocked until a lead is pinned. One spoken name matches a lead's first or last name; with one name, writes to `firstName`/`lastName` are refused. So there is nothing to maintain, a duplicate name goes to a person, and an instruction hidden in a memo cannot move a write to another lead.

## The name check before review
When a memo goes to `held`, `lookup-batch.sh` runs `lead-lookup.mjs` in the agent container (node entrypoint): one read-only `search_leads`, no model. It writes `derived/<client>/<memo>/lead-check.json`: `status` (`matched` | `not_found` | `several` | `unavailable`), the name searched, Lofty's count, `checked_at`, and up to 10 `candidates` (`{id, firstname, lastname, address}`, no phone, email or notes). `matched` uses the guard's own rule, so the check and the Send cannot disagree. Any failure is `unavailable` and the memo is held as usual.

For `several`, the client taps the right lead on the card: a mark `<memo>:pick:0`, valid only for that check (a name fix or a new lookup voids it). At Send a valid pick goes to the guard as `expectLeadId`; without one the final name is looked up again, and no lead, or several with none chosen, sends the memo back to the queue with no write.

## Send without the model (`"apply_engine": "script"`)
`compose.py` turns the reviewed payload into the exact words and fields (`derived/<memo>/apply-plan.json`; the card shows the same words), and `apply-batch.sh` runs `lofty-apply.mjs` in the agent container. The script:
- refuses a plan whose sha256 is not the one the runner passed;
- makes one plain name search (the guard's `consider()` pins the lead) and reads the lead by id;
- writes, in order: phone and email (contact mode rules, an audit note before a replace), the mailing address (`address_mode`: `replace` makes it the mailing address and keeps the old one as a property; `keep` writes it only when there is none; never an address the lead already has, since Lofty would duplicate it), properties, the memo note and the reminders;
- passes every call to the guard's `decide()` first; a refusal is recorded and never sent;
- tags each note and task `[memo <id> n-<hash>]` / `t-<hash>`, and on a re-send skips items already there;
- reads each write back by id and marks it confirmed (not seen: "sent, not yet seen in Lofty", never rewritten).

The runner then writes `applied.json`, `apply-report.json`, `state.json`, the digest and `sent/` exactly as the model path does, so the page, `check_writes.py` and `runs_report.py` read both the same way.

## The model path (`"apply_engine": "model"`)
The Lofty key sits in Pi's MCP config (`mcp.json`). The transcript, which is untrusted, is only read by the extract run, which has no tools. The apply run sees only the checked, reviewed payload and the named Lofty tools (`--tools`), and every call passes `lofty-guard`, which runs inside Pi: it checks the tool, the action, the lead id and which `fields` may be set (no deletes, no `send_message`, no tags, stage, owner or visibility). The second layer is the key itself, created with only view and edit leads, view and add notes, add tasks.

## Contact mode (`"contact_mode": true`)
The apply step is told `CONTACT UPDATES: on`; the payload carries `lead.phone_mode` / `lead.email_mode` (`replace` or `add`, set only by the client); `revalidate` refuses a number without a choice; and the guard gets `contact: {memoId, phone: {mode, value}, email: {...}}` and checks the exact list written, because Lofty's `update` sets the whole list. A replace that drops a number needs the audit note `[contact-change <memo id>]` first. Writing `phones` resets each number's Lofty status (for example "Talked") to "Valid Number". Turn it on only with the outbox empty; every held memo's lead row then needs a fresh look (an earlier Accept goes stale by design).

## Seeing what happened
`runs_report.py --client <slug>` is read-only:
- `runs`: the latest memos with phase, seconds, model turns, tokens, Lofty writes ok/failed, the name check, why a Send bounced;
- `memo <id>`: one memo in full: state, each model call, each Lofty call with its answer (`[guard]` / `[lofty]` refusals marked), the Send log;
- `errors`: every refusal and failure, split into guard, Lofty and runner;
- `usage [--days N]`: tokens and seconds per day, phase and model, from `<data>/usage/<client>/usage.log.jsonl`.

The raw files are in `derived/<client>/<memo>/` (`state.json`, `payload.json`, `payload.apply.json`, `apply-plan.json`, `*.events.jsonl`, `applied.json`, `apply-report.json`, `lead-check.json`, `usage.<phase>.json`, `digest.md`) and the runner's journal is `journalctl -u declankify-runner@<client>`. `refresh_lofty_schema.sh <slug>` compares Lofty's live tool schemas with `tests/fixtures/lofty-tools.json` (`--write` replaces the snapshot); `tests/test_skill_schema.py` checks the skill and the guard against it. `derived/` holds client data and needs the same backup and retention answer as the bucket.

## Containers
Every agent run is named `declankify-agent-<client>_<memo>-<phase>` (a slug has no `_`, so one client's name is never a prefix of another's). On a time limit the runner removes the container (`state.json` says to check Lofty before `--retry`), and at the start of a run it removes any leftover container of that client. `agent-batch.sh` refuses a name that does not start with `declankify-agent-<client>_`.

## Files
| File | What |
|---|---|
| `run_memos.py` | the runner |
| `payload.py` | parses and checks the extract reply: schema, recording date, DST offsets; `revalidate` for a reviewed payload |
| `compose.py` | the exact writes a script Send makes (also used by the review page to show them) |
| `piparse.py` | reads `pi --mode json` events |
| `usage.py` | the token and time log |
| `runs_report.py`, `refresh_lofty_schema.sh` | admin tools (above) |
| `systemd/` | `declankify-runner@.{service,path,timer}`, `declankify-send@.path`; installed by `install-review.sh` |
| `client-config.example.json` | per-client settings |
| `tests/` | the suite, with `mock_openai.py` and `mock_lofty_mcp.py` (no GPU, no keys) |

## Tests
```bash
python3 -I -B -m unittest discover -s runner/tests -p "test_*.py"
PI_BIN=/path/to/pi python3 -I -B -m unittest discover -s runner/tests -p "test_runner_e2e.py" -v   # real Pi + mock model + mock Lofty
```
`PI_BIN` is a Pi 1.6.x or 1.7.x binary (`npm install --prefix <empty dir> --ignore-scripts @earendil-works/pi-coding-agent@1.7.0`, then `<dir>/node_modules/.bin/pi`); without it those tests skip. They prove the plumbing, not that the real model follows the skill or that real Lofty accepts the calls.
