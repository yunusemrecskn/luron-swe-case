"""A worker: claim a recording, run its remaining steps, keep the lease alive.

Run as many as you like. If one is killed, its lease expires and another worker
continues from the first step that has not committed.
"""

import logging
import os
import signal
import socket
import threading
import time

import psycopg

from . import config, queue, steps
from .crypto import TenantCipher, load_or_create_master_key
from .db import Database
from .errors import LeaseLost, PermanentError, TransientError
from .stt import build_provider

log = logging.getLogger("worker")
WAIT_TURN_SECONDS = 2


class Heartbeat(threading.Thread):
    """Renews the lease during long calls such as transcription, on its own connection."""

    def __init__(self, dsn, job, lease_seconds):
        super().__init__(daemon=True)
        self._db = Database(dsn)
        self._job = job
        self._lease_seconds = lease_seconds
        self._stop_event = threading.Event()

    def run(self):
        try:
            while not self._stop_event.wait(self._lease_seconds / 3):
                try:
                    if not queue.renew_lease(self._db, self._job, self._lease_seconds):
                        return
                except psycopg.Error:
                    log.warning("heartbeat failed for %s, will try again", self._job.recording_id)
        finally:
            self._db.close()

    def stop(self):
        self._stop_event.set()


class Worker:
    def __init__(self, settings, db, services, name=None):
        self.settings = settings
        self.db = db
        self.services = services
        self.name = name or f"{socket.gethostname()}-{os.getpid()}"
        self._stopping = False

    def stop(self, *_):
        self._stopping = True

    def run_forever(self):
        reported_idle = False
        while not self._stopping:
            if self.run_once():
                reported_idle = False
                continue
            if not reported_idle:
                log.info("no work available, waiting")
                reported_idle = True
            time.sleep(self.settings.poll_seconds)

    def run_once(self):
        """Process one claimed recording. Returns False when there was nothing to claim."""
        job = queue.claim(self.db, self.name, self.settings.worker_lease_seconds)
        if job is None:
            return False
        heartbeat = Heartbeat(self.settings.app_dsn, job, self.settings.worker_lease_seconds)
        heartbeat.start()
        try:
            self._process(job)
        except LeaseLost:
            log.warning("%s/%s: lease lost, another worker continues", job.tenant_id, job.recording_id)
        finally:
            heartbeat.stop()
        return True

    def _process(self, job):
        while True:
            with self.db.tenant_tx(job.tenant_id) as conn:
                recording = conn.execute("SELECT * FROM recordings WHERE id = %s", (job.recording_id,)).fetchone()
            if recording["status"] == "done":
                log.info("%s/%s: done", job.tenant_id, job.recording_id)
                return
            if recording["lease_token"] != job.lease_token:
                raise LeaseLost()
            if not self._run_step(job, recording, recording["current_step"]):
                return

    def _run_step(self, job, recording, step):
        """Returns True if the step finished and the next one may run now."""
        context = steps.StepContext(self.db, job, recording, self.services)
        if steps.must_wait_for_earlier_call(context, step):
            with self.db.tenant_tx(job.tenant_id) as conn:
                queue.wait_turn(conn, job, step, WAIT_TURN_SECONDS)
            return False

        limit = queue.max_attempts(step, self.settings)
        with self.db.tenant_tx(job.tenant_id) as conn:
            attempt = queue.begin_step(conn, job, step)
            queue.log_event(conn, job.tenant_id, job.recording_id, "step_started", step, f"attempt {attempt}", self.name)

        log.info("%s/%s: %s (attempt %d/%d)", job.tenant_id, job.recording_id, step, attempt, limit)
        try:
            if attempt > limit:
                raise PermanentError(f"{step}: gave up after {limit} attempts")
            steps.HANDLERS[step](context)
            return True
        except TransientError as exc:
            self._handle_transient(job, step, attempt, limit, exc)
            return False
        except PermanentError as exc:
            self._fail(job, step, str(exc))
            return False
        except LeaseLost:
            raise
        except Exception as exc:  # A bug must not lose the recording: keep it, with a reason.
            log.exception("%s/%s: unexpected error in %s", job.tenant_id, job.recording_id, step)
            self._handle_transient(job, step, attempt, limit, TransientError(f"{step}: {type(exc).__name__}"))
            return False

    def _handle_transient(self, job, step, attempt, limit, exc):
        if not exc.counts_as_attempt:
            with self.db.tenant_tx(job.tenant_id) as conn:
                queue.refund_attempt(conn, job, step)
                queue.schedule_retry(conn, job, step, str(exc), exc.retry_after or 1, self.name)
            return
        if attempt >= limit:
            self._fail(job, step, f"{exc} (gave up after {attempt} attempts)")
            return
        delay = exc.retry_after or queue.backoff_seconds(
            attempt, self.settings.backoff_base_seconds, self.settings.backoff_max_seconds
        )
        log.warning("%s/%s: %s failed, retry in %.1fs: %s", job.tenant_id, job.recording_id, step, delay, exc)
        with self.db.tenant_tx(job.tenant_id) as conn:
            queue.schedule_retry(conn, job, step, str(exc), delay, self.name)

    def _fail(self, job, step, error):
        log.error("%s/%s: FAILED at %s: %s", job.tenant_id, job.recording_id, step, error)
        with self.db.tenant_tx(job.tenant_id) as conn:
            queue.mark_failed(conn, job, step, error, self.name)


def build_services(settings, db):
    master_key = load_or_create_master_key(settings.secret_key_file)
    return steps.Services(
        settings=settings,
        stt=build_provider(settings),
        cipher=TenantCipher(master_key),
        crm_db=db,
    )


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for noisy in ("httpx", "httpx2", "huggingface_hub", "faster_whisper"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    settings = config.load()
    db = Database(settings.app_dsn)
    worker = Worker(settings, db, build_services(settings, db))
    signal.signal(signal.SIGTERM, worker.stop)
    signal.signal(signal.SIGINT, worker.stop)
    log.info("worker %s started, stt=%s", worker.name, worker.services.stt.name)
    while not worker._stopping:
        try:
            worker.run_forever()
        except psycopg.OperationalError as exc:
            # A database restart must not end the worker. Its lease simply expires.
            log.warning("database unavailable (%s), retrying", type(exc).__name__)
            db.close()
            time.sleep(2)


if __name__ == "__main__":
    main()
