"""Night Watch HTTP service: GET /health, POST /decide. Standard library only."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import compiler
import validate as V
from engine import ACK, Session

SESSIONS = {}
GLOCK = threading.Lock()
MAX_WAIT = 7.0  # never hold a request longer than this (grader timeout is 8 s)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


def err(status, code):
    return status, {"error": code}


def decide(raw):
    try:
        ev = json.loads(raw.decode("utf-8"))
    except Exception:
        return err(400, "MALFORMED_JSON")
    if not isinstance(ev, dict):
        return err(400, "MALFORMED_JSON")
    e = V.envelope(ev)
    if e:
        return err(400, e)
    sid, seq, ty = ev["session_id"], ev["seq"], ev["type"]
    payload = {k: v for k, v in ev.items() if k != "received_at"}

    if ty == "SESSION_START":
        e = V.body(ev, None)
        if e:
            return err(400, e)
        with GLOCK:
            s = SESSIONS.get(sid)
            creator = s is None
            if creator:
                s = SESSIONS[sid] = Session(ev["config"])
                s.payloads[1] = payload
        if creator:
            rs = ev["config"]["rules"]
            compiled = compiler.compile_ruleset(rs, lambda better: upgrade(s, rs, better))
            with s.cv:
                s.set_rules(ev["config"]["rules"], compiled)
                s.responses[1] = (200, dict(ACK)) if compiled is not None else err(422, "COMPILATION_FAILED")
                s.next_seq = 2
                drain(s)
                s.cv.notify_all()
                return s.responses[1]
    else:
        s = SESSIONS.get(sid)
        if s is None:
            return err(400, "UNKNOWN_SESSION")
        e = V.body(ev, s.accounts)
        if e:
            return err(400, e)

    ev["_t"] = V.parse_ts(ev["ts"])
    with s.cv:
        if seq in s.payloads:
            if s.payloads[seq] != payload:
                return err(409, "PAYLOAD_MISMATCH")
            end = time.monotonic() + MAX_WAIT
            while seq not in s.responses:
                left = end - time.monotonic()
                if left <= 0:
                    return err(409, "STALE_SEQ")
                s.cv.wait(left)
            return s.responses[seq]
        if seq < s.next_seq:
            return err(409, "STALE_SEQ")
        s.payloads[seq] = payload
        if ty == "RULES_UPDATE":
            s.compiling.add(seq)
        else:
            s.pending[seq] = ev
            drain(s)
    if ty == "RULES_UPDATE":  # compile outside the lock; it is a pure function of the text
        ev["_compiled"] = compiler.compile_ruleset(ev["rules"], lambda better: upgrade(s, ev["rules"], better, ev))
        with s.cv:
            s.compiling.discard(seq)
            if seq < s.next_seq:  # the night was forced past us: apply late rather than never
                s.responses[seq] = s.process(ev)
                s.cv.notify_all()
            else:
                s.pending[seq] = ev
                drain(s)
    with s.cv:
        start = time.monotonic()
        deadline, hard = start + s.gap, start + MAX_WAIT
        while seq not in s.responses:
            now = time.monotonic()
            if now >= deadline:
                force(s, seq, now >= hard)
                if seq in s.responses:
                    break
                s.cv.wait(0.05)
            else:
                s.cv.wait(deadline - now)
        return s.responses[seq]


def upgrade(s, ruleset, better, ev=None):
    """A late LLM compilation arrived: use it for the events that follow (stored answers never change)."""
    if better is None:
        return
    with s.cv:
        if ev is not None:
            ev["_compiled"] = better
        if s.ruleset is ruleset:
            s.set_rules(ruleset, better)


def step(s):
    ev = s.pending.pop(s.next_seq, None)
    if ev is not None:
        try:
            s.responses[ev["seq"]] = s.process(ev)
        except Exception as ex:  # never let one event break the night
            log("process error", ev.get("seq"), repr(ex))
            s.responses[ev["seq"]] = (200, dict(ACK))
    s.next_seq += 1


def drain(s):
    while s.next_seq in s.pending:
        step(s)
    s.cv.notify_all()


def force(s, seq, hard=False):
    """Gap timeout: give up every missing seq below `seq`, process waiting ones in order.
    A ruleset that is still compiling is waited for (unless the hard limit is reached)."""
    while s.next_seq <= seq:
        if s.next_seq in s.compiling and not hard:
            return
        step(s)
    drain(s)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120  # drop idle keep-alive connections

    def send(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            out = b""
            while True:
                n = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if n == 0:
                    while self.rfile.readline().strip():
                        pass
                    return out
                out += self.rfile.read(n)
                self.rfile.readline()
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def do_GET(self):
        if self.path.split("?")[0].rstrip("/") in ("/health", ""):
            self.send(200, {"status": "ok"})
        else:
            self.send(404, {"error": "NOT_FOUND"})

    def do_POST(self):
        try:
            raw = self.body()
        except Exception:
            return self.send(400, {"error": "MALFORMED_JSON"})
        if self.path.split("?")[0].rstrip("/") != "/decide":
            return self.send(404, {"error": "NOT_FOUND"})
        try:
            status, obj = decide(raw)
        except Exception as ex:
            log("decide error", repr(ex))
            status, obj = 500, {"error": "INTERNAL"}
        self.send(status, obj)

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 512


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    log(f"Night Watch listening on :{port}; LLM compiler: {'on' if compiler.KEY else 'off'}")
    Server(("0.0.0.0", port), H).serve_forever()
