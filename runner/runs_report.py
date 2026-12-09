#!/usr/bin/env python3
"""Admin view of the runner: what each memo did, how long it took, what it cost in tokens, and every error that came back. Standard library only.

  python3 runner/runs_report.py --client example-realty runs              the latest memos: phase, seconds, tokens, writes, name check, why a Send bounced
  python3 runner/runs_report.py --client example-realty memo <memo-id>    one memo in full: state, each model call, each Lofty call with its answer
  python3 runner/runs_report.py --client example-realty errors            every refusal and failure, from the guard, from Lofty, and from the runner
  python3 runner/runs_report.py --client example-realty usage [--days 7]  tokens and seconds per phase and model (from the run log)

Read-only. It reads the files the runner already writes under <data>/derived/<client>/<memo>/ and <data>/usage/<client>/ and <data>/reviews/<client>/push.log.jsonl.
Run it on the LXC; it prints to the terminal only. Error texts are printed as the guard or Lofty wrote them (they can echo a name), so it is an admin tool, not a client page.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path


def rj(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def rlines(path: Path) -> list[dict]:
    out = []
    try:
        for ln in path.read_text(encoding="utf-8").splitlines():
            try:
                v = json.loads(ln)
            except ValueError:
                continue
            if isinstance(v, dict):
                out.append(v)
    except OSError:
        pass
    return out


def source(text: str) -> str:
    return "guard" if str(text or "").startswith("lofty-guard:") else "lofty"


def short(text, n=170) -> str:
    return " ".join(str(text or "").split())[:n]


class Data:
    def __init__(self, data_dir: Path, client: str):
        self.derived = data_dir / "derived" / client
        self.reviews = data_dir / "reviews" / client
        self.usage = data_dir / "usage" / client
        self.bucket = data_dir / "buckets" / client / "memos"

    def memos(self) -> list[str]:
        if not self.derived.is_dir():
            return []
        return sorted(p.name for p in self.derived.iterdir() if p.is_dir() and not p.name.startswith(".") and (p / "state.json").exists())

    def state(self, m: str) -> dict:
        return rj(self.derived / m / "state.json") or {}

    def meta(self, m: str) -> dict:
        return rj(self.bucket / m / "meta.json") or {}

    def calls(self, m: str) -> list[dict]:
        v = rj(self.derived / m / "applied.json")
        return v if isinstance(v, list) else []

    def usage_of(self, m: str, phase: str) -> list[dict]:
        v = rj(self.derived / m / f"usage.{phase}.json")
        return v.get("runs", []) if isinstance(v, dict) else []

    def push_log(self) -> list[dict]:
        return rlines(self.reviews / "push.log.jsonl")


def when_key(d: Data, m: str) -> str:
    return str(d.meta(m).get("received_at") or d.state(m).get("updated_at") or "")


def runs(d: Data, limit: int) -> str:
    rows = [f"{'memo':27} {'received (UTC)':17} {'phase':13} {'extract':>8} {'apply':>7} {'turns':>5} {'out tok':>8} {'writes ok/bad':>13}  name check / note"]
    for m in sorted(d.memos(), key=lambda x: when_key(d, x), reverse=True)[:limit]:
        st = d.state(m)
        ex = d.usage_of(m, "extract")
        script = st.get("apply_engine") == "script"                 # D17: the Send ran no model; an older usage.apply.json is an earlier attempt's
        ap = [] if script else d.usage_of(m, "apply")
        wall = lambda rs: f"{sum(r.get('wall_s') or 0 for r in rs):.0f}s" if rs else "-"           # noqa: E731
        turns = sum((r.get("totals") or {}).get("turns", 0) for r in ex + ap) or "-"
        outt = sum((r.get("totals") or {}).get("output", 0) or 0 for r in ex + ap) or "-"
        lc = (rj(d.derived / m / "lead-check.json") or {}).get("status", "-")
        note = st.get("push_error") or st.get("error") or ""
        apply_col = (f"{st.get('apply_seconds', 0):.0f}s*" if script and st.get("apply_seconds") is not None else wall(ap))
        rows.append(f"{m:27} {when_key(d, m)[:16].replace('T', ' '):17} {str(st.get('phase')):13} {wall(ex):>8} {apply_col:>7} {turns!s:>5} {outt!s:>8} "
                    f"{str(st.get('writes_ok', '-')) + '/' + str(st.get('writes_failed', '-')):>13}  {lc}{('; ' + short(note, 90)) if note else ''}")
    if any("s* " in r for r in rows[1:]):
        rows.append("  * sent by the script, no model (D17): the seconds are the whole Send, Lofty included")
    return "\n".join(rows) if len(rows) > 1 else "(no memos found)"


def memo(d: Data, m: str) -> str:
    if m not in d.memos():
        return f"{m}: no such memo for this client"
    st, meta = d.state(m), d.meta(m)
    out = [f"MEMO {m}", f"  received {meta.get('received_at')}  source {meta.get('source')}  audio {meta.get('audio_bytes')} bytes",
           f"  state: phase={st.get('phase')} updated={st.get('updated_at')} writes_ok={st.get('writes_ok')} writes_failed={st.get('writes_failed')} "
           f"already_applied={st.get('already_applied')}"]
    for k in ("reason", "error", "push_error"):
        if st.get(k):
            out.append(f"  {k}: {short(st[k], 300)}")
    lc = rj(d.derived / m / "lead-check.json")
    if lc:
        out.append(f"  name check: {lc.get('status')} (leads returned: {lc.get('n')}) at {lc.get('checked_at')}")
    script = st.get("apply_engine") == "script"
    if script:
        out.append(f"\n  SEND by the script, no model (D17): {st.get('apply_seconds')}s in all; written items not yet seen when read back: {st.get('unconfirmed', 0)}")
    for phase in ("extract",) if script else ("extract", "apply"):
        for r in d.usage_of(m, phase):
            t = r.get("totals") or {}
            out.append(f"\n  {phase.upper()} run (attempt {r.get('attempt')}): wall {r.get('wall_s')}s, model {t.get('model_s')}s, lofty {r.get('tool_s')}s, "
                       f"tokens in {t.get('input')} / out {t.get('output')} / reasoning {t.get('reasoning')}, {t.get('tokens_per_s')} tok/s, configured model {r.get('configured_model')}")
            out.append(f"    {'turn':>4} {'model s':>8} {'in':>7} {'out':>6} {'reason':>7} {'tok/s':>6}  stop    tools")
            for c in r.get("calls", []):
                out.append(f"    {c['turn']:>4} {c.get('model_s')!s:>8} {c.get('input')!s:>7} {c.get('output')!s:>6} {c.get('reasoning')!s:>7} {c.get('tokens_per_s')!s:>6}  {c.get('stop')!s:7} {', '.join(c.get('tools') or [])}")
    cs = d.calls(m)
    if cs:
        out.append("\n  LOFTY CALLS (applied.json), in order:")
        for i, c in enumerate(cs, 1):
            action = (c.get("args") or {}).get("action")
            flag = "ERROR" if c.get("isError") else ("ok, not yet seen on read-back" if c.get("confirmed") is False else "ok")
            line = f"    {i:>2}. {c.get('tool')}{('.' + action) if action else ''}: {flag}"
            if c.get("isError"):
                line += f" [{source(c.get('text'))}] {short(c.get('text'), 200)}"
            out.append(line)
    pl = [x for x in d.push_log() if x.get("memo_id") == m]
    if pl:
        out.append("\n  SEND LOG: " + "; ".join(f"{x.get('at', '')[:19]} {x.get('result')}{(' (' + short(x.get('detail'), 80) + ')') if x.get('detail') else ''}" for x in pl))
    out.append(f"\n  files: {d.derived / m}  (apply.events.jsonl is the full model and tool transcript; digest.md the readable summary)")
    return "\n".join(out)


def errors(d: Data) -> str:
    rows, kinds = [], Counter()
    for m in d.memos():
        for c in d.calls(m):
            if c.get("isError"):
                action = (c.get("args") or {}).get("action")
                src = source(c.get("text"))
                key = (src, f"{c.get('tool')}{('.' + action) if action else ''}", short(c.get("text"), 70))
                kinds[key] += 1
                rows.append(f"  {m}  {src:5}  {key[1]}: {short(c.get('text'), 200)}")
        st = d.state(m)
        if st.get("phase") in ("extract_failed", "apply_failed") or st.get("push_error"):
            rows.append(f"  {m}  runner {st.get('phase')}: {short(st.get('error') or st.get('push_error'), 220)}")
    for x in d.push_log():
        if x.get("result") not in ("applied", "dismissed", "withdrawn"):
            rows.append(f"  {x.get('memo_id')}  send   {x.get('result')} at {str(x.get('at'))[:19]}: {short(x.get('detail'), 160)}")
    out = ["ERROR RETURNS (guard = our own safety check refused the call; lofty = Lofty answered with an error; runner = the runner's own failure)"]
    out += rows or ["  none"]
    if kinds:
        out.append("\nCOUNTS BY KIND")
        out += [f"  {n:>3} x [{s}] {t}: {msg}" for (s, t, msg), n in kinds.most_common()]
    return "\n".join(out)


def usage(d: Data, days: int | None) -> str:
    lines = rlines(d.usage / "usage.log.jsonl")
    if days:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        lines = [x for x in lines if str(x.get("at", "")) >= cutoff]
    if not lines:
        return "(no usage recorded yet: the log starts with the first run after the usage tracking was deployed)"
    agg = defaultdict(lambda: Counter())
    for x in lines:
        t = x.get("totals") or {}
        key = (str(x.get("at", ""))[:10], x.get("phase"), ", ".join(x.get("models") or [x.get("configured_model") or "?"]))
        a = agg[key]
        a["runs"] += 1
        for k in ("turns", "input", "output", "reasoning", "cache_read"):
            a[k] += t.get(k) or 0
        a["model_s"] += t.get("model_s") or 0
        a["wall_s"] += x.get("wall_s") or 0
        a["tool_s"] += x.get("tool_s") or 0
    out = [f"{'day':10} {'phase':8} {'runs':>4} {'turns':>5} {'tokens in':>10} {'out':>8} {'reasoning':>9} {'model s':>8} {'wall s':>7} {'lofty s':>7} {'out tok/s':>9}  model"]
    for (day, phase, model), a in sorted(agg.items()):
        out.append(f"{day:10} {phase!s:8} {a['runs']:>4} {a['turns']:>5} {a['input']:>10} {a['output']:>8} {a['reasoning']:>9} {a['model_s']:>8.0f} {a['wall_s']:>7.0f} {a['tool_s']:>7.1f} "
                   f"{(a['output'] / a['model_s'] if a['model_s'] else 0):>9.1f}  {model}")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--client", required=True)
    ap.add_argument("--data-dir", default="/srv/declankify")
    ap.add_argument("--limit", type=int, default=12)
    ap.add_argument("--days", type=int)
    ap.add_argument("what", choices=["runs", "memo", "errors", "usage"])
    ap.add_argument("memo_id", nargs="?")
    a = ap.parse_args(argv)
    d = Data(Path(a.data_dir), a.client)
    if a.what == "runs":
        print(runs(d, a.limit))
    elif a.what == "memo":
        if not a.memo_id:
            ap.error("memo needs a memo id")
        print(memo(d, a.memo_id))
    elif a.what == "errors":
        print(errors(d))
    else:
        print(usage(d, a.days))
    return 0


if __name__ == "__main__":
    sys.exit(main())
