# Review: the queue, the review page, and what a decision means

A memo is extracted and **held**; it appears on the review page as a card. The client accepts, changes or deletes each item, fixes a misheard name or picks between two leads, then presses **Send** (the button reads "Run queued changes now") whenever they like. Nothing reaches Lofty before Send. Under "Sent to Lofty" they can look back at any day.

```
runner → derived/<client>/<memo>/{state,payload,payload.apply,applied,apply-report,lead-check}.json   payload.json = as heard, never edited
         buckets/<client>/memos/<memo>/meta.json                                                   received_at
page / review.py → reviews/<client>/<memo>.jsonl         the client's marks (append-only, latest per row wins)
page / review.py → reviews/<client>/outbox/<memo>.json   a Send: memo id + hash of payload.json + hash of the marks
runner           → reads both, builds the reviewed payload, writes it to Lofty, then reviews/<client>/sent/<memo>.json and push.log.jsonl
```
`reviews/` is deliberately not under `derived/`: the agent container mounts `derived/<client>/` writable, so a mark kept there could be rewritten by an agent run. Nothing mounts `reviews/` into an agent. The page never writes to Lofty and never starts the runner.

## Files
| File | What |
|---|---|
| `review.py` | the core: marks, readiness, `final_payload` (the one place that decides what is sent), Send requests, the day list. Also a CLI. |
| `web.py` | the page: server-rendered HTML, standard library only |
| `static/app.css`, `static/app.js`, icons | the look, the progressive enhancement (swipes, the Edit sheet, fetch posting), the home-screen app |
| `access.py` | verifies Cloudflare Access's signed token |
| `auth.py` | the password login and its CLI |
| `check_writes.py` | read-only: which lead ids each memo actually wrote to |
| `tests/` | the suite; `demo_data.py` and `ui_sample.py` build made-up data; `ui_check.py` is a Playwright screenshot tool |

## Run it on made-up data
```bash
python3 -I -B -m unittest discover -s review/tests -p "test_*.py"
python3 -I -B review/tests/ui_sample.py --port 8765 [--scene base|some|all|recheck|queued|empty]   # then open http://127.0.0.1:8765/
python3 -I review/tests/demo_data.py /tmp/demo                 # or build a sample tree and use the CLI on it:
python3 -I review/review.py --client demo --data-dir /tmp/demo --home-dir /tmp/demo queue
python3 -I review/review.py --client demo --data-dir /tmp/demo --home-dir /tmp/demo mark DEMO-20261128-0930-100006:name:0 change --set firstname=Test --set lastname=Testerson
python3 -I review/review.py --client demo --data-dir /tmp/demo --home-dir /tmp/demo send
python3 -I review/review.py --client demo --data-dir /tmp/demo --home-dir /tmp/demo day --day 2026-11-27
```
On the server the defaults (`/srv/declankify`, `/opt/declankify`) apply and the page runs in the `review` container (`install-review.sh`).

**Sample data is always made up:** client slug `demo`, memo ids `DEMO-...`, and the page and day list open with "Sample data, made up for testing. Nothing here came from Lofty." The sample shows only the test lead, Test Testerson (once heard wrong, as "Test Testerston", to show the name fix); grouping tests use "Lead One", "Lead Two", "100 Sample Road". Both builders refuse a non-empty folder and refuse `/srv/declankify` and `/opt/declankify` outright.

