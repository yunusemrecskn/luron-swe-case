"""No duplicates, against the real unmodified CRM mock, including with CHAOS=1."""

import threading
import time
from datetime import datetime

import pytest
import requests

from callpipe import crm as crm_module
from callpipe.errors import TransientError
from conftest import FakeStt, drain, row, steps_of

MEETING = "Temsilci: Hangi gün ve saat size uygun?\nMüşteri: Salı saat 10 olsun."
COMPLAINT = "Temsilci: Yaşadığınız durum için üzgünüm.\nMüşteri: Sistem çalışmıyor."


def crm_rows(base_url, call_id=None):
    bookings = requests.get(base_url + "/bookings", timeout=5).json()["bookings"]
    complaints = requests.get(base_url + "/complaints", timeout=5).json()["complaints"]
    if call_id:
        bookings = [b for b in bookings if b["call_id"] == call_id]
        complaints = [c for c in complaints if c["call_id"] == call_id]
    return bookings, complaints


def meeting_of(db, tenant, recording):
    with db.tenant_tx(tenant) as conn:
        return conn.execute("SELECT * FROM meetings WHERE recording_id = %s", (recording,)).fetchone()


def test_books_the_requested_slot_and_stores_both(db, tenants, make_worker, crm_server):
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_1")
    drain(make_worker(FakeStt(default=MEETING)))
    bookings, _ = crm_rows(crm_server)
    assert [b["slot_start"] for b in bookings] == ["2026-11-03T10:00:00+03:00"]
    assert bookings[0]["requested_start"] == "2026-11-03T10:00:00+03:00"
    stored = meeting_of(db, tenant, "rec_1")
    assert stored["status"] == "booked" and stored["crm_booking_id"] == bookings[0]["id"]
    assert stored["requested_start"] == stored["booked_slot"]


def test_taken_slot_books_the_next_and_records_what_was_asked(db, tenants, make_worker, crm_server):
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_1")
    # 16:00 and 17:00 on 3 November are prebooked in the calendar; next is the morning after.
    drain(make_worker(FakeStt(default="Temsilci: Hangi gün?\nMüşteri: Salı saat 16'da.")))
    bookings, _ = crm_rows(crm_server)
    assert bookings[0]["slot_start"] == "2026-11-04T10:00:00+03:00"
    assert bookings[0]["requested_start"] == "2026-11-03T16:00:00+03:00"


def test_a_slot_lost_between_reading_and_booking_moves_on(db, tenants, make_worker, crm_server):
    """Someone outside this system takes the slot right after GET /slots: 409, next slot."""
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_1")
    worker = make_worker(FakeStt(default=MEETING))
    original_slots = crm_module.CrmClient.slots

    def slots_then_rival_books(self):
        result = original_slots(self)
        if not getattr(slots_then_rival_books, "done", False):
            slots_then_rival_books.done = True
            requests.post(crm_server + "/bookings", headers={"Idempotency-Key": "rival"}, timeout=5,
                          json={"call_id": "rival", "slot_start": "2026-11-03T10:00:00+03:00"})
        return result

    crm_module.CrmClient.slots = slots_then_rival_books
    try:
        drain(worker)
    finally:
        crm_module.CrmClient.slots = original_slots
    assert meeting_of(db, tenant, "rec_1")["booked_slot"] == datetime.fromisoformat("2026-11-03T11:00:00+03:00")


def test_lost_response_after_the_write_does_not_book_twice(db, tenants, make_worker, crm_server, monkeypatch):
    """The trap: the retry sees its own slot as taken. A naive retry books a second one."""
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_1")
    real_post = crm_module.CrmClient._post
    calls = []

    def post_then_lose_response(self, path, body, key):
        calls.append(key)
        response = real_post(self, path, body, key)
        if len(calls) == 1:
            raise TransientError("CRM POST: no response (simulated)")
        return response

    monkeypatch.setattr(crm_module.CrmClient, "_post", post_then_lose_response)
    drain(make_worker(FakeStt(default=MEETING)))
    bookings, _ = crm_rows(crm_server)
    assert len(bookings) == 1
    assert calls[0] == calls[1], "the retry must reuse the idempotency key"
    assert meeting_of(db, tenant, "rec_1")["crm_booking_id"] == bookings[0]["id"]


