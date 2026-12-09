#!/usr/bin/env python3
"""DeClankify review core: what the pipeline changed, row by row, for the client to mark. Standard library only.

Reads what the runner already writes under <data>/derived/<client>/<memo_id>/ (state.json, payload.json, applied.json,
apply-report.json) and the memo's meta.json in the bucket. Writes only marks, to a separate tree the agent container
never mounts: <data>/reviews/<client>/<memo_id>.jsonl (append-only; the latest mark on a row wins).

The workflow (decision D8, Will, 2026-11-28): a memo is extracted and HELD; it joins the queue; the client accepts, changes
or deletes each item (and can fix the lead's name); then the client presses Send and the runner writes the reviewed items to
Lofty. So on a HELD memo a mark decides what Send pushes. Nothing here writes to Lofty: `send` only leaves one small request
file per ready memo in reviews/<client>/outbox/, and `run_memos.py` (which owns the Lofty access, behind lofty-guard) picks
it up. A memo is ready when every item has a decision; a memo with any item still unmarked stays in the queue.
After a memo has gone to Lofty its items are a record: delete and change there need write-back (decision D9, deferred).
A mark is kept with the old value of its row and is ignored (shown as stale) if payload.json was rewritten and the row under
that id now holds something else.

  review.py --client example-realty queue                            the held memos: ready, or what is left to look at
  review.py --client example-realty send                             queue every ready memo for the runner (what the page's Send does)
  review.py --client example-realty day [--day 2026-11-27]            the day list: by lead, then by time done (markdown)
  review.py --client example-realty mark ROW_ID accept|delete|change|clear [--set key=value ...]
  review.py --client example-realty mark MEMO_ID:name:0 change --set firstname=John --set lastname=Jameson   fix a name heard wrong

Rules this follows (decided with the advisor, 2026-11-27):
  - Days are cut in the client's time zone (client config `timezone`), never in UTC.
  - Time done is the memo's state.json `updated_at` when its phase is `applied`. Per-change times are not recorded by the
    runner today. A memo that was run again and wrote nothing says so: its original time is gone.
  - Rows group by Lofty lead id (from apply-report.json), not by the name as heard ("test testerson" and "Test Testerson"
    are one lead). A memo with no lead id joins a group whose name matches, else groups by name.
  - Held memos have no time done: they are the queue. Failed ones are listed apart, as needing attention.
  - A row's id is `<memo_id>:<kind>:<index>`; never the position in a list. The lead's name is `<memo_id>:name:0`.
  - What was sent is read from payload.apply.json (the reviewed payload the runner applied), not payload.json (what was heard).
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import hashlib
import json
import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "runner"))
import payload as P  # noqa: E402  (the runner's checks: used to keep a changed reminder time honest)
import compose as C  # noqa: E402  (D17: the exact words a Send writes; the card shows them, the runner sends them)

MARKS = ("accept", "delete", "change", "clear", "move")   # "clear" is undo: the latest mark on a row wins, and a clear leaves it unmarked
# D17, Will 2026-11-30: the client can send an item as another kind. A reminder or a property can go into the note; a note can become a reminder
# (only by saving the reminder form, so its due time is one the client confirmed). `move` carries {"to": "note"} or {"to": "reminder", title,
# message, timedueby}; review.final_payload (the one place deciding what is sent) applies it.
MOVES = {"reminder": ("note",), "property": ("note",), "note": ("reminder",)}
KINDS = ("lead", "property", "note", "reminder")
# What the client may change on each kind of row (the payload's own field names).
EDITABLE = {
    "lead": ("address", "phonenumber", "email", "phone_mode", "email_mode", "address_mode"),   # the modes (contact mode), set only here
    "property": ("address", "bd", "bth", "sqft", "style", "value", "description"),
    "note": ("notes",),
    "reminder": ("title", "message", "timedueby"),
}
NAME_ROW = "name:0"      # the lead's name is not a change sent to Lofty: it is who the changes are for, so it has its own id
PICK_ROW = "pick:0"      # which of several same-named leads the client chose (decision D14): who the changes are for, like the name
REMOVE_ROW = "remove:0"  # D18, Will 2026-12-03: the whole recording taken off the queue. Nothing from it is sent; the runner closes it at once.
AFTER_PUSH = ("applying", "applied", "apply_failed")      # phases after the runner took a memo from the queue
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
SAMPLE_CLIENT = "demo"   # the only client slug the demo builder writes; its data is made up
SAMPLE_LINE = "Sample data, made up for testing. Nothing here came from Lofty."
DEFAULT_TZ = "America/Los_Angeles"
DEFAULT_REMINDER_TIME = "09:00"
LOFTY_WORDS = {"sent": "in Lofty", "failed": "REFUSED OR FAILED", "not_sent": "not in Lofty", "already": "in Lofty (earlier run)",
               "partial": "PART IN LOFTY", "unconfirmed": "sent to Lofty, not yet seen there when read back"}
# A buy-side property has no record of its own: it goes inside the note, so its words say that.
LOFTY_WORDS_VIA_NOTE = {"sent": "in Lofty, inside the note", "failed": "REFUSED OR FAILED (it goes inside the note)",
                        "not_sent": "not in Lofty (goes inside the note)", "already": "in Lofty, inside the note (earlier run)",
                        "partial": "PART IN LOFTY", "unconfirmed": "sent inside the note, not yet seen in Lofty when read back"}


class ReviewError(Exception):
    """A mark that cannot be recorded (unknown row, bad value). The message is safe to show the client."""


# ---------------------------------------------------------------------------------------------------------------
# small helpers

def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def parse_dt(ts) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------------------------------------------
# the model

@dataclass
class Row:
    id: str                    # memo_id:kind:index
    memo_id: str
    kind: str                  # lead | property | note | reminder
    index: int
    summary: str               # the change in plain words
    words: str                 # what he said (his own words where the payload keeps them)
    value: dict                # the current value, structured: what "change" edits and what a mark snapshots as `old`
    lofty: str                 # sent | failed | not_sent | already | partial (a lead-details row where only some details were written)
    phase: str                 # the memo's phase: what a mark means depends on it (held: before Lofty; applied: after)
    via: str | None = None     # "note": a buy-side property goes into the note, so its status is the note's
    error: str | None = None   # the guard's or Lofty's own words when refused
    mark: str | None = None
    marked_at: str | None = None
    new_value: dict | None = None
    stale: bool = False        # a mark exists under this id, but for different content (the memo was re-extracted)
    recheck: str | None = None  # the name was fixed after this row was looked at, and the row still has the old spelling (that spelling)
    contact: bool = False      # contact mode is on for this client: the page may offer the replace-or-add choice and say what will happen

    @property
    def lofty_text(self) -> str:
        return (LOFTY_WORDS_VIA_NOTE if self.via == "note" else LOFTY_WORDS)[self.lofty]

    @property
    def mark_text(self) -> str:
        """Says what the mark IS and what it does. On a held row it decides what Send pushes; once the memo has left the
        queue, or for a row already in Lofty, it is a record only: Lofty is never touched from here (write-back is D9)."""
        if self.stale:
            return "earlier mark ignored: the memo was run again and this row changed"
        if self.mark is None:
            return f"look again: it still says {self.recheck!r}" if self.recheck else "-"
        in_lofty = self.lofty in ("sent", "already", "unconfirmed")
        held = self.phase == "held"
        if self.mark == "accept":
            return "accepted" if in_lofty else ("accepted; goes to Lofty when Send is pressed" if held else "accept recorded")
        if self.mark == "delete":
            return ("delete recorded; still in Lofty" if in_lofty else
                    "removed; will not be sent" if held else "delete recorded only")
        diff = ", ".join(f"{k} -> {v}" for k, v in (self.new_value or {}).items() if v != self.value.get(k))
        if held:
            return f"changed ({diff}); the changed version goes to Lofty when Send is pressed"
        return f"change recorded ({diff}); " + ("Lofty still has the old text" if in_lofty else "recorded only")


@dataclass
class MemoView:
    memo_id: str
    phase: str
    received_at: datetime | None
    updated_at: datetime | None
    done_at: datetime | None          # updated_at, only when phase == "applied"
    lead_id: str | None
    lead_name: str
    rows: list[Row] = field(default_factory=list)
    review_notes: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)   # every call Lofty or the guard refused, in their words
    already_applied: bool = False
    reason: str | None = None         # why held / why failed
    writes_ok: int = 0
    writes_failed: int = 0
    lead_key: str = ""
    first_name: str = ""              # the name that will be used (the client's fix, if any)
    heard: dict = field(default_factory=dict)          # the name as the transcription heard it: {firstname, lastname}
    name_edit: dict | None = None     # the client's fix: {firstname, lastname}
    name_edit_at: str | None = None
    queued: bool = False              # Send was pressed: a request is waiting for the runner
    push_error: str | None = None     # why the last Send for this memo did not go through, in plain words
    blocking: list[str] = field(default_factory=list)   # the runner's reasons it could not take this memo on its own
    lead_check: dict | None = None    # the runner's Lofty name check (D13), only while it is about the name that will be used: {status, searched, n}
    lead_check_outdated: bool = False  # a check exists but was for another name (the name was fixed since): say Lofty checks at Send
    lead_pick: dict | None = None     # the lead the client chose among several with this name (D14): that candidate {id, firstname, lastname, address}; only while it still stands
    default_due: str | None = None    # the day after the recording at the client's default time: what a note made into a reminder starts with (D17)
    plan: dict | None = None          # D17: compose.py's plan for the payload as reviewed so far: the exact words a Send would write
    plan_error: str | None = None     # why the reviewed payload could not be sent as it stands (revalidate's words)
    removed: bool = False             # D18: the client took the whole recording off the queue (a REMOVE_ROW mark); nothing from it is sent
    fp: str = ""                      # D18: Store.memo_fp while held: what the person saw of the whole recording (the Remove form carries it)


@dataclass
class QueueItem:
    memo: MemoView
    ready: bool
    unreviewed: int
    why: str                          # "" when ready; else "3 still to look at" | "needs a name" | "sending"


@dataclass
class LeadGroup:
    key: str
    name: str
    lead_id: str | None
    heard_as: list[str]
    memos: list[MemoView]


@dataclass
class DayList:
    day: date
    tz: str
    leads: list[LeadGroup]
    waiting: list[MemoView]
    attention: list[MemoView]
    sample: bool = False


# ---------------------------------------------------------------------------------------------------------------
# matching the runner's Lofty calls to rows

def _fields(c: dict) -> dict:
    f = (c.get("args") or {}).get("fields")
    return f if isinstance(f, dict) else {}


def _kind_of_call(c: dict) -> str | None:
    a, t = (c.get("args") or {}).get("action"), c.get("tool")
    if t == "manage_leads" and a == "update":
        return "lead"
    if t == "manage_leads" and a == "update_property":
        return "lead" if _fields(c).get("mailAddress") else "property"   # a mailing address belongs to the lead's row
    if t == "manage_leads" and a == "add_note":
        return "note"
    if t == "manage_tasks" and a == "create":
        return "task"
    return None


class _Calls:
    """Claims calls for rows. First by what the call says (address, due time), then, for rows still unmatched, in order."""

    def __init__(self, calls: list[dict]):
        self.items = [{"c": c, "kind": _kind_of_call(c), "used": False} for c in calls]
        self.items = [i for i in self.items if i["kind"]]

    def take(self, kind: str, pred=None) -> list[dict]:
        got = [i for i in self.items if i["kind"] == kind and not i["used"] and (pred is None or pred(i["c"]))]
        for i in got:
            i["used"] = True
        return [i["c"] for i in got]

    def take_next(self, kind: str) -> list[dict]:
        for i in self.items:
            if i["kind"] == kind and not i["used"]:
                i["used"] = True
                return [i["c"]]
        return []


def _status(matched: list[dict], already: bool) -> tuple[str, str | None]:
    if matched:
        last = matched[-1]
        if last.get("isError"):
            return "failed", str(last.get("text") or "")[:220]
        return ("unconfirmed" if last.get("confirmed") is False else "sent"), None     # D17: the writer read it back by id and did not see it
    return ("already" if already else "not_sent"), None


def _due_words(iso: str) -> str:
    dt = parse_dt(iso)
    return dt.strftime("%a %Y-%m-%d %H:%M") if dt else str(iso)


def build_rows(memo_id: str, phase: str, payload: dict, calls: list[dict], already: bool) -> list[Row]:
    """One row per change, in the order the digest lists them: lead details, properties, note, reminders."""
    specs: list[dict] = []     # each: kind, summary, words, value, via, match (call kind), pred
    lead = payload.get("lead") or {}
    modes = {m for _, m in P.MODE_KEYS}
    details = {k: v for k, v in lead.items() if v and k not in ("firstname", "lastname") and k not in modes}
    if details:
        value = dict(details)
        for num, mode in P.MODE_KEYS:     # explicit on the row, default replace: so a mark made before this existed no longer matches (it goes stale)
            if details.get(num):
                value[mode] = lead.get(mode) if lead.get(mode) in P.MODE_VALUES[mode] else "replace"
        chosen = {m: lead[m] for _, m in P.MODE_KEYS if lead.get(m)}        # a chosen replace/add: a note alone is not the number written
        specs.append(dict(kind="lead", call="lead", value=value, via=None, words="", details={**details, **chosen},
                          summary="Lead details: " + ", ".join(f"{k} {v}" for k, v in details.items())))
    for p in payload.get("properties") or []:
        buy = p.get("agent_representation") == "buy"
        bits = [f"{p[k]} {u}" for k, u in (("bd", "bd"), ("bth", "bth"), ("sqft", "sqft")) if p.get(k)]
        if p.get("value"):
            bits.append(f"${p['value']:,}" if isinstance(p["value"], (int, float)) else str(p["value"]))
        if p.get("style"):
            bits.append(str(p["style"]))
        addr = p.get("address")
        summary = f"{'Buy' if buy else 'Sell'} property: {addr or '(no address)'}" + (f" ({', '.join(bits)})" if bits else "")
        pred = None if buy or not addr else (lambda c, a=addr: str(_fields(c).get("streetAddress", "")).casefold() == a.casefold())
        specs.append(dict(kind="property", call="note" if buy else "property", value=dict(p), via="note" if buy else None,
                          words=p.get("description") or "", summary=summary, pred=pred))
    if payload.get("notes"):
        specs.append(dict(kind="note", call="note", value={"notes": payload["notes"]}, via=None,
                          words=payload["notes"], summary="Note added to the lead"))
    for r in payload.get("reminders") or []:
        due = r.get("timedueby")
        specs.append(dict(kind="reminder", call="task",
                          value={"title": r.get("title"), "message": r.get("message"), "timedueby": due}, via=None,
                          words=r.get("message") or "", summary=f"Reminder {_due_words(due)}: {r.get('title') or r.get('message')}",
                          pred=lambda c, d=due: str(_fields(c).get("endAt", "")).strip() == str(d).strip()))   # endAt is sent exactly as written

    cl = _Calls(calls)
    note_calls = [i["c"] for i in cl.items if i["kind"] == "note"]       # buy rows and the note row share these (peek, no claim)
    matched: list[list[dict] | None] = []
    for s in specs:                                                       # pass 1: by what the call says
        if s["call"] == "note":
            matched.append(note_calls)
        elif s["call"] == "lead":
            matched.append(cl.take("lead"))
        else:
            matched.append((cl.take(s["call"], s["pred"]) or None) if s.get("pred") else None)
    for n, s in enumerate(specs):                                         # pass 2: rows still unmatched, in order
        if matched[n] is None:
            matched[n] = cl.take_next(s["call"])
    rows, counts = [], {k: 0 for k in KINDS}
    for s, m in zip(specs, matched):
        if s["kind"] == "lead":      # a status per detail: a written address must not hide a phone that was skipped
            reads = [c for c in calls if c.get("tool") == "search_leads" and c.get("read_contact")]       # what the run read: "he already had it"
            lofty, err, via = P.lead_status(s["details"], (m or []) + note_calls + reads, already)
            s["via"] = via
        else:
            lofty, err = _status(m or [], already)
        i = counts[s["kind"]]
        counts[s["kind"]] += 1
        rows.append(Row(id=f"{memo_id}:{s['kind']}:{i}", memo_id=memo_id, kind=s["kind"], index=i, summary=s["summary"],
                        words=s["words"], value=s["value"], lofty=lofty, phase=phase, via=s["via"], error=err))
    return rows


def _lead_id(report, calls: list[dict]) -> str | None:
    if isinstance(report, dict) and str(report.get("lead_id") or "").strip().isdigit():
        return str(report["lead_id"]).strip()
    for c in calls:
        a = c.get("args") or {}
        for v in (a.get("lead_id"), _fields(c).get("leadId"), (a.get("ids") or [None])[0] if isinstance(a.get("ids"), list) else None):
            if str(v or "").strip().isdigit():
                return str(v).strip()
    return None


# ---------------------------------------------------------------------------------------------------------------
# the store: reads derived/, reads and writes reviews/

class Store:
    def __init__(self, client: str, data_dir: Path, home_dir: Path | None = None):
        if not SAFE_ID.match(client):
            raise ReviewError("bad client name")
        self.client = client
        self.sample = client == SAMPLE_CLIENT
        self.derived = data_dir / "derived" / client
        self.bucket = data_dir / "buckets" / client / "memos"
        self.reviews = data_dir / "reviews" / client       # outside derived/: the agent container mounts derived/ writable
        self.outbox = self.reviews / "outbox"              # one request file per memo the client sent; the runner empties it
        self.sent = self.reviews / "sent"                  # one file per memo the runner took: what was approved, as applied
        cfg =read_json(home_dir / "clients" / f"{client}.json") if home_dir else None
        cfg = cfg if isinstance(cfg, dict) else {}
        self.tz = cfg.get("timezone", DEFAULT_TZ)
        self.default_reminder_time = cfg.get("default_reminder_time", DEFAULT_REMINDER_TIME)
        self.contact_mode = cfg.get("contact_mode") is True      # same reading as the runner: only a real true

    # ---- reading ----
    def memo_ids(self) -> list[str]:
        if not self.derived.is_dir():
            return []
        return sorted(d.name for d in self.derived.iterdir() if d.is_dir() and SAFE_ID.match(d.name))   # skips .rerun-backup-* etc.

    def load_memo(self, memo_id: str) -> MemoView | None:
        if not SAFE_ID.match(memo_id):
            return None
        out = self.derived / memo_id
        state = read_json(out / "state.json")
        if not isinstance(state, dict):
            return None                                   # never processed
        meta = read_json(self.bucket / memo_id / "meta.json") or {}
        original = read_json(out / "payload.json")                 # what was heard
        phase = str(state.get("phase") or "?")
        held = phase == "held"
        payload = original
        if phase in AFTER_PUSH:                                    # what was applied: the reviewed payload, when the runner wrote one
            payload = read_json(out / "payload.apply.json") or original
        calls = read_json(out / "applied.json") if not held else None   # a held memo that came back from a push that wrote nothing has old calls: ignore them
        calls = calls if isinstance(calls, list) else []
        report = read_json(out / "apply-report.json")
        updated = parse_dt(state.get("updated_at"))
        already = bool(state.get("already_applied"))
        lead = (payload or {}).get("lead") or {}
        heard = {"firstname": ((original or {}).get("lead") or {}).get("firstname"), "lastname": ((original or {}).get("lead") or {}).get("lastname")}
        first, last = lead.get("firstname"), lead.get("lastname")
        marks = self.read_marks(memo_id)
        consumed = phase in AFTER_PUSH and (self.sent / f"{memo_id}.json").exists()   # its marks were applied to the payload: do not show them again
        nm = marks.get(f"{memo_id}:{NAME_ROW}") if held else None
        name_edit = nm["new"] if nm and nm["mark"] == "change" and nm.get("old") == heard and isinstance(nm.get("new"), dict) else None
        if name_edit:
            first, last = name_edit.get("firstname"), name_edit.get("lastname")
        name = " ".join(x for x in (first, last) if x) or "(no name)"
        mv = MemoView(memo_id=memo_id, phase=phase, received_at=parse_dt(meta.get("received_at")), updated_at=updated,
                      done_at=updated if phase == "applied" else None, lead_id=_lead_id(report, calls), lead_name=name,
                      already_applied=already,
                      reason=((state.get("error") or state.get("reason")) if phase.endswith("_failed") else (state.get("reason") or state.get("error"))),
                      writes_ok=int(state.get("writes_ok") or 0), writes_failed=int(state.get("writes_failed") or 0),
                      first_name=str(first or ""), heard=heard, name_edit=name_edit, name_edit_at=nm["at"] if name_edit else None,
                      queued=(self.outbox / f"{memo_id}.json").exists(),
                      push_error=(str(state.get("push_error"))[:300] if state.get("push_error") else None),
                      blocking=[str(b) for b in state.get("blocking") or []])
        if isinstance(payload, dict):
            mv.rows = build_rows(memo_id, phase, payload, calls, already)
            for r in mv.rows:
                r.contact = self.contact_mode
            mv.review_notes = [str(n) for n in (original or payload).get("review_notes") or []]
        for c in calls:
            if c.get("isError"):
                a = (c.get("args") or {}).get("action")
                mv.problems.append(f"{c.get('tool')}{('.' + a) if a else ''}: {str(c.get('text'))[:220]}")
        if not consumed:
            for r in mv.rows:
                ev = marks.get(r.id)
                if ev and ev["mark"] == "clear":
                    continue           # undone: unmarked, and not "stale" even if the row has changed since
                if ev and ev.get("old") != r.value:
                    r.stale = True     # `--retry` rewrites payload.json: the same id can now be a different change. Never inherit its mark.
                elif ev:
                    r.mark, r.marked_at = ev["mark"], ev["at"]
                    r.new_value = ev.get("new") if ev["mark"] in ("change", "move") else None
        if name_edit:
            self._recheck_after_name_fix(mv)
        if held:
            rm = marks.get(f"{memo_id}:{REMOVE_ROW}")
            # only for the payload it was made on: after a re-extraction (`--retry`) it is stale, like an item's mark, and never inherited
            mv.removed = bool(rm and rm["mark"] == "delete" and isinstance(rm.get("old"), dict)
                              and rm["old"].get("payload_sha") == self.payload_sha(memo_id))
            mv.fp = self.memo_fp(mv)
        if held:       # also while a Send is waiting: the runner reads the pick through this
            mv.lead_check, mv.lead_check_outdated = self._lead_check(out, first, last)
            if mv.push_error and mv.lead_check and mv.lead_check["status"] == "matched":
                mv.lead_check = None       # the last Send found no single lead by this name: "Found in Lofty" beside that would contradict it
            mv.lead_pick = self._lead_pick(marks.get(f"{memo_id}:{PICK_ROW}"), mv.lead_check)
            try:
                ctx = P.context_for(memo_id, meta, self.tz, self.default_reminder_time)
                mv.default_due = P.fix_timedueby(None, ctx, [], "due time")
                if isinstance(payload, dict):
                    mv.plan = C.compose(P.revalidate(self.final_payload(mv), ctx, self.contact_mode).payload, memo_id, self.contact_mode)
            except P.PayloadError as exc:
                mv.plan_error = str(exc)
            except Exception:   # noqa: BLE001 - the preview must never take the page down; Send checks again on its own
                mv.plan, mv.plan_error = None, "the preview could not be made"
        return mv

    @staticmethod
    def _lead_pick(mark: dict | None, lc: dict | None) -> dict | None:
        """The client's choice among several same-named leads, valid only while it is about the check the card shows: that check is for the
        name the memo will be sent under (a name fix hides it), it is the same check (`checked_at`: a new lookup voids the pick), it still
        says `several`, and the chosen lead is still one of its candidates. The id comes from the client's own mark (reviews/, which no agent
        container mounts), and the guard checks it again, live, at Send."""
        if not mark or mark.get("mark") != "change" or not isinstance(mark.get("new"), dict) or not lc or lc.get("status") != "several":
            return None
        old, new = mark.get("old"), mark["new"]
        if not isinstance(old, dict) or old.get("checked_at") != lc.get("checked_at") or not lc.get("checked_at"):
            return None
        return next((c for c in lc.get("candidates") or [] if c["id"] == str(new.get("id"))), None)

    @staticmethod
    def _lead_check(out: Path, first, last) -> tuple[dict | None, bool]:
        """derived/<memo>/lead-check.json, written by the runner (D13). It is a hint about ONE name: it is used only while that
        is the name the memo will be sent under. After a name fix it is hidden (the page cannot ask Lofty); Send checks again."""
        lc = read_json(out / "lead-check.json")
        s = lc.get("searched") if isinstance(lc, dict) else None
        if not isinstance(lc, dict) or lc.get("status") not in ("matched", "not_found", "several", "unavailable") or not isinstance(s, dict):
            return None, False
        norm = lambda v: " ".join(unicodedata.normalize("NFKC", str(v or "")).lower().split())   # noqa: E731  # the guard's own: NFKC, lower case, one space
        n = lc.get("n")
        if norm(s.get("firstname")) == norm(first) and norm(s.get("lastname")) == norm(last):
            cands = Store._candidates(lc.get("candidates")) if lc["status"] in ("matched", "several") else []
            named = lc.get("named")
            return {"status": lc["status"], "n": n if isinstance(n, int) and 0 <= n <= 100000 else 0,
                    "named": named if isinstance(named, int) and 0 <= named <= 100000 else len(cands),
                    "checked_at": str(lc.get("checked_at") or ""), "candidates": cands,
                    "searched": {"firstname": str(s.get("firstname") or ""), "lastname": str(s.get("lastname") or "")}}, False
        return None, lc["status"] != "unavailable"

    @staticmethod
    def _candidates(raw) -> list[dict]:
        """The runner's validated candidate list, checked again before the page shows or trusts it: anything unexpected drops the whole list."""
        if not isinstance(raw, list) or len(raw) > 10:
            return []
        out = []
        for c in raw:
            if not isinstance(c, dict) or set(c) != {"id", "firstname", "lastname", "address"}:
                return []
            cid, fn, ln, ad = c["id"], c["firstname"], c["lastname"], c["address"]
            if not (isinstance(cid, str) and re.fullmatch(r"[0-9]{1,16}", cid) and isinstance(fn, str) and isinstance(ln, str)
                    and len(fn) <= 60 and len(ln) <= 60 and (ad is None or (isinstance(ad, str) and 0 < len(ad) <= 260))):
                return []
            if any(unicodedata.category(ch) in ("Cf", "Cc", "Zl", "Zp") for ch in fn + ln + (ad or "")):
                return []
            out.append({"id": cid, "firstname": fn, "lastname": ln, "address": ad})
        return out

    @staticmethod
    def _recheck_after_name_fix(mv: MemoView) -> None:
        """A fixed name leaves the old spelling inside other rows (reminder titles are built from it; the note and the pasted
        message may contain it). Such a row cannot count as looked at unless it was looked at AFTER the fix: it is un-marked
        and flagged, so the misspelling cannot ship under an earlier OK."""
        olds = [heard for key, heard in (("firstname", mv.heard.get("firstname")), ("lastname", mv.heard.get("lastname")))
                if heard and len(heard) >= 2 and heard.casefold() != str((mv.name_edit or {}).get(key) or "").casefold()]
        for r in mv.rows:
            if r.mark == "delete":
                continue
            effective = r.new_value if r.mark == "change" and r.new_value else r.value
            text = " ".join(str(v) for v in effective.values() if v is not None)
            hit = next((o for o in olds if re.search(rf"(?<!\w){re.escape(o)}(?!\w)", text, re.I)), None)
            if not hit:
                continue
            marked, fixed = parse_dt(r.marked_at), parse_dt(mv.name_edit_at)
            if r.mark is None:
                r.recheck = hit
            elif marked and fixed and marked > fixed:
                continue               # looked at after the fix: the person saw the old spelling and let it stand
            else:
                r.mark, r.marked_at, r.new_value, r.recheck = None, None, None, hit

    def memos(self) -> list[MemoView]:
        views = [m for m in (self.load_memo(i) for i in self.memo_ids()) if m]
        by_name = {m.lead_name.casefold(): f"id:{m.lead_id}" for m in views if m.lead_id}
        for m in views:                                   # a memo with no lead id joins the group of the same name
            m.lead_key = f"id:{m.lead_id}" if m.lead_id else by_name.get(m.lead_name.casefold(), f"name:{m.lead_name.casefold()}")
        return views

    def open_memos(self) -> list[MemoView]:
        """Held and failed memos of EVERY day: they wait on a person, so they must not fall off the list with the date.
        A recording the client removed, while the runner has yet to close it, waits on nobody: it is left out."""
        return sorted((m for m in self.memos() if m.phase in ("held", "extracted", "apply_failed", "extract_failed") and not (m.removed and m.queued)),
                      key=lambda m: (ref_time(m), m.memo_id))

    # ---- the queue: held memos the client is looking over, and what Send does with them ----
    def readiness(self, mv: MemoView, ignore_queued: bool = False) -> tuple[bool, int, str]:
        """(ready, items still unmarked, why not). A memo is ready when every item has a decision and it has someone to go to."""
        if mv.phase != "held":
            return False, 0, "not waiting"
        if mv.queued and not ignore_queued:
            return False, 0, "sending"
        if mv.removed:                 # D18: nothing from it is sent, so there is nothing to look at and nobody needed
            return True, 0, ""
        unreviewed = sum(1 for r in mv.rows if r.mark is None)         # a stale or re-check row has no live mark: it needs a look
        if unreviewed:
            return False, unreviewed, f"{unreviewed} still to look at"
        if mv.rows and not mv.first_name:
            return False, 0, "needs a name"
        return True, 0, ""

    def queue(self) -> list[QueueItem]:
        out = []
        # A removed recording whose request is with the runner has left the client's list: it is not "on its way to Lofty" (D18).
        for m in sorted((m for m in self.memos() if m.phase == "held" and not (m.removed and m.queued)), key=lambda m: (ref_time(m), m.memo_id)):
            ready, unreviewed, why = self.readiness(m)
            out.append(QueueItem(m, ready, unreviewed, why))
        return out

    def final_payload(self, mv: MemoView) -> dict:
        """payload.json with the client's decisions applied: deleted items dropped, changed ones replaced, the name fixed.
        This is the ONE place that decides what gets sent (the runner calls it too); payload.json itself is never edited."""
        pl = copy.deepcopy(read_json(self.derived / mv.memo_id / "payload.json") or {})
        lead = pl.setdefault("lead", {})
        if mv.name_edit:
            lead["firstname"], lead["lastname"] = mv.name_edit.get("firstname"), mv.name_edit.get("lastname")
        if mv.removed:                 # D18: the whole recording was taken off the queue: nothing in it is sent
            if isinstance(lead, dict):
                for k in EDITABLE["lead"]:
                    lead[k] = None
            pl["properties"], pl["notes"], pl["reminders"] = [], None, []
            return pl
        props, rems = list(pl.get("properties") or []), list(pl.get("reminders") or [])
        drop_p: set[int] = set()
        drop_r: set[int] = set()
        to_note: list[str] = []          # items the client sent as part of the note (D17), in row order
        new_rems: list[dict] = []        # notes the client sent as a reminder
        for r in mv.rows:
            if r.mark == "move" and isinstance(r.new_value, dict):
                if r.kind == "reminder" and r.new_value.get("to") == "note":
                    drop_r.add(r.index)
                    to_note.append(C.reminder_line(r.value))
                elif r.kind == "property" and r.new_value.get("to") == "note":
                    drop_p.add(r.index)
                    to_note.append(C.property_line(r.value))
                elif r.kind == "note" and r.new_value.get("to") == "reminder":
                    pl["notes"] = None
                    new_rems.append({k: r.new_value.get(k) for k in ("timedueby", "title", "message")})
                continue
            eff = r.new_value if r.mark == "change" and r.new_value else r.value
            if r.kind == "lead":
                if r.mark in ("delete", "change"):
                    for k in EDITABLE["lead"]:
                        lead[k] = None if r.mark == "delete" else eff.get(k)
                else:        # accepted (or left as it is): the choices on the row, default replace, are part of what is sent
                    for _, mode in P.MODE_KEYS:
                        if eff.get(mode) is not None or mode in lead:
                            lead[mode] = eff.get(mode)
            elif r.kind == "property":
                if r.mark == "delete":
                    drop_p.add(r.index)
                elif r.mark == "change":
                    props[r.index] = dict(eff)
            elif r.kind == "note":
                if r.mark == "delete":
                    pl["notes"] = None
                elif r.mark == "change":
                    pl["notes"] = eff.get("notes")
            elif r.kind == "reminder":
                if r.mark == "delete":
                    drop_r.add(r.index)
                elif r.mark == "change":
                    rems[r.index] = {"timedueby": eff.get("timedueby"), "title": eff.get("title"), "message": eff.get("message")}
        pl["properties"] = [p for i, p in enumerate(props) if i not in drop_p]
        pl["reminders"] = [x for i, x in enumerate(rems) if i not in drop_r] + new_rems
        if to_note:
            pl["notes"] = "\n".join(([str(pl["notes"]).strip()] if pl.get("notes") else []) + [x for x in to_note if x])
        return pl

    def payload_sha(self, memo_id: str) -> str:
        try:
            return hashlib.sha256((self.derived / memo_id / "payload.json").read_bytes()).hexdigest()
        except OSError:
            return ""

    def marks_sha(self, memo_id: str) -> str:
        try:
            return hashlib.sha256(self.mark_path(memo_id).read_bytes()).hexdigest()
        except OSError:
            return hashlib.sha256(b"").hexdigest()

    def send(self, by: str | None = None, now: datetime | None = None) -> dict:
        """Queue every ready memo for the runner: one request file each (memo id, a hash of payload.json and of the marks).
        The runner re-reads everything, checks the hashes still match, and does the writing. Memos not ready are left alone."""
        queued: list[str] = []
        waiting = 0
        for item in self.queue():
            if item.why == "sending":
                continue
            if not item.ready:
                waiting += 1
                continue
            self._request(item.memo.memo_id, by, now)
            queued.append(item.memo.memo_id)
        return {"queued": queued, "waiting": waiting}

    def _request(self, memo_id: str, by: str | None, now: datetime | None, **extra) -> dict:
        """One request file for the runner: the memo id and a hash of payload.json and of the marks, as they are now."""
        req = {"memo_id": memo_id, "payload_sha": self.payload_sha(memo_id), "marks_sha": self.marks_sha(memo_id),
               "queued_at": (now or now_utc()).isoformat(timespec="seconds"), "by": by, **extra}
        self.outbox.mkdir(parents=True, exist_ok=True)
        tmp = self.outbox / f".{memo_id}.tmp"
        tmp.write_text(json.dumps(req) + "\n", encoding="utf-8")
        os.replace(tmp, self.outbox / f"{memo_id}.json")        # whole or not at all: the runner never sees half a request
        return req

    def memo_fp(self, mv: MemoView) -> str:
        """What the person saw of a whole recording: its payload.json and its marks. A Remove made from an older view is refused."""
        return hashlib.sha256(f"{self.payload_sha(mv.memo_id)}|{self.marks_sha(mv.memo_id)}".encode()).hexdigest()[:16]

    def remove(self, memo_id: str, by: str | None = None, now: datetime | None = None) -> dict:
        """D18 (Will, 2026-12-03: "clear payloads from the queue ... should be an option"): take one recording off the queue without
        running the others. A REMOVE_ROW mark (so final_payload sends nothing from it), then a request for this memo alone, flagged
        `remove`: the runner closes it as dismissed and never looks the lead up or writes. Nothing reaches Lofty, so it does not wait
        for Run (D8 is about what reaches Lofty). Not undone from the page: the page asks first."""
        mv = self.load_memo(memo_id) if SAFE_ID.match(memo_id) else None
        if mv is None:
            raise ReviewError("unknown recording")
        if mv.phase != "held":
            raise ReviewError("that recording is no longer waiting")
        if mv.queued:
            raise ReviewError("that recording is on its way to Lofty")
        event = {"type": "mark", "row_id": f"{memo_id}:{REMOVE_ROW}", "memo_id": memo_id, "kind": "memo", "mark": "delete",
                 "old": {"payload_sha": self.payload_sha(memo_id)}, "new": None, "checks": [], "memo_phase": mv.phase, "lofty": "not_sent",
                 "effect": "removes the recording: nothing from it is sent", "by": by,
                 "at": (now or now_utc()).isoformat(timespec="microseconds")}
        self._append(memo_id, event)
        self._request(memo_id, by, now, remove=True)
        return event

    def days_with_changes(self) -> list[date]:
        """The client-time days on which something was applied, oldest first."""
        zone = ZoneInfo(self.tz)
        return sorted({m.done_at.astimezone(zone).date() for m in self.memos() if m.phase == "applied" and m.done_at})

    def orphaned_marks(self) -> list[dict]:
        """Marks whose row no longer exists (a re-extract dropped it). Kept in the file, never shown to the client."""
        out: list[dict] = []
        if not self.reviews.is_dir():
            return out
        for f in sorted(self.reviews.glob("*.jsonl")):
            mv = self.load_memo(f.stem)
            live = ({r.id for r in mv.rows} | {f"{f.stem}:{NAME_ROW}", f"{f.stem}:{PICK_ROW}", f"{f.stem}:{REMOVE_ROW}"}) if mv else set()
            for row_id, ev in self.read_marks(f.stem).items():
                if row_id not in live and ev["mark"] != "clear":
                    out.append({"row_id": row_id, "mark": ev["mark"], "at": ev["at"]})
        return out

    def day_list(self, day: date) -> DayList:
        zone = ZoneInfo(self.tz)
        done, waiting, attention = [], [], []
        for m in self.memos():
            if m.phase == "applied":
                if m.done_at and m.done_at.astimezone(zone).date() == day:
                    done.append(m)
                continue
            ref = m.received_at or m.updated_at
            if ref and ref.astimezone(zone).date() == day:
                (waiting if m.phase in ("held", "extracted") else attention).append(m)
        groups: dict[str, LeadGroup] = {}
        for m in sorted(done, key=lambda m: (m.done_at, m.memo_id)):
            g = groups.setdefault(m.lead_key, LeadGroup(m.lead_key, m.lead_name, m.lead_id, [], []))
            g.memos.append(m)
            if m.lead_name != g.name and m.lead_name not in g.heard_as:
                g.heard_as.append(m.lead_name)
        leads = sorted(groups.values(), key=lambda g: (g.name.casefold(), g.key))
        by_time = lambda m: (ref_time(m), m.memo_id)  # noqa: E731
        return DayList(day, self.tz, leads, sorted(waiting, key=by_time), sorted(attention, key=by_time), sample=self.sample)

    # ---- marks ----
    def mark_path(self, memo_id: str) -> Path:
        return self.reviews / f"{memo_id}.jsonl"

    def read_marks(self, memo_id: str) -> dict[str, dict]:
        latest: dict[str, dict] = {}
        try:
            lines = self.mark_path(memo_id).read_text(encoding="utf-8").split("\n")
        except OSError:
            return latest
        for line in lines:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev, dict) and ev.get("type") == "mark" and ev.get("row_id") and ev.get("mark") in MARKS:
                latest[ev["row_id"]] = ev                  # later lines win
        return latest

    def find_row(self, row_id: str) -> tuple[MemoView, Row]:
        parts = str(row_id).rsplit(":", 2)
        if len(parts) != 3:
            raise ReviewError("unknown row")
        mv = self.load_memo(parts[0])
        row = next((r for r in (mv.rows if mv else []) if r.id == row_id), None)
        if mv is None or row is None:
            raise ReviewError("unknown row")
        return mv, row

    def add_mark(self, row_id: str, mark: str, new: dict | None = None, by: str | None = None, now: datetime | None = None) -> dict:
        if mark not in MARKS:
            raise ReviewError(f"mark must be one of: {', '.join(MARKS)}")
        if str(row_id).endswith(":" + NAME_ROW):
            if mark not in ("change", "clear"):
                raise ReviewError("a name can only be changed (or the change undone)")
            return self.add_name(str(row_id)[: -len(NAME_ROW) - 1], new, clear=(mark == "clear"), by=by, now=now)
        if str(row_id).endswith(":" + PICK_ROW):
            if mark not in ("change", "clear"):
                raise ReviewError("a lead can only be chosen (or the choice undone)")
            return self.add_pick(str(row_id)[: -len(PICK_ROW) - 1], new, clear=(mark == "clear"), by=by, now=now)
        if str(row_id).endswith(":" + REMOVE_ROW):
            if mark != "delete" or new:
                raise ReviewError("a recording can only be removed")
            return self.remove(str(row_id)[: -len(REMOVE_ROW) - 1], by=by, now=now)
        mv, row = self.find_row(row_id)
        if mark == "move" and row.mark == "change":
            raise ReviewError("this one was changed: undo the change first, then send it as another kind")
        if mark == "accept" and row.mark == "change":
            # The page shows only Undo on an edited row, and a stale tab fails its fingerprint, so this is not reachable from the page. It is
            # refused here too: a bare accept after an edit would drop the edit, and with it a replace-or-add choice.
            raise ReviewError("this one was changed: undo the change first, or leave it as it is")
        resulting, checks = None, []
        if mark == "change":
            resulting, checks = self._changed_value(mv, row, new)
        elif mark == "move":
            resulting, checks = self._moved_value(mv, row, new)
        elif new:
            raise ReviewError("only a change carries new values")
        event = {"type": "mark", "row_id": row.id, "memo_id": mv.memo_id, "kind": row.kind, "mark": mark,
                 "old": row.value, "new": resulting, "checks": checks, "memo_phase": row.phase, "lofty": row.lofty,
                 "effect": "decides what Send pushes" if row.phase == "held" else "recorded only",
                 "by": by, "at": (now or now_utc()).isoformat(timespec="microseconds")}   # fine enough to order a name fix against a mark made seconds later
        self._append(mv.memo_id, event)
        return event

    def _append(self, memo_id: str, event: dict) -> None:
        self.reviews.mkdir(parents=True, exist_ok=True)
        with open(self.mark_path(memo_id), "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def add_name(self, memo_id: str, new: dict | None, clear: bool = False, by: str | None = None, now: datetime | None = None) -> dict:
        """Fix (or undo the fix of) the lead's name on a memo that is still in the queue. The name is who the changes are for,
        so it is checked here and again by the runner, and it is not required to appear in the transcript: the corrected
        spelling, by design, does not."""
        mv = self.load_memo(memo_id) if SAFE_ID.match(memo_id) else None
        if mv is None:
            raise ReviewError("unknown row")
        if mv.phase != "held":
            raise ReviewError("that recording is no longer waiting: change the name in Lofty")
        if mv.queued:
            raise ReviewError("that recording is on its way to Lofty")
        resulting = None
        if not clear:
            if not isinstance(new, dict):
                raise ReviewError("a name change needs the new name")
            resulting = {}
            for k in ("firstname", "lastname"):
                v = _coerce(k, new.get(k))
                v = " ".join(v.split()) if v else None
                if v and len(v) > P.NAME_MAX:
                    raise ReviewError(f"a name can be at most {P.NAME_MAX} characters")
                resulting[k] = v
            if not resulting["firstname"]:
                raise ReviewError("a first name is needed")
            if resulting == mv.heard:
                raise ReviewError("nothing changed")
        event = {"type": "mark", "row_id": f"{memo_id}:{NAME_ROW}", "memo_id": memo_id, "kind": "name",
                 "mark": "clear" if clear else "change", "old": mv.heard, "new": resulting, "checks": [], "memo_phase": mv.phase,
                 "lofty": "not_sent", "effect": "decides who Send writes to", "by": by,
                 "at": (now or now_utc()).isoformat(timespec="microseconds")}
        self._append(memo_id, event)
        return event

    def add_pick(self, memo_id: str, new: dict | None, clear: bool = False, by: str | None = None, now: datetime | None = None) -> dict:
        """Choose (or undo the choice of) which lead Send writes to, when the name search found several (decision D14). `new` is {"cand": index
        into the card's candidate list}. The mark stores the lead id itself (this tree is never mounted into an agent) and the check it was made
        from, so a new lookup, a name fix or a changed list voids it. The guard checks the id again, live, at Send."""
        mv = self.load_memo(memo_id) if SAFE_ID.match(memo_id) else None
        if mv is None:
            raise ReviewError("unknown row")
        if mv.phase != "held":
            raise ReviewError("that recording is no longer waiting")
        if mv.queued:
            raise ReviewError("that recording is on its way to Lofty")
        lc = mv.lead_check
        resulting, old = None, None
        if clear:
            old = {"checked_at": (lc or {}).get("checked_at")}
        else:
            if not lc or lc.get("status") != "several" or not lc.get("candidates"):
                raise ReviewError("there is no list of leads to choose from")
            idx = (new or {}).get("cand")
            if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < len(lc["candidates"]):
                raise ReviewError("that lead is not in the list")
            cand = lc["candidates"][idx]
            resulting = {"id": cand["id"], "cand": idx}
            old = {"searched": lc["searched"], "checked_at": lc["checked_at"]}
        event = {"type": "mark", "row_id": f"{memo_id}:{PICK_ROW}", "memo_id": memo_id, "kind": "pick",
                 "mark": "clear" if clear else "change", "old": old, "new": resulting, "checks": [], "memo_phase": mv.phase,
                 "lofty": "not_sent", "effect": "decides which lead Send writes to", "by": by,
                 "at": (now or now_utc()).isoformat(timespec="microseconds")}
        self._append(memo_id, event)
        return event

    def _changed_value(self, mv: MemoView, row: Row, new: dict | None) -> tuple[dict, list[str]]:
        if not isinstance(new, dict) or not new:
            raise ReviewError("a change needs the new value")
        allowed = EDITABLE[row.kind]
        bad = [k for k in new if k not in allowed]
        if bad:
            raise ReviewError(f"cannot change {', '.join(sorted(bad))} on a {row.kind} row (can change: {', '.join(allowed)})")
        result, checks = dict(row.value), []
        for k, v in new.items():
            result[k] = _coerce(k, v)
        result = {k: v for k, v in result.items() if v is not None or k in row.value}   # clearing a field keeps its key
        if row.kind == "lead":
            for num, mode in P.MODE_KEYS:
                if result.get(num) is None:
                    result.pop(mode, None)                      # a choice with nothing to apply it to
                elif result.get(mode) is None:
                    result[mode] = "replace"                    # a number typed into an empty field: the default
        if row.kind == "note" and not str(result.get("notes") or "").strip():
            raise ReviewError("a note cannot be empty: mark it delete instead")
        if row.kind == "reminder":
            result["timedueby"], checks = self._check_due(mv, result.get("timedueby"))
            for k in ("title", "message"):
                if not str(result.get(k) or "").strip():
                    raise ReviewError(f"a reminder needs a {k}")
        if result == row.value:
            raise ReviewError("nothing changed")
        return result, checks

    def _moved_value(self, mv: MemoView, row: Row, new: dict | None) -> tuple[dict, list[str]]:
        """What a `move` mark records. Refused, never defaulted: a kind a row cannot become, extra fields, a reminder without its words or a real date."""
        to = (new or {}).get("to") if isinstance(new, dict) else None
        if to not in MOVES.get(row.kind, ()):
            raise ReviewError(f"a {row.kind} cannot be sent as a {to or 'something else'}")
        if row.kind == "property" and row.value.get("agent_representation") == "buy":
            raise ReviewError("a buy-side property already goes into the note")
        if to == "note":
            if set(new) != {"to"}:
                raise ReviewError("moving to the note carries nothing else")
            return {"to": "note"}, []
        bad = set(new) - {"to", "title", "message", "timedueby"}
        if bad:
            raise ReviewError(f"cannot set {', '.join(sorted(bad))} on a reminder")
        title = str(new.get("title") or "").strip()
        message = str(new.get("message") or "").strip()
        if not title or not message:
            raise ReviewError("a reminder needs a title and its words")
        due, checks = self._check_due(mv, new.get("timedueby"))
        return {"to": "reminder", "title": title[:200], "message": message, "timedueby": due}, checks

    def _check_due(self, mv: MemoView, raw) -> tuple[str, list[str]]:
        m = P.TIMEDUE_RE.match(str(raw or "").strip())
        if not m:
            raise ReviewError("the due time must look like 2026-12-04T14:00:00-08:00 (a date, optionally with a time)")
        y, mo, d, h, mi, *_ = m.groups()
        try:
            date(int(y), int(mo), int(d))
        except ValueError:
            raise ReviewError("that date does not exist") from None
        meta = read_json(self.bucket / mv.memo_id / "meta.json")
        ctx = P.context_for(mv.memo_id, meta, self.tz, self.default_reminder_time)
        notes: list[str] = []
        fixed = P.fix_timedueby(raw, ctx, notes, "due time")      # puts the right offset on it, as the runner does
        return fixed, notes


def ref_time(m: MemoView) -> datetime:
    return m.received_at or m.updated_at or datetime.min.replace(tzinfo=timezone.utc)


def _coerce(key: str, value):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if value == "" or value.lower() in ("null", "none"):
            return None
        if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
            raise ReviewError("control characters are not allowed")
    if key in ("bd", "sqft", "value"):
        n = P._num(value, True)
        if n is None:
            raise ReviewError(f"{key} must be a number")
        return n
    if key in ("phone_mode", "email_mode", "address_mode"):
        mode = str(value).strip().lower()
        if mode not in P.MODE_VALUES[key]:
            raise ReviewError("choose " + " or ".join(P.MODE_VALUES[key]))
        return mode
    if key == "bth":
        n = P._num(value, False)
        if n is None:
            raise ReviewError("bth must be a number")
        return n
    return value if isinstance(value, str) else str(value)


# ---------------------------------------------------------------------------------------------------------------
# the day list as markdown (the page will show the same thing)

def _cell(text) -> str:
    return str(text or "").replace("|", "/").replace("\n", " ")


def _rows_table(rows: list[Row]) -> list[str]:
    lines = ["| Change | What he said | In Lofty | Your mark | id |", "|---|---|---|---|---|"]
    for r in rows:
        lofty = r.lofty_text + (f": {r.error}" if r.error else "")
        lines.append(f"| {_cell(r.summary)} | {_cell(r.words)} | {_cell(lofty)} | {_cell(r.mark_text)} | `{r.id.split(':', 1)[1]}` |")
    return lines


def _memo_block(m: MemoView, tz: ZoneInfo, heading: str) -> list[str]:
    lines = [heading, ""]
    if m.reason and m.phase != "applied":
        lines += [f"Status: **{m.phase}**: {m.reason}", ""]
    if m.already_applied and m.writes_ok == 0:
        lines += ["This memo was run a second time and wrote nothing new: its changes were already in Lofty. The time above is the second run; the original time is not recorded.", ""]
    if m.rows:
        lines += _rows_table(m.rows) + [""]
    if m.problems:
        lines += ["Refused or failed (Lofty's or the guard's own answer):"] + [f"- {p}" for p in m.problems] + [""]
    if m.review_notes:
        lines += ["Review notes (the model's doubts about this memo):"] + [f"- {n}" for n in m.review_notes] + [""]
    return lines


def render_markdown(dl: DayList) -> str:
    tz = ZoneInfo(dl.tz)
    out = ([f"> **{SAMPLE_LINE}**", ""] if dl.sample else []) + [f"# Day list: {dl.day.strftime('%a %Y-%m-%d')} ({dl.tz})", "",
           "By lead name, then in the order done. Times are when each memo's changes were applied.", ""]
    if not (dl.leads or dl.waiting or dl.attention):
        out += ["Nothing was changed on this day.", ""]
    for g in dl.leads:
        also = f" (also heard as: {', '.join(g.heard_as)})" if g.heard_as else ""
        out += [f"## {g.name}{also}" + (f" · lead {g.lead_id}" if g.lead_id else ""), ""]
        for m in g.memos:
            t = m.done_at.astimezone(tz).strftime("%H:%M")
            out += _memo_block(m, tz, f"### {t} · memo {m.memo_id}" + (" · run again, nothing new" if m.already_applied and not m.writes_ok else ""))
    if dl.waiting:
        out += ["## Waiting to send (not in Lofty yet)", ""]
        for m in dl.waiting:
            out += _memo_block(m, tz, f"### {m.lead_name} · memo {m.memo_id} · {m.phase}")
    if dl.attention:
        out += ["## Needs attention", ""]
        for m in dl.attention:
            out += _memo_block(m, tz, f"### {m.lead_name} · memo {m.memo_id} · {m.phase}")
    return "\n".join(out).rstrip() + "\n"


# ---------------------------------------------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--client", required=True)
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "/srv/declankify"))
    ap.add_argument("--home-dir", default=os.environ.get("DECLANKIFY_HOME", "/opt/declankify"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("day", help="the day list as markdown")
    d.add_argument("--day", help="YYYY-MM-DD in the client's time zone (default: today there)")
    sub.add_parser("orphans", help="marks whose row no longer exists (the client never sees these)")
    sub.add_parser("queue", help="the held memos: ready to send, or what is left to look at")
    sub.add_parser("send", help="queue every ready memo for the runner (what the page's Send button does)")
    m = sub.add_parser("mark", help="record a mark on one row")
    m.add_argument("row_id")
    m.add_argument("mark", choices=MARKS)
    m.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="for change: a new value (repeatable)")
    m.add_argument("--by")
    a = ap.parse_args(argv)
    try:
        store = Store(a.client, Path(a.data_dir), Path(a.home_dir))
        if a.cmd == "day":
            day = date.fromisoformat(a.day) if a.day else datetime.now(ZoneInfo(store.tz)).date()
            sys.stdout.write(render_markdown(store.day_list(day)))
            return 0
        if a.cmd == "orphans":
            found = store.orphaned_marks()
            print("\n".join(f"{o['row_id']}  {o['mark']}  {o['at']}" for o in found) or "(none)")
            return 0
        if a.cmd == "queue":
            items = store.queue()
            print("\n".join(f"{i.memo.memo_id}  {i.memo.lead_name}  {'READY' if i.ready else i.why}" + (f"  (not sent last time: {i.memo.push_error})" if i.memo.push_error else "")
                            for i in items) or "(nothing waiting)")
            return 0
        if a.cmd == "send":
            res = store.send(by="cli")
            print(f"queued {len(res['queued'])} memo(s) for the runner: {', '.join(res['queued']) or '-'}; {res['waiting']} still waiting for a decision."
                  " Nothing has been written to Lofty: the runner does that when it picks the requests up.")
            return 0
        new = {}
        for kv in a.set:
            k, sep, v = kv.partition("=")
            if not sep:
                raise ReviewError(f"--set wants KEY=VALUE, got {kv!r}")
            new[k] = v
        ev = store.add_mark(a.row_id, a.mark, new or None, by=a.by)
        print(f"recorded: {ev['mark']} on {ev['row_id']} ({ev['effect']}; nothing was sent to Lofty)")   # a mark never sends: Send does
        return 0
    except (ReviewError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
