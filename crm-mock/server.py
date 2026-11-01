"""Luron CRM mock: a deliberately unreliable third-party API.

Standard library only. Run with `python3 crm-mock/server.py` or via the Dockerfile.

Environment variables:
  PORT        default 8080
  CHAOS       1 (default) = failures on, 0 = well-behaved
  CHAOS_SEED  optional, makes the failure sequence reproducible
  STATE_FILE  default crm-mock/state.json; bookings and complaints survive restarts
"""

import json
import os
import random
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("PORT", "8080"))
CHAOS = os.environ.get("CHAOS", "1") != "0"
STATE_FILE = Path(os.environ.get("STATE_FILE", HERE / "state.json"))
RNG = random.Random(os.environ.get("CHAOS_SEED"))

ERROR_RATE = 0.15        # 500 Internal Server Error
SLOW_RATE = 0.10         # response delayed by SLOW_SECONDS
SLOW_SECONDS = 8
LOST_RESPONSE_RATE = 0.05  # write is committed, then the connection is dropped
RATE_LIMIT_PER_SECOND = 2

CALENDAR = json.loads((HERE / "calendar.json").read_text())
SLOT_STARTS = {s["start"] for s in CALENDAR["slots"]}
PREBOOKED = {s["start"] for s in CALENDAR["slots"] if not s["available"]}

lock = threading.Lock()
rate_window = {"second": 0, "count": 0}


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"bookings": [], "complaints": [], "idempotency": {}}


state = load_state()


def save_state():
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2))
    tmp.replace(STATE_FILE)


def rate_limited():
    now = int(time.time())
    with lock:
        if rate_window["second"] != now:
            rate_window["second"], rate_window["count"] = now, 0
        rate_window["count"] += 1
        return rate_window["count"] > RATE_LIMIT_PER_SECOND


class Handler(BaseHTTPRequestHandler):
    server_version = "LuronCRMMock/1.0"

    def log_message(self, fmt, *args):
        print("%s %s" % (self.log_date_time_string(), fmt % args), flush=True)

    def send_json(self, status, body, headers=None):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def chaos_before(self):
        """Returns True if the request was already answered with a failure."""
        if not CHAOS:
            return False
        if rate_limited():
            self.send_json(429, {"error": "rate_limited"}, {"Retry-After": "1"})
            return True
        if RNG.random() < SLOW_RATE:
            time.sleep(SLOW_SECONDS)
        if RNG.random() < ERROR_RATE:
            self.send_json(500, {"error": "internal_error"})
            return True
        return False

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return None

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            return self.send_json(200, {"ok": True, "chaos": CHAOS})
        if path == "/slots" and self.chaos_before():
            return
        with lock:
            if path == "/slots":
                taken = PREBOOKED | {b["slot_start"] for b in state["bookings"]}
                slots = [{"start": s["start"], "end": s["end"], "available": s["start"] not in taken}
                         for s in CALENDAR["slots"]]
                return self.send_json(200, {"timezone": CALENDAR["timezone"], "slots": slots})
            if path == "/bookings":
                return self.send_json(200, {"bookings": state["bookings"]})
            if path == "/complaints":
                return self.send_json(200, {"complaints": state["complaints"]})
        self.send_json(404, {"error": "not_found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/bookings", "/complaints"):
            return self.send_json(404, {"error": "not_found"})
        if self.chaos_before():
            return
        key = self.headers.get("Idempotency-Key")
        if not key:
            return self.send_json(400, {"error": "missing_idempotency_key"})
        body = self.read_body()
        if body is None:
            return self.send_json(400, {"error": "invalid_json"})

        with lock:
            seen = state["idempotency"].get(key)
            if seen:
                if seen["path"] != path or seen["request"] != body:
                    return self.send_json(422, {"error": "idempotency_key_reused_with_different_request"})
                return self.send_json(seen["status"], seen["response"], {"Idempotent-Replayed": "true"})

            if path == "/bookings":
                status, response = self.create_booking(body)
            else:
                status, response = self.create_complaint(body)

            if status in (200, 201, 409):
                state["idempotency"][key] = {"path": path, "request": body,
                                             "status": status, "response": response}
                save_state()

        if CHAOS and status == 201 and RNG.random() < LOST_RESPONSE_RATE:
            self.close_connection = True  # committed, but the client never hears back
            return
        self.send_json(status, response)

    def create_booking(self, body):
        call_id, slot = body.get("call_id"), body.get("slot_start")
        if not call_id or not slot:
            return 422, {"error": "call_id_and_slot_start_required"}
        if slot not in SLOT_STARTS:
            return 422, {"error": "unknown_slot"}
        if slot in PREBOOKED or any(b["slot_start"] == slot for b in state["bookings"]):
            return 409, {"error": "slot_taken"}
        booking = {"id": "bk_" + uuid.uuid4().hex[:10], "call_id": call_id, "slot_start": slot,
                   "requested_start": body.get("requested_start"), "note": body.get("note"),
                   "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        state["bookings"].append(booking)
        return 201, booking

    def create_complaint(self, body):
        call_id, summary = body.get("call_id"), body.get("summary")
        if not call_id or not summary:
            return 422, {"error": "call_id_and_summary_required"}
        complaint = {"id": "cp_" + uuid.uuid4().hex[:10], "call_id": call_id, "summary": summary,
                     "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        state["complaints"].append(complaint)
        return 201, complaint


if __name__ == "__main__":
    print(f"Luron CRM mock on :{PORT} (chaos={'on' if CHAOS else 'off'}, state={STATE_FILE})", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
