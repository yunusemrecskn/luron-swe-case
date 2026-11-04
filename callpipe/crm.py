"""Client for the third-party CRM: translates its failure modes into step outcomes."""

import time

import requests

from .errors import PermanentError, TransientError

# The CRM sometimes takes 8 seconds to answer; a shorter timeout would turn every
# slow answer into a retry.
TIMEOUT = (5, 20)


class SlotTaken(Exception):
    pass


class CrmClient:
    def __init__(self, base_url: str, db=None, spacing_ms: int = 550):
        self._base = base_url.rstrip("/")
        self._db = db
        self._spacing_ms = spacing_ms

    def _throttle(self):
        """All workers share one request budget, reserved through the database."""
        if self._db is None:
            return
        with self._db.system_tx() as conn:
            wait = conn.execute("SELECT reserve_crm_slot(%s) AS wait", (self._spacing_ms,)).fetchone()["wait"]
        if wait and wait > 0:
            time.sleep(wait)

    def _request(self, method, path, **kwargs):
        self._throttle()
        try:
            response = requests.request(method, self._base + path, timeout=TIMEOUT, **kwargs)
        except requests.RequestException as exc:
            # Includes "connection closed after the write was committed", so the
            # caller must retry with the same idempotency key, never a new one.
            raise TransientError(f"CRM {method} {path}: no response ({type(exc).__name__})") from exc
        if response.status_code == 429:
            retry_after = float(response.headers.get("Retry-After", 1))
            raise TransientError(f"CRM {method} {path}: 429", retry_after=retry_after, counts_as_attempt=False)
        if response.status_code >= 500:
            raise TransientError(f"CRM {method} {path}: {response.status_code}")
        return response

    def _get_json(self, path):
        response = self._request("GET", path)
        if response.status_code != 200:
            raise TransientError(f"CRM GET {path}: {response.status_code}")
        return response.json()

    def slots(self):
        return self._get_json("/slots")["slots"]

    def find_booking(self, call_id):
        """A booking for this call that the CRM already has, if any."""
        return next((b for b in self._get_json("/bookings")["bookings"] if b["call_id"] == call_id), None)

    def find_complaint(self, call_id):
        return next((c for c in self._get_json("/complaints")["complaints"] if c["call_id"] == call_id), None)

    def create_booking(self, body, idempotency_key):
        response = self._post("/bookings", body, idempotency_key)
        if response.status_code == 409:
            raise SlotTaken(body["slot_start"])
        return response.json()

    def create_complaint(self, body, idempotency_key):
        return self._post("/complaints", body, idempotency_key).json()

    def _post(self, path, body, idempotency_key):
        response = self._request("POST", path, json=body, headers={"Idempotency-Key": idempotency_key})
        if response.status_code in (200, 201, 409):
            return response
        # 400/422 mean our request is wrong: repeating it cannot succeed.
        raise PermanentError(f"CRM POST {path}: rejected with {response.status_code}")
