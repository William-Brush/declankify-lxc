#!/usr/bin/env python3
"""The review page on made-up data, for looking at it in a real browser (Playwright, or by hand). Standard library only.

  python3 -I -B review/tests/ui_sample.py [--port 8765] [--scene base|some|all|recheck|queued|empty|choose] [--data-dir EMPTY_DIR]

It builds a sample data folder (a fresh temporary one unless --data-dir names an empty folder) and serves the REAL page
(web.make_server: the same handler, headers, CSP and static files as production) on 127.0.0.1, with no sign-in (loopback only,
as web.py does without --auth-dir). It prints the URL, then serves until Ctrl-C. Marks and Sends go into the sample folder only.

The only lead anywhere is the test lead, Test Testerson (once heard wrong as "Test Testerston", to show "Wrong name?" and the
re-check after a fix). Client slug `demo`, memo ids `DEMO-...`, so the page shows the sample banner. Phone 555-0100 and
test@example.test are reserved for fiction. Nothing here is real or came from Lofty.

Recordings (Pacific time):
  Nov 25 16:05  sent: a note
  Nov 26 15:30  sent: contact phone, a sell property, a note, two reminders              -> "Sent to Lofty"
  Nov 26 23:16  sent: a buy-side note Lofty refused (403), a reminder that went through   -> "Didn't save to Lofty"
  Nov 27 08:00  held: contact email (accepted) + a reminder still to look at
  Nov 27 09:00  could not be read                                                         -> "Needs a look"
  Nov 28 07:05  held, every item accepted, and Run pressed                                -> "On its way to Lofty…"
  Nov 28 09:30  held, the name heard wrong ("Testerston"): phone, a note and a reminder carrying the wrong spelling
  Nov 28 11:15  held: a sell property and a note

Scenes (for the screenshots): base (the above); some (one recording ready); all (every recording decided, the name fixed first);
recheck (the name fixed, so two items say "Still says …"); queued (everything sent: only "on its way"); empty (nothing held).
"""
import argparse
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1] / "runner"))
import demo_data as D  # noqa: E402
import review as R  # noqa: E402

assert D.CLIENT == R.SAMPLE_CLIENT     # the sample banner depends on it

PHONE = "555-0100"
EMAIL = "test@example.test"
TL = "100001"                          # the test lead's made-up Lofty id

SENT_0 = "DEMO-20261125-1605-100000"
SENT_1 = "DEMO-20261126-1530-100001"
SENT_2 = "DEMO-20261126-2316-100002"
EARLY = "DEMO-20261127-0800-100004"
FAILED = "DEMO-20261127-0900-100005"
ON_ITS_WAY = "DEMO-20261128-0705-100008"
MISSPELLED = "DEMO-20261128-0930-100006"
PROPERTY = "DEMO-20261128-1115-100009"
SCENES = ("base", "some", "all", "recheck", "queued", "empty", "choose")


def _held(root, memo_id, received_at, pl, **state):
    D.write_memo(root, memo_id, received_at, {"phase": "held", "apply_mode": "hold", "updated_at": received_at,
                                              "reason": "waiting for review (apply_mode hold)", **state}, pl, [])


