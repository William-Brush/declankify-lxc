"""Checks and normalises what the extract step returns, before anything can reach Lofty.

The model writes the memo JSON (rules: memo-to-json-flow/3-step.md). This module is the program that
"rechecks every offset after you": it parses the reply, rebuilds the object with exactly the fields the
map defines, recomputes every time-zone offset from the real calendar (Run 3 of the Lyceum test got
Mar 1, 2027 wrong), and flags values that cannot be found in the transcript. Standard library only.

Nothing here talks to a model, to Lofty or to the network.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

LEAD_KEYS = ("firstname", "lastname", "address", "phonenumber", "email")
# Replace or add (contact mode): what to do with a phone number or an email the lead already has. Set only by the client on the review page
# (the model's reply never carries them: `normalise` builds the lead from LEAD_KEYS alone). Absent means "not chosen"; the page always chooses.
CONTACT_MODES = ("replace", "add")
MODE_KEYS = (("phonenumber", "phone_mode"), ("email", "email_mode"), ("address", "address_mode"))
# What each choice may be. A mailing address is one per lead: "replace" makes the new one his mailing address (Lofty adds it as a property with
# the mailing flag and the old one stays as an ordinary property: probed on the test lead 2026-11-30); "keep" leaves his current one (D17).
MODE_VALUES = {"phone_mode": CONTACT_MODES, "email_mode": CONTACT_MODES, "address_mode": ("replace", "keep")}
MODE_NOUN = {"phonenumber": "phone number", "email": "email", "address": "address"}
CONTACT_TAG = "[contact-change "     # the audit note's tag; deliberately not "[memo <id>]" so a note written before a failed update is not "already applied"
PROPERTY_KEYS = ("agent_representation", "address", "bd", "bth", "sqft", "style", "value", "daysonmarket", "description")
TOP_KEYS = ("lead", "properties", "notes", "reminders", "review_notes")

MEMO_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,15}-(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})-[A-Za-z0-9]+$")
# Unambiguous "when" phrases. Day and month names are not listed: they can be part of a name ("Friday thank you card list").
TITLE_TIME_RE = re.compile(
    r"(?<!\w)(tomorrow|tonight|today|next (?:week|month|year)|in \d+ (?:days?|weeks?|months?|years?)"
    r"|at \d{1,2}(?::\d{2})? ?(?:a\.?m\.?|p\.?m\.?))(?!\w)", re.I)
TIMEDUE_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?)?\s*(Z|[+-]\d{2}:?\d{2})?$"
)


class PayloadError(Exception):
    """The reply cannot be used at all (not JSON, wrong shape). The runner may retry once."""


@dataclass
class Context:
    """What the runner knows about one memo before the model sees it."""

    memo_id: str
    recorded: date
    tz: str
    default_reminder_time: str  # "HH:MM"
    date_source: str            # "memo_id" | "received_at" | "today"

    def header(self, step: str) -> str:
        return (
            f"STEP: {step}\n"
            f"MEMO ID: {self.memo_id}\n"
            f"RECORDING DATE: {self.recorded.strftime('%A')} {self.recorded.isoformat()} (source: {self.date_source})\n"
            f"TIME ZONE: {self.tz}\n"
            f"DEFAULT REMINDER TIME: {self.default_reminder_time}\n"
        )


def context_for(memo_id: str, meta: dict | None, tz: str, default_reminder_time: str, now: datetime | None = None) -> Context:
    """Recording date from the memo_id (phone-local), else meta.received_at (UTC, converted), else today."""
    zone = ZoneInfo(tz)
    m = MEMO_ID_RE.match(memo_id)
    if m:
        try:
            return Context(memo_id, date(int(m[1]), int(m[2]), int(m[3])), tz, default_reminder_time, "memo_id")
        except ValueError:
            pass
    received = (meta or {}).get("received_at")
    if isinstance(received, str):
        try:
            dt = datetime.fromisoformat(received.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return Context(memo_id, dt.astimezone(zone).date(), tz, default_reminder_time, "received_at")
        except ValueError:
            pass
    today = (now or datetime.now(zone)).astimezone(zone).date()
    return Context(memo_id, today, tz, default_reminder_time, "today")


def parse_reply(text: str) -> tuple[dict, bool]:
    """Pull the one JSON object out of the model's reply. Returns (object, had_stray_text)."""
    t = (text or "").strip()
    fence = re.match(r"^```(?:json)?\s*\n(.*?)\n```\s*$", t, re.S)
    if fence:
        t = fence.group(1).strip()
    start = t.find("{")
    if start < 0:
        raise PayloadError("the reply contains no JSON object")
    try:
        obj, end = json.JSONDecoder().raw_decode(t[start:])
    except ValueError as exc:
        raise PayloadError(f"the reply is not valid JSON: {exc}") from None
    if not isinstance(obj, dict):
        raise PayloadError("the reply JSON is not an object")
    stray = (t[:start] + t[start + end:]).strip()
    return obj, bool(stray) and not fence