def test_the_retry_really_sends_the_same_key_and_body_on_the_wire(db, tenants, make_worker, crm_server, monkeypatch):
    """Checked at the HTTP level. The second safety net (GET /bookings) would otherwise hide a
    changed key, as a mutation check showed: the system stayed correct but lost a layer."""
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_1")
    real_request = requests.request
    posts = []

    def spy(method, url, **kwargs):
        response = real_request(method, url, **kwargs)
        if method == "POST":
            posts.append((kwargs["headers"]["Idempotency-Key"], kwargs["json"], response.headers.get("Idempotent-Replayed")))
            if len(posts) == 1:
                raise requests.ConnectionError("connection closed after the write")
        return response

    monkeypatch.setattr(crm_module.requests, "request", spy)
    drain(make_worker(FakeStt(default=MEETING)))
    assert len(posts) == 2
    assert posts[0][:2] == posts[1][:2]
    assert posts[1][2] == "true", "the CRM must recognise the retry as a replay"
    assert len(crm_rows(crm_server)[0]) == 1


def test_worker_killed_right_after_the_post_does_not_book_twice(db, tenants, owner, make_worker, crm_server):
    """Same trap via a crash: the attempt was committed, the outcome never was."""
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_1")
    worker = make_worker(FakeStt(default=MEETING))
    original = crm_module.CrmClient.create_booking

    class Killed(BaseException):
        pass

    def post_then_die(self, body, key):
        original(self, body, key)
        raise Killed()

    crm_module.CrmClient.create_booking = post_then_die
    try:
        with pytest.raises(Killed):
            worker.run_once()
    finally:
        crm_module.CrmClient.create_booking = original
    owner.execute("UPDATE recordings SET lease_expires = now() - interval '1 second' WHERE tenant_id = %s", (tenant,))

    drain(make_worker(FakeStt(default=MEETING)))
    bookings, _ = crm_rows(crm_server)
    assert len(bookings) == 1
    assert row(db, tenant, "rec_1")["status"] == "done"


def test_complaint_lost_response_does_not_create_two(db, tenants, make_worker, crm_server, monkeypatch):
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_1")
    real_post = crm_module.CrmClient._post
    calls = []

    def post_then_lose_response(self, path, body, key):
        calls.append(key)
        response = real_post(self, path, body, key)
        if len(calls) == 1:
            raise TransientError("no response (simulated)")
        return response

    monkeypatch.setattr(crm_module.CrmClient, "_post", post_then_lose_response)
    drain(make_worker(FakeStt(default=COMPLAINT)))
    assert len(crm_rows(crm_server)[1]) == 1


def test_a_wiped_database_does_not_book_again(db, tenants, owner, make_worker, crm_server):
    """A rerun with no memory of the first run: the CRM's own records prevent the duplicate."""
    first = tenants.create(crm_server)
    tenants.add_recording(first, "rec_1")
    drain(make_worker(FakeStt(default=MEETING)))
    assert len(crm_rows(crm_server)[0]) == 1

    second_run = tenants.create(crm_server)
    tenants.add_recording(second_run, "rec_1")
    drain(make_worker(FakeStt(default=MEETING)))
    assert len(crm_rows(crm_server)[0]) == 1


def test_crm_outage_keeps_the_recording_and_reprocess_finishes_it_once(db, tenants, make_worker, crm_server):
    from callpipe import queue

    tenant = tenants.create("http://127.0.0.1:9")  # nothing listens here
    tenants.add_recording(tenant, "rec_1")
    stt = FakeStt(default=MEETING)
    drain(make_worker(stt, crm_max_attempts=2))
    failed = row(db, tenant, "rec_1")
    assert failed["status"] == "failed" and failed["current_step"] == "book" and "no response" in failed["last_error"]

    tenants.owner.execute("UPDATE tenants SET crm_base_url = %s WHERE id = %s", (crm_server, tenant))
    with db.tenant_tx(tenant) as conn:
        queue.reprocess(conn, tenant)
    drain(make_worker(stt))
    assert row(db, tenant, "rec_1")["status"] == "done"
    assert stt.calls == ["rec_1"], "the successful transcription is not repeated"
    assert steps_of(db, tenant, "rec_1")["transcribe"]["attempts"] == 1
    assert len(crm_rows(crm_server)[0]) == 1


def test_earlier_call_gets_the_slot_whichever_worker_runs_first(db, tenants, make_worker, crm_server):
    """Two callers want the same slot. The later call's worker is ready first, but must wait."""
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "late", "2026-10-30T11:00:00+03:00")
    tenants.add_recording(tenant, "early", "2026-10-30T10:00:00+03:00")
    tenants.owner.execute("UPDATE recordings SET next_attempt_at = now() + interval '1 hour' "
                          "WHERE tenant_id = %s AND id = 'early'", (tenant,))
    worker = make_worker(FakeStt(default=MEETING))
    worker.run_once()  # the late call goes as far as it may
    late = row(db, tenant, "late")
    assert late["status"] == "waiting_turn" and late["current_step"] == "book"
    assert crm_rows(crm_server)[0] == []

    tenants.owner.execute("UPDATE recordings SET next_attempt_at = now() WHERE tenant_id = %s", (tenant,))
    drain(worker)
    assert meeting_of(db, tenant, "early")["booked_slot"] < meeting_of(db, tenant, "late")["booked_slot"]


