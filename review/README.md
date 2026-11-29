# Review: the queue, the review page, and what a decision means

Written 2026-11-27, rewritten 2026-11-28 for decision D8 (`projects/DeClankify/_shared/decisions.md`). Part of the feedback portion (`projects/DeClankify/NEXT-STEPS.md`, "MAIN GOAL").

**The workflow (Will, 2026-11-28):** Andy records a memo from the Shortcut → the memo with its transcript is sent to DeClankify → the payload is **held** and appended to the review list in the DeClankify UI → the client goes into the UI, sees the queued payloads, and **accepts, changes or deletes** each one → the client **presses Send** at any time in the day → he can see what was sent, by date. Nothing reaches Lofty before Send, so a name the transcription heard wrong never gets there.

**Label (2026-11-28, the owner's words):** on the page, the Send button now reads **"Run queued changes now"**. It is the same action: it posts to `/send`, `do_send` and its messages are unchanged, and "Send" in D8 and in this file means that button.

**State (2026-11-28):** built, tested, and **deployed on CT110, redesigned page live since 2026-11-28 22:43, reachable at https://declankify.willit.live behind Cloudflare Access**: the core (`review.py`), the page (`web.py`), the login (`auth.py`) and the runner side (`../runner/run_memos.py --push`). 347 review tests on made-up data (54 of them in a real Chromium; the login, the Access check and the page each have their own), 83 runner tests, 11 end-to-end tests on real Pi 1.6.0 with a mock model and a mock Lofty, 41 guard tests. On CT110 itself the same suites pass, and a synthetic memo about the test lead went through the real chain (held; the misspelled name sent back to the queue; the name fixed; Send; the right lead written), and a second one through the page's login, queue and Send. The page runs in a `review` container on CT110 (LAN port 8080, where only a valid Access token signs anyone in); the public address goes through Cloudflare Access (D10).

```
runner → derived/<client>/<memo>/{state,payload,payload.apply,applied,apply-report}.json    held memo: payload.json = as heard, never edited
         buckets/<client>/memos/<memo>/meta.json                                            received_at
page / review.py → reviews/<client>/<memo>.jsonl      the client's marks (append-only, latest per row wins)
page / review.py → reviews/<client>/outbox/<memo>.json   a Send: memo id + hash of payload.json + hash of the marks
runner --push    → reads both, builds the reviewed payload, applies it, writes reviews/<client>/sent/<memo>.json and push.log.jsonl
```

`reviews/` is deliberately **not** under `derived/`: the agent container mounts `derived/<client>/` writable as `/out`, so a mark kept there could be rewritten by an agent run (an agent approving its own work). Nothing mounts `reviews/` into an agent.

## Run it

```bash
cd /root/mindvault/30_Workflows/declankify-lxc
python3 -I -B -m unittest discover -s review/tests -p "test_*.py"             # made-up data only (see "The page" for the count)
python3 -I review/tests/demo_data.py /tmp/demo                                 # the sample: only the test lead, two recordings in the queue
python3 -I -B review/web.py --client demo --data-dir /tmp/demo --home-dir /tmp/demo --port 8080   # the page (loopback only; pick a free port)
python3 -I review/review.py --client demo --data-dir /tmp/demo --home-dir /tmp/demo queue
python3 -I review/review.py --client demo --data-dir /tmp/demo --home-dir /tmp/demo mark DEMO-20261128-0930-100006:name:0 change --set firstname=Test --set lastname=Testerson
python3 -I review/review.py --client demo --data-dir /tmp/demo --home-dir /tmp/demo send      # what the page's Send does: leaves requests, writes nothing else
python3 -I review/review.py --client demo --data-dir /tmp/demo --home-dir /tmp/demo day --day 2026-11-27   # the sent list as markdown
```

On CT110 the defaults (`/srv/declankify`, `/opt/declankify`) apply. `reviews/<client>/outbox/` must exist and be writable by whoever runs the page and the runner (`bootstrap.sh` now creates it, root-owned). Nothing here has run against real memos.

## The rules it follows

**The queue**
- **A held memo is a card in the queue**, oldest recording first. Each item (lead details, each property, the note, each reminder) can be **accepted, changed or removed**; a change is checked (only the fields a client may edit, numbers must be numbers, a reminder time goes through the runner's own `fix_timedueby` so the offset is right). Each mark stores the item's old value and the new one.
- **A memo is ready** when every item has a decision and it has a first name. A memo with an item still undecided stays in the queue; Send never takes it. A memo with nothing in it ("Nothing to add") is ready and is cleared by Send.
- **The lead's name has its own fix** (`<memo>:name:0`, a "Wrong name?" control on the card). The corrected name is **not** checked against the transcript: it is, by design, not in it. It is labelled "Changed from …" with Undo.
- **A fixed name leaves the old spelling inside other items** (reminder titles are built from the name; the note and the pasted message may contain it). Any item still containing the old spelling goes back to *unreviewed* with a plain flag ("Still says …. Is that right?") unless it was looked at **after** the fix. The blanket "All of this looks right" skips such items; each needs its own "That's fine" or a fix. Undoing the name fix brings the earlier decisions back.
- **A mark is tied to its item's content, not only its id.** `--retry` re-extracts and rewrites `payload.json`, so `reminder:0` can become a different reminder; a mark whose old value no longer matches is shown as stale ("This changed since you last looked") and is never inherited by another item. A name fix is likewise ignored if the memo was re-extracted with a different heard name.
- **A held memo ignores `applied.json`**: if an earlier Send wrote nothing, its old call list must not make items read as "refused".

**Send**
- `review.py send` (the page's button) writes one request per ready memo: `{memo_id, payload_sha, marks_sha, queued_at}`, whole-or-nothing (temp file then rename). A memo with a request waiting is read-only ("On its way to Lofty…") and is never queued twice. Nothing else is written, and nothing here has a Lofty or network client.
- **`Store.final_payload` is the one place that decides what is sent** (`payload.json` + the decisions: deleted items dropped, changed ones replaced, name fixed). The runner calls it too, instead of trusting anything the page wrote; it also refuses if either hash changed since Send. `payload.json` is never edited.
- What the runner does with a request, and the three outcomes (applied; back to the queue because nothing was written; "Needs a look" because every write was refused): `../runner/README.md`, "The queue and Send".

**After a memo has gone to Lofty**
- Its items are a **record**, read from `payload.apply.json` (what was applied), with its spent marks hidden once `reviews/<client>/sent/<memo>.json` exists. They cannot be changed from the page ("That one has already gone to Lofty. Change it in Lofty."): delete and change on something already in Lofty need write-back, decision D9 (deferred; with the queue, nothing wrong should get in).
- **Days are cut in the client's time zone** (`timezone` in the client config), never UTC. **Time done** = `state.json` `updated_at` when `phase` is `applied`; the runner does not stamp individual calls, so every item of one memo shares its time. A memo that was run again and wrote nothing is labelled, because its original time is gone.
- **Group by Lofty lead id** (`apply-report.json`), not by the name as heard. A memo with no lead id joins the group of the same name, else groups by name. The markdown day list shows other spellings ("also heard as").
- **A row's id** is `<memo_id>:<kind>:<index>` (kind: lead, property, note, reminder). Lofty calls are matched to rows by what the call says (street address, due time), then in order. A mailing-address call belongs to the lead's row. `DigestAgreement` in the tests checks these rows against the runner's own `write_digest`.

## Checking what actually reached Lofty (`check_writes.py`)

Read-only, for CT110: `python3 -I -B /opt/declankify/review/check_writes.py --client rosse-realty`. A payload's name says what was extracted; what reached Lofty is the successful write calls in each memo's `applied.json` (the `.rerun-backup-*` folders too). It lists the lead ids each memo wrote to and flags any id not in `allowed_lead_ids`, or a write with no lead id. Output is safe to paste: the test lead by name, anyone else as `OTHER NAME`, no notes, numbers or transcripts. It reads this server's run files only; it does not look inside Lofty.

## Sample data (read this before showing anyone a screenshot)

Everything the tests, the sample page and the sample day list show is **made up**, and is built to be impossible to mistake for the real client's data:
- It uses the client slug **`demo`** and memo ids **`DEMO-...`**, never `rosse-realty` or `RR-...`. The page and the markdown day list open with **"Sample data, made up for testing. Nothing here came from Lofty."** whenever the client is `demo`.
- **The sample (`build_demo`) shows only the test lead, Test Testerson**, in the states the real CT110 memos were in (a clean memo, a refused note, a memo run a second time, one that failed) and two recordings in the queue. One queued recording is the **same test lead heard wrong ("Test Testerston")**: it exists to show the name fix. Nobody else appears.
- **The test fixtures (`build`) use placeholder leads ("Lead One", "Lead Two", "Lead Three") and addresses ("100 Sample Road")**, because grouping and ordering tests need more than one. They exist only in temporary folders during a test run.
- **Both builders refuse a folder that already has files in it, and refuse `/srv/declankify` and `/opt/declankify` outright**, so made-up records can never land in the real client's config, bucket or derived folders (tested).
- `lofty-guard` pins each run to the one lead its name search finds (no list; see `../runner/README.md`). The skill's own worked examples in `memo-to-json-flow/` (with other invented names) were there before this folder, and are Will's to keep or change.

## The page (`web.py`)

Simplified on purpose (Will: the first day list was "really busy and would be very difficult to read as a normal person"): one narrow column built for a phone, one card per recording, one plain sentence per item with a kind chip (Contact, Property, Note, Reminder). No memo or row ids, no phases, no lead ids, no error codes (a refused item just says "Didn't save to Lofty"), and none of the runner's `[check]` lines (the model's own doubts stay, as "Worth a look"). Those remain in the markdown day list (`review.py day`). Nothing needs JavaScript; `static/app.js` only makes it quicker (below).

- **Top: "Waiting to send"** (or "Nothing waiting"), "Nothing goes to Lofty until you run it.", a ring "3 of 7 items looked at", and chips (recordings, ready, on the way). Then the queue cards, each with: the name and when it was recorded; "Wrong name?"; the items, each with **Accept / Edit / Cancel** and, once decided, "Will be sent" / "Edited · will be sent" / "Won't be sent" with **Undo**; the model's doubts ("Worth a look"); one big button "All of this looks right" (or "The rest looks right" when something is set aside).
- **One Run bar**, "Run queued changes now", always at the bottom of the queue (details in "The page: how it looks and behaves"). After a Run a banner says what was queued. A memo that came back with nothing written shows why, in plain words, on its card.
- **"Needs a look"** for a memo that failed (extract or apply).
- **"Sent to Lofty"**, below: read-only, one card per lead for one day, with arrows between days that have anything and a **date picker** ("Show another day"). Opens on the latest day with something sent, not on today (today may be empty).
- **"All of this looks right" posts exactly the items on screen**, each with a fingerprint of what was shown. The server skips an item that is already decided, already sent, changed since (a re-extract), or flagged for the old spelling of a fixed name, so a memo that changes between page load and tap is never accepted unseen.
- **A fingerprint covers what the person saw: the item's words and its state** (its decision, an edited version, the "Still says …" re-check, the stale flag). A post from a page rendered before any of that changed is refused ("That item just changed. Please look at it again."): a stale second tab cannot overwrite another tab's decision, and a stale Accept made after a name fix cannot count as "looked at after the fix" (which could have shipped the old spelling). Found by QA, 2026-11-28; `StaleTabs` in `tests/test_web.py`.
- **Times** are the client's zone, never the server's; the reminder picker is filled from the stored wall-clock string, with no conversion.
- **Safety, because it lists client names and Send is a path to production Lofty:** a login (below); binds to loopback only unless `REVIEW_ALLOW_BIND` is set **and** a login is configured (the container sets both: it listens on the private container network only); an exact Host allow-list (`--public-host` / `REVIEW_PUBLIC_HOSTS`, plus loopback) so another name is refused (DNS rebinding); a POST must carry the session's form token and a same-site `Origin`, and `Sec-Fetch-Site: cross-site` is refused; escapes everything; CSP `default-src 'none'` with only this origin's own script, style, fetch, images and manifest (below); no access log. The page never writes to Lofty and never starts the runner.
- **Found only in a real browser:** with `Referrer-Policy: no-referrer`, browsers send `Origin: null` on a form post and the cross-site check refused every tap. It is `same-origin` now, and a test pins it.
- Phone checks at 360, 390 and 1024px (Playwright, below): no sideways scroll, every control at least 44px, inputs 16px (iOS does not zoom).

### The page: how it looks and behaves (redesign, 2026-11-28)

Markup in `web.py` (`render_*`), look in `static/app.css`, behaviour in `static/app.js`. No framework, no build step, no web fonts, icons are inline SVG.

- **The three actions** on every undecided item, always visible, real buttons: **Accept** (it will be sent as it is), **Edit** (change it; your version is sent), **Cancel** (it will not be sent). Each is the existing `/mark` form (`accept`, `fix`, `remove`), with the item's fingerprint. A decided item shows what will happen and its own **Undo**. An item with the old spelling after a name fix says "Still says “X”. Is that right?" and its Accept reads **"That's fine"**. "All of this looks right" still posts exactly the items on screen (`/accept`); each item keeps its own Undo (there is no single Undo for the batch).
- **Swipe** is a shortcut for the same buttons: right = Accept, left = Cancel (Pointer Events; a short drag springs back; vertical scrolling stays native). Only undecided items in an open recording can be swiped: never a recording on its way, the history, "Needs a look" or the name.
- **Edit** opens a bottom sheet (`<dialog>`; its button is "Close", never "Cancel") holding the same server-rendered form; on a laptop it is a centred dialog.
- **The Run bar** ("Run queued changes now", posts `/send`). Readiness stays per recording (every item decided and a first name). States from the server: *none* (locked look, still a real button, `aria-disabled`, says why: "Look at 6 more items to unlock"; a press explains, nothing is sent), *some* ("1 recording ready · 4 items still to look at"), *all* (glows, "All 3 recordings ready · 6 changes") and *queued* (only "on its way" left). When everything is decided it glows and **waits**: nothing is ever sent without the press. After a Run the redirect carries `&sent=N&changes=M`; the page echoes them (only as small integers) as `data-sent` / `data-changes` on the info banner, which is what starts the celebration (confetti; none with `prefers-reduced-motion`).
- **With JavaScript** the same forms are posted with `fetch` (same fields, `_csrf` included), the 303 is followed, and only the changed parts (`#banners`, `#progress`, `#runbar`, the one card, or the whole queue after a Run) are swapped in from the returned page; app.js never decides readiness or anything else itself. If the answer is not a normal page from this origin (form expired, signed out, Cloudflare Access expired), it submits the form natively so the browser shows the real page. **Without JavaScript** every action is a plain form post and Edit opens inline under the item.
- **CSP** on every response: `default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'; manifest-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`. So there is no `<style>`, no `style=""` and no inline script anywhere (tested); app.js sets styles only through the CSSOM.
- **Static files:** `/app.css` and `/app.js` are public, like the icons and the manifest (nothing private in them, and the login page needs the CSS before anyone is signed in). They are read once at start and linked as `?v=<hash of the contents>`: the versioned URL is sent `Cache-Control: public, max-age=31536000, immutable`, any other form `no-cache`; pages stay `no-store`. The script tag has `data-cfasync="false"` so Cloudflare's Rocket Loader leaves it alone. `Dockerfile.review` already copies `review/static/`, so the image needs no change.
- **Look at it on made-up data** (the real handler, CSP and static files; only the test lead, Test Testerson; loopback, no sign-in):
  `python3 -I -B review/tests/ui_sample.py --port 8765 [--scene base|some|all|recheck|queued|empty]`, then open `http://127.0.0.1:8765/`.
- **Browser check** (needs Playwright with Chromium; a dev tool, not part of the suite): `python3 -I -B review/tests/ui_check.py all --out /tmp/ui-shots`. It takes the design's screenshots at 390×844 (light and dark), 360 and 1024, no-JS and the login, swipes with real touch events, uses the sheet, the name fix, Run and the celebration, and fails on any CSP violation, page error or console error, any sideways scroll or any tap target under 44px. Not checked: Safari/WebKit (not installed here); try it on a real iPhone before relying on sticky-in-`#queue`, `<dialog>`, `color-mix()` and `overflow-x: clip` (Safari 16.2+).
- Tests: `tests/test_page.py` (headers, static files, the markup contract app.js relies on, the Run bar states) and `tests/test_ui_browser.py` (independent QA in Chromium: layout, contrast in both themes, no-JS, swipes, the sheet, two-tab conflicts, hung and failed requests, XSS, accessibility; skips itself when Playwright or Chromium is missing, as on CT110).
- After "All of this looks right" the redirect carries `&accepted=N` (rendered as `data-accepted` on `#banners`), so the toast says how many the server really accepted. app.js queues requests per recording (a stalled one never holds up another card; Run waits for all), gives up on fetch after 10 s and posts natively, and says "Still sending…" after 2.5 s.

## Sign-in through Cloudflare Access (`access.py`, decision D10)

With Cloudflare Access in front (it is, on `declankify.willit.live`), people sign in there and never see the page's own login. Cloudflare adds a signed token (`Cf-Access-Jwt-Assertion`) to every request it forwards; `access.py` checks it (standard library only: RS256 against the keys at `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`, `iss`, this application's AUD tag, expiry, and the `email` on a configured list) and signs the request in as that email. Marks and Sends are recorded under it; Log out is a link to Cloudflare's own logout. A request without a good token (anyone on the home network, where Cloudflare is not in the path) gets the password login below. A bare `Cf-Access-Authenticated-User-Email` header is never trusted. Turn it on with all three of `REVIEW_ACCESS_TEAM`, `REVIEW_ACCESS_AUD` and `REVIEW_ACCESS_EMAILS` in `.env` (or `install-review.sh --access-team T --access-aud TAG --access-email E ...`); half a setting stops the page from starting. Tests: `tests/test_access.py` (a throwaway key in `tests/access_testkey.py`, one test checks our RSA code against `openssl`'s signature). Limits, and what was checked live: D10.

