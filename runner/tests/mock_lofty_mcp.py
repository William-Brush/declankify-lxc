#!/usr/bin/env python3
"""Offline stand-in for the Lofty MCP server (Streamable HTTP, JSON-RPC 2.0), standard library only.

Serves a few of Lofty's real tool names with loose input schemas, records every tools/call to a log, and
returns canned results. It does NOT reproduce Lofty's real validation: it exists to prove that Pi connects,
that the guard extension blocks what it should, and that the runner records what happened. Test tool.

  mock_lofty_mcp.py --port 18100 --log calls.jsonl
"""
import argparse, json, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARGS = None
LOCK = threading.Lock()
OBJ = {"type": "object", "additionalProperties": True}
TOOLS = [
    ("search_leads", "READ. Filter leads or fetch by id."),
    ("search_lead_activities", "READ. Notes, calls, texts, emails of a lead."),
    ("search_tasks", "READ. Tasks and appointments."),
    ("manage_leads", "WRITE. create/update/assign/update_property/add_inquiry/trash/add_note/..."),
    ("manage_tasks", "WRITE. create/update/delete/complete tasks."),
    ("send_message", "WRITE. Sends SMS or email to a lead."),
    ("notify_agent", "WRITE. Notifies an agent."),
]
LEADS = {
    "100001": {"leadId": 100001, "firstName": "Test", "lastName": "Lead", "phones": [], "emails": []},
    "100002": {"leadId": 100002, "firstName": "Real", "lastName": "Client", "phones": ["555-0100"], "emails": []},
}


TASKS: dict[str, list[dict]] = {}      # lead id -> tasks created (manage_tasks create), in Lofty's shapes (D17)
NOTES: dict[str, list[str]] = {}      # lead id -> the contents of the notes written to it (add_note), so a later read of the notes sees them


DUPLICATE = {"leadId": 100003, "firstName": "Test", "lastName": "Lead", "phones": [], "emails": [], "streetAddress": "9 Elm Court", "city": "Albany", "state": "OR", "zipCode": "97321"}


