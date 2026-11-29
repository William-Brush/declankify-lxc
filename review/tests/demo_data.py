#!/usr/bin/env python3
"""Made-up data in the shape the runner writes. Used by the tests and for the sample page and day list.

  python3 -I demo_data.py /some/EMPTY/dir      then:  review.py --client demo --data-dir DIR --home-dir DIR day

Two builders, both under the client slug `demo` and memo ids `DEMO-...`, so nothing here can be mistaken for, or written
into, the real client's data (`rosse-realty`, `RR-...`):
  build_demo(root)  the SAMPLE: only the test lead (Test Testerson, and once "Test Testerston": the same lead heard wrong, to show
                    the name fix), in the states the real CT110 memos were in, plus two recordings waiting in the queue.
  build(root)       the test fixture: several placeholder leads ("Lead One"...), because grouping and ordering need more than one.
Both refuse a folder that already has files in it, and never write into /srv/declankify or /opt/declankify.
Times are UTC, as the runner writes them; the client's zone is Pacific, so 2026-11-28T01:30Z is 17:30 on the 27th.
"""
import json
import sys
from pathlib import Path

CLIENT = "demo"
DENIED = 'The Lofty API returned HTTP 403: {"code":200127,"message":"This API Key was not granted permission for this endpoint."}'


def lead(first, last=None, **kw):
    return {"firstname": first, "lastname": last, "address": None, "phonenumber": None, "email": None, **kw}


def prop(rep, address=None, description=None, **kw):
    base = {"agent_representation": rep, "address": address, "bd": None, "bth": None, "sqft": None, "style": None,
            "value": None, "daysonmarket": None, "description": description}
    return {**base, **kw}


def reminder(due, title, message):
    return {"timedueby": due, "title": title, "message": message}


def payload(ld, props=(), notes=None, reminders=(), review_notes=()):
    return {"lead": ld, "properties": list(props), "notes": notes, "reminders": list(reminders), "review_notes": list(review_notes)}


def call(tool, action, fields=None, ok=True, text="ok", lead_id="4001"):
    args = {"action": action}
    if lead_id and action != "create_lead":
        args["lead_id"] = lead_id
    if fields is not None:
        args["fields"] = fields
    return {"id": f"c{abs(hash((tool, action, str(fields)))) % 10**6}", "tool": tool, "args": args, "isError": not ok, "text": text}


def read_calls():
    return [{"id": "r1", "tool": "search_leads", "args": {"filters": {"key": "x"}}, "isError": False, "text": "{}"}]


def write_memo(root: Path, memo_id, received_at, state, pl=None, calls=None, report=None):
    d = root / "derived" / CLIENT / memo_id
    d.mkdir(parents=True, exist_ok=True)
    b = root / "buckets" / CLIENT / "memos" / memo_id
    b.mkdir(parents=True, exist_ok=True)
    (b / "meta.json").write_text(json.dumps({"status": "transcribed", "received_at": received_at}))
    (d / "state.json").write_text(json.dumps({"memo_id": memo_id, **state}))
    if pl is not None:
        (d / "payload.json").write_text(json.dumps(pl))
    if calls is not None:
        (d / "applied.json").write_text(json.dumps(calls))
    if report is not None:
        (d / "apply-report.json").write_text(json.dumps(report))


REAL_DATA_FOLDERS = ("/srv/declankify", "/opt/declankify")


def _fresh(root) -> Path:
    """A made-up tree may only be written into an empty folder, and never into where real client data lives."""
    root = Path(root)
    if str(root.resolve()) in REAL_DATA_FOLDERS or any(str(root.resolve()).startswith(f + "/") for f in REAL_DATA_FOLDERS):
        raise SystemExit(f"refusing to write made-up data into {root}: that is where real client data lives")
    if root.exists() and any(root.iterdir()):
        raise SystemExit(f"refusing to write made-up data into {root}: the folder already has files in it (use an empty one)")
    (root / "clients").mkdir(parents=True, exist_ok=True)
    (root / "clients" / f"{CLIENT}.json").write_text(json.dumps({"timezone": "America/Los_Angeles", "default_reminder_time": "09:00"}))
    return root


