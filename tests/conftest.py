"""Tests run against a real Postgres and the real CRM mock, in their own database,
so they never touch the data of a running system and RLS is really exercised."""

import dataclasses
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import wave
from pathlib import Path

import psycopg
import pytest
import requests
from psycopg.rows import dict_row

from callpipe import config, init_db, steps, worker as worker_module
from callpipe.crypto import TenantCipher
from callpipe.db import Database
from callpipe.errors import TransientError
from callpipe.stt import TranscriptResult
from callpipe.worker import Worker

TEST_DB = "luron_test"
CRM_SERVER = Path(__file__).resolve().parent.parent / "crm-mock" / "server.py"


def _with_db(dsn, name):
    return " ".join(part if not part.startswith("dbname=") else f"dbname={name}" for part in dsn.split())


@pytest.fixture(scope="session")
def settings():
    base = config.load()
    with psycopg.connect(_with_db(base.owner_dsn, "postgres"), autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    owner_dsn = _with_db(base.owner_dsn, TEST_DB)
    with psycopg.connect(owner_dsn, row_factory=dict_row) as conn:
        init_db.migrate(conn, os.environ.get("APP_DB_USER", "luron_app"), os.environ["APP_DB_PASSWORD"])
    return dataclasses.replace(
        base,
        app_dsn=_with_db(base.app_dsn, TEST_DB),
        owner_dsn=owner_dsn,
        data_dir=Path(tempfile.mkdtemp()),
        backoff_base_seconds=0,
        worker_lease_seconds=30,
        crm_max_attempts=30,
    )


@pytest.fixture
def owner(settings):
    with psycopg.connect(settings.owner_dsn, row_factory=dict_row, autocommit=True) as conn:
        yield conn


@pytest.fixture
def db(settings):
    database = Database(settings.app_dsn)
    yield database
    database.close()


def write_wav(path, seconds=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(2)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\x01\x00" * 2 * 8000 * seconds)


class Tenants:
    """Creates uniquely named tenants, so tests stay independent of one another."""

    def __init__(self, owner, settings):
        self.owner = owner
        self.settings = settings

    def create(self, crm_base_url=None):
        tenant_id = "t_" + uuid.uuid4().hex[:8]
        self.owner.execute("INSERT INTO tenants (id, name, crm_base_url) VALUES (%s, %s, %s)",
                           (tenant_id, tenant_id, crm_base_url))
        return tenant_id

    def add_recording(self, tenant_id, recording_id, recorded_at="2026-10-30T09:00:00+03:00", duplicate_of=None):
        file_path = f"{tenant_id}/{recording_id}.wav"
        write_wav(self.settings.data_dir / file_path)
        self.owner.execute(
            "INSERT INTO recordings (tenant_id, id, file_path, language, recorded_at, duplicate_of) "
            "VALUES (%s, %s, %s, 'tr', %s, %s)",
            (tenant_id, recording_id, file_path, recorded_at, duplicate_of),
        )
        return file_path


@pytest.fixture
def tenants(owner, settings):
    # A clean queue: leftovers of an earlier test must not be claimed by this one.
    owner.execute("UPDATE recordings SET status = 'done', current_step = 'done' WHERE status <> 'done'")
    return Tenants(owner, settings)


class FakeStt:
    """Scripted speech-to-text: fails `fail_times`, then returns a transcript by file name."""

    name = "fake"

    def __init__(self, transcripts=None, default="Müşteri: Merhaba.", fail_times=0):
        self.transcripts = transcripts or {}
        self.default = default
        self.fail_times = fail_times
        self.calls = []

    def transcribe(self, path, language):
        self.calls.append(path.stem)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise TransientError("transcribe: fake outage")
        return TranscriptResult(self.transcripts.get(path.stem, self.default), "fake", "fake-1")


@pytest.fixture
def make_worker(settings, monkeypatch):
    monkeypatch.setattr(worker_module, "WAIT_TURN_SECONDS", 0)
    created = []

    def build(stt=None, name=None, **overrides):
        db = Database(settings.app_dsn)
        services = steps.Services(
            settings=dataclasses.replace(settings, **overrides),
            stt=stt or FakeStt(),
            cipher=TenantCipher(b"test-master-key"),
            crm_db=db,
        )
        worker = Worker(services.settings, db, services, name=name or uuid.uuid4().hex[:6])
        created.append(db)
        return worker

    yield build
    for database in created:
        database.close()


def drain(worker, limit=500):
    """Run the worker until the queue has nothing it may claim right now."""
    for _ in range(limit):
        if not worker.run_once():
            return
    raise AssertionError("the queue did not drain: something is looping")


def row(db, tenant_id, recording_id):
    with db.tenant_tx(tenant_id) as conn:
        return conn.execute("SELECT * FROM recordings WHERE id = %s", (recording_id,)).fetchone()


def steps_of(db, tenant_id, recording_id):
    with db.tenant_tx(tenant_id) as conn:
        rows = conn.execute("SELECT step, status, attempts FROM recording_steps WHERE recording_id = %s",
                            (recording_id,)).fetchall()
    return {r["step"]: r for r in rows}


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def crm_server(tmp_path, request):
    """The unmodified CRM mock. Indirect param: CHAOS value, default off."""
    chaos = getattr(request, "param", "0")
    port = _free_port()
    process = subprocess.Popen(
        [sys.executable, str(CRM_SERVER)],
        env={**os.environ, "PORT": str(port), "CHAOS": chaos, "STATE_FILE": str(tmp_path / "state.json")},
        stdout=subprocess.DEVNULL,
    )
    base_url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            requests.get(base_url + "/health", timeout=1)
            break
        except requests.RequestException:
            time.sleep(0.1)
    yield base_url
    process.kill()
    process.wait()
