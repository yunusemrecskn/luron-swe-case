"""The queue is the recordings table: Postgres gives us leases and SKIP LOCKED.

State changes and step results commit in one transaction, so there is no moment
where "the queue says done" and "the database has no transcript" can disagree.
"""

import random
from dataclasses import dataclass
from uuid import UUID

STEPS = ("validate", "transcribe", "mask", "extract", "book", "complain")
THIRD_PARTY_STT = {"transcribe"}
THIRD_PARTY_CRM = {"book", "complain"}
LOCAL_STEP_MAX_ATTEMPTS = 3
DONE = "done"


@dataclass(frozen=True)
class Job:
    tenant_id: str
    recording_id: str
    lease_token: UUID


def next_step(step):
    index = STEPS.index(step) + 1
    return STEPS[index] if index < len(STEPS) else DONE


def claim(db, worker, lease_seconds):
    with db.system_tx() as conn:
        row = conn.execute("SELECT * FROM claim_job(%s, %s)", (worker, lease_seconds)).fetchone()
    if row is None:
        return None
    return Job(row["job_tenant"], row["job_recording"], row["job_token"])


def holds_lease(conn, job):
    row = conn.execute(
        "SELECT 1 FROM recordings WHERE id = %s AND lease_token = %s", (job.recording_id, job.lease_token)
    ).fetchone()
    return row is not None


def renew_lease(db, job, lease_seconds):
    with db.tenant_tx(job.tenant_id) as conn:
        cur = conn.execute(
            "UPDATE recordings SET lease_expires = now() + make_interval(secs => %s) "
            "WHERE id = %s AND lease_token = %s",
            (lease_seconds, job.recording_id, job.lease_token),
        )
        return cur.rowcount == 1


def log_event(conn, tenant_id, recording_id, event, step=None, detail=None, worker=None):
    conn.execute(
        "INSERT INTO recording_events (tenant_id, recording_id, step, event, detail, worker) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (tenant_id, recording_id, step, event, detail, worker),
    )


def begin_step(conn, job, step):
    """Count the attempt before doing the work, so a worker killed mid-step still
    uses up its budget and a recording that kills workers cannot loop forever."""
    row = conn.execute(
        "INSERT INTO recording_steps (tenant_id, recording_id, step, attempts) VALUES (%s, %s, %s, 1) "
        "ON CONFLICT (tenant_id, recording_id, step) "
        "DO UPDATE SET attempts = recording_steps.attempts + 1, updated_at = now() RETURNING attempts",
        (job.tenant_id, job.recording_id, step),
    ).fetchone()
    return row["attempts"]


def refund_attempt(conn, job, step):
    conn.execute(
        "UPDATE recording_steps SET attempts = attempts - 1 WHERE recording_id = %s AND step = %s",
        (job.recording_id, step),
    )


def complete_step(conn, job, step, status="succeeded"):
    """Advance to the next step. Runs in the same transaction as the step's output."""
    following = next_step(step)
    conn.execute(
        "UPDATE recording_steps SET status = %s, last_error = NULL, updated_at = now() "
        "WHERE recording_id = %s AND step = %s",
        (status, job.recording_id, step),
    )
    if following == DONE:
        conn.execute(
            "UPDATE recordings SET status = 'done', current_step = 'done', last_error = NULL, lease_token = NULL, "
            "lease_owner = NULL, lease_expires = NULL, updated_at = now() WHERE id = %s",
            (job.recording_id,),
        )
    else:
        conn.execute(
            "UPDATE recordings SET current_step = %s, last_error = NULL, updated_at = now() WHERE id = %s",
            (following, job.recording_id),
        )
    log_event(conn, job.tenant_id, job.recording_id, f"step_{status}", step=step)


def _release(conn, job, status, error, delay_seconds):
    conn.execute(
        "UPDATE recordings SET status = %s, last_error = %s, next_attempt_at = now() + make_interval(secs => %s), "
        "lease_token = NULL, lease_owner = NULL, lease_expires = NULL, updated_at = now() "
        "WHERE id = %s AND lease_token = %s",
        (status, error, delay_seconds, job.recording_id, job.lease_token),
    )


