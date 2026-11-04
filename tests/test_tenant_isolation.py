"""If someone breaks tenant isolation, one of these fails."""

import psycopg
import pytest

from callpipe import cli
from callpipe.crypto import TenantCipher


@pytest.fixture
def two_tenants(tenants, owner):
    """Both tenants use the same recording id, the case that catches id-only lookups."""
    a, b = tenants.create(), tenants.create()
    for tenant, text in ((a, "gizli A"), (b, "gizli B")):
        tenants.add_recording(tenant, "rec_001")
        owner.execute("UPDATE recordings SET status = 'done', current_step = 'done' WHERE tenant_id = %s", (tenant,))
        owner.execute(
            "INSERT INTO transcripts (tenant_id, recording_id, masked_text, pii_counts, stt_provider) "
            "VALUES (%s, 'rec_001', %s, '{}', 'seed')", (tenant, text),
        )
        owner.execute(
            "INSERT INTO complaints (tenant_id, recording_id, summary, idempotency_key) VALUES (%s, 'rec_001', %s, %s)",
            (tenant, f"sikayet {tenant}", f"{tenant}:k"),
        )
    return a, b


def test_a_tenant_sees_only_its_own_rows(db, two_tenants):
    a, b = two_tenants
    with db.tenant_tx(a) as conn:
        rows = conn.execute("SELECT tenant_id, masked_text FROM transcripts").fetchall()
    assert rows == [{"tenant_id": a, "masked_text": "gizli A"}]


def test_asking_for_another_tenant_by_id_returns_nothing(db, two_tenants):
    """A query that explicitly names the other tenant, as a buggy or malicious caller would."""
    a, b = two_tenants
    with db.tenant_tx(a) as conn:
        assert conn.execute("SELECT * FROM transcripts WHERE tenant_id = %s", (b,)).fetchall() == []
        assert conn.execute("SELECT * FROM tenants WHERE id = %s", (b,)).fetchall() == []


def test_no_tenant_scope_means_no_data(db, two_tenants):
    """Fail closed: forgetting to set a tenant shows nothing, instead of everything."""
    with db.system_tx() as conn:
        for table in ("recordings", "transcripts", "complaints", "meetings", "recording_steps", "recording_events"):
            assert conn.execute(f"SELECT * FROM {table}").fetchall() == []


def test_a_tenant_cannot_write_into_or_change_another_tenant(db, two_tenants):
    a, b = two_tenants
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.tenant_tx(a) as conn:
            conn.execute(
                "INSERT INTO recordings (tenant_id, id, file_path, language, recorded_at) "
                "VALUES (%s, 'planted', 'x', 'tr', now())", (b,),
            )
    with db.tenant_tx(a) as conn:
        assert conn.execute("UPDATE transcripts SET masked_text = 'x' WHERE tenant_id = %s", (b,)).rowcount == 0
    with db.tenant_tx(b) as conn:
        assert conn.execute("SELECT masked_text FROM transcripts").fetchone()["masked_text"] == "gizli B"


def test_scope_does_not_leak_to_the_next_transaction(db, two_tenants):
    a, b = two_tenants
    with db.tenant_tx(a) as conn:
        conn.execute("SELECT 1")
    with db.system_tx() as conn:
        assert conn.execute("SELECT * FROM transcripts").fetchall() == []
    with db.tenant_tx(b) as conn:
        assert conn.execute("SELECT masked_text FROM transcripts").fetchone()["masked_text"] == "gizli B"


def test_every_table_with_a_tenant_column_has_a_forced_policy(owner):
    """The guard against the next migration forgetting RLS on a new table."""
    tables = owner.execute(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
        "(SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = 'r' AND (c.relname = 'tenants' OR EXISTS "
        "(SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped))"
    ).fetchall()
    assert len(tables) >= 8
    for table in tables:
        assert table["relrowsecurity"] and table["relforcerowsecurity"] and table["policies"] >= 1, table["relname"]


def test_the_runtime_role_cannot_bypass_row_security(db, owner):
    with db.system_tx() as conn:
        user = conn.execute("SELECT current_user AS u").fetchone()["u"]
    role = owner.execute("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s", (user,)).fetchone()
    assert role == {"rolsuper": False, "rolbypassrls": False}


def test_runtime_role_cannot_turn_row_security_off(db, two_tenants):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with db.system_tx() as conn:
            conn.execute("ALTER TABLE transcripts DISABLE ROW LEVEL SECURITY")


def test_a_row_cannot_point_at_another_tenants_recording(db, tenants):
    a, b = tenants.create(), tenants.create()
    tenants.add_recording(b, "only_at_b")
    with pytest.raises(psycopg.errors.Error):
        with db.tenant_tx(a) as conn:
            conn.execute(
                "INSERT INTO complaints (tenant_id, recording_id, summary, idempotency_key) "
                "VALUES (%s, 'only_at_b', 's', 'k')", (a,),
            )


def test_claim_job_returns_identifiers_only(db, tenants):
    a = tenants.create()
    tenants.add_recording(a, "rec_x")
    with db.system_tx() as conn:
        claimed = conn.execute("SELECT * FROM claim_job('w', 30)").fetchone()
    assert set(claimed) == {"job_tenant", "job_recording", "job_token"}


def test_cli_only_shows_the_tenant_it_acts_as(settings, two_tenants, capsys, monkeypatch):
    a, b = two_tenants
    monkeypatch.setattr(cli.config, "load", lambda: settings)
    assert cli.main(["--tenant", a, "transcript", "rec_001"]) == 0
    output = capsys.readouterr().out
    assert "gizli A" in output and "gizli B" not in output

    cli.main(["--tenant", a, "complaints"])
    output = capsys.readouterr().out
    assert f"sikayet {a}" in output and f"sikayet {b}" not in output


def test_cli_answers_the_same_for_foreign_and_missing_ids(settings, tenants, capsys, monkeypatch):
    a, b = tenants.create(), tenants.create()
    tenants.add_recording(b, "only_at_b")
    monkeypatch.setattr(cli.config, "load", lambda: settings)
    assert cli.main(["--tenant", a, "transcript", "only_at_b"]) == 1
    foreign = capsys.readouterr().err.replace("only_at_b", "ID")
    assert cli.main(["--tenant", a, "transcript", "does_not_exist"]) == 1
    missing = capsys.readouterr().err.replace("does_not_exist", "ID")
    assert foreign == missing


def test_reprocess_cannot_touch_another_tenant(settings, tenants, owner, capsys, monkeypatch):
    a, b = tenants.create(), tenants.create()
    tenants.add_recording(b, "rec_b")
    owner.execute("UPDATE recordings SET status = 'failed' WHERE tenant_id = %s", (b,))
    monkeypatch.setattr(cli.config, "load", lambda: settings)
    cli.main(["--tenant", a, "reprocess", "--all-failed"])
    status = owner.execute("SELECT status FROM recordings WHERE tenant_id = %s", (b,)).fetchone()["status"]
    assert status == "failed"


def test_raw_transcript_keys_differ_per_tenant():
    cipher = TenantCipher(b"master")
    token = cipher.encrypt("a", "gizli")
    assert cipher.decrypt("a", token) == "gizli"
    with pytest.raises(Exception):
        cipher.decrypt("b", token)
