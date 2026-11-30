# DeClankify

**Press once, say it, and get back to the people.** A real-estate agent presses his iPhone's Action Button and talks. A couple of minutes later the memo is waiting on his review page as cards (a note, a reminder with a real date, a property, a contact change), already matched to the lead in his CRM (Lofty). He accepts, edits or swipes away each card. Nothing reaches the CRM until he presses **Send**.

This repo is the build: the upload endpoint, the memo runner, the review page, the CRM guard, and the installer for the Proxmox LXC it all runs on. It has been live for one pilot client since 2026-11-28. Built for Lyceum Demo Day; the 5-minute Demo Day video is handed in with this repo.

## The Demo Day story
| | |
|---|---|
| **Who says yes** | My first client, a real-estate agent. He needed to work his leads in his CRM but hated more screen time. He already talked into voice memos all day; they never reached the CRM. |
| **What he'd pay** | $100 a month, his figure, once it does everything he wants. Several agents he knows want it too. |
| **The build running** | Live on a server I run, with the model on my own GPUs (no public AI company, nothing trained on his data). The video shows a real memo going from the phone to the CRM. |
| **The evidence** | Live Send of 2026-11-30, done by plain code (decision D17, no model): 3 memos, 10 writes, 0 failed, and every write matched a read of the CRM afterwards. An earlier live Send found two leads with the same name and refused to write until he picked one. Only the test lead (Test Testerson) was used. |
| **The ask** | Early access to the beta, free for the first two months; referral bonuses after version 1. |

## How one memo travels
```
iPhone   Action Button → Shortcut records and transcribes on the phone
intake/  upload over an encrypted tunnel, with a token that can only upload; one private folder per client
runner/  1. the model writes a draft list (JSON only, no tools), following the skill
         2. payload.py checks it with no model: schema, dates and time zones, names really in the transcript
         3. one read-only CRM search for the lead (D13), so the card says "Found in Lofty" or warns
review/  cards behind an email sign-in: accept, edit, delete, fix a misheard name, choose between two leads; Send
runner/  4. Send: plain code writes each approved item (D17), behind lofty-guard: no deletes, no messages,
            no lead except the one he approved; each write is read back
```

**The skill** is `pi/client-template/skills/memo-to-lead/` (`SKILL.md`, `2-map.md`, `3-step.md`, `lofty-mapping.md`). It started as the ICM folder from class; every mistake a test run made became a written rule. `sync-skill.sh` copies it byte for byte from the workspace, so the files I edit are the files in production.

**More detail:** `runner/README.md` (the pipeline and the queue), `review/README.md` (the page), `docs/SERVICE-GUIDE.md` (running it), `docs/*-plan.md` (how each feature was planned), `BRANCHING.md` (main = what is deployed, tagged `deployed-*`).

## Run the tests
```bash
python3 -I -B -m unittest discover -s runner/tests -p "test_*.py"   # some skip without a real Pi binary or Docker
python3 -I -B -m unittest discover -s review/tests -p "test_*.py"   # made-up data only
node --test pi/client-template/tests/*.test.mjs                     # guard, lookup and writer
cd intake && python -m pytest -q                                    # in a venv built from requirements-dev.txt
```
Last run on `main`, 2026-11-29 (macOS, Python 3.11): runner 242 tests OK (24 skipped), review 371 tests OK (1 skipped), Node 175 tests OK. The intake suite was not run that day.

---

# Install and operate: create the LXC, install Docker, run intake, build the Pi agent

<details>
<summary>First install on the real LXC (2026-11-25)</summary>

