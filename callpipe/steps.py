"""The pipeline steps. Each one commits its output and its "done" mark atomically."""

import json
import wave
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from . import extract as extraction
from . import masking, queue
from .booking import MeetingRequest, choose_slot
from .crm import CrmClient, SlotTaken
from .errors import LeaseLost, PermanentError


@dataclass
class Services:
    settings: Any
    stt: Any
    cipher: Any
    crm_db: Any


class StepContext:
    def __init__(self, db, job, recording, services):
        self.db = db
        self.job = job
        self.recording = recording
        self.services = services

    @property
    def tenant_id(self):
        return self.job.tenant_id

    @property
    def recording_id(self):
        return self.job.recording_id

    @contextmanager
    def tx(self):
        """A tenant-scoped transaction that aborts if this worker lost the lease."""
        with self.db.tenant_tx(self.tenant_id) as conn:
            if not queue.holds_lease(conn, self.job):
                raise LeaseLost()
            yield conn

    @contextmanager
    def finish(self, step, status="succeeded"):
        with self.tx() as conn:
            yield conn
            queue.complete_step(conn, self.job, step, status)

    def crm(self):
        with self.tx() as conn:
            tenant = conn.execute("SELECT crm_base_url FROM tenants WHERE id = %s", (self.tenant_id,)).fetchone()
        if not tenant or not tenant["crm_base_url"]:
            return None
        return CrmClient(tenant["crm_base_url"], self.services.crm_db, self.services.settings.crm_spacing_ms)


def inspect_audio(path):
    """Reject files the speech-to-text service cannot produce a true transcript from."""
    if not path.exists():
        raise PermanentError("validate: audio file is missing")
    size = path.stat().st_size
    try:
        with wave.open(str(path), "rb") as audio:
            frame_size = audio.getsampwidth() * audio.getnchannels()
            declared = audio.getnframes() * frame_size
            rate = audio.getframerate()
    except (wave.Error, EOFError) as exc:
        raise PermanentError(f"validate: not a readable WAV file ({exc})") from exc
    if declared == 0:
        raise PermanentError("validate: WAV file contains no audio")
    # 44 bytes is the standard header; a shortfall means the file was cut off.
    if size < declared + 44 - 1024:
        raise PermanentError(
            f"validate: truncated audio, header declares {declared} bytes of samples "
            f"({declared / frame_size / rate:.0f}s) but the file is {size} bytes"
        )


def validate(ctx):
    inspect_audio(ctx.services.settings.data_dir / ctx.recording["file_path"])
    if ctx.recording["duplicate_of"]:
        with ctx.tx() as conn:
            queue.finish_as_duplicate(conn, ctx.job, ctx.recording["duplicate_of"])
        return
    with ctx.finish("validate"):
        pass


def transcribe(ctx):
    path = ctx.services.settings.data_dir / ctx.recording["file_path"]
    result = ctx.services.stt.transcribe(path, ctx.recording["language"])
    if not result.text.strip():
        raise PermanentError("transcribe: the service returned an empty transcript")
    encrypted = ctx.services.cipher.encrypt(ctx.tenant_id, result.text)
    with ctx.finish("transcribe") as conn:
        conn.execute(
            "INSERT INTO transcripts (tenant_id, recording_id, raw_encrypted, stt_provider, stt_model) "
            "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, recording_id) DO UPDATE "
            "SET raw_encrypted = EXCLUDED.raw_encrypted, stt_provider = EXCLUDED.stt_provider, "
            "stt_model = EXCLUDED.stt_model",
            (ctx.tenant_id, ctx.recording_id, encrypted, result.provider, result.model),
        )


def mask(ctx):
    with ctx.tx() as conn:
        row = conn.execute("SELECT raw_encrypted FROM transcripts WHERE recording_id = %s",
                           (ctx.recording_id,)).fetchone()
    raw = ctx.services.cipher.decrypt(ctx.tenant_id, row["raw_encrypted"])
    masked, counts = masking.mask_text(raw)
    with ctx.finish("mask") as conn:
        conn.execute(
            "UPDATE transcripts SET masked_text = %s, pii_counts = %s WHERE recording_id = %s",
            (masked, json.dumps(counts), ctx.recording_id),
        )


def extract(ctx):
    """Only ever sees the masked transcript, so no personal data can reach the CRM."""
    with ctx.tx() as conn:
        row = conn.execute("SELECT masked_text FROM transcripts WHERE recording_id = %s",
                           (ctx.recording_id,)).fetchone()
        timezone = conn.execute("SELECT timezone FROM tenants WHERE id = %s", (ctx.tenant_id,)).fetchone()["timezone"]
    # The database returns UTC. "Tomorrow at 10" has to be read on the caller's clock.
    local_call_time = ctx.recording["recorded_at"].astimezone(ZoneInfo(timezone))
    actions = extraction.extract_actions(row["masked_text"], local_call_time)
    with ctx.finish("extract") as conn:
        if actions.meeting:
            m = actions.meeting
            conn.execute(
                "INSERT INTO meetings (tenant_id, recording_id, requested_text, requested_start, window_start, window_end, "
                "status, follow_up_reason) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, recording_id) DO NOTHING",
                (ctx.tenant_id, ctx.recording_id, m.requested_text, m.requested_start, m.window_start, m.window_end,
                 "needs_follow_up" if m.unresolved else "pending", m.unresolved),
            )
        if actions.complaint_summary:
            conn.execute(
                "INSERT INTO complaints (tenant_id, recording_id, summary, idempotency_key) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, recording_id) DO NOTHING",
                (ctx.tenant_id, ctx.recording_id, actions.complaint_summary,
                 f"{ctx.tenant_id}:{ctx.recording_id}:complaint"),
            )


