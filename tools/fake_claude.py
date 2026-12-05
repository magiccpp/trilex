"""Stand-in for api.anthropic.com/v1/messages, for tests.

Streams a canned answer as server-sent events, the way the real API does, and
appends each request it receives to a log file as one JSON line.

    python tools/fake_claude.py PORT [LOGFILE]

Point the desktop app at it with ANTHROPIC_BASE_URL=http://127.0.0.1:PORT, or
the Swift tests with TUTOR_TEST_URL. An API key of "bad" gets a 401.
"""
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
LOG = sys.argv[2] if len(sys.argv) > 2 else "/dev/null"
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        with open(LOG, "a") as fh:
            fh.write(json.dumps({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body}) + "\n")
        if "bad" in (self.headers.get("x-api-key"), (self.headers.get("authorization") or "")[7:]):
            out = json.dumps({"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}).encode()
            self.send_response(401); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(out))); self.end_headers(); self.wfile.write(out); return
        n = len(body["messages"])
        words = [f"Answer {n}: ", "**vatten** ", "är ", "ett ", "substantiv. ", "水 shuǐ"]
        ev = [("message_start", {"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": [], "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 5, "output_tokens": 0}}}),
              ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": "", "signature": ""}}),
              ("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig"}}),
              ("content_block_stop", {"type": "content_block_stop", "index": 0}),
              ("ping", {"type": "ping"}),
              ("content_block_start", {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}})]
        ev += [("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": w}}) for w in words]
        ev += [("content_block_stop", {"type": "content_block_stop", "index": 1}),
               ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 9}}),
               ("message_stop", {"type": "message_stop"})]
        self.send_response(200); self.send_header("content-type", "text/event-stream"); self.end_headers()
        for name, data in ev:
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()); self.wfile.flush()
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
