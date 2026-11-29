# Handoff to Hermes: install and test the DeClankify stack

> **COMPLETED 2026-11-25** (Hermes runs `run_985550e848ca4e66b61632131c829a6a` + `run_5fd375927ddc4913a58dcb0a26bb1144`). First run stopped at step 5: CT110's `net0` had ip/gw swapped (`ip=192.168.1.1/24` = router's IP, `gw=192.168.1.110`), so the LXC had no egress/DNS and `apt-get update` hung. After Will approved the net0 fix + container stop/start, the install completed: both images built, intake healthy (internal-only), 37/37 tests in a Python 3.14.4 venv, LAN healthz `{"status":"ok"}` then reverted. Full report: final message of session `run_5fd375927ddc4913a58dcb0a26bb1144`. Body below kept as the original task record.

Written 2026-11-25 by Claude (Claude Code session). Read the whole file before running anything.

## Goal
Install the DeClankify stack in the new Ubuntu 26.04 LXC named `DeClankify`, run its tests, and report back what worked and what did not. The files were written and statically checked but have **never run on the real LXC**, so expect problems and report them rather than papering over them.

## Where things are
- This bundle: `/root/mindvault/30_Workflows/declankify-lxc/` (read `README.md` first).
- One-file installer (already built, 35 KB): `/root/mindvault/30_Workflows/declankify-lxc/dist/declankify-install.sh`. Rebuild with `./make-installer.sh` if you change anything in the bundle.
- Design: `/root/mindvault/projects/DeClankify/03_spec/client-storage-lxc.md` (background only; you do not need it to run the install).

## Do these in order
0. **Update 2026-11-25 (Will):** the LXC is CT110, now renamed `DeClankify`, and Will confirms its settings (features, cores, RAM, storage) are fine and must not be checked or changed. Skip the CT105 comparison entirely. Start CT110 if it is stopped; that is the only change to the container you may make.
1. **Reach CT110** (`pct exec 110` / `pct push 110` on the Proxmox host). Confirm `hostname` inside it prints `DeClankify`. If you cannot reach it, **stop and report**.
2. *(skipped, see 0)* If Docker fails to run a container in step 5, the installer prints its own diagnosis. Quote it in your report and **stop**; do not change LXC config without asking Will.
3. **Copy the installer in:** `dist/declankify-install.sh` to `/root/` inside the LXC.
4. **Dry run:** `bash /root/declankify-install.sh --dry-run`. Read the output. It changes nothing.
5. **Real install, no token:** `bash /root/declankify-install.sh --skip-token`. Use `--skip-token` because you have no interactive terminal and the token must never land in a log. Capture the output.
6. **Verify:** inside the LXC, `cd /opt/declankify && docker compose ps` (intake should be `healthy`), `docker compose --profile agents build agent-rosse-realty` result, and `docker image ls`.
7. **Tests:** pytest is not in the runtime image, so use a throwaway venv inside the LXC (or wherever Python 3.13 exists): `python3 -m venv /tmp/v && /tmp/v/bin/pip install -r /opt/declankify/intake/requirements.txt -r /opt/declankify/intake/requirements-dev.txt && cd /opt/declankify/intake && /tmp/v/bin/pytest -q`. Expect 37 passing. If the LXC's Python is too old, say so and report the count from whatever you used instead.
8. **Live intake check on the LAN only:** `cd /opt/declankify && LAN_IP=<the LXC's LAN IP> docker compose -f compose.yml -f compose.lan-test.yml up -d`, then `curl http://<LAN IP>:8000/healthz`. Then go back: `docker compose -f compose.yml up -d --remove-orphans`. Without a token only the health endpoint can be tested; that is fine.

## Do NOT
- Touch CT-108 (your own container) or any other container.
- Start the `ingress` profile, set `TS_AUTHKEY`, or touch Tailscale, Cloudflare, DNS or the Funnel.
- Change any Proxmox firewall rule or any LXC config without asking Will.
- Open `_secrets/`, any `*.env`, or `projects/kotoba-smpt-pass.txt`. Do not print `/opt/declankify/.env`.
- Print, store or send any upload token. Do not create one (Will does that in a terminal).
- Edit the files in `/root/mindvault/30_Workflows/declankify-lxc/` yourself. If a script is wrong, write down the exact fix in your report and let Claude apply it.
- Publish hostnames or the service inventory anywhere outside the vault.

## Report back (reply with exactly this)
1. LXC id, how you reached it, `features:` line for it and for CT105.
2. Result of each step above: pass / fail / skipped, with the error text for any failure (last ~30 lines).
3. `docker compose ps` output and the image list.
4. Test count (passed/failed).
5. Anything unexpected: package versions that differed, warnings, steps that were slow, anything in `bootstrap.sh` that looked wrong. Quote the output.
6. What you did **not** do or could not verify.

If something fails and the cause is not obvious in two attempts, stop and report instead of trying more fixes.