def _load_booking_state(ctx):
    with ctx.tx() as conn:
        meeting = conn.execute("SELECT * FROM meetings WHERE recording_id = %s", (ctx.recording_id,)).fetchone()
        attempts = conn.execute("SELECT * FROM booking_attempts WHERE recording_id = %s", (ctx.recording_id,)).fetchall()
    return meeting, attempts


def must_wait_for_earlier_call(ctx, step):
    """Slots go to callers in call order, however the workers interleave. A booking
    already in flight is past this gate: it only has to finish what it started."""
    if step != "book":
        return False
    with ctx.tx() as conn:
        in_flight = conn.execute(
            "SELECT 1 FROM booking_attempts WHERE recording_id = %s AND outcome = 'pending'", (ctx.recording_id,)
        ).fetchone()
        return not in_flight and queue.earlier_calls_pending(conn, ctx.recording_id, ctx.recording["recorded_at"]) > 0


def _mark_booked(ctx, slot_start, crm_id):
    with ctx.finish("book") as conn:
        conn.execute(
            "UPDATE booking_attempts SET outcome = 'booked' WHERE recording_id = %s AND outcome = 'pending'",
            (ctx.recording_id,),
        )
        conn.execute(
            "UPDATE meetings SET status = 'booked', booked_slot = %s, crm_booking_id = %s, follow_up_reason = NULL "
            "WHERE recording_id = %s",
            (slot_start, crm_id, ctx.recording_id),
        )


def _mark_follow_up(ctx, reason):
    with ctx.finish("book") as conn:
        conn.execute(
            "UPDATE meetings SET status = 'needs_follow_up', follow_up_reason = %s WHERE recording_id = %s",
            (reason, ctx.recording_id),
        )


def _new_attempt(ctx, meeting, tried, crm):
    """Pick a slot and commit the exact request before anything is sent."""
    slot = choose_slot(
        crm.slots(),
        MeetingRequest(meeting["requested_start"], meeting["window_start"], meeting["window_end"]),
        ctx.recording["recorded_at"],
        excluded=tried,
    )
    if slot is None:
        return None
    body = {
        "call_id": ctx.recording_id,
        "slot_start": slot["start"],  # verbatim: the CRM matches the string, including the offset
        "requested_start": meeting["requested_start"].astimezone(datetime.fromisoformat(slot["start"]).tzinfo).isoformat()
        if meeting["requested_start"] else None,
        "note": meeting["requested_text"],
    }
    key = f"{ctx.tenant_id}:{ctx.recording_id}:booking:{slot['start']}"
    with ctx.tx() as conn:
        conn.execute(
            "INSERT INTO booking_attempts (tenant_id, recording_id, slot_start, idempotency_key, request_body) "
            "VALUES (%s, %s, %s, %s, %s)",
            (ctx.tenant_id, ctx.recording_id, slot["start"], key, json.dumps(body)),
        )
    return {"slot_start": slot["start"], "idempotency_key": key, "request_body": body}


def book(ctx):
    meeting, attempts = _load_booking_state(ctx)
    if meeting is None:
        with ctx.finish("book", status="skipped"):
            return
    if meeting["status"] != "pending":
        with ctx.finish("book"):
            return

    crm = ctx.crm()
    if crm is None:
        _mark_follow_up(ctx, "tenant has no CRM configured")
        return

    pending = next((a for a in attempts if a["outcome"] == "pending"), None)
    tried = {a["request_body"]["slot_start"] for a in attempts if a["outcome"] != "pending"}
    while True:
        if pending is None:
            # A booking we cannot remember, say after the database was restored.
            existing = crm.find_booking(ctx.recording_id)
            if existing:
                _mark_booked(ctx, existing["slot_start"], existing["id"])
                return
            pending = _new_attempt(ctx, meeting, tried, crm)
            if pending is None:
                _mark_follow_up(ctx, "no available slot matches the request")
                return
        body = pending["request_body"]
        try:
            booking = crm.create_booking(body, pending["idempotency_key"])
        except SlotTaken:
            _close_attempt(ctx, body["slot_start"], "slot_taken")
        except PermanentError:
            _close_attempt(ctx, body["slot_start"], "rejected")
            raise
        else:
            _mark_booked(ctx, body["slot_start"], booking["id"])
            return
        tried.add(body["slot_start"])
        pending = None


def _close_attempt(ctx, slot_start, outcome):
    with ctx.tx() as conn:
        conn.execute(
            "UPDATE booking_attempts SET outcome = %s WHERE recording_id = %s AND slot_start = %s",
            (outcome, ctx.recording_id, slot_start),
        )


def complain(ctx):
    with ctx.tx() as conn:
        complaint = conn.execute("SELECT * FROM complaints WHERE recording_id = %s", (ctx.recording_id,)).fetchone()
    if complaint is None:
        with ctx.finish("complain", status="skipped"):
            return
    if complaint["status"] == "sent":
        with ctx.finish("complain"):
            return
    crm = ctx.crm()
    if crm is None:
        raise PermanentError("complain: tenant has no CRM configured")
    existing = crm.find_complaint(ctx.recording_id)
    result = existing or crm.create_complaint(
        {"call_id": ctx.recording_id, "summary": complaint["summary"]}, complaint["idempotency_key"]
    )
    with ctx.finish("complain") as conn:
        conn.execute(
            "UPDATE complaints SET status = 'sent', crm_complaint_id = %s WHERE recording_id = %s",
            (result["id"], ctx.recording_id),
        )


HANDLERS = {
    "validate": validate,
    "transcribe": transcribe,
    "mask": mask,
    "extract": extract,
    "book": book,
    "complain": complain,
}
