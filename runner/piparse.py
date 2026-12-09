"""Reads the JSON event stream that `pi --mode json` writes (docs/json.md in the Pi package). Standard library only.

Framing: one JSON object per line, split on LF only. Wire `message_end` carries the authoritative final
message; `tool_execution_start` has the arguments, `tool_execution_end` the result, matched by toolCallId.
"""
from __future__ import annotations

import json


def read_events(stdout_text: str) -> list[dict]:
    events = []
    for line in (stdout_text or "").split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue  # a stray non-JSON line must not hide the real events
        if isinstance(obj, dict):
            events.append(obj)
    return events


def final_assistant(events: list[dict]) -> tuple[str, str | None]:
    """(text, stopReason) of the last assistant message. Text is only its text blocks, never thinking."""
    last = None
    for e in events:
        if e.get("type") == "message_end" and (e.get("message") or {}).get("role") == "assistant":
            last = e["message"]
    if last is None:
        return "", None
    content = last.get("content")
    if isinstance(content, str):
        return content, last.get("stopReason")
    text = "".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")
    return text, last.get("stopReason")


def settled(events: list[dict]) -> bool:
    ends = [e for e in events if e.get("type") == "agent_settled"]
    return bool(ends) and not ends[-1].get("aborted", False)


def tool_calls(events: list[dict]) -> list[dict]:
    """Every tool call in order: {id, tool, args, isError, text}. `tool` has the mcp__server__ prefix removed."""
    starts: dict[str, dict] = {}
    out: list[dict] = []
    for e in events:
        t = e.get("type")
        if t == "tool_execution_start":
            starts[e.get("toolCallId")] = e
        elif t == "tool_execution_end":
            s = starts.get(e.get("toolCallId"), {})
            res = e.get("result") or {}
            text = "".join(b.get("text", "") for b in res.get("content", []) if isinstance(b, dict))
            name = e.get("toolName") or s.get("toolName") or ""
            out.append({
                "id": e.get("toolCallId"),
                "tool": name.split("__", 2)[-1] if name.startswith("mcp__") else name,
                "args": s.get("args"),
                "isError": bool(e.get("isError")),
                "text": text,
            })
    return out