def result(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj=None):
        raw = b"" if obj is None else json.dumps(obj).encode()
        self.send_response(code)
        if obj is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._send(405, {"error": "no server-initiated stream"})

    def do_DELETE(self):
        self._send(200, {})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        msg = json.loads(self.rfile.read(n) or b"{}")
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:  # notification
            return self._send(202)
        if method == "initialize":
            return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}}, "serverInfo": {"name": "mock-lofty", "version": "0"},
                "instructions": "Mock of the Lofty MCP server for offline tests."}})
        if method == "tools/list":
            tools = [{"name": n_, "description": d, "inputSchema": OBJ} for n_, d in TOOLS]
            return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}})
        if method == "tools/call":
            p = msg["params"]
            with LOCK:
                with open(ARGS.log, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"tool": p["name"], "arguments": p.get("arguments", {}),
                                        "auth_present": bool(self.headers.get("Authorization"))}) + "\n")
            a = p.get("arguments", {})
            if p["name"] == "search_leads" and a.get("ids"):
                # By id, Lofty answers in its own shape: {"results": [{"id", "ok", "data": {"lead": {...}}}]} (seen on the test lead, 2026-11-29)
                res = [({"id": str(i), "ok": True, "data": {"lead": LEADS[str(i)]}} if str(i) in LEADS else {"id": str(i), "ok": False, "error": "not found"}) for i in a["ids"]]
                return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"results": res}))})
            if p["name"] == "search_leads":
                ids = [str(i) for i in a.get("ids", [])]
                key = json.dumps(a.get("filters", {})).lower()
                hits = [v for k, v in LEADS.items() if k in ids or (not ids and (v["lastName"].lower() in key or v["firstName"].lower() in key))]
                return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"_metadata": {"collection": "leads", "limit": 25, "total": len(hits)}, "leads": hits}))})
            if p["name"] == "search_lead_activities" and a.get("id"):
                # one note by id: {"note": {...}} (seen on the test lead, 2026-11-30)
                for lid, contents in NOTES.items():
                    for n, c in enumerate(contents, 1):
                        if str(202380000 + n) == str(a["id"]) or str(n) == str(a["id"]):
                            return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"note": {"noteId": int(a["id"]), "content": c}}))})
                return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result("The Lofty API returned HTTP 404: not found", True)})
            if p["name"] == "search_tasks" and a.get("id"):
                for lid, ts in TASKS.items():
                    for x in ts:
                        if x["id"] == a["id"]:
                            return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"data": dict(x, leadId=int(lid))}))})
                return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result("The Lofty API returned HTTP 404: not found", True)})
            if p["name"] == "search_tasks":
                items = TASKS.get(str(a.get("lead_id")), [])
                return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"total": len(items), "page": 0, "pageSize": len(items), "items": items}))})
            if p["name"] == "manage_tasks" and a.get("action") == "create":
                f = a.get("fields") or {}
                with LOCK:
                    x = {"id": f"{908836000 + sum(len(v) for v in TASKS.values())}-task", "type": "TASK", "content": f.get("content"), "endAt": f.get("endAt"),
                         "finished": False, "assignedRole": f.get("assignedRole")}
                    TASKS.setdefault(str(f.get("leadId")), []).append(x)
                return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"data": {"id": x["id"], "type": "TASK", "message": "Calendar created successfully"}}))})
            if p["name"] == "manage_leads" and a.get("action") == "update_property":
                # a new address is added as another property; the same address updates it (seen on the test lead, 2026-11-30)
                for i in a.get("ids", []):
                    lead = LEADS.get(str(i))
                    if lead is not None:
                        props = lead.setdefault("leadPropertyList", [])
                        f = dict(a.get("fields") or {})
                        same = [q for q in props if str(q.get("streetAddress", "")).lower() == str(f.get("streetAddress", "")).lower()]
                        if same:
                            same[0].update(f)
                        else:
                            props.append(dict(f, mailAddress=bool(f.get("mailAddress"))))
                return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"results": [{"id": str(i), "ok": True, "data": {"leadId": int(i)}} for i in a.get("ids", [])]}))})
            if p["name"] == "search_lead_activities" and a.get("channel") == "note":
                notes = [{"noteId": n, "content": c} for n, c in enumerate(NOTES.get(str(a.get("lead_id")), []), 1)]
                return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"notes": notes}))})
            if p["name"].startswith("search_"):
                return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"items": []}))})
            if p["name"] == "manage_leads" and a.get("action") == "add_note":
                with LOCK:
                    NOTES.setdefault(str(a.get("lead_id")), []).append(str((a.get("fields") or {}).get("content", "")))
                    note_id = 202380000 + sum(len(v) for v in NOTES.values())
                return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"noteId": note_id}))})      # Lofty's own answer to a saved note
            if p["name"] == "manage_leads" and a.get("action") == "update":
                # Lofty's `update` SETS THE WHOLE phones / emails list (probed on the test lead, 2026-11-29): what is sent is what the lead has afterwards
                for i in a.get("ids", []):
                    lead = LEADS.get(str(i))
                    if lead is not None:
                        for k in ("phones", "emails"):
                            if k in (a.get("fields") or {}):
                                lead[k] = list(a["fields"][k])
            return self._send(200, {"jsonrpc": "2.0", "id": mid, "result": result(json.dumps({"ok": True, "echo": a}))})
        return self._send(200, {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}})


def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--duplicate", action="store_true", help="add a second lead with the same name as 100001 (to test choosing one of several)")
    ap.add_argument("--phones", action="append", default=[], metavar="ID=n1,n2", help="the phones this lead has at the start")
    ap.add_argument("--emails", action="append", default=[], metavar="ID=e1,e2", help="the emails this lead has at the start")
    ARGS = ap.parse_args()
    for spec, key in [(x, "phones") for x in ARGS.phones] + [(x, "emails") for x in ARGS.emails]:
        lead_id, _, values = spec.partition("=")
        LEADS[lead_id][key] = [v for v in values.split(",") if v]
    if ARGS.duplicate:
        LEADS[str(DUPLICATE["leadId"])] = DUPLICATE
    open(ARGS.log, "w").close()
    srv = ThreadingHTTPServer(("127.0.0.1", ARGS.port), H)
    print(f"mock_lofty_mcp listening on 127.0.0.1:{ARGS.port}", file=sys.stderr, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