def test_a_failed_earlier_call_does_not_block_later_ones(db, tenants, make_worker, crm_server):
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "early", "2026-10-30T10:00:00+03:00")
    tenants.add_recording(tenant, "late", "2026-10-30T11:00:00+03:00")

    class FailsForEarly(FakeStt):
        def transcribe(self, path, language):
            if path.stem == "early":
                raise TransientError("outage")
            return super().transcribe(path, language)

    drain(make_worker(FailsForEarly(default=MEETING), stt_max_attempts=1))
    assert row(db, tenant, "early")["status"] == "failed"
    assert row(db, tenant, "late")["status"] == "done"


def test_nothing_fits_is_a_follow_up_not_a_failure(db, tenants, make_worker, crm_server):
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_1")
    drain(make_worker(FakeStt(default="Temsilci: Hangi gün?\nMüşteri: 5 Aralık sabah uygun.")))
    stored = meeting_of(db, tenant, "rec_1")
    assert stored["status"] == "needs_follow_up" and stored["follow_up_reason"]
    assert row(db, tenant, "rec_1")["status"] == "done"
    assert crm_rows(crm_server)[0] == []


def test_personal_data_does_not_reach_the_crm(db, tenants, make_worker, crm_server):
    transcript = ("Temsilci: Yaşadığınız durum için üzgünüm. Adınızı alabilir miyim?\nMüşteri: Tuna Avcı\n"
                  "Müşteri: Sistem çalışmıyor, IBAN TR330006100519786457841326 hesabıma iade edin.\n"
                  "Temsilci: Anladım Tuna Bey, iade talebinizi kaydediyorum.")
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_1")
    drain(make_worker(FakeStt(default=transcript)))
    payload = str(crm_rows(crm_server))
    assert "Tuna" not in payload and "Avcı" not in payload and "TR33" not in payload
    assert len(crm_rows(crm_server)[1]) == 1


@pytest.mark.parametrize("crm_server", ["1"], indirect=True)
def test_times_are_read_on_the_callers_clock_not_utc(db, tenants, make_worker, crm_server):
    """Regression: the database returns UTC, and "saat 10" once became 13:00 in Istanbul."""
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_1", "2026-11-01T23:30:00+03:00")  # still 1 November in Istanbul, 20:30 UTC
    drain(make_worker(FakeStt(default="Temsilci: Hangi gün?\nMüşteri: Yarın saat 10 olsun.")))
    assert meeting_of(db, tenant, "rec_1")["requested_start"] == datetime.fromisoformat("2026-11-02T10:00:00+03:00")


def test_many_calls_with_chaos_on_create_no_duplicates(db, tenants, make_worker, crm_server):
    """The whole path under real CRM failures: 429s, 500s, slow answers, lost responses."""
    tenant = tenants.create(crm_server)
    ids = [f"rec_{i:02d}" for i in range(8)]
    for i, recording in enumerate(ids):
        tenants.add_recording(tenant, recording, f"2026-10-30T09:{i:02d}:00+03:00")
    transcripts = {r: MEETING + "\n" + COMPLAINT for r in ids}
    workers = [make_worker(FakeStt(transcripts)) for _ in range(3)]
    deadline = time.time() + 240

    def work(worker):
        while time.time() < deadline:
            with worker.db.tenant_tx(tenant) as conn:
                remaining = conn.execute(
                    "SELECT count(*) AS n FROM recordings WHERE status NOT IN ('done', 'failed')"
                ).fetchone()["n"]
            if remaining == 0:
                return
            if not worker.run_once():
                time.sleep(0.2)

    threads = [threading.Thread(target=work, args=(w,)) for w in workers]
    [t.start() for t in threads]
    [t.join() for t in threads]
    bookings, complaints = crm_rows(crm_server)
    assert sorted(b["call_id"] for b in bookings) == ids
    assert sorted(c["call_id"] for c in complaints) == ids
    assert len({b["slot_start"] for b in bookings}) == len(ids)
    # Call order decides: earlier calls hold earlier slots.
    by_call = {b["call_id"]: b["slot_start"] for b in bookings}
    assert [by_call[r] for r in ids] == sorted(by_call.values())