**Status: installed and tested on the real LXC, 2026-11-25.** The one-file installer ran end-to-end on CT110 (`DeClankify`, Ubuntu 26.04 LTS, unprivileged, `nesting=1`): Docker installed, both images built (`declankify/intake:0.1.0`, `declankify/pi:1.6.0`), intake container healthy on the internal network, 37/37 intake tests passing in a Python 3.14.4 venv, LAN-only healthz check passed and reverted to internal-only. Issue found and fixed during the run: CT110's `net0` had ip/gw swapped (the container was holding the router's IP `192.168.1.1`); corrected to `ip=192.168.1.110/24,gw=192.168.1.1` (Will-approved). Tailscale Funnel ingress deployed and publicly verified 2026-11-25 (`https://declankify.tail6bf09e.ts.net/healthz` → `ok` from the internet via the Funnel relay; node tagged `tag:declankify`; ACL containment per spec §6 — tag cannot initiate, only Will's identity reaches it). Not yet checked: the Pi `models.json` config, Debian 13. Caveat: `/srv/declankify` sits on the container rootfs, not an mp0 volume (installer warning; flagged to Will). Design lives in `projects/DeClankify/03_spec/client-storage-lxc.md`; this is the execution side.

</details>

## One-file install (the short way)
`make-installer.sh` packs this whole folder into **one file**, `dist/declankify-install.sh`. Copy that file into the LXC and run it:
```bash
bash /root/declankify-install.sh --dry-run     # unpacks to a temp folder, changes nothing, prints every step
bash /root/declankify-install.sh               # does everything: unpack, Docker, data layout, .env, tokens, build, start
```
It unpacks to `/opt/declankify` (an existing `.env` and `pi/agent-*` are kept), then runs `bootstrap.sh` with your arguments. Rebuild the file after editing anything in this folder: `./make-installer.sh`. Tested here: unpack matches the source tree exactly, `--dry-run` leaves nothing behind, a truncated copy is refused by checksum. **Not tested: the full run on a real Ubuntu 26.04 LXC.**
Two things stay manual by design: each client's Pi model key (`pi/agent-<slug>/models.json`) and Tailscale (`TS_AUTHKEY`, after the tailnet/ACL decision). **Tokens:** run the real install from an interactive terminal. The upload token is shown on that terminal only, at the very end, once; press Enter and the screen and its scrollback are cleared. With no terminal (an agent, a log) the installer refuses to mint and tells you so; pass `--skip-token` there and mint later from a terminal with `bash /opt/declankify/bootstrap.sh --rotate-token`.

**More clients later, from the same script:** `bash /root/declankify-install.sh --client acme` (repeat `--client` for several). Existing clients and their tokens are not touched. Each client gets its own bucket, `derived/` folder, agent home and upload token; all share one Pi image and one intake service. Run an agent for one client with `/opt/declankify/agent.sh <slug> ...`. For a server-side admin token (list/read/download/mark dispatched; never for the phone) add `--admin-token <slug>`.

## Goal
A Proxmox LXC named `DeClankify` (Ubuntu 26.04 LTS, unprivileged, 2 cores, 4 GB RAM, Docker inside, data volume at `/srv/declankify`) that runs:
- **intake** (default stack, always on): the FastAPI upload endpoint from spec section 5. It stores uploads per client under `/srv/declankify/buckets/<client>/memos/<memo_id>/` (Quick Memo) or `…/meetings/<memo_id>/` (Upload Meeting).
- **Pi agent** for Rosse Realty (`agents` profile, one-shot). It reads its own client's memos read-only and writes only to `derived/<client>/`.
- **Tailscale Funnel** (`ingress` profile), later. The stack runs without it.

| File | What it is |
|---|---|
| `create-lxc.sh` | Proxmox host: creates the CT (dry run unless `--apply`) |
| `bootstrap.sh` | inside the CT: installs Docker, data layout per client, `.env`, tokens, starts intake |
| `agent.sh` | runs the Pi agent once for ONE client (mounts only that client's folders) |
| `shortcut/BUILD-THE-SHORTCUT.md` | how to build the iPhone Shortcut once and share it as an iCloud link |
| `compose.yml` | default = intake; `--profile ingress` = Tailscale; `--profile agents` = Pi |
| `compose.lan-test.yml` | **testing only**: publishes intake on the LAN over plain HTTP |
| `intake/` | FastAPI app, Dockerfile (uid 10002), pinned requirements, tests |
| `Dockerfile.pi`, `pi/models.json.example` | Pi agent image (uid 10001) and its model config template |
| `lookup-batch.sh`, `pi/client-template/lookup/` | the Lofty name check (decision D13): one read-only `search_leads`, no model, before a memo reaches the review page. See `runner/README.md` |
| `runner/`, `agent-batch.sh` | the memo runner (a memo lands, Pi extracts, a program checks, Pi applies to Lofty), its systemd units and tests; `agent.sh` without a terminal. See `runner/README.md` |
| `pi/client-template/`, `install-agent-home.sh`, `sync-skill.sh` | what goes into each client's agent home: the memo skill, `lofty-guard`, model (API portal, vLLM for rollback) and Lofty config templates |
| `review/`, `Dockerfile.review`, `install-review.sh` | the client's review page (a queue, a Send button, a login), its container image (uid 10003) and the script that installs its server side. See `review/README.md` |
| `serve.json`, `serve-with-review.json`, `env.example`, `.dockerignore` | Funnel config (intake only: live), the same plus the review page on `:8443` (**not live**), `.env` template (no secrets), build-context excludes |

## Prerequisites (you decide or look up)
1. A free CT id: `pvesh get /cluster/nextid` on the Proxmox host. The script uses `192.168.1.<CTID>` as the address (house pattern); override with `IP_CIDR`.
2. The Ubuntu 26.04 template name: `pveam list local` (or `pveam available | grep ubuntu-26.04`, then `pveam download local <name>`). The script wants the full `storage:vztmpl/...` name. `--ostype` comes from the name (`ubuntu-*` gives `ubuntu`); set `CT_OSTYPE` to override. A Debian 13 template also works.
3. The Docker feature flags. The script defaults to `nesting=1,keyctl=1`. Compare with the container that already runs Docker: `pct config 105 | grep features`.
4. `DATA_GB` for the client-audio volume. 200 is a placeholder until spike S3 measures MB per minute.
5. A model key for the agent, and the model name it should call. Issuing a vLLM key may trigger a reload (the api-portal notes call that disruptive); ask first.

## Steps
1. **Host, dry run:** `CTID=<id> TEMPLATE=<template> ./create-lxc.sh`. Read the printed `pct create` line.
2. **Host, create:** same command with `--apply`. It creates the container stopped and refuses if the id exists.
3. **Host, copy files:** `pct start <id>`, then copy this whole folder (including `intake/`, `pi/`, `.dockerignore`) to `/opt/declankify/` in the CT. The script prints the `tar` + `pct push` commands. Never copy a `.env`.
4. **Inside the LXC, rehearse:** `bash /opt/declankify/bootstrap.sh --dry-run`. It prints every action and changes nothing. Like the real run, it refuses unless the hostname is `DeClankify` (`FORCE=1` overrides).
5. **Inside the LXC, install:** open a real terminal (`pct enter <id>`, or SSH) and run `bash /opt/declankify/bootstrap.sh`. It:
   - detects Ubuntu or Debian from `/etc/os-release` and installs the base tools;
   - removes unofficial Docker packages if present;
   - adds Docker's apt repo (`/etc/apt/sources.list.d/docker.sources`, deb822) and checks `apt-cache policy docker-ce`;
   - installs Docker CE and the compose and buildx plugins;
   - sets log rotation in `daemon.json`, merging into an existing file and never overwriting it;
   - runs `hello-world`. On failure it prints the error and a checklist to compare against CT105, then stops;
   - for each client (default `rosse-realty`): creates `buckets/<slug>` (owner 10002), `derived/<slug>` and `pi/agent-<slug>` (owner 10001);
   - creates `.env` (mode 600) if it is missing;
   - **mints one upload token per client** (the phone's token: it can only PUT a memo). Only its sha256 goes into `.env` as `UPLOAD_TOKEN_HASHES`; the plaintext is shown once on the terminal at the end (Enter clears the screen). An admin token (`ADMIN_TOKEN_HASHES`) is minted only with `--admin-token <slug>`;
   - runs `docker compose up -d --build --wait` and builds the Pi image.

   Flags:
   - `--no-start`: prepare everything but build and start nothing.
   - `--skip-token`: no token step.
   - `--rotate-token`: replace the listed clients' upload tokens (see below).
   - `--client <slug>`: add or keep a client; repeatable. Default `rosse-realty`.
   - `--admin-token <slug>`: also mint a server-side admin token for that client.

   Tokens are never printed to stdout or a log. If tokens must be minted and there is no terminal, the installer stops before changing anything.
6. **Test intake before Funnel exists (testing only, plain HTTP on the LAN):**
   ```sh
   cd /opt/declankify
   LAN_IP=192.168.1.<CTID> docker compose -f compose.yml -f compose.lan-test.yml up -d
   curl http://192.168.1.<CTID>:8000/healthz                       # {"status":"ok"}
   # from a LAN machine; TOKEN is the value bootstrap printed (do not paste it anywhere permanent)
   ID=$(uuidgen | tr A-Z a-z); SHA=$(openssl dgst -sha256 -r memo.m4a | cut -d' ' -f1)
   curl -X PUT -H "X-API-Key: $TOKEN" -H "X-Content-SHA256: $SHA" \
        -F audio=@memo.m4a --form-string transcript="test transcript" \
        http://192.168.1.<CTID>:8000/v1/buckets/rosse-realty/memos/$ID      # 201; same again = 200
   curl -H "X-API-Key: $TOKEN" http://192.168.1.<CTID>:8000/v1/buckets/rosse-realty/memos
   docker compose -f compose.yml up -d --remove-orphans             # back to internal-only
   ```
   API, all under `/v1/buckets/{bucket}/{kind}`, header `X-API-Key`. `{kind}` is `memos` (short actionable notes: Quick Memo) or `meetings` (conversation recordings: Upload Meeting); it is also the folder name, `buckets/<client>/<kind>/<memo_id>/`. Any other kind returns 404 (after auth). Each kind has its own ids, and `meta.json` records the kind. The list reply is `{"memos": [...]}` or `{"meetings": [...]}`.
   - `PUT /{memo_id}`: multipart with an `audio` file and a `transcript` file or text field. Optional `source`, `duration_s` and `title` (a human label such as the Voice Memos name; stored in `meta.json` only, 200 chars max, never used in a path). `memo_id` is a UUID, a ULID, or a plain id of 8-64 letters, digits, `-` or `_` starting with a letter or digit, such as `RR-20261125-0930-482913` (no dots, slashes or spaces; it names the folder).
   - `GET /`: list memos. Optional `?status=`.
   - `GET /{id}`: memo metadata.
   - `GET /{id}/audio`: the audio file.
   - `PATCH /{id}` with `{"status": "cleaned"}`: status moves forward only (received → transcribed → cleaned → dispatched). Repeating the current status returns 200; going backward returns 409.
   - `GET /healthz`: no auth.
   Re-uploading the same audio and transcript returns 200. A different upload under the same id returns 409. A wrong `X-Content-SHA256` (sha256 of the audio) returns 400. An upload over the size cap returns 413.
7. **Pi model config:** write `/opt/declankify/pi/agent-<slug>/models.json` from `pi/client-template/models.json.example` (endpoint, key, model name; it also sets the thinking levels vLLM accepts; `pi/models.json.example` is the older, simpler template), then `chmod 600` and `chown 10001:10001`. The key never goes in the vault, and never in `pi/models.json` inside this bundle (the installer would pack it). Smoke test with no client data: `/opt/declankify/agent.sh rosse-realty --no-approve -p "Reply with the word ready."`. The memo pipeline's own setup (skill, guard, Lofty key, runner) is in `runner/README.md`.
8. **Before real memos:** Pi can restrict its own tools: `--tools <allow-list>` or `--no-tools` (built-in and MCP tools; answered 2026-11-27 from Pi 1.6.0's docs and a mock-model test, spec §7). The runner passes them on every run, so no run has bash, write or edit. Memo transcripts are untrusted text, and Pi has no permission prompts, so the container limits stay as the second guard:
   - non-root;
   - read-only root filesystem;
   - all capabilities dropped and `no-new-privileges`;
   - client folder mounted read-only, with only `/out` writable;
   - a CT firewall that allows only the model host and Lofty.
10. **The review page (added 2026-11-28, decisions D8 and D10).** Unpack the installer (`bash declankify-install.sh --extract-only`, which keeps `.env` and `pi/agent-*`), then `bash /opt/declankify/install-review.sh <slug> --public-host declankify.<tailnet>.ts.net`: it makes `reviews/<slug>/outbox` (owned by uid 10003), installs the runner's systemd units including `declankify-send@` (fires on a Send), records `REVIEW_CLIENT`, `REVIEW_PUBLIC_HOSTS` and `REVIEW_COOKIE_SECURE` in `.env`, and builds the `review` image. It starts the page only once a user exists: `python3 -I /opt/declankify/review/auth.py --client <slug> add NAME --generate --out /root/NAME-login.txt` (the password goes into that private file, never to the screen), then run the script again. The page listens on the internal network only. **It is not reachable from the internet until you switch on its Funnel route** (below).
    - **Public address, chosen route (Cloudflare, D10): `declankify.willit.live`.** Publishing is done with the scripts on CT104, not by hand: `generate-traefik-config.sh NAME FQDN BACKEND` writes `/etc/traefik/dynamic/NAME.yml`, and `traefik-dns.py` (cron, every 2 minutes) creates a proxied Cloudflare CNAME to the tunnel for any `Host()` rule that has none; the tunnel already sends `*.willit.live` to Traefik on CT104. So **writing the route file is what makes the name public**: put the Cloudflare Access policy (Allow: just the two emails) in place first. **Published by Will on 2026-11-28, with the Access policy in front; the page verifies Access's signed token and no longer asks for a password (D10).** Steps: (1) on CT110, `bash install-review.sh <slug> --public-host declankify.willit.live --publish <this LXC's LAN address>:8080 --access-team <team> --access-aud <the application's AUD tag> --access-email <one allowed address> [--access-email <another>]` (done 2026-11-28; all three Access flags or none); (2) Cloudflare Zero Trust, Access, Applications, Self-hosted, `declankify.willit.live`, Allow policy (the AUD tag is on the application's Overview page); (3) `pve exec 104 -- bash /opt/scripts/generate-traefik-config.sh declankify declankify.willit.live http://192.168.1.110:8080`; (4) wait for the cron, or `pve exec 104 -- python3 /opt/scripts/traefik-dns.py`; (5) open it: the Access prompt, then straight to the queue (no second sign-in; the page's own password login is only for a request without a good Access token, i.e. from the LAN). Undo: delete `/etc/traefik/dynamic/declankify.yml` and the CNAME in Cloudflare (the script never deletes records). Logins are email addresses; move an old login with `python3 -I review/auth.py --client <slug> rename OLD NEW`.
    - **The other route, Tailscale Funnel on `:8443` (not live, not chosen).** Funnel allows ports 443, 8443 and 10000 (checked on CT110). `cp serve.json serve.json.bak; cp serve-with-review.json serve.json; docker compose up -d --force-recreate tailscale` (restarts the Tailscale container: the intake address is gone for a few seconds). First check that the page does not answer 421 "wrong host" (what Tailscale forwards as Host there has not been seen; if it rewrites it, add that name to `REVIEW_PUBLIC_HOSTS`). Undo: put `serve.json.bak` back and recreate the container.
    - `declankify.com` cannot be shown without owning it, and a CNAME to the `ts.net` name fails TLS; see D10.
9. **Ingress, later** (after the tailnet/ACL decision, spec section 6):
   1. Put `TS_AUTHKEY` in `.env`.
   2. Uncomment `--advertise-tags` in `compose.yml` if the node joins the main tailnet.
   3. Run `docker compose --profile ingress up -d`.

   The node name is `declankify` and must never contain a client name, because it is published in certificate-transparency logs.

**Rotate a token:** `bash /opt/declankify/bootstrap.sh --client <slug> --rotate-token` in a real terminal (`--admin-token <slug>` as well to rotate the admin one). It shows the new token once, replaces only that client's hash in `.env`, and recreates intake. The old token stops working at that point. Update the Shortcut. To revoke a token without issuing a new one, delete its `bucket:hash` entry from `UPLOAD_TOKEN_HASHES` / `ADMIN_TOKEN_HASHES` in `.env`, then run `docker compose up -d`. The old single-token name `BUCKET_TOKEN_HASHES` must stay empty: intake refuses to start if it has a value.

## How to tell it worked
- `pct config <id>` shows 4096 MB, `ostype: ubuntu`, the `features` line you chose, and `mp0` at `/srv/declankify`.
- `docker --version` and `docker compose version` work inside the LXC, and bootstrap's `hello-world` step passed.
- `docker compose ps` shows `intake` as `healthy`. `docker compose exec intake python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/healthz').read())"` prints `{"status":"ok"}`.
- `grep -c UPLOAD_TOKEN_HASHES /opt/declankify/.env` shows the line exists (don't print its value in shared logs), it holds `rosse-realty:<64 hex>`, and the plaintext token is nowhere on disk.
- Step 6: the upload returns 201, then 200 on repeat. The files appear under `/srv/declankify/buckets/rosse-realty/memos/<id>/` as `0644`, owned by 10002.
- `docker image ls` shows `declankify/intake:0.1.0` and `declankify/pi:1.7.0`. Step 7 prints a reply from the local model.
- `touch /in/x` inside the agent container fails (read-only), and `touch /out/x` works.

## Not done here
- Tailscale Funnel enablement, the tailnet/ACL choice, the Proxmox firewall rules.
- The Lofty MCP wiring and the runner that starts an agent per memo: **drafted 2026-11-27** (`runner/`, `pi/client-template/`, `agent-batch.sh`, `install-agent-home.sh`; decision D7). Tested offline with real Pi 1.6.0 and mocks. On CT110, Pi to vLLM is verified (real key, one-line prompt, 2026-11-27); the Lofty connection and the runner have not been run there. Lofty API keys take per-resource permissions at creation (view/add/edit/del/run), so create the key narrow; `lofty-guard` is the second layer. Steps and what is verified: `runner/README.md`.
- Backups and retention (spec section 8). Do not accept real client audio before backups are answered.
- What `X-Forwarded-For` holds behind Funnel (spike S1b). Intake rate-limits per token and on failed auth only, never per IP.
- `tailscale/tailscale` healthcheck variables (`TS_ENABLE_HEALTH_CHECK`, `TS_LOCAL_ADDR_PORT`) are taken from Tailscale's docs as remembered. They have not been run.

## Update later
- **Pi:** bump `PI_VERSION` in `.env`, then run `docker compose --profile agents build agent`. Check `npm view @earendil-works/pi-coding-agent version` first. Pi releases roughly weekly; do not float. Before bumping, install the new version into an empty folder and run `runner/tests/test_runner_e2e.py` with `PI_BIN` pointing at it (13 tests: the guard, the tool list, the thinking level and the token tracking against a real Pi). 1.7.0 passed that on 2026-11-29; keep the previous image (`declankify/pi:<old>`) so a rollback is one line in `.env`.
- **Tailscale:** bump `TAILSCALE_VERSION` in `.env`, then run `docker compose --profile ingress up -d`.
- **Intake:**
  1. Edit the code.
  2. Re-pin `intake/requirements.txt` from a fresh venv's `pip freeze`.
  3. Run the tests: `cd intake && python -m pytest -q`, in a venv built from `requirements-dev.txt`.
  4. Bump `INTAKE_VERSION`.
  5. Run `docker compose up -d --build`.
