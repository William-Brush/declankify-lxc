#!/usr/bin/env python3
"""DeClankify review page: the queue of what was heard, in plain sentences, for the client to look over and send. Standard library only.

  python3 -I -B web.py --client example-realty [--port 8080]      then open http://127.0.0.1:8080/

The workflow (decision D8, 2026-11-28): the client records a memo; it is extracted and HELD; it appears here, in the queue. They
accept, change or delete each item (and can fix the lead's name if it was heard wrong), then press Send whenever they like.
Send only leaves a request for the runner (review.py `send`); the runner, which holds the Lofty access behind lofty-guard, writes
the reviewed items to Lofty. Under "Sent to Lofty" they can look back at any day.

Built for a phone and a person who is not technical: one narrow column, one card per recording, one sentence per item. No memo
ids, no error codes, no phases: those stay in the markdown day list (`review.py day`). Nothing needs JavaScript: every action is an
ordinary form post. static/app.js only upgrades the same server-rendered forms (swipe, a bottom sheet for Edit, posting with fetch and
swapping in the re-rendered parts); static/app.css is the look. Both are public static files (they hold nothing private, and the
login page needs the CSS before anyone is signed in), versioned by a hash of their contents.

Safety, because the page lists client names and its Send button is a path to production Lofty:
  - A sign-in guards everything except /healthz, the manifest and the icons: Cloudflare Access's signed token (access.py) when one is
    configured and present, else the page's own login (auth.py). Without --auth-dir it runs with NO login and binds to loopback only
    (an SSH tunnel). A non-loopback bind needs REVIEW_ALLOW_BIND and --auth-dir.
  - It rejects a Host that is not loopback or a --public-host name (DNS rebinding), and a POST whose Origin is not one of those.
  - Every POST carries the session's form token (put in by inject_csrf, so no form can miss it) and a fingerprint of what the person saw;
    if the row has changed since, it is refused. "All of this looks right" posts exactly the rows that were on screen.
  - Only a held memo that has not been sent can be changed. Once it has gone to Lofty it is a record (delete there is D9).
  - The page never writes to Lofty and never starts the runner: it records marks and leaves request files.
  - CSP allows only this origin's own script, style, fetch and images: no inline script, no <style>, no style="" anywhere in the markup.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import unicodedata
import sys
import time
from dataclasses import dataclass
from http.cookies import SimpleCookie
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import access as AC  # noqa: E402
import auth as A  # noqa: E402
import review as R  # noqa: E402
C = R.C          # compose.py, through review.py (one import path, the same one the review image has)

LOOPBACK = ("127.0.0.1", "localhost", "::1")
MAX_BODY = 32 * 1024
esc = html.escape


# ---------------------------------------------------------------------------------------------------------------
# words and times (always the client's time zone, never the server's)

def nice_name(name: str) -> str:
    """Display only: a name heard in all lower case reads better capitalised. The stored name is never changed."""
    return name.title() if name == name.lower() else name


def clock(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%I:%M %p").lstrip("0")


def due_words(iso) -> str:
    """'Mon, Nov 30 · 2:00 PM' from the wall-clock part of the stored time. No conversion: the string already carries its zone."""
    try:
        dt = datetime.strptime(str(iso).strip().replace(" ", "T")[:16], "%Y-%m-%dT%H:%M")
    except ValueError:
        return str(iso or "")
    return f"{dt.strftime('%a, %b')} {dt.day} · {dt.strftime('%I:%M %p').lstrip('0')}"


def short_day(d: date) -> str:
    return f"{d.strftime('%a, %b')} {d.day}"


def day_title(d: date, today: date) -> str:
    if d == today:
        return "Today"
    if d == today - timedelta(days=1):
        return "Yesterday"
    return f"{d.strftime('%A, %B')} {d.day}"


def number(v) -> str:
    if isinstance(v, bool) or v is None:
        return ""
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def client_notes(mv: R.MemoView) -> list[str]:
    """The model's own doubts. The runner's "[check]" corrections are jargon for the client; they stay in the CLI."""
    return [n for n in mv.review_notes if not n.lstrip().startswith("[check]")]


def fingerprint(row: R.Row) -> str:
    """What the person saw, in twelve characters: the item AND its state (its decision, an edited version, the "Still says …"
    re-check, the stale flag). A post made from a page rendered before any of that changed (another tab decided it, the name was
    fixed so it now needs a re-check) is refused instead of silently overwriting the newer state: without the state in here a
    stale Accept after a name fix would count as "looked at after the fix" and could ship the old spelling."""
    seen = {"value": row.value, "mark": row.mark, "new": row.new_value if row.mark in ("change", "move") else None,
            "recheck": row.recheck, "stale": row.stale}
    return hashlib.sha256(json.dumps(seen, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def name_fp(mv: R.MemoView) -> str:
    """The name as heard plus the client's fix, if any: a name mark sent with another fingerprint is refused."""
    return hashlib.sha256(json.dumps({"heard": mv.heard, "edit": mv.name_edit}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def pick_fp(mv: R.MemoView) -> str:
    """What the person saw in the lead chooser: the check it comes from (its status, the name searched, when it was made), the candidate ids in
    order, and the current choice. A pick posted from a page rendered before any of that changed (another tab, a new lookup, a name fix) is refused."""
    lc = mv.lead_check or {}
    seen = {"status": lc.get("status"), "searched": lc.get("searched"), "checked_at": lc.get("checked_at"),
            "ids": [c["id"] for c in lc.get("candidates") or []], "pick": (mv.lead_pick or {}).get("id")}
    return hashlib.sha256(json.dumps(seen, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def candidate_label(c: dict) -> str:
    name = " ".join(x for x in (c.get("firstname"), c.get("lastname")) if x) or "(no name)"
    return f"{nice_name(name)} · {c['address'] or 'no address on file'}"


def anchor(row: R.Row) -> str:
    return "r-" + row.id.replace(":", "-")


def memo_anchor(memo_id: str) -> str:
    return "m-" + memo_id


def client_flags(mv: R.MemoView) -> list[str]:
    """Plain-words flags for a queued recording. The runner's reasons are jargon; these say what the person can do about it."""
    flags = []
    if mv.push_error:
        flags.append(mv.push_error[:240])
    if not mv.name_edit:
        if any(b.startswith("no lead name") for b in mv.blocking):
            flags.append("No name was heard. Add who this is for.")
        elif any(b.startswith("lead first name") for b in mv.blocking):
            flags.append("Check the name: it may have been heard wrong.")
    return flags


KIND_CLASS = {"lead": "contact", "property": "property", "note": "note", "reminder": "reminder"}   # CSS class / data-kind
KIND_LABEL = {"lead": "Contact", "property": "Property", "note": "Note", "reminder": "Reminder"}


CONTACT_WORDS = {("phonenumber", "replace"): "Replaces his phone number if he has one", ("phonenumber", "add"): "Added as another phone number",
                 ("email", "replace"): "Replaces his email if he has one", ("email", "add"): "Added as another email",
                 ("address", "replace"): "Becomes his mailing address (his current one stays as a property)",
                 ("address", "keep"): "Saved only if he has no mailing address yet"}
CONTACT_CHOICES = {"phone_mode": ("If he already has a phone number", (("replace", "Replace it"), ("add", "Add as another number"))),
                   "email_mode": ("If he already has an email", (("replace", "Replace it"), ("add", "Add as another email"))),
                   "address_mode": ("If he already has a mailing address", (("replace", "Make this his mailing address (the old one stays as a property)"),
                                                                            ("keep", "Keep his current one")))}


def row_view(row: R.Row) -> dict:
    """One change as the row shows it: `meta` (a due time, or Selling / Buying), `html` (the thing to read, already escaped),
    `sub` and `quote` (plain text). If the client edited it, the edited words show."""
    v = row.new_value if row.mark == "change" and row.new_value else row.value
    if row.kind == "lead":
        kv = [(lab, v[k]) for k, lab in (("phonenumber", "Phone"), ("email", "Email"), ("address", "Address")) if v.get(k)]
        body = "".join(f'<span class="kv"><span class="k">{lab}</span> {esc(str(val))}</span>' for lab, val in kv)
        # What will happen to a number or email he already has (decided by the client in the Edit sheet; default replace). Only while it can still change.
        sub = " · ".join(CONTACT_WORDS[(k, v[m])] for k, m in R.P.MODE_KEYS
                         if v.get(k) and v.get(m) in R.P.MODE_VALUES[m]) if row.phase == "held" and row.contact else ""
        return {"meta": "", "html": body or "Contact details", "text": " · ".join(f"{lab} {val}" for lab, val in kv), "sub": sub, "quote": ""}
    if row.kind == "property":
        bits = []
        if v.get("bd"):
            bits.append(f"{number(v['bd'])} bd")
        if v.get("bth"):
            bits.append(f"{number(v['bth'])} ba")
        if v.get("sqft"):
            bits.append(f"{number(v['sqft'])} sq ft")
        if v.get("value"):
            bits.append(f"${number(v['value'])}")
        if v.get("style"):
            bits.append(str(v["style"]))
        text = v.get("address") or "(no address given)"
        return {"meta": "Selling" if v.get("agent_representation") == "sell" else "Buying", "html": esc(str(text)), "text": text,
                "sub": " · ".join(bits), "quote": v.get("description") or ""}
    if row.kind == "note":
        text = v.get("notes") or ""
        return {"meta": "", "html": esc(str(text)), "text": text, "sub": "", "quote": ""}
    text = v.get("title") or v.get("message") or ""
    return {"meta": due_words(v.get("timedueby")), "html": esc(str(text)), "text": text, "sub": "", "quote": v.get("message") or ""}


def fix_fields(row: R.Row) -> list[tuple[str, str, str, str]]:
    """The edit form for a row: (field key, input type, label, current value). Plain words; a date picker for a time."""
    v = row.new_value if row.mark == "change" and row.new_value else row.value
    if row.kind == "reminder":
        return [("title", "text", "Reminder", v.get("title") or ""),
                ("timedueby", "datetime-local", "When", str(v.get("timedueby") or "").replace(" ", "T")[:16])]
    if row.kind == "note":
        return [("notes", "textarea", "Note", v.get("notes") or "")]
    if row.kind == "lead":
        fields = [("phonenumber", "text", "Phone", v.get("phonenumber") or "")]
        if v.get("phone_mode") and row.contact:       # with contact mode off the page makes no promise: the run keeps the old rule
            fields.append(("phone_mode", "select", CONTACT_CHOICES["phone_mode"][0], v["phone_mode"]))
        fields.append(("email", "text", "Email", v.get("email") or ""))
        if v.get("email_mode") and row.contact:
            fields.append(("email_mode", "select", CONTACT_CHOICES["email_mode"][0], v["email_mode"]))
        fields.append(("address", "text", "Address", v.get("address") or ""))
        if v.get("address_mode") and row.contact:
            fields.append(("address_mode", "select", CONTACT_CHOICES["address_mode"][0], v["address_mode"]))
        return fields
    fields = [("address", "text", "Address", v.get("address") or ""), ("description", "textarea", "What you said about it", v.get("description") or "")]
    for k, lab in (("bd", "Bedrooms"), ("bth", "Bathrooms"), ("sqft", "Square feet"), ("value", "Price")):
        if v.get(k) is not None:
            fields.append((k, "text", lab, number(v[k]).replace(",", "")))
    return fields


# ---------------------------------------------------------------------------------------------------------------
# html

# The look lives in static/app.css and the upgrades in static/app.js (README "The page"). The markup contract app.js relies on: ids #banners #queue #progress #cards #runbar #attention #sent, article.rec#m-<memo>[data-state],
# li.item#r-<row>[data-row][data-mark][data-swipe], buttons [data-action], details[data-sheet]). There is no <style>, no style=""
# and no inline script anywhere: the CSP forbids all three. The ring's fill is the SVG presentation attribute stroke-dashoffset.

# Icons: inline SVG on a 24 grid, stroked in currentColor (no icon font, no images: the CSP and "nothing external" rule them out).
ICONS_SVG = {
    "contact": '<circle cx="12" cy="8" r="4"/><path d="M4 21c0-4.4 3.6-7 8-7s8 2.6 8 7"/>',
    "property": '<path d="M3 11l9-7 9 7"/><path d="M5 10v10h14V10"/><path d="M10 20v-6h4v6"/>',
    "note": '<path d="M6 3h9l4 4v14H6z"/><path d="M14 3v5h5"/><path d="M9 13h7M9 17h5"/>',
    "reminder": '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2"/><path d="M5 3L2.5 5.5M19 3l2.5 2.5"/>',
    "check": '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
    "x": '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
    "edit": '<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>',
    "send": '<path d="M21 3L10.5 13.5"/><path d="M21 3l-6.5 18-4-7.5L3 9.5z"/>',
    "lock": '<rect x="5" y="11" width="14" height="10" rx="2.5"/><path d="M8 11V8a4 4 0 018 0v3"/>',
    "warn": '<path d="M12 3.5l9.5 16.5h-19z"/><path d="M12 10v4.5M12 17.5h.01"/>',
    "bulb": '<path d="M9.5 18h5M10.5 21h3"/><path d="M12 3a6 6 0 00-3.8 10.6c.8.7 1.3 1.6 1.3 2.4h5c0-.8.5-1.7 1.3-2.4A6 6 0 0012 3z"/>',
    "flask": '<path d="M9 3h6M10 3v6l-5.5 9.5A2 2 0 006.2 21h11.6a2 2 0 001.7-2.5L14 9V3"/><path d="M7.5 15h9"/>',
    "undo": '<path d="M9 14L4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 010 11H11"/>',
    "left": '<path d="M15 5l-7 7 7 7"/>',
    "right": '<path d="M9 5l7 7-7 7"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
    "refresh": '<path d="M20 11a8 8 0 10-2.3 5.7"/><path d="M20 4v7h-7"/>',
    "mic": '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0014 0M12 18v3"/>',
    "swap": '<path d="M7 7h12l-3-3M17 17H5l3 3"/>',
}


def icon(name: str, cls: str = "") -> str:
    return f'<svg class="i{" " + cls if cls else ""}" viewBox="0 0 24 24" aria-hidden="true" focusable="false">{ICONS_SVG[name]}</svg>'


def plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


# ---- static files: /app.css and /app.js -------------------------------------------------------------------------------
# Read once (at import, or again by load_assets) and served from memory, so the bytes sent always match the hash in the markup:
# a file edited on disk after start is never served as "immutable" under the old hash. A missing file is a broken install, and
# fails loudly here rather than serving an unstyled page.

STATIC = HERE / "static"
ASSET_FILES = {"/app.css": ("app.css", "text/css; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8")}
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"


@dataclass
class Asset:
    body: bytes
    ctype: str
    version: str                      # first 10 hex of the sha256 of the body: the ?v= in the markup


ASSETS: dict[str, Asset] = {}


def load_assets(folder: Path | None = None) -> dict[str, Asset]:
    folder = folder or STATIC
    fresh = {}
    for path, (name, ctype) in ASSET_FILES.items():
        body = (folder / name).read_bytes()
        fresh[path] = Asset(body, ctype, hashlib.sha256(body).hexdigest()[:10])
    ASSETS.clear()
    ASSETS.update(fresh)
    return ASSETS


def asset_url(path: str) -> str:
    a = ASSETS.get(path)
    return f"{path}?v={a.version}" if a else path


load_assets()


def html_head(title: str, body_class: str = "page-queue", main_class: str = "", script: bool = True) -> str:
    """Everything up to <main>. The web-app tags make 'Add to Home Screen' on an iPhone show an app called DeClankify.
    The script tag: `defer` (runs after parsing, in order), and data-cfasync="false" so Cloudflare's Rocket Loader leaves it alone."""
    js = f'<script data-cfasync="false" src="{asset_url("/app.js")}" defer></script>' if script else ""
    main = f'<main class="{main_class}">' if main_class else "<main>"
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            '<meta name="color-scheme" content="light dark"><meta name="robots" content="noindex,nofollow">'
            '<meta name="theme-color" content="#FAF6F0" media="(prefers-color-scheme: light)">'
            '<meta name="theme-color" content="#141211" media="(prefers-color-scheme: dark)">'
            '<meta name="apple-mobile-web-app-capable" content="yes">'
            '<meta name="apple-mobile-web-app-title" content="DeClankify"><link rel="manifest" href="/manifest.webmanifest" crossorigin="use-credentials">'
            f'<link rel="apple-touch-icon" href="/icon-180.png"><link rel="stylesheet" href="{asset_url("/app.css")}">{js}'
            f'<title>{esc(title)}</title></head><body class="{body_class}">{main}<!--email_off-->')   # Cloudflare's opt-out: its email obfuscation would turn every address on the page into "[email protected]"


def sample_banner() -> str:
    return f'<p class="banner banner--sample">{icon("flask")}{esc(R.SAMPLE_LINE)}</p>'


def render_login(error: str | None = None, sample: bool = False) -> str:
    """No app.js here: sign-in and log out stay plain form posts."""
    out = [html_head("Sign in", "page-login", "login", script=False), sample_banner() if sample else "",
           f'<div class="login-card"><div class="logo" aria-hidden="true">{icon("mic")}</div>'
           '<h1>DeClankify</h1><p class="lede">Sign in to look over what is waiting to go to Lofty.</p>']
    if error:
        out.append(f'<p class="banner banner--error" role="alert">{icon("warn")}{esc(error)}</p>')
    out.append('<form class="editform" method="post" action="/login">'
               '<label class="field">Email<input type="text" name="username" inputmode="email" autocomplete="username" autocapitalize="none" '
               'autocorrect="off" spellcheck="false" required maxlength="254"></label>'
               '<label class="field">Password<input type="password" name="password" autocomplete="current-password" required maxlength="256"></label>'
               '<button class="btn btn--primary">Sign in</button></form></div><!--/email_off--></main></body></html>')
    return "".join(out)


FORM_POST = re.compile(r'(<form\b[^>]*\bmethod="post"[^>]*>)')


def inject_csrf(page: str, token: str) -> str:
    """Put the session's form token in every POST form. (Built here, once, so no form can be forgotten.)"""
    return FORM_POST.sub(lambda m: m.group(1) + f'<input type="hidden" name="_csrf" value="{esc(token)}">', page)


def hidden(**kw) -> str:
    return "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(str(v))}">' for k, v in kw.items())


def _undo_form(common: str) -> str:
    return (f'<form method="post" action="/mark">{common}{hidden(action="clear")}'
            f'<button class="btn-link" data-action="clear">{icon("undo")}Undo</button></form>')


def kind_chip(row: R.Row) -> str:
    return f'<span class="kind kind--{KIND_CLASS[row.kind]}">{icon(KIND_CLASS[row.kind])}{KIND_LABEL[row.kind]}</span>'


def _item_top(row: R.Row, v: dict) -> str:
    meta = ""
    if v["meta"]:
        meta = f'<span class="{"item-tag" if row.kind == "property" else "item-meta"}">{esc(v["meta"])}</span>'
    return f'<div class="item-top">{kind_chip(row)}{meta}</div>'


MARK_STATE = {"accept": ("accept", "check", "Will be sent"), "change": ("change", "edit", "Edited · will be sent"),
              "delete": ("delete", "x", "Won’t be sent"), "move": ("move", "swap", "Will be sent as another kind")}


def move_words(row: R.Row) -> str:
    """What a `move` mark does, in the state pill (D17)."""
    nv = row.new_value or {}
    if nv.get("to") == "note":
        return "Will be sent inside the note"
    if nv.get("to") == "reminder":
        return f"Will be sent as a reminder · {due_words(nv.get('timedueby'))}"
    return MARK_STATE["move"][2]


def first_sentence(text: str, limit: int = 80) -> str:
    s = " ".join(str(text or "").split())
    m = re.match(r"(.+?[.!?])(\s|$)", s)
    s = m.group(1) if m else s
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"


def render_moves(row: R.Row, day: date, default_due: str | None) -> str:
    """D17: send this item as another kind. A reminder or a sell-side property: one tap puts it in the note. A note: a reminder form,
    pre-filled, that the client saves (so the due time is always one he confirmed). Rendered in the item's actions, open rows only."""
    common = hidden(row_id=row.id, fp=fingerprint(row), day=day.isoformat())
    if row.kind in ("reminder", "property") and "note" in R.MOVES.get(row.kind, ()) and row.value.get("agent_representation") != "buy":
        return (f'<form class="act act--move" method="post" action="/mark">{common}{hidden(action="to_note")}'
                f'<button class="btn btn--move" data-action="to_note">{icon("swap")}Make it a note</button></form>')
    if row.kind == "note":
        text = row.value.get("notes") or ""
        due = str(default_due or "").replace(" ", "T")[:16]
        return (f'<details class="act act--move" data-sheet data-sheet-title="Make it a reminder" data-sheet-kind="reminder">'
                f'<summary class="btn btn--move" data-action="to_reminder">{icon("swap")}Make it a reminder</summary>'
                f'<form class="editform" method="post" action="/mark">{common}{hidden(action="to_reminder")}'
                f'<label class="field">Reminder<input type="text" name="f_title" value="{esc(first_sentence(text), quote=True)}"></label>'
                f'<label class="field">When<input type="datetime-local" name="f_timedueby" value="{esc(due, quote=True)}"></label>'
                f'<label class="field">What it says<textarea name="f_message" rows="3">{esc(text)}</textarea></label>'
                '<button class="btn btn--primary">Send it as a reminder</button></form></details>')
    return ""


def render_plan(m: R.MemoView) -> str:
    """D17: "What Send will write": the exact words and fields, from the same composer the runner sends with (compose.py). The parts that
    depend on what Lofty holds at Send (his current numbers, whether he has a mailing address) are said in words."""
    if m.plan_error:
        return f'<p class="rec-flag">{icon("warn")}This can’t be sent as it stands: {esc(m.plan_error)}.</p>'
    plan = m.plan
    if not plan or not C.has_writes(plan):
        return ""
    li = []
    for kind in ("phone", "email"):
        e = plan["contact"].get(kind)
        if e:
            li.append(f'<li><span class="plan-k">{"Phone" if kind == "phone" else "Email"}</span> {esc(C.contact_words(kind, e))}</li>')
    if plan.get("mailing_address"):
        li.append(f'<li><span class="plan-k">Mailing address</span> {esc(C.address_words(plan["mailing_address"], plan.get("address_mode")))}</li>')
    for pr in plan["properties"]:
        li.append(f'<li><span class="plan-k">Property</span> {esc(C.property_words(pr))}</li>')
    for n in plan["notes"]:
        li.append(f'<li><span class="plan-k">Note</span><pre class="plan-text">{esc(n["body"])}</pre></li>')
    for tk in plan["tasks"]:
        li.append(f'<li><span class="plan-k">Reminder · {esc(due_words(tk["endAt"]))}</span><pre class="plan-text">{esc(tk["body"])}</pre></li>')
    return (f'<details class="plan"><summary>{icon("info")}What Send will write to Lofty</summary>'
            '<p class="plan-sub">Exactly these words, on the lead it was checked against. Each note and reminder also ends with a short tag, so sending twice never adds it twice.</p>'
            f'<ul class="plan-list">{"".join(li)}</ul></details>')


def render_row(row: R.Row, day: date, editable: bool, default_due: str | None = None) -> str:
    """One item of a recording in the queue. Unmarked: Accept / Edit / Cancel (siblings; Edit is a <details> holding the fix form,
    so with no JavaScript it opens inline). Marked: what the mark means, and Undo. `editable` is False on a recording that is on
    its way: no actions, no swipe."""
    v = row_view(row)
    mk = row.mark if editable else None
    swipe = editable and mk is None             # only an undecided row in an open recording can be swiped
    kc = KIND_CLASS[row.kind]
    out = [f'<li class="item item--{kc}{" is-marked" if mk else ""}" id="{anchor(row)}" data-row="{esc(row.id)}" data-kind="{kc}" '
           f'data-mark="{mk or "none"}"{" data-swipe" if swipe else ""}>']
    if swipe:
        ok = "That’s fine" if row.recheck else "Accept"
        out.append(f'<div class="item-bg" aria-hidden="true"><span class="item-bg-accept">{icon("check")}<span class="item-bg-label">{ok}</span></span>'
                   f'<span class="item-bg-cancel"><span class="item-bg-label">Won’t send</span>{icon("x")}</span></div>')
    out.append(f'<div class="item-fg">{_item_top(row, v)}<p class="item-text">{v["html"]}</p>')
    if v["sub"] and mk != "delete":
        out.append(f'<p class="item-sub">{esc(v["sub"])}</p>')
    if v["quote"] and v["quote"] != v["text"] and row.kind in ("reminder", "property") and not mk:
        out.append(f'<p class="item-quote">You said: “{esc(v["quote"])}”</p>')
    if editable:
        common = hidden(row_id=row.id, fp=fingerprint(row), day=day.isoformat())
        if mk:
            cls, ic, words = MARK_STATE[mk]
            if mk == "move":
                words = move_words(row)
            out.append(f'<div class="item-state item-state--{cls}"><span class="state-pill">{icon(ic)}{words}</span>{_undo_form(common)}</div>')
        else:
            if row.recheck:      # the name was fixed after this was looked at, and it still has the old spelling
                out.append(f'<p class="item-flag">{icon("warn")}Still says “{esc(row.recheck)}”. Is that right?</p>')
            elif row.stale:
                out.append(f'<p class="item-stale">{icon("refresh")}This changed since you last looked at it.</p>')
            ok = "That’s fine" if row.recheck else "Accept"
            out.append('<div class="item-actions">'
                       f'<form class="act act--accept" method="post" action="/mark">{common}{hidden(action="accept")}'
                       f'<button class="btn btn--accept" data-action="accept">{icon("check")}{ok}</button></form>'
                       f'{render_fix(row, day)}'
                       f'<form class="act act--cancel" method="post" action="/mark">{common}{hidden(action="remove")}'
                       f'<button class="btn btn--cancel" data-action="remove" aria-label="Cancel: this won’t be sent">{icon("x")}Cancel</button></form>'
                       '</div>')
            moves = render_moves(row, day, default_due)
            if moves:
                out.append(f'<div class="item-moves">{moves}</div>')
    out.append("</div></li>")
    return "".join(out)


NUMBER_KEYS = ("bd", "bth", "sqft", "value")


def render_fix(row: R.Row, day: date) -> str:
    """Edit: a <details> whose summary is the Edit button and whose body is the fix form. app.js moves the same form into a
    bottom sheet; with no JavaScript it opens inline under the row."""
    inputs = []
    for key, kind, label, value in fix_fields(row):
        name = f"f_{key}"
        extra = (' inputmode="decimal"' if key in NUMBER_KEYS else ' inputmode="tel"' if key == "phonenumber"
                 else ' inputmode="email" autocapitalize="none" spellcheck="false"' if key == "email" else "")
        if kind == "select":
            opts = "".join(f'<option value="{o}"{" selected" if o == value else ""}>{esc(w)}</option>' for o, w in CONTACT_CHOICES[key][1])
            field = f'<select name="{name}">{opts}</select>'
        else:
            field = (f'<textarea name="{name}" rows="3">{esc(value)}</textarea>' if kind == "textarea"
                     else f'<input type="{kind}" name="{name}" value="{esc(value, quote=True)}"{extra}>')
        inputs.append(f'<label class="field">{esc(label)}{field}</label>')
    common = hidden(row_id=row.id, fp=fingerprint(row), day=day.isoformat())
    kc = KIND_CLASS[row.kind]
    return (f'<details class="act act--edit" data-sheet data-sheet-title="Edit {KIND_LABEL[row.kind].lower()}" data-sheet-kind="{kc}">'
            f'<summary class="btn btn--edit" data-action="edit">{icon("edit")}Edit</summary>'
            f'<form class="editform" method="post" action="/mark">{common}{hidden(action="fix")}{"".join(inputs)}'
            '<button class="btn btn--primary">Save changes</button></form></details>')


def render_lookup(mv: R.MemoView) -> str:
    """What the runner's Lofty name check found (D13), in plain words. 'matched' is the guard's own rule (exactly one lead with this first and
    last name). Since D14 the address of a found lead is shown, and render_pick lists same-named leads to choose from; both are text from
    Lofty and are escaped like everything else. No lead id is ever rendered."""
    lc = mv.lead_check
    name = esc(nice_name(mv.lead_name))
    if lc:
        s = lc["status"]
        if s == "matched":
            cands = lc.get("candidates") or []
            where = next((c["address"] for c in cands if c.get("address")), None)   # the lead's address, so a same-named stranger is noticed
            # One spoken name can be a first OR a last name ("Testerson" for Test Testerson): say which lead it found, so a wrong one is noticed.
            full = " ".join(v for v in ((cands[0].get("firstname") or "").strip(), (cands[0].get("lastname") or "").strip()) if v) if len(cands) == 1 else ""
            fold = lambda v: " ".join(unicodedata.normalize("NFKC", v).lower().split())   # noqa: E731
            as_name = f" as {esc(full)}" if full and fold(full) != fold(mv.lead_name) else ""
            return f'<p class="rec-found">{icon("check")}Found in Lofty{as_name}{(" · " + esc(where)) if where else ""}</p>'
        if s == "not_found":
            return (f'<p class="rec-flag">{icon("warn")}No lead named {name} found in Lofty. If this is a new contact, add them in Lofty '
                    'first, then send. If the name is wrong, fix it.</p>')
        if s == "several" and lc.get("candidates"):
            n, named = lc.get("n") or 0, lc.get("named") or 0
            if mv.lead_pick:
                return ""                       # the choice is shown by render_pick
            if named > 1:
                more = f" {n - named} more came back with other names." if n > named else ""
                return f'<p class="rec-flag">{icon("warn")}More than one lead in Lofty is named {name}. Choose the right one below before you send.{more}</p>'
            return (f'<p class="rec-flag">{icon("warn")}Lofty\u2019s search for {name} found {n} leads, and one of them has exactly that name. '
                    'Confirm that one below before you send.</p>')
        if s == "several":
            n = lc.get("n") or 0
            found = f"found {n} leads" if n > 1 else "found more than one lead"
            return (f'<p class="rec-flag">{icon("warn")}Lofty\u2019s search for {name} {found}. Sending needs exactly one, '
                    'so it will be refused until the search finds just one.</p>')
        return ""
    if mv.lead_check_outdated:
        return '<p class="rec-hint">Lofty checks this name when you press Send.</p>'
    return ""


def render_pick(mv: R.MemoView, day: date) -> str:
    """When the name search found several leads (D14): each candidate with its address, to choose from. A tap posts the existing /mark form with the
    candidate's position in the list (never an id). After a choice: what was chosen, with Undo. Only leads with exactly the reviewed name are listed."""
    lc = mv.lead_check
    if not lc or lc.get("status") != "several" or not lc.get("candidates"):
        return ""
    common = hidden(row_id=f"{mv.memo_id}:{R.PICK_ROW}", fp=pick_fp(mv), day=day.isoformat())
    if mv.lead_pick:
        return (f'<div class="item-state item-state--name pick-state"><span class="state-pill">{icon("check")}Chosen: {esc(candidate_label(mv.lead_pick))}</span>'
                f'{_undo_form(common)}</div>')
    items = "".join(
        f'<li><form class="pickform" method="post" action="/mark">{common}{hidden(action="fix", cand=i)}'
        f'<button class="pick-btn"><span class="pick-name">{esc(nice_name(" ".join(x for x in (c.get("firstname"), c.get("lastname")) if x) or "(no name)"))}</span>'
        f'<span class="pick-addr">{esc(c["address"]) if c["address"] else "No address on file"}</span></button></form></li>'
        for i, c in enumerate(lc["candidates"]))
    named = lc.get("named") or 0
    more = (f'<p class="rec-hint">Showing {len(lc["candidates"])} of {named} leads with this name.</p>' if named > len(lc["candidates"]) else "")
    return f'<ul class="pick-list" aria-label="Which lead is this?">{items}</ul>{more}'


def render_name_fix(mv: R.MemoView, day: date) -> str:
    common = hidden(row_id=f"{mv.memo_id}:{R.NAME_ROW}", fp=name_fp(mv), day=day.isoformat())
    if mv.name_edit:
        heard = " ".join(x for x in (mv.heard.get("firstname"), mv.heard.get("lastname")) if x) or "(no name)"
        return (f'<div class="item-state item-state--name namefix-state"><span class="state-pill">{icon("edit")}Changed from “{esc(heard)}”</span>'
                f'{_undo_form(common)}</div>')
    ef = mv.heard.get("firstname") or ""
    el = mv.heard.get("lastname") or ""
    return ('<details class="namefix" data-sheet data-sheet-title="Fix the name" data-sheet-kind="contact">'
            f'<summary class="btn-link" data-action="name">{icon("edit")}Wrong name?</summary>'
            f'<form class="editform" method="post" action="/mark">{common}{hidden(action="fix")}'
            f'<label class="field">First name<input type="text" name="f_firstname" maxlength="30" value="{esc(ef, quote=True)}" autocomplete="off"></label>'
            f'<label class="field">Last name<input type="text" name="f_lastname" maxlength="30" value="{esc(el, quote=True)}" autocomplete="off"></label>'
            '<button class="btn btn--primary">Save name</button></form></details>')


def render_remove(mv: R.MemoView, day: date) -> str:
    """D18 (Will, 2026-12-03): take the whole recording off the queue without running the others, e.g. a memo recorded by accident or
    the same memo recorded twice. A sheet that asks first: app.js moves its form into the bottom sheet (Close keeps it); with no
    JavaScript it opens inline. Nothing from the recording goes to Lofty, and the page cannot bring it back."""
    common = hidden(row_id=f"{mv.memo_id}:{R.REMOVE_ROW}", fp=mv.fp, day=day.isoformat())
    return ('<details class="rec-remove" data-sheet data-sheet-title="Remove this recording?">'
            f'<summary class="btn-link" data-action="remove-recording">{icon("x")}Remove recording</summary>'
            f'<form class="editform" method="post" action="/mark">{common}{hidden(action="drop")}'
            '<p class="sheet-text">It comes off your list, and nothing from it goes to Lofty. You can’t bring it back from this page.</p>'
            f'<button class="btn btn--cancel" data-action="drop">{icon("x")}Remove recording</button></form></details>')


def when_text(mv: R.MemoView, tz: ZoneInfo, today: date) -> str:
    return f"{day_title(mv.received_at.astimezone(tz).date(), today)}, {clock(mv.received_at, tz)}" if mv.received_at else ""


def initials(name: str) -> str:
    """Two letters for the avatar (decorative: aria-hidden). A memo with no name gets a question mark."""
    words = [w for w in re.split(r"\s+", name) if w and w[0].isalnum()]
    return "".join(w[0] for w in words)[:2].upper() or "?"


def _rec_head(name: str, sub: str, chip: str = "", hid: str = "") -> str:
    h = f' id="{esc(hid)}"' if hid else ""
    return (f'<header class="rec-head"><span class="avatar" aria-hidden="true">{esc(initials(name))}</span><div class="rec-who">'
            f'<h3 class="rec-name"{h}>{esc(name)}</h3>{sub}</div>{chip}</header>')


def render_queue_card(item: R.QueueItem, day: date, tz: ZoneInfo, today: date) -> str:
    """One recording waiting to be sent: its name (fixable), its items (each Accept / Edit / Cancel), its doubts, one OK button."""
    m = item.memo
    state = "queued" if m.queued else "ready" if item.ready else "open"
    name = nice_name(m.lead_name)
    if m.queued:
        chip = ""
    elif item.ready:
        chip = f'<span class="chip chip--ready rec-status">{icon("check")}Ready</span>'
    elif item.unreviewed:
        chip = f'<span class="chip chip--left rec-status"><span class="num">{item.unreviewed}</span> left</span>'
    else:                                     # every item decided, but nobody to send it to yet
        chip = '<span class="chip chip--left rec-status">Needs a name</span>'
    when = f'<p class="rec-when">{icon("mic", "tiny")}<time>{esc(when_text(m, tz, today))}</time></p>'
    mid = esc(m.memo_id)
    parts = [f'<article class="rec" id="{esc(memo_anchor(m.memo_id))}" data-memo="{mid}" data-state="{state}" aria-labelledby="h-{mid}">',
             _rec_head(name, when, chip, f"h-{m.memo_id}")]
    if m.queued:
        parts.append(f'<p class="rec-queued">{icon("send")}On its way to Lofty…</p>')
    else:
        parts += [f'<p class="rec-flag">{icon("warn")}{esc(f)}</p>' for f in client_flags(m)]
        parts.append(render_lookup(m))
        parts.append(render_pick(m, day))
        parts.append(render_name_fix(m, day))
    if m.rows:
        parts.append('<ul class="items">' + "".join(render_row(r, day, not m.queued, m.default_due) for r in m.rows) + "</ul>")
        if not m.queued:
            parts.append(render_plan(m))
    else:
        parts.append('<p class="rec-empty">Nothing to add from this recording.</p>')
    notes = client_notes(m)
    if notes:
        parts.append(f'<aside class="look"><p class="look-title">{icon("bulb")}Worth a look</p><ul>'
                     + "".join(f"<li>{esc(n)}</li>" for n in notes) + "</ul></aside>")
    if not m.queued and m.rows:
        # Rows with the old spelling after a name fix are set aside: they need their own "That's fine", never a blanket OK.
        eligible = [r for r in m.rows if r.mark is None and not r.recheck]
        if item.why == "needs a name":
            parts.append(f'<p class="rec-flag">{icon("warn")}Add a name above before this can be sent.</p>')
        if eligible:
            ids = "".join(hidden(row_id=r.id, **{"fp_" + r.id: fingerprint(r)}) for r in eligible)   # exactly what was on screen
            label = "The rest looks right" if any(r.mark or r.recheck for r in m.rows) else "All of this looks right"
            parts.append(f'<form class="rec-foot" method="post" action="/accept">{hidden(day=day.isoformat())}{ids}'
                         f'<button class="btn btn--all" data-action="accept-all">{icon("check")}{label}</button></form>')
        elif item.ready:
            parts.append(f'<p class="rec-foot rec-done">{icon("check")}Ready to send</p>')
    if not m.queued:
        parts.append(render_remove(m, day))
    parts.append("</article>")
    return "".join(parts)


@dataclass
class Counts:
    """What the progress header and the Run bar say, computed once from the queue (the server's rules, never app.js's)."""
    open: int          # recordings still being looked at (not on their way)
    sending: int       # recordings on their way to Lofty
    total: int         # items in the open recordings
    reviewed: int      # of those, items with a live decision (a re-check or stale item has none)
    ready: int         # open recordings ready to go
    changes: int       # accepted + edited items in the ready recordings: what Run will write
    names: int         # open recordings with every item decided but no first name

    @property
    def left(self) -> int:
        return self.total - self.reviewed


def queue_counts(queue: list[R.QueueItem]) -> Counts:
    open_ = [i for i in queue if i.why != "sending"]
    ready = [i for i in open_ if i.ready]
    return Counts(open=len(open_), sending=len(queue) - len(open_),
                  total=sum(len(i.memo.rows) for i in open_),
                  reviewed=sum(1 for i in open_ for r in i.memo.rows if r.mark is not None),
                  ready=len(ready), changes=sum(1 for i in ready for r in i.memo.rows if r.mark in ("accept", "change")),
                  names=sum(1 for i in open_ if i.why == "needs a name"))


def render_progress(queue: list[R.QueueItem], c: Counts) -> str:
    title = "Waiting to send" if queue else "Nothing waiting"
    looked = c.total > 0 and c.left == 0
    if not queue:
        lede = ""
    elif c.open and c.left == 0 and c.names:
        lede = "All looked at. Add the missing name, then run it."
    elif c.open and c.left == 0:
        lede = "All looked at. Run it whenever you like."
    else:
        lede = "Nothing goes to Lofty until you run it."
    ring = ""
    if c.total:
        pct = round(c.reviewed * 100 / c.total)
        ring = (f'<div class="ring" role="img" aria-label="{c.reviewed} of {c.total} items looked at"{" data-done" if looked else ""}>'
                '<svg viewBox="0 0 68 68" aria-hidden="true"><defs><linearGradient id="ring-grad" x1="0" y1="0" x2="1" y2="1"><stop offset="0"/>'
                '<stop offset="1"/></linearGradient></defs><circle class="ring-track" cx="34" cy="34" r="29"/>'
                f'<circle class="ring-fill" cx="34" cy="34" r="29" pathLength="100" stroke-dashoffset="{100 - pct}"/></svg>'
                f'<span class="ring-num" aria-hidden="true"><span><span class="num" data-count>{c.reviewed}</span><small>of {c.total}</small></span></span>'
                f'<span class="ring-done" aria-hidden="true">{icon("check")}</span></div>')
    chips = ""
    if c.open:
        chips += f'<span class="chip"><span class="num">{plural(c.open, "recording")}</span></span>'
    if c.ready:
        chips += f'<span class="chip chip--ready">{icon("check")}<span class="num">{c.ready}</span> ready</span>'
    if c.sending:
        chips += f'<span class="chip">{icon("send")}<span class="num">{c.sending}</span> on the way</span>'
    lede_html = f'<p class="lede">{lede}</p>' if lede else ""
    return (f'<header class="qhead" id="progress" data-reviewed="{c.reviewed}" data-total="{c.total}"><div><h1>{title}</h1>'
            f'{lede_html}</div>{ring}'
            + (f'<div class="qhead-sum">{chips}</div>' if chips else "") + "</header>")


def render_send(c: Counts, day: date) -> str:
    """The Run bar ("Run queued changes now", Will's words; it posts to /send). States the server decides: none | some | all |
    queued. It is always a real button: with nothing ready it is aria-disabled and says why, and a press (with or without JS)
    explains instead of failing quietly. Readiness stays per recording; nothing here sends single items. When everything is
    decided it glows and WAITS: nothing is ever sent without the press."""
    if not c.open and not c.sending:
        return ""
    label, ic, disabled = "Run queued changes now", "send", False
    if c.ready and c.ready == c.open:
        state = "all"
        sub = f"{'All ' if c.ready > 1 else ''}{plural(c.ready, 'recording')} ready · {plural(c.changes, 'change')}"
    elif c.ready:
        state = "some"
        rest = (f"{plural(c.left, 'item')} still to look at" if c.left
                else f"{plural(c.names, 'recording')} still need{'s' if c.names == 1 else ''} a name")
        sub = f"{plural(c.ready, 'recording')} ready · {rest}"
    elif c.open:
        state, ic, disabled = "none", "lock", True
        sub = f"Look at {plural(c.left, 'more item')} to unlock" if c.left else "Add the missing name to unlock"
    else:
        state, ic, disabled, label = "queued", "send", True, "On its way to Lofty"
        sub = f"{plural(c.sending, 'recording')} sending · shows under Sent soon"
    badge = f'<span class="run-count num">{c.ready}</span>' if c.ready else ""
    aria = ' aria-disabled="true"' if disabled else ""
    return (f'<div class="runbar" id="runbar" data-state="{state}" data-ready="{c.ready}" data-changes="{c.changes}">'
            f'<form method="post" action="/send">{hidden(day=day.isoformat())}'
            f'<button class="run" data-action="send"{aria} aria-describedby="run-sub">'
            f'<span class="run-clip" aria-hidden="true"></span><span class="run-icon" aria-hidden="true">{icon(ic)}{badge}</span>'
            f'<span class="run-text"><span class="run-label">{label}</span><span class="run-sub" id="run-sub">{sub}</span></span></button></form></div>')


EMPTY_HERO = ('<div class="empty-hero"><svg class="empty-art" viewBox="0 0 168 132" aria-hidden="true">'
              '<defs><linearGradient id="eg" x1="0" y1="0" x2="1" y2="1"><stop offset="0"/><stop offset="1"/></linearGradient></defs>'
              '<g class="tray"><rect x="34" y="42" width="100" height="70" rx="18" class="tray-box" stroke-width="2"/>'
              '<rect x="48" y="30" width="72" height="22" rx="8" class="tray-lid"/><circle cx="84" cy="80" r="22" fill="url(#eg)"/>'
              '<path d="M73 80.5l7.5 7.5L96 72.5" fill="none" class="tray-tick" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/></g>'
              '<path class="spark s1" d="M24 30l3 7 7 3-7 3-3 7-3-7-7-3 7-3z"/>'
              '<path class="spark s2" d="M146 22l2 5 5 2-5 2-2 5-2-5-5-2 5-2z"/>'
              '<path class="spark s3" d="M150 92l2.5 5.5 5.5 2.5-5.5 2.5-2.5 5.5-2.5-5.5-5.5-2.5 5.5-2.5z"/></svg>'
              '<p class="empty-title">All caught up</p><p class="empty-sub">Nothing is waiting. Record a memo and it shows up here to look over.</p></div>')


def render_history_item(row: R.Row) -> str:
    """An item already sent (or, under "Needs a look", one that failed): a quiet read-only tile. Only a refusal is worth saying."""
    v = row_view(row)
    out = [f'<li class="hitem item--{KIND_CLASS[row.kind]}">{_item_top(row, v)}<p class="item-text">{v["html"]}</p>']
    if v["sub"]:
        out.append(f'<p class="item-sub">{esc(v["sub"])}</p>')
    if row.lofty == "failed":
        out.append(f'<p class="hitem-flag">{icon("warn")}Didn’t save to Lofty</p>')
    elif row.lofty == "unconfirmed":      # D17: the writer sent it and Lofty said ok, but reading it back by id did not show it (yet)
        out.append(f'<p class="hitem-flag hitem-flag--soft">{icon("info")}Sent to Lofty, not yet seen there when read back. Check it in Lofty.</p>')
    out.append("</li>")
    return "".join(out)


def render_card(g: R.LeadGroup, day: date, tz: ZoneInfo) -> str:
    """One lead's day under "Sent to Lofty": a record, as a timeline. Nothing here can be changed (deleting from Lofty is D9)."""
    rows = [r for m in g.memos for r in m.rows]
    name = nice_name(g.name)
    count = f'<p class="rec-when num">{plural(len(rows), "change")}</p>'
    parts = [f'<article class="lead">{_rec_head(name, count)}<ol class="timeline">']
    for m in g.memos:
        # A memo run a second time keeps the second run's time in state.json; the recording time is the honest label there.
        shown = m.received_at if (m.already_applied and not m.writes_ok and m.received_at) else m.done_at
        parts.append(f'<li class="tl"><p class="tl-time"><time>{clock(shown, tz)}</time></p><ul class="tl-items">'
                     + "".join(render_history_item(r) for r in m.rows) + "</ul></li>")
    parts.append("</ol></article>")
    return "".join(parts)


def render_attention(open_memos: list[R.MemoView], tz: ZoneInfo, today: date) -> str:
    broken = [m for m in open_memos if m.phase in ("apply_failed", "extract_failed")]
    if not broken:
        return ""
    out = [f'<section class="attn" id="attention"><article class="rec"><h2 class="attn-title">{icon("warn")}Needs a look</h2>']
    for m in broken:
        who = nice_name(m.lead_name) if m.lead_name != "(no name)" else "A recording"
        out.append(f'<div class="attn-item"><p class="attn-when">{esc(who)} · <time>{esc(when_text(m, tz, today))}</time></p>'
                   '<p class="attn-msg">Something went wrong with this one.</p>')
        if m.rows:
            out.append('<ul class="tl-items">' + "".join(render_history_item(r) for r in m.rows) + "</ul>")
        out.append("</div>")
    out.append("</article></section>")
    return "".join(out)


def render_history(store: R.Store, day: date, today: date, days: list[date]) -> str:
    """"Sent to Lofty": read-only, one day at a time, arrows between days that have anything, and a plain GET date form."""
    dl = store.day_list(day)
    tz = ZoneInfo(store.tz)
    rows = [r for g in dl.leads for m in g.memos for r in m.rows]
    earlier = [d for d in days if d < day]
    later = [d for d in days if d > day]

    def nav(d, left):
        if d is None:
            return "<span></span>"
        label = esc(short_day(d))
        return f'<a class="daylink" href="/?day={d.isoformat()}#sent">{icon("left") + label if left else label + icon("right")}</a>'

    out = [f'<section class="history" id="sent"><h2 class="sec">{icon("send")}Sent to Lofty</h2>'
           '<p class="sec-lede">A record of what went in. Grouped by lead, then by time.</p>',
           f'<nav class="days" aria-label="Days">{nav(earlier[-1] if earlier else None, True)}{nav(later[0] if later else None, False)}</nav>',
           f'<form class="datef" method="get" action="/"><label class="field">Show another day<input type="date" name="day" value="{day.isoformat()}" '
           f'max="{today.isoformat()}"></label><button class="btn btn--quiet">Show</button></form>',
           f'<h3 class="day">{esc(day_title(day, today))}</h3>']
    if rows:
        out.append(f'<div class="day-sum"><span class="chip num">{plural(len(dl.leads), "lead")}</span>'
                   f'<span class="chip num">{plural(len(rows), "change")}</span></div>')
    if dl.leads:
        out += [render_card(g, day, tz) for g in dl.leads]
    else:
        near = min(days, key=lambda d: abs((d - day).days)) if days else None
        out.append('<p class="hist-empty">' + (f'Nothing was sent on this day. <a href="/?day={near.isoformat()}#sent">See {esc(short_day(near))}</a>' if near
                                                else "Nothing sent yet. What you send shows up here.") + "</p>")
    out.append("</section>")
    return "".join(out)


def render_page(store: R.Store, day: date | None = None, error: str | None = None, today: date | None = None, info: str | None = None,
                user: str | None = None, via: str = "password", sent: int | None = None, changes: int | None = None,
                accepted: int | None = None) -> str:
    """The whole page. `sent` / `changes` (already validated small integers) ride on the info banner after a Send, as
    data-sent / data-changes: app.js reads them to start the celebration. Without JavaScript the banner's words say the same.
    `accepted` (after "All of this looks right") rides on #banners as data-accepted: how many rows the server really accepted,
    which can be fewer than were on screen (another tab decided some)."""
    tz = ZoneInfo(store.tz)
    today = today or datetime.now(tz).date()
    queue = store.queue()
    days = store.days_with_changes()
    day = day or (days[-1] if days else today)         # the Sent list opens on the latest day with changes: "today" may be empty
    c = queue_counts(queue)

    banners = ""
    if error:
        banners += f'<p class="banner banner--error" role="alert">{icon("warn")}{esc(error)}</p>'
    if info:
        data = f' data-sent="{sent}" data-changes="{changes}"' if isinstance(sent, int) and isinstance(changes, int) else ""
        banners += f'<p class="banner banner--info" role="status"{data}>{icon("send")}{esc(info)}</p>'
    acc = f' data-accepted="{accepted}"' if isinstance(accepted, int) else ""
    out = [html_head("Waiting to send"), sample_banner() if store.sample else "", f'<div id="banners"{acc}>{banners}</div>',
           '<section id="queue">', render_progress(queue, c)]
    if queue:
        out.append('<div class="cards" id="cards">' + "".join(render_queue_card(i, day, tz, today) for i in queue) + "</div>")
    else:
        out.append(EMPTY_HERO)
    out += [render_send(c, day), "</section>", render_attention(store.open_memos(), tz, today), render_history(store, day, today, days)]
    if user and via == "access":        # Cloudflare answers this link itself (same host name), so no form and no cross-site redirect
        out.append(f'<footer class="who"><span>Signed in as {esc(user)}</span><a class="btn-link" href="{AC.LOGOUT_PATH}">Log out</a></footer>')
    elif user:
        out.append(f'<footer class="who"><span>Signed in as {esc(user)}</span>'
                   '<form method="post" action="/logout"><button class="btn-link">Log out</button></form></footer>')
    out.append("<!--/email_off--></main></body></html>")
    return "".join(out)


# ---------------------------------------------------------------------------------------------------------------
# actions (what a POST does). Each returns an error message for the client, or None.

ACTION_MARK = {"remove": "delete", "fix": "change", "clear": "clear", "accept": "accept", "to_note": "move", "to_reminder": "move",
               "drop": "delete"}   # drop: the whole recording (D18), only on its REMOVE_ROW; "remove" is one item's Cancel


def _closed(mv: R.MemoView) -> str | None:
    """Only a held memo that has not been sent can change. Said in plain words; None means it is open."""
    if mv.phase != "held":
        return "That one has already gone to Lofty. Change it in Lofty."
    if mv.queued:
        return "That one is on its way to Lofty now."
    return None


def _plain_error(exc: R.ReviewError) -> str:
    msg = str(exc)
    return (msg[:1].upper() + msg[1:]) if msg else "That didn’t work."


def do_mark(store: R.Store, form: dict[str, list[str]], by: str = "client") -> tuple[str | None, str | None]:
    """Returns (error, anchor). The memo must be in the queue, not yet sent, and the item unchanged since the person saw it."""
    one = lambda k: (form.get(k) or [""])[0]  # noqa: E731
    action, row_id = one("action"), one("row_id")
    if action not in ACTION_MARK or (action == "drop") != row_id.endswith(":" + R.REMOVE_ROW):
        return "That didn’t work. Please try again.", None
    try:
        if action == "drop":                                        # D18: the whole recording off the queue, nothing sent
            memo_id = row_id[: -len(R.REMOVE_ROW) - 1]
            mv = store.load_memo(memo_id) if R.SAFE_ID.match(memo_id) else None
            if mv is None:
                return "That one isn’t there any more.", None
            if (gate := _closed(mv)):
                return gate, None
            if one("fp") != store.memo_fp(mv):
                return "That recording just changed. Please look at it again.", memo_anchor(memo_id)
            store.add_mark(row_id, "delete", by=by)
            return None, None
        if row_id.endswith(":" + R.NAME_ROW):                       # the lead's name: who the memo is for
            memo_id = row_id[: -len(R.NAME_ROW) - 1]
            mv = store.load_memo(memo_id) if R.SAFE_ID.match(memo_id) else None
            if mv is None:
                return "That one isn’t there any more.", None
            if (gate := _closed(mv)):
                return gate, None
            if one("fp") != name_fp(mv):
                return "That item just changed. Please look at it again.", memo_anchor(memo_id)
            new = {k: one(f"f_{k}") for k in ("firstname", "lastname")} if action == "fix" else None
            store.add_mark(row_id, ACTION_MARK[action], new, by=by)
            return None, memo_anchor(memo_id)
        if row_id.endswith(":" + R.PICK_ROW):                       # which of several same-named leads: who the memo is for
            memo_id = row_id[: -len(R.PICK_ROW) - 1]
            mv = store.load_memo(memo_id) if R.SAFE_ID.match(memo_id) else None
            if mv is None:
                return "That one isn’t there any more.", None
            if (gate := _closed(mv)):
                return gate, None
            if one("fp") != pick_fp(mv):
                return "That list just changed. Please look at it again.", memo_anchor(memo_id)
            new = None
            if action == "fix":
                if not re.fullmatch(r"[0-9]{1,3}", one("cand")):
                    return "That didn’t work. Please try again.", None
                new = {"cand": int(one("cand"))}
            store.add_mark(row_id, ACTION_MARK[action], new, by=by)
            return None, memo_anchor(memo_id)
        mv, row = store.find_row(row_id)
        if (gate := _closed(mv)):
            return gate, None
        if one("fp") != fingerprint(row):
            return "That item just changed. Please look at it again.", anchor(row)
        new = None
        if action == "fix":
            new = {k: one(f"f_{k}") for k in R.EDITABLE[row.kind] if f"f_{k}" in form}
        elif action == "to_note":
            new = {"to": "note"}
        elif action == "to_reminder":
            new = {"to": "reminder", **{k: one(f"f_{k}") for k in ("title", "message", "timedueby")}}
        store.add_mark(row_id, ACTION_MARK[action], new, by=by)
        return None, anchor(row)
    except R.ReviewError as exc:
        return _plain_error(exc), None


def do_accept(store: R.Store, form: dict[str, list[str]], by: str = "client") -> tuple[str | None, int]:
    """Accept exactly the rows that were on screen and still look the same. Marked rows, rows sent already, rows that
    changed, and rows flagged for the old spelling of a fixed name (they need their own "That's fine") are skipped."""
    accepted = 0
    for row_id in (form.get("row_id") or [])[:200]:
        try:
            mv, row = store.find_row(row_id)
        except R.ReviewError:
            continue
        if _closed(mv) or row.mark is not None or row.recheck:
            continue
        if (form.get("fp_" + row_id) or [""])[0] != fingerprint(row):
            continue
        store.add_mark(row_id, "accept", by=by)
        accepted += 1
    return None, accepted


def do_send(store: R.Store, by: str = "client") -> tuple[str | None, str | None]:
    """Leave a request for the runner for every ready recording. Returns (error, info) for the banner."""
    res = store.send(by=by)
    n = len(res["queued"])
    if n == 0:
        return ("Nothing is ready to send yet. Look at each item first." if res["waiting"] else "There is nothing to send."), None
    left = f" {res['waiting']} still need a look." if res["waiting"] else ""
    return None, f"Sending {n} recording{'' if n == 1 else 's'} to Lofty. {'It' if n == 1 else 'They'} will show under Sent in a few minutes.{left}"


# ---------------------------------------------------------------------------------------------------------------
# the server

CSP = ("default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'; manifest-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")


def small_count(q: dict, key: str) -> int | None:
    """A count from the query string, echoed into the page only if it is a small non-negative integer (anything else: None)."""
    v = (q.get(key) or [""])[0]
    return int(v) if re.fullmatch(r"[0-9]{1,4}", v) else None


def host_ok(host_header: str | None, allowed: tuple = ()) -> bool:
    """Loopback, or one of the names this page is served under (DNS-rebinding guard: a Host we did not expect is refused)."""
    h = (host_header or "").strip().lower()
    h = h[1:h.index("]")] if h.startswith("[") and "]" in h else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
    return h in LOOPBACK or h in allowed


def origin_ok(origin: str | None, allowed: tuple = ()) -> bool:
    if not origin or origin == "null":
        return origin is None
    return (urlsplit(origin).hostname or "") in LOOPBACK or (urlsplit(origin).hostname or "") in allowed


ICONS = {"/icon-180.png": "icon-180.png", "/icon-192.png": "icon-192.png", "/icon-512.png": "icon-512.png"}
MANIFEST = json.dumps({"name": "DeClankify", "short_name": "DeClankify", "start_url": "/", "display": "standalone",
                       "background_color": "#FAF6F0", "theme_color": "#FAF6F0",
                       "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
                                 {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}]}).encode()


@dataclass
class AuthConfig:
    users: A.UserStore
    key: bytes
    secure: bool = False                  # served over HTTPS (set from config, not guessed: Funnel ends TLS in front of us)
    audit_path: Path | None = None
    throttle: A.Throttle | None = None
    access: AC.Verifier | None = None     # Cloudflare Access: a valid signed token signs the request in as its email (no password asked)

    def __post_init__(self):
        self.throttle = self.throttle or A.Throttle()


def make_handler(store: R.Store, auth: AuthConfig | None = None, allowed_hosts: tuple = ()):
    allowed_hosts = tuple(h.strip().lower() for h in allowed_hosts if h.strip())

    class Handler(BaseHTTPRequestHandler):
        server_version = "review"
        sys_version = ""

        def log_message(self, *a):          # no access log: URLs carry days, bodies carry client words
            pass

        def _send(self, code: int, body: bytes = b"", ctype: str = "text/html; charset=utf-8", location: str | None = None, cookies: tuple = (),
                  cache: str = "no-store"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if location:
                self.send_header("Location", location)
            for c in cookies:
                self.send_header("Set-Cookie", c)
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            # NOT "no-referrer": with that, browsers send `Origin: null` on a form post, and the cross-site check below would
            # refuse every real tap. "same-origin" sends the true Origin to us and nothing to anyone else.
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Content-Security-Policy", CSP)
            if auth and auth.secure:
                self.send_header("Strict-Transport-Security", "max-age=15552000")
            self.end_headers()
            self.wfile.write(body)

        def _guard(self) -> bool:
            if not host_ok(self.headers.get("Host"), allowed_hosts):
                self._send(421, b"wrong host", "text/plain")
                return False
            return True

        def _session(self) -> A.Session | None:
            if not auth:
                return None
            if auth.access:
                via_access = AC.session_for(auth.access, self.headers.get(AC.HEADER), auth.key, auth.audit_path)
                if via_access:
                    return via_access
            try:
                jar = SimpleCookie(self.headers.get("Cookie") or "")
            except Exception:
                return None
            morsel = jar.get(A.cookie_name(auth.secure))
            return A.read_token(auth.key, morsel.value, auth.users) if morsel else None

        def _renewal(self, session: A.Session | None) -> tuple:
            """Sliding expiry: re-issue the cookie at most once a day while it is in use (never past 90 days from the login)."""
            if not auth or not session or session.via != "password" or session.expires - time.time() > A.SESSION_IDLE - A.RENEW_AFTER:
                return ()
            token = A.make_token(auth.key, session.user, session.epoch, issued=session.issued, csrf=session.csrf)
            return (A.cookie_header(A.cookie_name(auth.secure), token, auth.secure, A.SESSION_IDLE),)

        def do_GET(self):
            if not self._guard():
                return
            url = urlsplit(self.path)
            if url.path == "/healthz":
                return self._send(200, b"ok", "text/plain")
            if url.path == "/manifest.webmanifest":
                return self._send(200, MANIFEST, "application/manifest+json")
            if url.path in ASSETS:          # public like the icons: nothing private in them, and the login page needs the CSS
                a = ASSETS[url.path]
                versioned = (parse_qs(url.query).get("v") or [""])[0] == a.version
                return self._send(200, a.body, a.ctype, cache=CACHE_IMMUTABLE if versioned else "no-cache")
            if url.path in ICONS:
                try:
                    return self._send(200, (STATIC / ICONS[url.path]).read_bytes(), "image/png")
                except OSError:
                    return self._send(404, b"not found", "text/plain")
            session = self._session()
            if url.path == "/login":
                if not auth:
                    return self._send(404, b"not found", "text/plain")
                return self._send(303, location="/") if session else self._send(200, render_login(sample=store.sample).encode("utf-8"))
            if auth and session is None:
                return self._send(303, location="/login")
            if url.path != "/":
                return self._send(404, b"not found", "text/plain")
            q = parse_qs(url.query)
            try:
                day = date.fromisoformat(q["day"][0]) if q.get("day") else None
            except ValueError:
                day = None
            page = render_page(store, day, ((q.get("e") or [""])[0][:200]) or None, info=((q.get("m") or [""])[0][:240]) or None,
                               user=session.user if session else None, via=session.via if session else "password",
                               sent=small_count(q, "sent"), changes=small_count(q, "changes"), accepted=small_count(q, "accepted"))
            if session:
                page = inject_csrf(page, session.csrf)
            self._send(200, page.encode("utf-8"), cookies=self._renewal(session))

        def _login(self, form: dict[str, list[str]]):
            name = A.normalize_user((form.get("username") or [""])[0])
            password = ((form.get("password") or [""])[0])[: A.MAX_PASSWORD + 1]
            audit_path = auth.audit_path
            blocked = auth.throttle.blocked(name)
            if blocked:
                A.audit(audit_path, "login_blocked", name, why=blocked)
                return self._send(429, render_login("Too many wrong tries. Please wait a few minutes, then try again.", store.sample).encode("utf-8"))
            if auth.users.verify(name, password):
                auth.throttle.succeeded(name)
                token = A.make_token(auth.key, name, auth.users.epoch(name) or 0)
                A.audit(audit_path, "login_ok", name)
                return self._send(303, location="/", cookies=(A.cookie_header(A.cookie_name(auth.secure), token, auth.secure, A.SESSION_IDLE),))
            auth.throttle.failed(name)
            A.audit(audit_path, "login_fail", name)
            self._send(401, render_login("That email and password do not match.", store.sample).encode("utf-8"))

        def do_POST(self):
            if not self._guard():
                return
            if not origin_ok(self.headers.get("Origin"), allowed_hosts) or self.headers.get("Sec-Fetch-Site") == "cross-site":
                return self._send(403, b"cross-site request refused", "text/plain")
            if self.path not in ("/mark", "/accept", "/send") + (("/login", "/logout") if auth else ()):
                return self._send(404, b"not found", "text/plain")
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY or not (self.headers.get("Content-Type") or "").startswith("application/x-www-form-urlencoded"):
                return self._send(400, b"bad request", "text/plain")
            form = parse_qs(self.rfile.read(n).decode("utf-8", "replace"), keep_blank_values=True)
            if self.path == "/login":
                return self._login(form)
            session = self._session()
            if auth:
                if session is None:
                    return self._send(303, location="/login")
                if not A.csrf_ok(session, (form.get("_csrf") or [""])[0]):
                    return self._send(403, b"this form has expired: go back and reload the page", "text/plain")
            if self.path == "/logout" and session.via == "access":      # Cloudflare ends that session, on this same host name
                return self._send(303, location=AC.LOGOUT_PATH)
            if self.path == "/logout":
                A.audit(auth.audit_path, "logout", session.user)
                return self._send(303, location="/login", cookies=(A.cookie_header(A.cookie_name(auth.secure), "", auth.secure, 0),))
            by = session.user if session else "client"
            day = (form.get("day") or [""])[0]
            back = "/?day=" + quote(day) if day else "/"
            anchor_, info, counts = "", None, ()
            if self.path == "/accept":
                err, n_ok = do_accept(store, form, by)
                counts = (("accepted", str(n_ok)),)                 # app.js says how many the server really accepted
            elif self.path == "/send":
                ready = [i for i in store.queue() if i.ready]        # counted before: once queued they are no longer "ready"
                err, info = do_send(store, by)
                if info:                                             # for the celebration (data-sent / data-changes on the banner)
                    gone = [i for i in ready if (store.outbox / f"{i.memo.memo_id}.json").exists()]
                    counts = (("sent", str(len(gone))),
                              ("changes", str(sum(1 for i in gone for r in i.memo.rows if r.mark in ("accept", "change")))))
            else:
                err, anchor_ = do_mark(store, form, by)
                anchor_ = f"#{anchor_}" if anchor_ else ""
            for key, text in (("e", err), ("m", info), *counts):
                if text:
                    back += ("&" if "?" in back else "?") + f"{key}=" + quote(text)
            self._send(303, b"", location=back + anchor_)

    return Handler


def make_server(store: R.Store, host: str = "127.0.0.1", port: int = 8080, auth: AuthConfig | None = None, allowed_hosts: tuple = (),
                allow_bind: bool = False) -> ThreadingHTTPServer:
    """Loopback only, unless the caller opts in AND there is a login: the only reason to bind wider is to sit on a private container
    network behind Tailscale, and a page that can write to Lofty must never listen on a network without one."""
    if host not in LOOPBACK and not (allow_bind and auth):
        raise SystemExit(f"refusing to bind {host}: only loopback ({', '.join(LOOPBACK)}) unless REVIEW_ALLOW_BIND is set AND a login is configured (--auth-dir)")
    return ThreadingHTTPServer((host, port), make_handler(store, auth, allowed_hosts))


def main(argv=None) -> int:
    env = os.environ.get
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--client", required=True)
    ap.add_argument("--data-dir", default=env("DATA_DIR", "/srv/declankify"))
    ap.add_argument("--home-dir", default=env("DECLANKIFY_HOME", "/opt/declankify"))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--auth-dir", default=env("REVIEW_AUTH_DIR"), help="turn the login on (users and signing key live here)")
    ap.add_argument("--public-host", action="append", default=[x for x in env("REVIEW_PUBLIC_HOSTS", "").split(",") if x.strip()],
                    help="a host name this page is served under (repeatable); anything else is refused")
    ap.add_argument("--access-team", default=env("REVIEW_ACCESS_TEAM"), help="Cloudflare Access team (e.g. myteam): turns on sign-in by Access's signed token")
    ap.add_argument("--access-aud", default=env("REVIEW_ACCESS_AUD"), help="the Access application's AUD tag (Zero Trust > Access > Applications > Overview)")
    ap.add_argument("--access-email", action="append", default=[x for x in re.split(r"[,;\s]+", env("REVIEW_ACCESS_EMAILS", "")) if x],
                    help="an email allowed in by Access (repeatable): a second lock behind the Access policy")
    ap.add_argument("--cookie-secure", action="store_true", default=env("REVIEW_COOKIE_SECURE") == "1", help="the page is served over HTTPS: Secure cookies and HSTS")
    ap.add_argument("--allow-bind", action="store_true", default=env("REVIEW_ALLOW_BIND") == "1", help="allow a non-loopback address (needs --auth-dir)")
    a = ap.parse_args(argv)
    store = R.Store(a.client, Path(a.data_dir), Path(a.home_dir))
    auth = None
    if a.auth_dir:
        key = A.load_key(Path(a.auth_dir))
        if key is None:
            raise SystemExit(f"login is not set up: no session.key in {a.auth_dir}. Add a user first: python3 -I auth.py --client {a.client} add NAME")
        users = A.UserStore(Path(a.auth_dir), a.client)
        access = None
        if a.access_team or a.access_aud or a.access_email:
            try:
                access = AC.Verifier(a.access_team or "", a.access_aud or "", a.access_email)
            except ValueError as exc:
                raise SystemExit(f"Cloudflare Access is half set up: {exc}. Team, AUD tag and at least one email are all needed (REVIEW_ACCESS_TEAM / _AUD / _EMAILS).")
        if not users.names() and not access:
            print(f"warning: no users yet in {a.auth_dir}: nobody can sign in. Add one with auth.py.", file=sys.stderr, flush=True)
        auth = AuthConfig(users, key, a.cookie_secure, store.reviews / "auth.log.jsonl", access=access)
    srv = make_server(store, a.host, a.port, auth, tuple(a.public_host), a.allow_bind)
    print(f"review page on http://{a.host}:{srv.server_address[1]}/ ({'login required' if auth else 'NO login: loopback only, reach it over an SSH tunnel'}"
          f"{'; Cloudflare Access: ' + auth.access.team + ', ' + str(len(auth.access.emails)) + ' address(es) let in' if auth and auth.access else ''}"
          f"{'; hosts: ' + ', '.join(a.public_host) if a.public_host else ''})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
