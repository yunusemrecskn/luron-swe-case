"""One-shot startup: create the schema and roles, register tenants, read the manifest.

Safe to run on every start: nothing here overwrites existing state, so a restart
never resets a recording that has already been processed.
"""

import hashlib
import json
import logging
import os
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from . import config

log = logging.getLogger("init")
MIGRATIONS = Path(__file__).resolve().parent.parent / "migrations"


def migrate(conn, app_user, app_password):
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = %s", (path.name,)).fetchone():
            continue
        log.info("applying %s", path.name)
        conn.execute(path.read_text(encoding="utf-8"))
        conn.execute("INSERT INTO schema_migrations VALUES (%s)", (path.name,))

    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (app_user,)).fetchone()
    statement = "ALTER ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS" if exists else \
        "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS"
    conn.execute(sql.SQL(statement).format(sql.Identifier(app_user), sql.Literal(app_password)))
    role = sql.Identifier(app_user)
    conn.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE ON recordings, recording_steps, transcripts, meetings, "
                         "booking_attempts, complaints TO {}").format(role))
    # History is append-only for the application.
    conn.execute(sql.SQL("GRANT SELECT, INSERT ON recording_events TO {}").format(role))
    conn.execute(sql.SQL("GRANT USAGE ON SEQUENCE recording_events_id_seq TO {}").format(role))
    conn.execute(sql.SQL("GRANT SELECT ON tenants TO {}").format(role))
    for function in ("claim_job(text, int)", "reserve_crm_slot(int)"):
        conn.execute(sql.SQL("REVOKE ALL ON FUNCTION " + function + " FROM PUBLIC"))
        conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION " + function + " TO {}").format(role))


def sha256_of(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(conn, manifest_path, data_dir, crm_base_url):
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for tenant in manifest["tenants"]:
        conn.execute(
            "INSERT INTO tenants (id, name, crm_base_url) VALUES (%s, %s, %s) "
            "ON CONFLICT (id) DO UPDATE SET crm_base_url = EXCLUDED.crm_base_url",
            (tenant["id"], tenant["name"], crm_base_url),
        )

    # Oldest first, so of two identical files the earlier delivery is the original.
    added = 0
    for rec in sorted(manifest["recordings"], key=lambda r: r["recorded_at"]):
        path = data_dir / rec["file"]
        digest = sha256_of(path) if path.exists() else None
        original = None
        if digest:
            row = conn.execute(
                "SELECT id FROM recordings WHERE tenant_id = %s AND audio_sha256 = %s AND id <> %s "
                "AND duplicate_of IS NULL ORDER BY recorded_at LIMIT 1",
                (rec["tenant_id"], digest, rec["id"]),
            ).fetchone()
            original = row["id"] if row else None
        cur = conn.execute(
            "INSERT INTO recordings (tenant_id, id, file_path, audio_sha256, language, channel, recorded_at, duplicate_of) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, id) DO NOTHING",
            (rec["tenant_id"], rec["id"], rec["file"], digest, rec.get("language", "tr"), rec.get("channel"),
             rec["recorded_at"], original),
        )
        added += cur.rowcount
    log.info("manifest: %d recordings, %d new", len(manifest["recordings"]), added)


def seed_second_tenant(conn, path):
    """A second company with its own data, including an id that also exists at Luron."""
    seed = json.loads(path.read_text(encoding="utf-8"))
    t = seed["tenant"]
    conn.execute("INSERT INTO tenants (id, name) VALUES (%s, %s) ON CONFLICT (id) DO NOTHING", (t["id"], t["name"]))
    for rec in seed["recordings"]:
        cur = conn.execute(
            "INSERT INTO recordings (tenant_id, id, file_path, language, channel, recorded_at, status, current_step) "
            "VALUES (%s, %s, %s, 'tr', 'phone', %s, 'done', 'done') ON CONFLICT DO NOTHING",
            (t["id"], rec["id"], rec["file"], rec["recorded_at"]),
        )
        if not cur.rowcount:
            continue
        conn.execute(
            "INSERT INTO transcripts (tenant_id, recording_id, masked_text, pii_counts, stt_provider) "
            "VALUES (%s, %s, %s, '{}', 'seed')",
            (t["id"], rec["id"], rec["masked_text"]),
        )
        if rec.get("complaint"):
            conn.execute(
                "INSERT INTO complaints (tenant_id, recording_id, summary, idempotency_key) VALUES (%s, %s, %s, %s)",
                (t["id"], rec["id"], rec["complaint"], f"{t['id']}:{rec['id']}:complaint"),
            )


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = config.load()
    root = settings.data_dir
    with psycopg.connect(settings.owner_dsn, row_factory=dict_row) as conn:
        migrate(conn, os.environ.get("APP_DB_USER", "luron_app"), os.environ["APP_DB_PASSWORD"])
        load_manifest(conn, root / "manifest.json", root, os.environ.get("CRM_BASE_URL", "http://crm-mock:8080"))
        seed_second_tenant(conn, Path(__file__).resolve().parent.parent / "seed" / "second_tenant.json")
    log.info("database ready")


if __name__ == "__main__":
    main()