def build_ui_sample(root, scene: str = "base") -> Path:
    """Write the sample into `root` (must be empty; never the real data folders) and put it in `scene`. Returns root."""
    if scene not in SCENES:
        raise SystemExit(f"unknown scene {scene!r}: one of {', '.join(SCENES)}")
    root = D._fresh(root)
    ok = {"lead_id": TL}

    # Sent, Nov 25 16:10 Pacific: a first note (so "Sent to Lofty" has a day to step back to).
    D.write_memo(root, SENT_0, "2026-11-26T00:05:00+00:00",
                 {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-26T00:10:00+00:00", "writes_ok": 1, "writes_failed": 0},
                 D.payload(D.lead("Test", "Testerson"), [], "First call. Thinking about selling next year."),
                 D.read_calls() + [D.call("manage_leads", "add_note", {"content": f"First call. Thinking about selling next year. [memo {SENT_0}]"}, lead_id=TL)],
                 {"memo_id": SENT_0, **ok, "result": "applied"})

    # Sent, Nov 26 15:34 Pacific: everything reached Lofty.
    due_a, due_b = "2026-12-01T14:00:00-08:00", "2027-01-17T09:00:00-08:00"
    D.write_memo(root, SENT_1, "2026-11-26T23:30:00+00:00",
                 {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-26T23:34:20+00:00", "writes_ok": 5, "writes_failed": 0},
                 D.payload(D.lead("Test", "Testerson", phonenumber=PHONE),
                           [D.prop("sell", "100 Sample Road", "wants to list it in the spring", bd=3, bth=2, sqft=1800, value=750000)],
                           "Prefers texts over calls.",
                           [D.reminder(due_a, "Call Test Testerson about the listing", "call him about the listing next Tuesday at 2 PM"),
                            D.reminder(due_b, "Wish Test Testerson happy birthday", "wish him happy birthday on January 17th")]),
                 D.read_calls() + [D.call("manage_leads", "update", {"phones": [PHONE]}, lead_id=TL),
                                   D.call("manage_leads", "update_property", {"streetAddress": "100 Sample Road", "price": 750000}, lead_id=TL),
                                   D.call("manage_leads", "add_note", {"content": f"Prefers texts over calls. [memo {SENT_1}]"}, lead_id=TL),
                                   D.call("manage_tasks", "create", {"endAt": due_a}, lead_id=TL),
                                   D.call("manage_tasks", "create", {"endAt": due_b}, lead_id=TL)],
                 {"memo_id": SENT_1, **ok, "result": "applied"})

    # Sent, Nov 26 23:16 Pacific: the note (a buy-side property goes into it) was refused, the reminder went through.
    due_c = "2026-11-27T14:00:00-08:00"
    D.write_memo(root, SENT_2, "2026-11-27T07:15:00+00:00",
                 {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-27T07:16:50+00:00", "writes_ok": 1, "writes_failed": 1},
                 D.payload(D.lead("Test", "Testerson"), [D.prop("buy", None, "showed him the house")], None,
                           [D.reminder(due_c, "Contact Test Testerson to review plumbing", "contact him on Friday at 2 PM to review plumbing")]),
                 D.read_calls() + [D.call("manage_leads", "add_note", {"content": f"showed him the house [memo {SENT_2}]"}, ok=False, text=D.DENIED, lead_id=TL),
                                   D.call("manage_tasks", "create", {"endAt": due_c}, lead_id=TL)],
                 {"memo_id": SENT_2, **ok, "result": "partial"})

    # Could not be read: "Needs a look".
    D.write_memo(root, FAILED, "2026-11-27T17:00:00+00:00",
                 {"phase": "extract_failed", "updated_at": "2026-11-27T17:03:00+00:00", "error": "the reply was not JSON"})

    if scene == "empty":
        return root

    # Held, Nov 27 08:00: contact email + a reminder.
    _held(root, EARLY, "2026-11-27T16:00:00+00:00",
          D.payload(D.lead("Test", "Testerson", email=EMAIL), [], None,
                    [D.reminder("2026-12-02T09:00:00-08:00", "Email Test Testerson the listing agreement", "email him the listing agreement on Wednesday")]))
    # Held, Nov 28 07:05: a short note; it is accepted and sent below, so it shows "On its way to Lofty…".
    _held(root, ON_ITS_WAY, "2026-11-28T15:05:00+00:00", D.payload(D.lead("Test", "Testerson"), [], "Just checked in today."))
    # Held, Nov 28 09:30: the name heard wrong. The runner's own reason becomes the plain flag "Check the name".
    _held(root, MISSPELLED, "2026-11-28T17:30:00+00:00",
          D.payload(D.lead("Test", "Testerston", phonenumber=PHONE), [], "Met Test Testerston at the open house. Prefers texts.",
                    [D.reminder("2026-12-03T14:00:00-08:00", "Call Test Testerston about the offer", "call him about the offer on Thursday at 2 PM")],
                    ["Heard the name only once: please check the spelling."]),
          blocking=["lead first name check: 'Test Testerston' was heard only once"])
    # Held, Nov 28 11:15: a property and a note.
    _held(root, PROPERTY, "2026-11-28T19:15:00+00:00",
          D.payload(D.lead("Test", "Testerson"),
                    [D.prop("sell", "100 Sample Road", "wants to list it in the spring", bd=3, bth=2, sqft=1800, value=750000)],
                    "Prefers texts over calls."))

    store = R.Store(D.CLIENT, root, root)

    def accept_all(memo_id, skip=()):
        for r in store.load_memo(memo_id).rows:
            if r.mark is None and r.id not in skip:
                store.add_mark(r.id, "accept", by="sample")

    # Order matters: only ON_ITS_WAY is ready when Send runs, so only it is queued (with real hashes in the request file).
    accept_all(ON_ITS_WAY)
    store.send(by="sample")
    store.add_mark(f"{EARLY}:lead:0", "accept", by="sample")

    if scene == "choose":       # the name check found two leads called Test Testerson (made up: the sample has only the test lead): choose by address (D14)
        cands = [{"id": "7001", "firstname": "Test", "lastname": "Testerson", "address": "1234 Test Ave, Springfield, OR 07322"},
                 {"id": "7002", "firstname": "Test", "lastname": "Testerson", "address": None}]
        (root / "derived" / D.CLIENT / PROPERTY / "lead-check.json").write_text(json.dumps(
            {"status": "several", "searched": {"firstname": "Test", "lastname": "Testerson"}, "n": 2, "named": 2, "candidates": cands, "checked_at": "2026-11-28T19:16:00+00:00"}))
    if scene == "some":
        accept_all(EARLY)
    elif scene == "recheck":
        store.add_mark(f"{MISSPELLED}:name:0", "change", {"firstname": "Test", "lastname": "Testerson"}, by="sample")
    elif scene in ("all", "queued"):
        store.add_mark(f"{MISSPELLED}:name:0", "change", {"firstname": "Test", "lastname": "Testerson"}, by="sample")   # the fix first
        store.add_mark(f"{MISSPELLED}:lead:0", "delete", by="sample")
        for m in (EARLY, MISSPELLED, PROPERTY):
            accept_all(m)
        if scene == "queued":
            store.send(by="sample")
    return root


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Serve the real review page on made-up data (loopback, no sign-in).")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--scene", default="base", choices=SCENES)
    ap.add_argument("--data-dir", help="an EMPTY folder to build into (default: a new temporary folder)")
    a = ap.parse_args(argv)
    import web as W      # imported here: it reads static/app.css and app.js at import
    tmp = None
    if a.data_dir:
        root = Path(a.data_dir)
    else:
        tmp = tempfile.TemporaryDirectory(prefix="declankify-ui-sample-")
        root = Path(tmp.name)
    build_ui_sample(root, a.scene)
    srv = W.make_server(R.Store(D.CLIENT, root, root), "127.0.0.1", a.port)
    print(f"sample page ({a.scene}) on http://127.0.0.1:{srv.server_address[1]}/   data: {root}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if tmp:
            tmp.cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