def schedule_retry(conn, job, step, error, delay_seconds, worker=None):
    _release(conn, job, "retrying", error, delay_seconds)
    conn.execute(
        "UPDATE recording_steps SET last_error = %s, updated_at = now() WHERE recording_id = %s AND step = %s",
        (error, job.recording_id, step),
    )
    log_event(conn, job.tenant_id, job.recording_id, "retry_scheduled", step, error, worker)


def mark_failed(conn, job, step, error, worker=None):
    _release(conn, job, "failed", error, 0)
    conn.execute(
        "UPDATE recording_steps SET status = 'failed', last_error = %s, updated_at = now() "
        "WHERE recording_id = %s AND step = %s",
        (error, job.recording_id, step),
    )
    log_event(conn, job.tenant_id, job.recording_id, "failed", step, error, worker)


def wait_turn(conn, job, step, delay_seconds):
    """Not a failure and not an attempt. The history records it once, not on every poll."""
    logged = conn.execute(
        "SELECT 1 FROM recording_events WHERE recording_id = %s AND step = %s AND event = 'waiting_turn' LIMIT 1",
        (job.recording_id, step),
    ).fetchone()
    _release(conn, job, "waiting_turn", None, delay_seconds)
    if not logged:
        log_event(conn, job.tenant_id, job.recording_id, "waiting_turn", step)


def finish_as_duplicate(conn, job, original_id):
    """The same audio was delivered twice: the first delivery owns transcript and CRM actions."""
    conn.execute(
        "UPDATE recording_steps SET status = 'succeeded', updated_at = now() WHERE recording_id = %s AND step = 'validate'",
        (job.recording_id,),
    )
    for step in STEPS[1:]:
        conn.execute(
            "INSERT INTO recording_steps (tenant_id, recording_id, step, status) VALUES (%s, %s, %s, 'skipped') "
            "ON CONFLICT (tenant_id, recording_id, step) DO UPDATE SET status = 'skipped'",
            (job.tenant_id, job.recording_id, step),
        )
    conn.execute(
        "UPDATE recordings SET status = 'done', current_step = 'done', last_error = NULL, lease_token = NULL, "
        "lease_owner = NULL, lease_expires = NULL, updated_at = now() WHERE id = %s",
        (job.recording_id,),
    )
    log_event(conn, job.tenant_id, job.recording_id, "duplicate_skipped", "validate", f"same audio as {original_id}")


def backoff_seconds(attempt, base, maximum):
    """Exponential with jitter, so parallel workers do not retry in lockstep."""
    delay = min(maximum, base * (2 ** max(0, attempt - 1)))
    return delay * random.uniform(0.75, 1.25)


def max_attempts(step, settings):
    if step in THIRD_PARTY_STT:
        return settings.stt_max_attempts
    if step in THIRD_PARTY_CRM:
        return settings.crm_max_attempts
    return LOCAL_STEP_MAX_ATTEMPTS


def earlier_calls_pending(conn, recording_id, recorded_at):
    """Earlier calls of this tenant that have not passed the booking step yet.

    Slots are first come, first served in call order, however workers interleave.
    Failed recordings do not block: an outage on one call must not stop the others.
    """
    row = conn.execute(
        "SELECT count(*) AS n FROM recordings r "
        "WHERE r.id <> %s AND r.recorded_at < %s AND r.duplicate_of IS NULL "
        "AND r.status NOT IN ('done', 'failed') AND r.current_step = ANY(%s)",
        (recording_id, recorded_at, list(STEPS[:STEPS.index("book") + 1])),
    ).fetchone()
    return row["n"]


def reprocess(conn, tenant_id, recording_id=None, worker="cli"):
    """Queue failed recordings again. They resume at the failed step: earlier steps
    are succeeded and untouched. Returns the ids that were queued."""
    query = "SELECT id, current_step FROM recordings WHERE status = 'failed'"
    params = []
    if recording_id:
        query += " AND id = %s"
        params.append(recording_id)
    queued = []
    for row in conn.execute(query, params).fetchall():
        conn.execute(
            "UPDATE recording_steps SET status = 'pending', attempts = 0, updated_at = now() "
            "WHERE recording_id = %s AND step = %s",
            (row["id"], row["current_step"]),
        )
        conn.execute(
            "UPDATE recordings SET status = 'queued', next_attempt_at = now(), updated_at = now() WHERE id = %s",
            (row["id"],),
        )
        log_event(conn, tenant_id, row["id"], "reprocess_requested", row["current_step"], worker=worker)
        queued.append(row["id"])
    return queued
