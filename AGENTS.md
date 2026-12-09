# AGENTS.md: the map of this repo for an AI agent

Read this first, then only the files your task needs. `README.md` is the overview for people; this file says where things are, what must not move, and how to help someone install DeClankify.

## What this is
The server side of DeClankify: a spoken memo from an iPhone becomes reviewed changes in a client's Lofty CRM. The centre is the ICM skill folder `pi/client-template/skills/memo-to-lead/` (four markdown files). The model follows that folder; all the code exists to make its rules hold (`README.md`, "The folder is the workflow").

## Route by task
| Task | Read | Skip |
|---|---|---|
| Help someone install it | `README.md` "Install" (what you need first, then steps 1 to 9 in order), `shortcut/README.md` for the phone | the code |
| Change how memos are read or written to Lofty | `pi/client-template/skills/memo-to-lead/` first, then `runner/README.md` | `review/`, `intake/` |
| The pipeline, the queue, Send, client settings | `runner/README.md`, `runner/run_memos.py` | `intake/` |
| The review page or sign-in | `review/README.md` | `runner/` internals |
| Uploads, tokens | `intake/README.md` | `review/` |
| The Shortcut | `shortcut/README.md` | server code |
| Branches, deploys, the public repo | `BRANCHING.md` | |
| What the client is told about their data | `docs/SERVICE-OVERVIEW-CLIENT.md` | |

## Paths that must not move
A running server calls these by absolute path under `/opt/declankify/`. Renaming or moving any of them breaks live installs:
- `agent-batch.sh`, `lookup-batch.sh`, `apply-batch.sh`: started by `runner/run_memos.py` (its `DEFAULTS`), and `agent_command` in every `clients/<slug>.json`
- `agent.sh`, `pi-wrapper.sh`: `pi` on the server is a link to `pi-wrapper.sh`; bootstrap checks for `agent.sh`
- `bootstrap.sh`: the installer runs it from the unpacked folder
- `install-agent-home.sh`, `install-review.sh`: operators type these paths
- `runner/run_memos.py`, `runner/systemd/*`: the systemd units point at them
- `review/auth.py`, `runner/runs_report.py`: operators type these paths

`tools/` holds what never runs on the server (`create-lxc.sh`, `make-installer.sh`, `sync-skill.sh`, `publish-public.sh`); `tools/make-installer.sh` leaves the whole folder out of the installer.

## Rules that are shared between files
Change one and you must change the others, then run all four test suites:
- **The memo id rule** (8 to 64 of `[A-Za-z0-9_-]`, starting with a letter or digit): `intake/app/main.py`, `runner/run_memos.py`, `review/review.py`, `pi/client-template/lookup/lead-lookup.mjs`, and the characters only (not the length) in `lookup-batch.sh` and `apply-batch.sh`
- **The client slug rule** (lowercase letters, digits, `-`; not starting or ending with `-`): `bootstrap.sh`, `install-review.sh`, `install-agent-home.sh`, the `*-batch.sh` scripts, `agent.sh`
- **Container uids**: 10001 agent (Pi), 10002 intake, 10003 review page. In `compose.yml`, `bootstrap.sh`, `install-agent-home.sh`, `install-review.sh`, `review/auth.py`
- **The JSON a memo becomes**: `skills/memo-to-lead/2-map.md` and `3-step.md` describe it; `runner/payload.py` checks it; `runner/compose.py` and `apply/lofty-apply.mjs` write it; `runner/tests/test_skill_schema.py` ties the skill to Lofty's tool schemas (snapshot in `runner/tests/fixtures/lofty-tools.json`, refreshed by `runner/refresh_lofty_schema.sh`)
- **What may reach Lofty**: `extensions/lofty-guard.js` (no deletes, no messages, one lead only). Every write goes through it, from the model and from the script alike. Never weaken it to make a test pass.

## Tests
```bash
python3 -I -B -m unittest discover -s runner/tests -p "test_*.py"
python3 -I -B -m unittest discover -s review/tests -p "test_*.py"
node --test pi/client-template/tests/*.test.mjs
cd intake && python -m pytest -q          # in a venv from requirements-dev.txt
bash runner/tests/test_pi_wrapper.sh
```
Linux or macOS only (`fcntl`). On Windows run them in a Linux container, for example `docker run --rm -v "$PWD:/w:ro" -w /w python:3.12 ...`. Some tests skip without a real Pi binary, Docker or Playwright; a skip is not a failure, but say which ones skipped.

## Helping someone install it
- Walk `README.md` "Install" in order. Before step 1, go through "What you need first" with them and stop at anything missing: each row is something they must set up themselves (a Proxmox host, a model endpoint, a Lofty API key, a Tailscale tailnet with Funnel, a hostname and reverse proxy, a Mac for the Shortcut).
- Never ask for a key, token or password in chat. Tell them which file it goes in (`pi/agent-<slug>/models.json`, `mcp.json`, `.env`) and let them type it there.
- The upload token is shown once, on the server's terminal. If they lost it, rotate it (`bootstrap.sh --client <slug> --rotate-token`); there is no way to read it back.
- Run every `--dry-run` before the real command, and read the output with them.
- `tools/sync-skill.sh` and `tools/publish-public.sh` only work in the original author's notes. Anyone else skips them and edits the skill copy in `pi/client-template/skills/memo-to-lead/` directly.
- Nothing reaches Lofty until the client presses Send on the review page. Do not change `apply_mode` from `hold` unless they ask for it and understand that it removes the review step.

## This repo is public
- Never commit `.env`, tokens, API keys, anything under `pi/agent-*/`, real client names, real phone numbers, real hostnames or LAN addresses. Use `example-realty`, `EX-` memo ids, `555` phone numbers, `review.example.com` and the test lead Test Testerson.
- The author publishes only through `tools/publish-public.sh` (a deny-list check, then one clean commit). Do not `git push` directly; do not push branches or tags.
