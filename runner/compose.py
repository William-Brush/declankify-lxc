"""The exact words and fields a Send writes to Lofty (D17, docs/send-without-model-plan.md).

ONE place decides them: the runner calls `compose` at Send and writes the result to derived/<memo>/apply-plan.json for the writer script
(pi/client-template/apply/lofty-apply.mjs), and the review page calls the same function to show the client, on the card, exactly what will
be written. So what the client looks at is what is sent; the writer adds only what depends on Lofty's live answer (the lead id, the lists
of phones and emails a replace or an add produces, the audit note naming his old numbers), and the card says so in words.

Standard library only (the review image copies this file next to payload.py).
"""
from __future__ import annotations

import hashlib

COMPOSE_VERSION = 1
NOTE_MAX = 2000        # Lofty keeps 2,000 characters of a note and silently drops the rest (lofty-mapping.md)
PROPERTY_TYPES = ("Single Family Home", "Multi-Family", "Condo", "Townhouse", "Mobile Home", "Manufactured Home", "Vacant Land", "Commercial")
TAG_HASH = 6           # hex digits of the content hash in an item's tag


def squash(text) -> str:
    """Whitespace-normalised text: what two copies of the same item are compared on (here and in the writer)."""
    return " ".join(str(text or "").split())


def item_tag(memo_id: str, kind: str, identity: str) -> str:
    """`[memo <id> n-<hash>]` (a note part) or `[memo <id> t-<hash>]` (a task). The hash is of the item's own normalised content, so a copy
    found in Lofty is this item and no other, whatever was deleted or reordered between two Sends. The old whole-memo tag `[memo <id>]` (the
    model path's) is a different string: it never matches an item tag, and an item tag never matches it."""
    h = hashlib.sha256(squash(identity).encode("utf-8")).hexdigest()[:TAG_HASH]
    return f"[memo {memo_id} {kind}-{h}]"


def split_note(body: str, room: int) -> list[str]:
    """Cut a long note into parts of at most `room` characters, at the last whitespace before the limit (never inside a word unless one word
    is longer than the limit). Line breaks inside a part are kept."""
    parts: list[str] = []
    rest = body.strip()
    while len(rest) > room:
        cut = max(rest.rfind(" ", 0, room + 1), rest.rfind("\n", 0, room + 1))
        if cut <= 0:
            cut = room
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest:
        parts.append(rest)
    return parts


def _money(v) -> str:
    return f"${v:,}" if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)


def property_fields(p: dict) -> dict:
    """A sell-side property as Lofty's update_property fields: only what the payload has, and propertyType only when it is one of Lofty's values."""
    f: dict = {}
    for src, dst in (("address", "streetAddress"), ("value", "price"), ("bd", "bedrooms"), ("bth", "bathrooms"), ("sqft", "squareFeet")):
        if p.get(src) is not None and p.get(src) != "":
            f[dst] = p[src]
    if p.get("style") in PROPERTY_TYPES:
        f["propertyType"] = p["style"]
    if p.get("description"):
        f["note"] = p["description"]
    return f


def note_lines(payload: dict) -> list[str]:
    """Everything that goes into the memo note: the note itself, then each buy-side property in the agent's own words, then sell-side values
    Lofty has no field for. No words of our own beyond the labels a value needs ("days on market")."""
    lines: list[str] = []
    if payload.get("notes"):
        lines.append(str(payload["notes"]).strip())
    for p in payload.get("properties") or []:
        addr, desc = p.get("address"), p.get("description")
        if p.get("agent_representation") == "buy":
            line = f"{addr}: {desc}" if addr and desc else (addr or desc)
            if line:
                lines.append(str(line))
            continue
        where = addr or "The property"
        if p.get("daysonmarket") is not None:
            lines.append(f"{where}: {p['daysonmarket']} days on market")
        if p.get("style") and p["style"] not in PROPERTY_TYPES:
            lines.append(f"{where}: {p['style']}")
    return [x for x in lines if x.strip()]


def reminder_line(r: dict) -> str:
    """A reminder the client chose to send as part of the note instead (D17): its title, then the words he said."""
    title, msg = str(r.get("title") or "").strip(), str(r.get("message") or "").strip()
    return f"{title}: {msg}" if title and msg and title != msg else (title or msg)


