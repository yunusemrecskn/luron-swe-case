"""Nothing is lost, nothing runs twice."""

import threading
from collections import Counter

from callpipe import queue
from conftest import FakeStt, drain, row, steps_of


def expire_lease(owner, tenant, recording):
    owner.execute("UPDATE recordings SET lease_expires = now() - interval '1 second' "
                  "WHERE tenant_id = %s AND id = %s", (tenant, recording))


def test_parallel_claims_never_return_the_same_recording(tenants, settings):
    from callpipe.db import Database

    tenant = tenants.create()
    for i in range(30):
        tenants.add_recording(tenant, f"rec_{i}")
    claimed, lock = [], threading.Lock()

    def claim_all(name):
        db = Database(settings.app_dsn)
        while (job := queue.claim(db, name, 30)) is not None:
            with lock:
                claimed.append(job.recording_id)
        db.close()

    threads = [threading.Thread(target=claim_all, args=(f"w{i}",)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(claimed) == sorted(f"rec_{i}" for i in range(30))
    assert max(Counter(claimed).values()) == 1


def test_a_live_lease_is_not_claimed_but_an_expired_one_is(db, tenants, owner):
    tenant = tenants.create()
    tenants.add_recording(tenant, "rec_1")
    first = queue.claim(db, "killed-worker", 30)
    assert queue.claim(db, "other", 30) is None

    expire_lease(owner, tenant, "rec_1")  # what the clock does after a worker is killed
    second = queue.claim(db, "other", 30)
    assert second.recording_id == "rec_1" and second.lease_token != first.lease_token


def test_killed_worker_job_is_finished_by_another_without_repeating_steps(db, tenants, owner, make_worker):
    """The worker dies after transcribe committed: the next one starts at mask."""
    tenant = tenants.create()
    tenants.add_recording(tenant, "rec_1")
    stt = FakeStt()
    worker = make_worker(stt)

    job = queue.claim(db, "doomed", 30)
    from callpipe import steps
    context = steps.StepContext(db, job, row(db, tenant, "rec_1"), worker.services)
    with db.tenant_tx(tenant) as conn:
        queue.begin_step(conn, job, "validate")
    steps.validate(context)
    with db.tenant_tx(tenant) as conn:
        queue.begin_step(conn, job, "transcribe")
    steps.transcribe(context)
    assert stt.calls == ["rec_1"]
    # ...kill -9 here: nothing cleans up, the lease is still held.
    assert row(db, tenant, "rec_1")["status"] == "processing"

    expire_lease(owner, tenant, "rec_1")
    drain(worker)
    assert row(db, tenant, "rec_1")["status"] == "done"
    assert stt.calls == ["rec_1"], "transcribe must not run again"


def test_a_worker_that_lost_its_lease_cannot_write(db, tenants, owner, make_worker):
    """A paused worker wakes up after someone else took over: its result is discarded."""
    from callpipe import steps
    from callpipe.errors import LeaseLost

    tenant = tenants.create()
    tenants.add_recording(tenant, "rec_1")
    worker = make_worker()
    zombie = queue.claim(db, "zombie", 30)
    context = steps.StepContext(db, zombie, row(db, tenant, "rec_1"), worker.services)
    expire_lease(owner, tenant, "rec_1")
    assert queue.claim(db, "new-owner", 30) is not None

    try:
        steps.validate(context)
        raise AssertionError("zombie write should have been refused")
    except LeaseLost:
        pass
    assert row(db, tenant, "rec_1")["current_step"] == "validate"


def test_stt_outage_is_retried_then_succeeds(db, tenants, make_worker):
    tenant = tenants.create()
    tenants.add_recording(tenant, "rec_1")
    stt = FakeStt(fail_times=2)
    drain(make_worker(stt, stt_max_attempts=5))
    assert row(db, tenant, "rec_1")["status"] == "done"
    assert steps_of(db, tenant, "rec_1")["transcribe"]["attempts"] == 3


def test_stt_that_keeps_failing_keeps_the_recording_with_its_reason(db, tenants, make_worker):
    tenant = tenants.create()
    tenants.add_recording(tenant, "rec_1")
    drain(make_worker(FakeStt(fail_times=99), stt_max_attempts=3))
    recording = row(db, tenant, "rec_1")
    assert recording["status"] == "failed"
    assert recording["current_step"] == "transcribe"
    assert "fake outage" in recording["last_error"]


def test_reprocess_resumes_at_the_failed_step_only(db, tenants, make_worker):
    tenant = tenants.create()
    tenants.add_recording(tenant, "rec_1")
    drain(make_worker(FakeStt(fail_times=99), stt_max_attempts=2))
    validate_attempts = steps_of(db, tenant, "rec_1")["validate"]["attempts"]

    with db.tenant_tx(tenant) as conn:
        assert queue.reprocess(conn, tenant) == ["rec_1"]
    stt = FakeStt()
    drain(make_worker(stt))
    recording = row(db, tenant, "rec_1")
    assert recording["status"] == "done" and recording["last_error"] is None
    assert steps_of(db, tenant, "rec_1")["validate"]["attempts"] == validate_attempts
    assert stt.calls == ["rec_1"]


def test_truncated_audio_fails_with_a_reason_and_never_reaches_stt(db, tenants, settings, make_worker):
    tenant = tenants.create()
    path = tenants.add_recording(tenant, "rec_cut")
    full = settings.data_dir / path
    full.write_bytes(full.read_bytes()[:2048])
    stt = FakeStt()
    drain(make_worker(stt))
    recording = row(db, tenant, "rec_cut")
    assert recording["status"] == "failed" and recording["current_step"] == "validate"
    assert "truncated" in recording["last_error"]
    assert stt.calls == []


def test_missing_audio_fails_with_a_reason(db, tenants, settings, make_worker):
    tenant = tenants.create()
    path = tenants.add_recording(tenant, "rec_gone")
    (settings.data_dir / path).unlink()
    drain(make_worker())
    recording = row(db, tenant, "rec_gone")
    assert recording["status"] == "failed" and "missing" in recording["last_error"]


def test_duplicate_delivery_is_done_without_work_and_says_why(db, tenants, make_worker):
    tenant = tenants.create()
    tenants.add_recording(tenant, "rec_a", "2026-10-30T09:00:00+03:00")
    tenants.add_recording(tenant, "rec_b", "2026-10-30T12:00:00+03:00", duplicate_of="rec_a")
    stt = FakeStt()
    drain(make_worker(stt))
    assert stt.calls == ["rec_a"]
    duplicate = row(db, tenant, "rec_b")
    assert duplicate["status"] == "done" and duplicate["duplicate_of"] == "rec_a"
    assert steps_of(db, tenant, "rec_b")["book"]["status"] == "skipped"


def test_raw_transcript_is_not_stored_readably(db, tenants, make_worker):
    tenant = tenants.create()
    tenants.add_recording(tenant, "rec_1")
    drain(make_worker(FakeStt(default="Müşteri: IBANIM TR330006100519786457841326")))
    with db.tenant_tx(tenant) as conn:
        stored = conn.execute("SELECT raw_encrypted, masked_text FROM transcripts").fetchone()
    assert b"TR33" not in bytes(stored["raw_encrypted"])
    assert "TR33" not in stored["masked_text"]
