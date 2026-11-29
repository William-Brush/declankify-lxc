# Handoff 2 to Hermes: update the DeClankify install on CT110 (two-token + multi-client change)

Written 2026-11-25 by Claude. Read all of it first. CT110 (`DeClankify`) already runs the first version; Will approved re-running the installer to update it. Nothing here needs LXC or Proxmox config changes.

## What changed in the bundle
- Intake now has two token scopes: `UPLOAD_TOKEN_HASHES` (PUT only, the phone) and `ADMIN_TOKEN_HASHES` (list/read/audio/PATCH). The old `BUCKET_TOKEN_HASHES` must be empty or intake refuses to start.
- One generic `agent` compose service run through `agent.sh <slug>` instead of `agent-rosse-realty`.
- `bootstrap.sh`: `--client` (repeatable), `--admin-token`, tokens shown on /dev/tty only. With no terminal it REFUSES to mint, so you must pass `--skip-token`.
- New installer file: `/root/mindvault/30_Workflows/declankify-lxc/dist/declankify-install.sh` (44079 bytes). Check its sha256 matches on both sides after copying.

## Do these in order
1. Reach CT110 as before (`pve exec 110 ...` / `pve push 110 ...`). Do not change CT config.
2. Copy the new installer to `/root/` in the LXC; verify the sha256 is identical to the source.
3. `bash /root/declankify-install.sh --dry-run` and read it.
4. `bash /root/declankify-install.sh --skip-token`. It overwrites bundle files in `/opt/declankify`, keeps `.env` and `pi/agent-*`, rebuilds and recreates intake. Capture the output.
5. Verify: `docker compose ps` (intake healthy), `docker image ls | grep declankify`, health check inside the container, `grep -c '^UPLOAD_TOKEN_HASHES=' .env` and `grep -c '^ADMIN_TOKEN_HASHES=' .env` (counts only; do NOT print .env), `ls -ld /srv/declankify/buckets/* /srv/declankify/derived/* /opt/declankify/pi/agent-*`.
6. Tests: throwaway venv as before, from `/opt/declankify/intake`. Expect **43 passed**.
7. Agent wrapper (reads no client data): `/opt/declankify/agent.sh rosse-realty --help`. Quote the output. In particular report whether Pi has an option to restrict its built-in tools (bash/write/edit); that answers README step 8. Also run `/opt/declankify/agent.sh does-not-exist --help` and report that it fails cleanly with the "missing ... is it a client" message.
8. Multi-client dry run only: `bash /root/declankify-install.sh --dry-run --client acme --admin-token acme` and confirm it lists acme's folders and both tokens as "would mint". Do not run it for real.

## Do NOT
- Touch CT-108 or other containers, Tailscale/Funnel/`TS_AUTHKEY`, firewall, or LXC/Proxmox config.
- Mint, print or store any token, and never print `.env` or open `_secrets/`.
- Edit files in the declankify-lxc folder; write exact fixes in your report instead.
- Start `compose.lan-test.yml`, and do not publish any port.
If a step fails and the cause is not obvious after two attempts, stop and report.

## Report back
1. Result of each step (pass/fail, error text of failures).
2. `docker compose ps`, image list, test count.
3. Step 7 output (Pi `--help` tool-restriction answer, wrapper failure message).
4. Anything unexpected, quoted. 5. What you did not do or verify.