def build_demo(root) -> Path:
    """The sample: only the test lead, in the states the real CT110 memos were in (a refused note, a re-run, held, failed)."""
    root = _fresh(root)
    tl, ok = "100001", {"lead_id": "100001"}

    # 1. a clean memo, everything reached Lofty (15:34 Pacific, Nov 26)
    m1 = "DEMO-20261126-1530-100001"
    due_a, due_b = "2026-12-01T14:00:00-08:00", "2027-01-17T09:00:00-08:00"
    write_memo(root, m1, "2026-11-26T23:30:00+00:00",
               {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-26T23:34:20+00:00", "writes_ok": 5, "writes_failed": 0},
               payload(lead("Test", "Testerson", phonenumber="555-0142"),
                       [prop("sell", "100 Sample Road", "wants to list it in the spring", bd=3, bth=2, sqft=1800, value=750000)],
                       "Prefers texts over calls.",
                       [reminder(due_a, "Call Test Testerson about the listing", "call him about the listing next Tuesday at 2 PM"),
                        reminder(due_b, "Wish Test Testerson happy birthday", "wish him happy birthday on January 17th")],
                       ["\"January 17th\" has no year, so I used the next one after the recording date: Jan 17, 2027."]),
               read_calls() + [call("manage_leads", "update", {"phones": ["555-0142"]}, lead_id=tl),
                               call("manage_leads", "update_property", {"streetAddress": "100 Sample Road", "price": 750000}, lead_id=tl),
                               call("manage_leads", "add_note", {"content": "Prefers texts over calls. [memo " + m1 + "]"}, lead_id=tl),
                               call("manage_tasks", "create", {"endAt": due_a}, lead_id=tl), call("manage_tasks", "create", {"endAt": due_b}, lead_id=tl)],
               {"memo_id": m1, **ok, "result": "applied"})

    # 2. the first real memo's shape: the note was refused (403), the reminder went through (23:16 Pacific)
    m2 = "DEMO-20261126-2316-100002"
    due_c = "2026-11-27T14:00:00-08:00"
    write_memo(root, m2, "2026-11-27T07:15:00+00:00",
               {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-27T07:16:50+00:00", "writes_ok": 1, "writes_failed": 1},
               payload(lead("Test", "Testerson"), [prop("buy", None, "showed him the house")], None,
                       [reminder(due_c, "Contact Test Testerson to review plumbing", "contact him on Friday at 2 PM to review plumbing")]),
               read_calls() + [call("manage_leads", "add_note", {"content": "showed him the house [memo " + m2 + "]"}, ok=False, text=DENIED, lead_id=tl),
                               call("manage_tasks", "create", {"endAt": due_c}, lead_id=tl)],
               {"memo_id": m2, **ok, "result": "partial"})

    # 3. a memo run a second time: it wrote nothing, because it was already in Lofty (the second run overwrote its state)
    m3 = "DEMO-20261126-2341-100003"
    write_memo(root, m3, "2026-11-27T07:41:00+00:00",
               {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-27T07:48:00+00:00", "writes_ok": 0, "writes_failed": 0, "already_applied": True},
               payload(lead("Test", "Testerson"), [], "Just checked in today.",
                       [reminder("2026-11-27T09:00:00-08:00", "Call Test Testerson", "call tomorrow")]),
               read_calls(), {"memo_id": m3, **ok, "result": "nothing_applied", "skipped": ["already applied"]})

    # 4. held, waiting for review (not in Lofty)
    m4 = "DEMO-20261127-0800-100004"
    write_memo(root, m4, "2026-11-27T16:00:00+00:00",
               {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-27T16:01:00+00:00", "reason": "waiting for review (apply_mode hold)"},
               payload(lead("Test", "Testerson", email="test@example.test"), [], None,
                       [reminder("2026-12-02T09:00:00-08:00", "Email Test Testerson the listing agreement", "email him the listing agreement on Wednesday")]), [])

    # 4b. held, and the test lead's name was heard wrong ("Testerston"): the case the queue exists for
    write_memo(root, "DEMO-20261128-0930-100006", "2026-11-28T17:30:00+00:00",
               {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-28T17:31:00+00:00", "reason": "waiting for review (apply_mode hold)"},
               payload(lead("Test", "Testerston", phonenumber="555-0142"), [],
                       "Met Test Testerston at the open house. Prefers texts.",
                       [reminder("2026-12-03T14:00:00-08:00", "Call Test Testerston about the offer", "call him about the offer on Thursday at 2 PM")],
                       ["Heard the name only once: please check the spelling."]), [])

    # 5. a recording that could not be read
    write_memo(root, "DEMO-20261127-0900-100005", "2026-11-27T17:00:00+00:00",
               {"phase": "extract_failed", "updated_at": "2026-11-27T17:03:00+00:00", "error": "the reply was not JSON"})

    (root / "derived" / CLIENT / ".rerun-backup-DEMO-20261126-2341-100003").mkdir(exist_ok=True)   # what CT110 really has in derived/
    (root / "derived" / CLIENT / ".runner-start").write_text("2026-11-27T07:15:00+00:00\n")
    return root


def build(root) -> Path:
    """The test fixture: several placeholder leads, so grouping and ordering can be tested."""
    root = _fresh(root)

    # A. Lead One, 09:20 Pacific: lead phone, a sell property, a buy property, a note, two reminders. All reached Lofty.
    a = "DEMO-20261127-0916-100001"
    due1, due2 = "2026-11-30T14:00:00-08:00", "2027-01-17T09:00:00-08:00"
    write_memo(root, a, "2026-11-27T17:16:30+00:00",
               {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-27T17:20:10+00:00", "writes_ok": 5, "writes_failed": 0},
               payload(lead("Lead", "One", phonenumber="555-0142"),
                       [prop("sell", "100 Sample Road", None, bd=3, bth=2, sqft=1800, value=750000),
                        prop("buy", "200 Sample Road", "He's interested in the property on 200 Sample Road")],
                       "His daughter's birthday is January 17th.",
                       [reminder(due1, "Link Lead One with the plumber", "link him with the plumber by Monday at 2 p.m."),
                        reminder(due2, "Remember Lead One's daughter's birthday", "remember his daughter's birthday on January 17th")],
                       ["\"January 17th\" has no year, so I used the next one after the recording date: Jan 17, 2027."]),
               read_calls() + [
                   call("manage_leads", "update", {"phones": ["555-0142"]}),
                   call("manage_leads", "update_property", {"streetAddress": "100 Sample Road", "price": 750000, "bedrooms": 3}),
                   call("manage_leads", "add_note", {"content": "His daughter's birthday is January 17th. 200 Sample Road: He's interested in the property on 200 Sample Road [memo " + a + "]"}),
                   call("manage_tasks", "create", {"endAt": due1, "content": "Link Lead One with the plumber"}),
                   call("manage_tasks", "create", {"endAt": due2, "content": "Remember Lead One's daughter's birthday"})],
               {"memo_id": a, "lead_id": "4001", "result": "applied"})

    # B. the same lead, heard in lower case, 13:35 Pacific: the note was refused, the reminder went through.
    b = "DEMO-20261127-1330-100002"
    due3 = "2026-11-28T09:00:00-08:00"
    write_memo(root, b, "2026-11-27T21:31:00+00:00",
               {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-27T21:35:40+00:00", "writes_ok": 1, "writes_failed": 1},
               payload(lead("lead", "one"), [], "Prefers texts over calls.", [reminder(due3, "Text lead one about the showing", "text him about the showing tomorrow")]),
               read_calls() + [call("manage_leads", "add_note", {"content": "Prefers texts over calls. [memo " + b + "]"}, ok=False, text=DENIED),
                               call("manage_tasks", "create", {"endAt": due3, "content": "Text lead one about the showing"})],
               {"memo_id": b, "lead_id": "4001", "result": "partial"})

    # C. Lead Two, applied at 17:30 Pacific on the 27th (01:30Z on the 28th): must land on the 27th, not the 28th.
    c = "DEMO-20261127-1700-100003"
    write_memo(root, c, "2026-11-28T01:25:00+00:00",
               {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-28T01:30:00+00:00", "writes_ok": 1, "writes_failed": 0},
               payload(lead("Lead", "Two"), [], "Knits. Asked about the schedule for spring."),
               read_calls() + [call("manage_leads", "add_note", {"content": "Knits. Asked about the schedule for spring. [memo " + c + "]"}, lead_id="4002")],
               {"memo_id": c, "lead_id": "4002", "result": "applied"})

    # D. Lead Two again, applied 00:05 Pacific on the 28th (08:05Z): belongs to the next day.
    d = "DEMO-20261128-0004-100004"
    write_memo(root, d, "2026-11-28T08:00:00+00:00",
               {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-28T08:05:00+00:00", "writes_ok": 1, "writes_failed": 0},
               payload(lead("Lead", "Two"), [], "Likes the yellow house."),
               read_calls() + [call("manage_leads", "add_note", {"content": "Likes the yellow house. [memo " + d + "]"}, lead_id="4002")],
               {"memo_id": d, "lead_id": "4002", "result": "applied"})

    # E. Lead Three: held, waiting for review (not in Lofty).
    e = "DEMO-20261127-1200-100005"
    write_memo(root, e, "2026-11-27T20:00:00+00:00",
               {"phase": "held", "apply_mode": "hold", "updated_at": "2026-11-27T20:01:00+00:00", "reason": "waiting for review (apply_mode hold)"},
               payload(lead("Lead", "Three", email="lead3@example.test"), [prop("sell", "300 Sample Road", "wants to list in spring")],
                       None, [reminder("2026-12-02T09:00:00-08:00", "Call Lead Three about listing", "call her about listing on Wednesday")], ["name heard once, spelling unchecked"]),
               [])

    # F. An extract that failed.
    f = "DEMO-20261127-1500-100006"
    write_memo(root, f, "2026-11-27T23:00:00+00:00", {"phase": "extract_failed", "updated_at": "2026-11-27T23:03:00+00:00", "error": "the reply was not JSON"})

    # G. The memo from A run again: nothing written, the note and tasks were found already in Lofty.
    g = "DEMO-20261127-1230-100007"
    write_memo(root, g, "2026-11-27T20:30:00+00:00",
               {"phase": "applied", "apply_mode": "auto", "updated_at": "2026-11-27T20:40:00+00:00", "writes_ok": 0, "writes_failed": 0, "already_applied": True},
               payload(lead("Test", "Testerson"), [], "Just checked in today.", [reminder("2026-11-28T09:00:00-08:00", "Call Test Testerson", "call tomorrow")]),
               read_calls(), {"memo_id": g, "lead_id": "4003", "result": "nothing_applied", "skipped": ["already applied"]})

    # Things that live in derived/ today and must be ignored.
    (root / "derived" / CLIENT / ".rerun-backup-DEMO-20261126-2341-445018").mkdir(exist_ok=True)
    (root / "derived" / CLIENT / ".runner-start").write_text("2026-11-27T07:15:00+00:00\n")
    (root / "derived" / CLIENT / ".runner.lock").write_text("")
    return root


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: demo_data.py EMPTY_DIR")
    print(build_demo(Path(sys.argv[1])))