## The rules
**The queue**
- A held memo is a card, oldest recording first. Each item (lead details, each property, the note, each reminder) can be accepted, changed or removed. A change is checked: only fields a client may edit, numbers must be numbers, a reminder time goes through the runner's own `fix_timedueby`. Each mark stores the item's old value and the new one.
- A memo is ready when every item has a decision and it has a first name. A memo with nothing in it is ready and is cleared by Send.
- **Remove recording**: a sheet asks first, then the mark `<memo>:remove:0` and a request with `"remove": true` are written at once. The runner closes it as `dismissed` with no lookup and no write. A Remove from an older view of the recording is refused. There is no Undo.
- **Wrong name?** (`<memo>:name:0`): the corrected name is not checked against the transcript (by design, it is not in it). Items that still contain the old spelling go back to unreviewed ("Still says …. Is that right?") unless looked at after the fix; undoing the fix brings the earlier decisions back.
- **Found in Lofty**: the card reads `lead-check.json` only while it is about the name the memo will be sent under: "Found in Lofty" (with the address, or "as <full name>" when one name was said), "No lead named X found in Lofty…", or "found N leads". After a name fix: "Lofty checks this name when you press Send". It is a hint; the guard decides at Send.
- **Several leads**: the card lists the candidates as name and address; a tap is the mark `<memo>:pick:0`, which stores the lead id (the page never shows one; the form posts the candidate's position) and is void after a name fix or a new lookup. It never blocks Send.
- **Make it a note / Make it a reminder**: a reminder or a sell-side property can be sent as one line of the memo note; a note can become a reminder once the client saves the pre-filled form (so the due time is always one they confirmed). Stored as the mark `move`.
- **What Send will write to Lofty**: each open card shows the note and reminder words exactly as `compose.py` makes them (the runner sends the same), and says in words what depends on Lofty at Send.
- A mark is tied to its item's content, not only its id: after `--retry` re-extracts, a mark whose old value no longer matches is shown as stale and never moves to another item.

**Send**
- `review.py send` (the button) writes one request per ready memo, `{memo_id, payload_sha, marks_sha, queued_at}`, whole-or-nothing. A memo with a request waiting is read-only ("On its way to Lofty…").
- The runner calls `Store.final_payload` itself rather than trusting anything the page wrote, and refuses if either hash changed since Send. What happens next: `../runner/README.md`, "The queue and Send".

**After Send**
- Sent items are a record, read from `payload.apply.json`, and cannot be changed from the page ("Change it in Lofty"). An item written but not seen on read-back says "sent to Lofty, not yet seen there when read back".
- Days are cut in the client's time zone. Time done is `state.json` `updated_at` when the phase is `applied` (per memo, not per item).
- The day list groups by Lofty lead id (`apply-report.json`), not by the name as heard, and shows other spellings. A row's id is `<memo_id>:<kind>:<index>`.

## The page
One narrow column built for a phone: one card per recording, one plain sentence per item with a kind chip (Contact, Property, Note, Reminder), Accept / Edit / Cancel on each, "All of this looks right" for the rest, and the Run bar at the bottom. No memo ids, lead ids, phases or error codes (those stay in `review.py day`). Below: "Needs a look" for a failed memo, and "Sent to Lofty" by day with a date picker.

- **Works without JavaScript:** every action is an ordinary form post. `app.js` only upgrades the same forms: swipe right to accept, left to cancel; Edit in a bottom sheet that sits above the iPhone keyboard (`visualViewport`); posts with `fetch`, swapping in only the re-rendered parts, and falls back to a native post on anything unexpected.
- **Fingerprints:** every post carries a fingerprint of what the person saw (the item's words and state). A post from an older render is refused ("That item just changed. Please look at it again."), so a stale tab cannot overwrite another tab's decision. "All of this looks right" posts exactly the items on screen.
- **Safety:** a sign-in guards everything except `/healthz`, the manifest and the icons. Loopback only unless `REVIEW_ALLOW_BIND` is set and a login is configured. Exact Host allow-list (`--public-host` / `REVIEW_PUBLIC_HOSTS`, plus loopback). Every POST needs the session's form token and a same-site `Origin`. Everything is escaped. CSP `default-src 'none'` with only this origin's script, style, fetch, images and manifest: no inline script or style anywhere. No access log.
- **Static files** are public (the login page needs the CSS), linked as `?v=<content hash>` and cached immutably; pages are `no-store`.
- **Checks:** `tests/test_page.py` (headers, static files, the markup contract, Run bar states) and `tests/test_ui_browser.py` (Chromium, or WebKit with `QA_ENGINE=webkit`: layout at 360/390/1024 px, contrast, no-JS, swipes, the sheet, two-tab conflicts, XSS, accessibility; skips without Playwright). `ui_check.py all --out <dir>` takes the design screenshots and fails on any CSP violation, console error, sideways scroll or tap target under 44 px.

## Sign-in
**Cloudflare Access (`access.py`, how the page is reached in production).** Cloudflare adds a signed token (`Cf-Access-Jwt-Assertion`) to each request; `access.py` verifies it with the standard library (RS256 against `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`, `iss`, this application's AUD tag, expiry, and the `email` on the configured list) and signs the request in as that email. A bare `Cf-Access-Authenticated-User-Email` header is never trusted. Turn it on with all three of `REVIEW_ACCESS_TEAM`, `REVIEW_ACCESS_AUD`, `REVIEW_ACCESS_EMAILS` (`install-review.sh --access-team --access-aud --access-email`); half a setting stops the page from starting. Log out goes to Cloudflare's logout. Cloudflare's revocation is not consulted: a removed person's token works until it expires. The tests sign with a throwaway key in `tests/access_testkey.py`.

**Password login (`auth.py`, for a request without a good Access token).** scrypt (n=2**14, r=8, p=1) with a per-user salt, 12+ characters, constant-time compare; an unknown user costs the same work. Sessions are HMAC-signed cookies (`session.key` beside the users file), HttpOnly, SameSite=Lax, `__Host-` and Secure with `REVIEW_COOKIE_SECURE=1`; 30 days idle, 90 at most. Five wrong passwords lock a name for 15 minutes; more than 30 a minute pause all logins. Events go to `reviews/<client>/auth.log.jsonl` (never a password or cookie). In production the users list is empty, so only Access gets in; add a login for as long as Cloudflare is unreachable, then remove it.
```bash
# a login is an email address, stored lower-cased
python3 -I review/auth.py --auth-dir /opt/declankify/review-auth --client <slug> add EMAIL --generate --out /root/login.txt   # random password into a 0600 file
python3 -I review/auth.py --auth-dir ... --client <slug> add EMAIL                  # asks for a password (needs a terminal)
python3 -I review/auth.py ... passwd EMAIL | remove EMAIL | list | logout-all EMAIL | rename OLD NEW
```

## Checking what reached Lofty
`python3 -I -B /opt/declankify/review/check_writes.py --client <slug>` lists the lead ids each memo wrote to (from the successful calls in `applied.json`), and flags an id outside `allowed_lead_ids` or a write with no lead id. Output is safe to paste: the test lead by name, anyone else as `OTHER NAME`, no notes or numbers. It reads this server's files; it does not look inside Lofty.

## Not built
- A second factor and a password reset by email.
- Per-IP limits (what Funnel puts in `X-Forwarded-For` is not known).
- Write-back: delete or change from the page after something reached Lofty. `lofty-guard` blocks deletes, and the writer has no note or task update.
- Per-item times.
- Backup and retention for `reviews/` (it holds the client's decisions, same custody as `derived/`).