def _s(v) -> str | None:
    if v is None or isinstance(v, (dict, list, bool)):
        return None
    s = str(v).strip()
    return None if s == "" or s.lower() in ("null", "none", "n/a") else s


def _num(v, as_int: bool):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(round(v)) if as_int else float(v)
    digits = re.sub(r"[^\d.]", "", str(v))
    if digits.count(".") > 1 or not re.search(r"\d", digits):
        return None
    f = float(digits)
    return int(round(f)) if as_int else f


def _offset(dt: datetime) -> str:
    off = dt.utcoffset() or timedelta(0)
    total = int(off.total_seconds() // 60)
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"{sign}{total // 60:02d}:{total % 60:02d}"


def fix_timedueby(raw, ctx: Context, notes: list[str], label: str) -> str:
    """Return ISO 8601 with the correct offset for ctx.tz. Corrections are written into `notes`."""
    zone = ZoneInfo(ctx.tz)
    hh, mm = (int(x) for x in ctx.default_reminder_time.split(":"))
    m = TIMEDUE_RE.match(str(raw).strip()) if raw is not None else None
    if not m:
        d = ctx.recorded + timedelta(days=1)
        wall = datetime(d.year, d.month, d.day, hh, mm, tzinfo=zone)
        notes.append(f"[check] {label}: the date {raw!r} was unreadable, so the day after the recording at the default time was used.")
        return wall.strftime("%Y-%m-%dT%H:%M:%S") + _offset(wall)
    y, mo, d_, h, mi, sec, given = m.groups()
    try:
        wall = datetime(int(y), int(mo), int(d_), int(h) if h else hh, int(mi) if mi else mm, int(sec) if sec else 0, tzinfo=zone)
    except ValueError:
        d = ctx.recorded + timedelta(days=1)
        wall = datetime(d.year, d.month, d.day, hh, mm, tzinfo=zone)
        notes.append(f"[check] {label}: the date {raw!r} does not exist, so the day after the recording at the default time was used.")
        return wall.strftime("%Y-%m-%dT%H:%M:%S") + _offset(wall)
    right = _offset(wall)
    if h is None:
        notes.append(f"[check] {label}: no time of day, so the default {ctx.default_reminder_time} was used.")
    if given is None:
        notes.append(f"[check] {label}: no time-zone offset given, {right} added.")
    elif given == "Z":
        notes.append(f"[check] {label}: 'Z' (UTC) was read as {ctx.tz} wall-clock time, offset {right}.")
    else:
        g = given if ":" in given else given[:3] + ":" + given[3:]
        if g != right:
            notes.append(f"[check] {label}: offset {g} corrected to {right} for {ctx.tz} on {wall.date().isoformat()}.")
    if wall.date() < ctx.recorded:
        notes.append(f"[check] {label}: the due date {wall.date().isoformat()} is before the recording date {ctx.recorded.isoformat()}.")
    return wall.strftime("%Y-%m-%dT%H:%M:%S") + right


@dataclass
class Checked:
    payload: dict
    notes_added: list[str] = field(default_factory=list)
    blocking: list[str] = field(default_factory=list)  # reasons not to apply automatically


def _in_transcript(value: str, transcript: str) -> bool:
    return value.casefold() in transcript.casefold()


def _squash(s: str) -> str:
    """Compare text the way a person would: curly quotes, runs of spaces and letter case do not matter."""
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", s).strip().casefold()


def _verbatim(piece: str, transcript: str) -> bool:
    """True if `piece` was pasted from the transcript (trailing punctuation aside)."""
    return _squash(piece).rstrip(".!?,;: ") in _squash(transcript)


def _property_item(p: dict, rep: str) -> dict:
    return {
        "agent_representation": rep,
        "address": _s(p.get("address")),
        "bd": _num(p.get("bd"), True),
        "bth": _num(p.get("bth"), False),
        "sqft": _num(p.get("sqft"), True),
        "style": _s(p.get("style")),
        "value": _num(p.get("value"), True),
        "daysonmarket": _num(p.get("daysonmarket"), True),
        "description": _s(p.get("description")),
    }


def normalise(obj: dict, ctx: Context, transcript: str) -> Checked:
    """Rebuild the payload with exactly the mapped fields, fix times, flag what the transcript doesn't back."""
    added: list[str] = []
    blocking: list[str] = []

    extra = [k for k in obj if k not in TOP_KEYS]
    if extra:
        added.append(f"[check] fields outside the map were dropped: {', '.join(sorted(extra))}.")

    src_lead = obj.get("lead") if isinstance(obj.get("lead"), dict) else {}
    lead = {k: _s(src_lead.get(k)) for k in LEAD_KEYS}
    if not isinstance(obj.get("lead"), dict):
        added.append("[check] the reply had no lead object; every lead field is null.")

    if lead["firstname"] is None:
        blocking.append("no lead name was found in the memo")
    elif not _in_transcript(lead["firstname"], transcript):
        blocking.append(f"lead first name {lead['firstname']!r} does not appear in the transcript")
        added.append(f"[check] lead first name {lead['firstname']!r} was not found in the transcript.")
    if lead["lastname"] and not _in_transcript(lead["lastname"], transcript):
        added.append(f"[check] lead last name {lead['lastname']!r} was not found in the transcript.")
    if lead["email"] and not _in_transcript(lead["email"], transcript):
        added.append(f"[check] email {lead['email']!r} was not found in the transcript.")
    if lead["phonenumber"]:
        want = re.sub(r"\D", "", lead["phonenumber"])
        if want and want not in re.sub(r"\D", "", transcript):
            added.append(f"[check] phone number {lead['phonenumber']!r} was not found in the transcript.")

    props = []
    for i, p in enumerate(obj.get("properties") if isinstance(obj.get("properties"), list) else [], 1):
        if not isinstance(p, dict):
            continue
        rep = (_s(p.get("agent_representation")) or "").lower()
        if rep not in ("buy", "sell"):
            added.append(f"[check] property {i} ({_s(p.get('address'))!r}) was dropped: agent_representation must be buy or sell, got {p.get('agent_representation')!r}.")
            continue
        item = _property_item(p, rep)
        if item["address"] and not _in_transcript(item["address"], transcript):
            added.append(f"[check] property address {item['address']!r} was not found verbatim in the transcript.")
        if not any(item.get(k) is not None for k in ("address", "bd", "bth", "sqft", "style", "value")):
            added.append(f"[check] property {i} has no address or details, so it may belong in the note instead "
                         "(delete it here and add its words to the note if so).")
        props.append(item)

    notes = obj.get("notes")
    if isinstance(notes, list):
        notes = " ".join(str(x).strip() for x in notes if str(x).strip())
        added.append("[check] notes came as a list and were joined into one string.")
    notes = _s(notes)

    reminders = []
    for i, r in enumerate(obj.get("reminders") if isinstance(obj.get("reminders"), list) else [], 1):
        if not isinstance(r, dict):
            continue
        msg = _s(r.get("message"))
        if msg is None:
            added.append(f"[check] reminder {i} had no message and was dropped.")
            continue
        label = f"reminder {i} ({msg[:40]!r})"
        title = _s(r.get("title"))
        if title is None:
            title = msg
            added.append(f"[check] {label}: no title was given, so the message was used as the title.")
        else:
            if lead["firstname"] and lead["firstname"].casefold() not in title.casefold():
                added.append(f"[check] {label}: the title does not name the lead ({lead['firstname']}).")
            when = TITLE_TIME_RE.search(title)
            if when:
                added.append(f"[check] {label}: the title includes time words ({when.group(0)!r}); the due date already carries them.")
        if not _verbatim(msg, transcript):
            added.append(f"[check] {label}: the message is not word for word from the transcript.")
        reminders.append({"timedueby": fix_timedueby(r.get("timedueby"), ctx, added, label), "title": title, "message": msg})

    review = [str(x).strip() for x in (obj.get("review_notes") if isinstance(obj.get("review_notes"), list) else []) if str(x).strip()]
    if ctx.date_source == "today":
        added.append("[check] no recording date could be read from the memo id or its metadata, so today's date was used.")
    elif ctx.date_source == "received_at":
        added.append("[check] the recording date comes from the server's receive time, not the phone's memo id.")

    payload = {
        "lead": lead,
        "properties": props,
        "notes": notes,
        "reminders": reminders,
        "review_notes": review + added,
    }
    return Checked(payload, added, blocking)


def for_apply(payload: dict, contact: bool = False) -> dict:
    """What the apply step sees: the payload without review_notes (they never go to Lofty). With contact mode off the replace/add choices are
    left out too, so the apply run sees exactly what it saw before the feature existed."""
    out = {k: v for k, v in payload.items() if k != "review_notes"}
    if not contact and isinstance(out.get("lead"), dict):
        out["lead"] = {k: v for k, v in out["lead"].items() if k not in dict(MODE_KEYS).values()}
    return out


NAME_MAX = 30   # Lofty keeps 30 characters of each name (lofty-mapping.md)


def revalidate(obj: dict, ctx: Context, contact: bool = False) -> Checked:
    """Rebuild a payload that a person has reviewed and edited, just before it is applied.

    Same shape and the same time-zone rules as `normalise`, but NO transcript checks: a name the client corrected is, by
    design, not in the transcript (that is why it needed correcting). Raises PayloadError when it cannot be used.
    With `contact` (contact mode on) every phone number and email must carry the client's replace-or-add choice: a path that skipped the
    review row must not turn into a replace by omission. A value that is neither is refused, never defaulted."""
    if not isinstance(obj, dict):
        raise PayloadError("the reviewed payload is not an object")
    added: list[str] = []
    src = obj.get("lead") if isinstance(obj.get("lead"), dict) else {}
    lead = {k: _s(src.get(k)) for k in LEAD_KEYS}
    if lead["firstname"] is None:
        raise PayloadError("the lead has no first name")
    for num, mode in MODE_KEYS:
        raw = _s(src.get(mode))
        if raw is not None and raw.lower() not in MODE_VALUES[mode]:
            raise PayloadError(f"{mode} must be {' or '.join(MODE_VALUES[mode])}")
        if lead[num] is None:
            continue                      # a choice with nothing to apply it to is dropped
        if raw is not None:
            lead[mode] = raw.lower()
        elif contact:
            raise PayloadError(f"the {MODE_NOUN[num]} has no {'replace-or-keep' if mode == 'address_mode' else 'replace-or-add'} choice")
    for k in ("firstname", "lastname"):
        if lead[k] and len(lead[k]) > NAME_MAX:
            raise PayloadError(f"the {k} is longer than {NAME_MAX} characters, which is all Lofty keeps")
    props = []
    for i, p in enumerate(obj.get("properties") if isinstance(obj.get("properties"), list) else [], 1):
        if not isinstance(p, dict):
            continue
        rep = (_s(p.get("agent_representation")) or "").lower()
        if rep not in ("buy", "sell"):
            raise PayloadError(f"property {i}: agent_representation must be buy or sell")
        props.append(_property_item(p, rep))
    reminders = []
    for i, r in enumerate(obj.get("reminders") if isinstance(obj.get("reminders"), list) else [], 1):
        if not isinstance(r, dict):
            continue
        msg, title = _s(r.get("message")), _s(r.get("title"))
        if msg is None or title is None:
            raise PayloadError(f"reminder {i} needs both a title and a message")
        reminders.append({"timedueby": fix_timedueby(r.get("timedueby"), ctx, added, f"reminder {i}"), "title": title, "message": msg})
    review = [str(x).strip() for x in (obj.get("review_notes") if isinstance(obj.get("review_notes"), list) else []) if str(x).strip()]
    payload = {"lead": lead, "properties": props, "notes": _s(obj.get("notes")), "reminders": reminders, "review_notes": review + added}
    return Checked(payload, added, [])


def has_content(payload: dict) -> bool:
    """True if there is anything left to write to Lofty (the name alone is not a change)."""
    lead = payload.get("lead") or {}
    return bool(any(lead.get(k) for k in ("address", "phonenumber", "email")) or payload.get("properties")
                or payload.get("notes") or payload.get("reminders"))


# ---------------------------------------------------------------------------------------------------------------
# what happened to the lead's contact details (shared by the digest and the review page)

LEAD_FIELD_LABELS = {"phonenumber": "phone", "email": "email", "address": "mailing address"}


def _digits(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


def same_phone(a, b) -> bool:
    """Equal as phone numbers: digits only, and the last ten digits (so +1 and punctuation do not matter)."""
    da, db = _digits(a), _digits(b)
    return bool(da) and bool(db) and da[-10:] == db[-10:]


def _call_fields(c: dict) -> dict:
    f = (c.get("args") or {}).get("fields")
    return f if isinstance(f, dict) else {}


def _call_action(c: dict) -> str | None:
    return (c.get("args") or {}).get("action")


def read_contact(text) -> dict | None:
    """The phones and emails in a read of ONE lead by id (Lofty's own answer, parsed from its full text), or None. The runner keeps this next to the
    call (the call's text is cut short in applied.json), so "he already had that number" can be told from "it was never written"."""
    try:
        body = json.loads(text)
    except (TypeError, ValueError):
        return None
    lead = None
    if isinstance(body, dict):
        res = body.get("results")
        if isinstance(res, list) and len(res) == 1 and isinstance(res[0], dict) and res[0].get("ok") is True:
            lead = (res[0].get("data") or {}).get("lead")
        elif isinstance(body.get("leads"), list) and len(body["leads"]) == 1:
            lead = body["leads"][0]
    if not isinstance(lead, dict):
        return None
    ok = lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)   # noqa: E731
    if not ok(lead.get("phones")) or not ok(lead.get("emails")):
        return None
    return {"phones": list(lead["phones"]), "emails": list(lead["emails"])}


def _addr_key(v) -> str:
    return re.sub(r"[^a-z0-9]", "", str(v or "").casefold())


def lead_field_status(lead: dict, calls: list[dict]) -> dict[str, tuple[str, str | None]]:
    """For each contact detail the payload wants written (phone, email, mailing address): was it written by a call that names it?
    'sent' (an update/update_property with this value), 'there' (the run's own read shows the lead already held it, so nothing needed writing),
    'note' (only mentioned in a note: what the OLD rule does when the lead already has a value), 'failed' (the last call for it was refused; the
    text is the refusal) or 'not_sent'. When the lead carries the client's replace-or-add choice (contact mode), a number that only went into a
    note is NOT written: 'note' counts only under the old rule. The audit note of a replace carries the new number too, so a note with the
    contact-change tag never counts as 'note'."""
    writes = [c for c in calls if c.get("tool") == "manage_leads"]
    notes = [c for c in writes if _call_action(c) == "add_note" and CONTACT_TAG not in str(_call_fields(c).get("content") or "")]
    held = next((c["read_contact"] for c in calls if c.get("tool") == "search_leads" and isinstance(c.get("read_contact"), dict)), None)

    def judge(direct: list[dict], via_note: list[dict], there: bool) -> tuple[str, str | None]:
        pool = direct or via_note
        if not pool:
            return ("there" if there else "not_sent"), None
        if pool[-1].get("isError"):
            return "failed", str(pool[-1].get("text") or "")[:220]
        return ("sent" if direct else "note"), None

    out: dict[str, tuple[str, str | None]] = {}
    phone, email, address = (lead.get(k) for k in ("phonenumber", "email", "address"))
    if phone:
        direct = [c for c in writes if _call_action(c) == "update"
                  and any(same_phone(x, phone) for x in (_call_fields(c).get("phones") if isinstance(_call_fields(c).get("phones"), list) else []))]
        via = [] if lead.get("phone_mode") else [c for c in notes if _digits(phone) and _digits(phone) in _digits(_call_fields(c).get("content"))]
        out["phonenumber"] = judge(direct, via, bool(held) and any(same_phone(x, phone) for x in held["phones"]))
    if email:
        want = str(email).strip().casefold()
        direct = [c for c in writes if _call_action(c) == "update"
                  and any(str(x).strip().casefold() == want for x in (_call_fields(c).get("emails") if isinstance(_call_fields(c).get("emails"), list) else []))]
        via = [] if lead.get("email_mode") else [c for c in notes if want in str(_call_fields(c).get("content") or "").casefold()]
        out["email"] = judge(direct, via, bool(held) and any(str(x).strip().casefold() == want for x in held["emails"]))
    if address:
        direct = [c for c in writes if _call_action(c) == "update_property" and _call_fields(c).get("mailAddress")
                  and _addr_key(_call_fields(c).get("streetAddress")) == _addr_key(address)]
        out["address"] = judge(direct, [], False)
    return out


def lead_status(lead: dict, calls: list[dict], already: bool) -> tuple[str, str | None, str | None]:
    """One status for the lead-details row: (lofty, error, via). lofty is sent | failed | not_sent | already | partial; via is "note" when
    every written detail went into a note only. A row is 'sent' only if every detail in it was written or was already on the lead (a written
    address must not hide a phone that was skipped)."""
    st = lead_field_status(lead, calls)
    if not st:
        return ("already" if already else "not_sent"), None, None
    for field_, (s, err) in st.items():
        if s == "failed":
            return "failed", err, None
    vals = [s for s, _ in st.values()]
    if all(v == "there" for v in vals):
        return "already", None, None
    if all(v in ("sent", "note", "there") for v in vals):
        return "sent", None, ("note" if all(v in ("note", "there") for v in vals) and "note" in vals else None)
    if all(v == "not_sent" for v in vals):
        return ("already" if already else "not_sent"), None, None
    missing = [LEAD_FIELD_LABELS[f] for f, (s, _) in st.items() if s == "not_sent"]
    return "partial", "not written: " + ", ".join(missing), None
