#!/usr/bin/env python3
"""Read-only check: which leads did the runner actually WRITE to in Lofty, and was each one allowed? Standard library only.

  python3 -I -B check_writes.py --client example-realty        (on the LXC; defaults are /srv/declankify and /opt/declankify)

A payload's name says what was extracted; what reached Lofty is the successful write calls in `applied.json` and the lead ids
they carry. This lists each memo (the `.rerun-backup-*` folders too, they hold an earlier run's writes) with the lead ids it
wrote to. If the client config has a fixed `allowed_lead_ids`, any other id is flagged. With no list (the default since D8,
2026-11-28) the guard pins each run to the one lead a name search for the reviewed name found, so there is no list to check
against: read the ids, and the OTHER NAME flag, against the leads you expect.

The output is safe to paste into a chat: the test lead is printed by name, any other name as OTHER NAME, never a transcript,
note or phone. It does not look inside Lofty itself; it only reads this server's own run files, and writes nothing.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

WRITE_ACTIONS = ("update", "update_property", "add_note", "create")
TEST_LEAD_NAME = "test testerson"


def load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def written_lead_ids(applied) -> tuple[set[str], int]:
    """Lead ids carried by the successful write calls, and how many successful writes carried no id at all."""
    ids: set[str] = set()
    no_id = 0
    for c in applied if isinstance(applied, list) else []:
        a = c.get("args") or {}
        if c.get("tool") not in ("manage_leads", "manage_tasks") or c.get("isError") or a.get("action") not in WRITE_ACTIONS:
            continue
        fields = a.get("fields") if isinstance(a.get("fields"), dict) else {}
        found = [a.get("lead_id"), fields.get("leadId")] + (list(a["ids"]) if isinstance(a.get("ids"), list) else [])
        found = [str(v) for v in found if v]
        ids.update(found)
        no_id += 0 if found else 1
    return ids, no_id


def report(derived: Path, config: Path, reviews: Path | None = None) -> tuple[list[str], list[str], bool]:
    cfg = load(config) if config.exists() else None
    cfg = cfg if isinstance(cfg, dict) else {}
    allowed = {str(x) for x in cfg.get("allowed_lead_ids") or []}
    lines = [f"apply_mode: {cfg.get('apply_mode', '(not set: default hold)')} | " +
             (f"fixed allowed lead ids: {sorted(allowed)}" if allowed else "no fixed list: each run is pinned to the one lead its name search found")]
    problems: list[str] = []
    dirs = sorted(d for d in derived.iterdir() if d.is_dir()) if derived.is_dir() else []     # includes .rerun-backup-*
    if not dirs:
        lines.append(f"(no memo folders under {derived})")
    for d in dirs:
        payload = load(d / "payload.apply.json") or load(d / "payload.json")      # what was sent (reviewed), else what was heard
        lead = (payload or {}).get("lead") or {}
        name = " ".join(x for x in (lead.get("firstname"), lead.get("lastname")) if x)
        shown = "(no payload)" if not isinstance(payload, dict) else (name if name.lower() == TEST_LEAD_NAME else "OTHER NAME")
        ids, no_id = written_lead_ids(load(d / "applied.json"))
        outside = sorted(ids - allowed) if allowed else []        # with no fixed list there is nothing to be outside of
        sent = load(reviews / "sent" / f"{d.name}.json") if reviews else None
        chosen = str(sent.get("chosen_lead_id")) if isinstance(sent, dict) and sent.get("chosen_lead_id") else None   # the client chose one of several same-named leads (D14)
        off_choice = sorted(ids - {chosen}) if chosen else []
        flags = []
        if off_choice:
            flags.append(f"WROTE OUTSIDE THE LEAD THE CLIENT CHOSE {off_choice}")
        if outside:
            flags.append(f"OUTSIDE ALLOWED {outside}")
        if no_id:
            flags.append(f"{no_id} write(s) with no lead id")
        if shown == "OTHER NAME":
            flags.append("memo is for someone other than the test lead")
        lines.append(f"{d.name} | {shown} | wrote to: {sorted(ids) or '-'}" + (f" | client chose lead {chosen}" if chosen else "") + (" | " + "; ".join(flags) if flags else ""))
        problems += [f"{d.name}: {f}" for f in flags if not f.startswith("memo is for")]
    return lines, problems, bool(allowed)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--client", required=True)
    ap.add_argument("--data-dir", default="/srv/declankify")
    ap.add_argument("--home-dir", default="/opt/declankify")
    a = ap.parse_args(argv)
    lines, problems, allowed = report(Path(a.data_dir) / "derived" / a.client, Path(a.home_dir) / "clients" / f"{a.client}.json",
                                      Path(a.data_dir) / "reviews" / a.client)
    print("\n".join(lines))
    allowed_ok = "every write went to an allowed lead" if allowed else "every write named a lead id (no fixed list to compare with)"
    print("\nRESULT: " + ("PROBLEM, a write reached a lead that is not allowed, or had no lead id: " + str(len(problems)) if problems
                          else allowed_ok + ". (This reads this server's run files; it does not look inside Lofty.)"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