## The password login (`auth.py`, decision D10)

Passwords: scrypt (n=2**14, r=8, p=1) with a per-user salt, 12 characters or more, compared in constant time; an unknown user costs the same work as a wrong password. A session is an HMAC-signed cookie (`session.key`, random, kept beside the users file): user, issued-at, expiry, a per-user epoch and a form token. HttpOnly, SameSite=Lax, and Secure with the `__Host-` name when `REVIEW_COOKIE_SECURE=1` (set from config, not guessed: Funnel ends TLS before the page). 30 days idle (the cookie slides forward at most once a day), 90 days at most from the login. A password change or `logout-all` ends every session of that user at once; Log out clears one device only (the token is stateless). Lockout: 5 wrong passwords lock that name for 15 minutes, and more than 30 a minute pause all logins for the rest of that minute (in memory, so a restart clears it; not per IP, because what Funnel puts in `X-Forwarded-For` is not known: spike S1b). Every sign-in event goes to `reviews/<client>/auth.log.jsonl` (name and result, never a password or cookie).

```bash
# A login is an EMAIL ADDRESS (the same one the client uses for Cloudflare Access), stored lower-cased and not case sensitive.
python3 -I review/auth.py --auth-dir /opt/declankify/review-auth --client rosse-realty add andy@example.com --generate --out /root/andy-login.txt   # a random password into a 0600 file; nothing secret is printed
python3 -I review/auth.py --auth-dir ... --client rosse-realty add andy@example.com   # asks for a password (needs a terminal); a password is never taken from the command line
python3 -I review/auth.py ... passwd EMAIL | remove EMAIL | list | logout-all EMAIL
python3 -I review/auth.py ... rename OLD NEW      # keeps the password, ends the old name's sessions
```