def property_line(p: dict) -> str:
    """A sell-side property the client chose to send as part of the note instead (D17): its address, what he said, and its numbers."""
    bits = [f"{p[k]} {u}" for k, u in (("bd", "bd"), ("bth", "ba"), ("sqft", "sq ft")) if p.get(k) is not None]
    if p.get("value") is not None:
        bits.append(_money(p["value"]))
    if p.get("style"):
        bits.append(str(p["style"]))
    if p.get("daysonmarket") is not None:
        bits.append(f"{p['daysonmarket']} days on market")
    head = ": ".join(x for x in (p.get("address"), p.get("description")) if x) or "A property"
    return head + (f" ({', '.join(bits)})" if bits else "")


def task_body(r: dict) -> str:
    return f"{r.get('title') or ''}\n\nFrom the memo: \"{r.get('message') or ''}\""


def compose(payload: dict, memo_id: str, contact_mode: bool = False) -> dict:
    """The plan for one Send. `payload` is the final, revalidated payload (moves and edits already applied by review.final_payload)."""
    lead = payload.get("lead") or {}
    contact: dict = {}
    for num, mode, key in (("phonenumber", "phone_mode", "phone"), ("email", "email_mode", "email")):
        if lead.get(num):
            m = lead.get(mode) if contact_mode and lead.get(mode) in ("replace", "add") else None
            contact[key] = {"value": str(lead[num]), "mode": m}
    properties = []
    for p in payload.get("properties") or []:
        if p.get("agent_representation") != "sell":
            continue
        f = property_fields(p)
        if f:
            properties.append({"address": p.get("address"), "fields": f})
    notes = []
    body = "\n".join(note_lines(payload))
    if body:
        room = NOTE_MAX - len(item_tag(memo_id, "n", "")) - 1
        for part in split_note(body, room):
            tag = item_tag(memo_id, "n", part)
            notes.append({"content": f"{part} {tag}", "body": part, "tag": tag})
    tasks = []
    for r in payload.get("reminders") or []:
        b = task_body(r)
        tag = item_tag(memo_id, "t", f"{b}|{r.get('timedueby')}")
        tasks.append({"content": f"{b} {tag}", "body": b, "endAt": r.get("timedueby"), "tag": tag})
    address_mode = lead.get("address_mode") if contact_mode and lead.get("address_mode") in ("replace", "keep") else None
    return {"version": COMPOSE_VERSION, "memo_id": memo_id,
            "lead": {"firstname": lead.get("firstname"), "lastname": lead.get("lastname")},
            "contact": contact, "mailing_address": lead.get("address") or None,
            "address_mode": address_mode if lead.get("address") else None,
            "properties": properties, "notes": notes, "tasks": tasks}


def has_writes(plan: dict) -> bool:
    return bool(plan.get("contact") or plan.get("mailing_address") or plan.get("properties") or plan.get("notes") or plan.get("tasks"))


# ---- plain words for the card (the parts that depend on Lofty's live answer) --------------------------------------------------------

def contact_words(kind: str, entry: dict) -> str:
    """What will happen to a phone number or an email, in the words the card shows."""
    noun, plural = ("phone number", "phone numbers") if kind == "phone" else ("email", "emails")
    v, mode = entry["value"], entry.get("mode")
    if mode == "add":
        return f"{v} is added to his {plural} (nothing if he already has it)."
    if mode == "replace":
        return (f"{v} replaces his {plural}. If he has others, a note listing them is saved first, then they are removed. "
                f"(Nothing if it is already his only one.)")
    return f"{v} is saved only if he has no {noun} yet; otherwise it is not written."


def address_words(addr: str, mode: str | None = None) -> str:
    if mode == "replace":
        return (f"{addr} becomes his mailing address. His current one stays on the lead as an ordinary property. "
                f"(If {addr} is already one of his properties, nothing is written: mark it as his mailing address in Lofty.)")
    return f"{addr} is saved as his mailing address only if he has none yet; otherwise it is not written."


def property_words(prop: dict) -> str:
    f = prop["fields"]
    bits = []
    for k, label in (("bedrooms", "bd"), ("bathrooms", "ba"), ("squareFeet", "sq ft")):
        if k in f:
            bits.append(f"{f[k]} {label}")
    if "price" in f:
        bits.append(_money(f["price"]))
    if "propertyType" in f:
        bits.append(f["propertyType"])
    head = f.get("streetAddress") or "(no address)"
    extra = f" ({', '.join(bits)})" if bits else ""
    note = f" Property note: \"{f['note']}\"." if f.get("note") else ""
    return (f"Added to his properties as {head}{extra}. If he already has this address, it is left as it is "
            f"(updating an existing property is not confirmed yet).{note}")
