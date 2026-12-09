#!/usr/bin/env python3
"""Offline stand-in for the vLLM endpoint (OpenAI chat-completions, streaming).

Replays a script of canned assistant turns and logs every request body, so the runner and Pi can be
tested with no GPU box and no API key. Python standard library only. Test tool, not production code.

  mock_openai.py --port 18000 --script script.json --log requests.jsonl

script.json: a list. Each item is one assistant turn:  {"text": "..."}  or
  {"tool_calls": [{"name": "mcp__lofty__search_leads", "arguments": {...}}]}
Turns are served in order; when the list runs out, the last item repeats.
"""
import argparse, json, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARGS = None
LOCK = threading.Lock()
STATE = {"i": 0, "script": []}


def sse(handler, obj):
    handler.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
    handler.wfile.flush()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):  # quiet
        pass

    def _json(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.endswith("/models"):
            self._json(200, {"object": "list", "data": [{"id": "mock-model", "object": "model"}]})
        elif self.path == "/health":
            self._json(200, {"status": "ok"})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(n) or b"{}")
        auth = self.headers.get("Authorization", "")
        with LOCK:
            idx = min(STATE["i"], len(STATE["script"]) - 1)
            STATE["i"] += 1
            with open(ARGS.log, "a", encoding="utf-8") as f:
                f.write(json.dumps({"path": self.path, "auth_present": bool(auth), "auth": auth, "body": body}) + "\n")
        step = STATE["script"][idx] if STATE["script"] else {"text": "ok"}
        model = body.get("model", "mock-model")
        base = {"id": f"chatcmpl-{idx}", "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        sse(self, {**base, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]})
        if "tool_calls" in step:
            for k, tc in enumerate(step["tool_calls"]):
                sse(self, {**base, "choices": [{"index": 0, "delta": {"tool_calls": [{
                    "index": k, "id": f"call_{idx}_{k}", "type": "function",
                    "function": {"name": tc["name"], "arguments": json.dumps(tc.get("arguments", {}))}}]}, "finish_reason": None}]})
            finish = "tool_calls"
        else:
            text = step.get("text", "")
            for i in range(0, len(text), 400):
                sse(self, {**base, "choices": [{"index": 0, "delta": {"content": text[i:i + 400]}, "finish_reason": None}]})
            finish = "stop"
        sse(self, {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]})
        sse(self, {**base, "choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--script", required=True)
    ap.add_argument("--log", required=True)
    ARGS = ap.parse_args()
    STATE["script"] = json.load(open(ARGS.script, encoding="utf-8"))
    open(ARGS.log, "w").close()
    srv = ThreadingHTTPServer(("127.0.0.1", ARGS.port), H)
    print(f"mock_openai listening on 127.0.0.1:{ARGS.port}", file=sys.stderr, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
