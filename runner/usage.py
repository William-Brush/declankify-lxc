"""Token and timing figures from the JSON event stream of `pi --mode json` (decision log: apply speed-up, A0). Standard library only.

What is read: every assistant `message_end` (its `usage`, `durationMs`, `model`, `provider`, `stopReason`, the NAMES of the tools it called)
and every `tool_execution_end` (`durationMs`: the time Lofty took). What is never copied: any text, tool argument or tool result, so a usage
file holds no client words. A field the event does not have is recorded as null, never guessed (an errored or aborted call often has none).

tokens_per_s = output tokens / the call's `durationMs`. That duration includes the prompt being read (prefill), so a long prompt with a short
answer looks slow; compare calls of similar size, or compare totals over many runs.
"""
from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timezone
from pathlib import Path


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def _iso(ms) -> str | None:
    ms = _num(ms)
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def _tool_name(name) -> str:
    return str(name or "").rsplit("__", 1)[-1][:60]


def calls(events: list[dict]) -> list[dict]:
    """One entry per assistant message (a 'model call'), in order."""
    out = []
    for e in events:
        if e.get("type") != "message_end":
            continue
        m = e.get("message")
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        u = m.get("usage") if isinstance(m.get("usage"), dict) else {}
        d, o = _num(m.get("durationMs")), _num(u.get("output"))
        content = m.get("content") if isinstance(m.get("content"), list) else []
        out.append({
            "turn": len(out) + 1,
            "at": _iso(m.get("timestamp")),
            "provider": str(m.get("provider") or "")[:60] or None,
            "model": str(m.get("model") or "")[:80] or None,
            "input": _num(u.get("input")), "output": o, "reasoning": _num(u.get("reasoning")),
            "cache_read": _num(u.get("cacheRead")), "cache_write": _num(u.get("cacheWrite")), "total": _num(u.get("totalTokens")),
            "model_s": round(d / 1000, 2) if d is not None else None,
            "tokens_per_s": round(o / (d / 1000), 1) if o is not None and d else None,
            "stop": str(m.get("stopReason") or "")[:20] or None,
            "tools": [_tool_name(b.get("name")) for b in content if isinstance(b, dict) and b.get("type") == "toolCall"],
        })
    return out


def tool_seconds(events: list[dict]) -> float:
    """Time spent inside tool calls (Lofty), from `tool_execution_end.durationMs`."""
    total = 0.0
    for e in events:
        if e.get("type") == "tool_execution_end" and _num(e.get("durationMs")) is not None:
            total += e["durationMs"] / 1000
    return round(total, 2)


def totals(cs: list[dict]) -> dict:
    def s(k):
        return sum(c[k] for c in cs if c.get(k) is not None)
    model_s = round(s("model_s"), 2)
    out_tokens = s("output")
    return {"turns": len(cs), "input": s("input"), "output": out_tokens, "reasoning": s("reasoning"), "cache_read": s("cache_read"),
            "cache_write": s("cache_write"), "total": s("total"), "model_s": model_s,
            "tokens_per_s": round(out_tokens / model_s, 1) if model_s else None,
            "bad_stops": sum(1 for c in cs if c.get("stop") in ("error", "aborted", "length")),
            "calls_without_usage": sum(1 for c in cs if c.get("total") is None)}


def record(phase: str, memo_id: str, events: list[dict], wall_s: float, configured_model: str, attempt: int = 1) -> dict:
    cs = calls(events)
    return {"memo_id": memo_id, "phase": phase, "attempt": attempt, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "configured_model": str(configured_model)[:100], "wall_s": round(wall_s, 2), "tool_s": tool_seconds(events),
            "totals": totals(cs), "calls": cs}


def log_line(rec: dict) -> dict:
    """The compact form for the run log: no per-call list."""
    return {k: rec[k] for k in ("at", "memo_id", "phase", "attempt", "configured_model", "wall_s", "tool_s", "totals")} | {
        "models": sorted({c["model"] for c in rec["calls"] if c.get("model")}), "providers": sorted({c["provider"] for c in rec["calls"] if c.get("provider")})}


def append_log(path: Path, line: dict) -> None:
    """One JSON line, appended under an exclusive lock (several workers may log at once)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, data)
    finally:
        os.close(fd)