Not done: a second factor (TOTP or a passkey), a password reset by email, per-device sessions. The lockout lets someone who knows a name stop that person signing in for 15 minutes at a time; it cannot let them in. On CT110 there are no password logins left (2026-11-28: both were removed because Access is the only way in; the page runs with an empty list). To get back in if Cloudflare is unreachable, add one on the server for as long as it is needed: `python3 -I review/auth.py --auth-dir /opt/declankify/review-auth --client rosse-realty add EMAIL --generate --out /root/login.txt`, then `remove` it.

**Server side:** `Dockerfile.review` (python slim, uid 10003, standard library only), the `review` service in `../compose.yml` (read-only filesystem, no capabilities, internal network only, no published port; `derived/` and `buckets/` mounted read-only, `reviews/` read-write, `review-auth/` read-only), and `../install-review.sh`. The home-screen app (manifest and icons in `static/`) lets an iPhone "Add to Home Screen" as DeClankify.

## What is not done (and why)

0. **The public address is live with Cloudflare Access in front, and the page checks the Access token itself.** `https://declankify.willit.live` was published by Will on 2026-11-28 with his scripts on CT104 (a route file; their cron made the DNS record two minutes later), and he then added the Access policy. The page also answers on the LAN address `192.168.1.110:8080`, where only a good Access token gets in (the password login exists but has no users; other Hosts refused). Not done: Cloudflare's revocation is not consulted (a removed person's token works until it expires), Andy's own first sign-in and a mark or Send through Cloudflare were not tried live, and the home-screen icon may be plain until Access bypasses `/icon-*.png` and `/manifest.webmanifest`. Cloudflare rewrites emails in HTML; the page opts out with `<!--email_off-->`. Steps and costs: `../README.md` step 10 and D10.
1. **A second factor and a password reset.** See "The login" above. Worth adding before a real client relies on it.
2. **Per-IP limits.** Not done: Funnel's `X-Forwarded-For` is unknown (spike S1b).
3. **Write-back to Lofty (decision D9, deferred).** Delete and change on something already in Lofty. Not needed on the normal path now. If it is ever wanted: `lofty-guard` blocks `trash`, `confirm_token`, `create` and `send_message`; `WRITE_TOOLS` / `WRITE_FIELDS` in `../runner/run_memos.py` have no note or task update or delete; Lofty's docs (read by a fetch agent, 2026-11-27, **not yet by hand**: `developer.lofty.com/mcp/tools/manage-leads.md`, `manage-tasks.md`, `mcp/guides/confirmation-tiers.md`) list `update_note`, `delete_note`, and task `update`/`delete` with "always confirm" deletes (a second call with a `confirm_token`); composite task ids; no documented property delete; the target is found by the `[memo <id>]` tag, not an id kept in `applied.json`.
4. **`--retry` throws the client's decisions away** (it extracts again, so every mark is stale). That is deliberate, and the page says "This changed since you last looked", but a retried memo has to be reviewed again.
5. **Per-change time** is not recorded. Untested idea: Pi's `apply.events.jsonl` may carry a timestamp per tool result.
6. **`reviews/` backup and retention.** It holds the client's decisions and, in `sent/`, what was approved: same custody as `derived/`, and it needs the same backup answer (spec §8).
