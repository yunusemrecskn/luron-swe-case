"""The caller acts as one tenant. There is no way to ask for "all tenants" here."""

import argparse
import json
import sys

from . import config, queue
from .db import Database


def _print_table(rows, columns):
    rows = [{c: "" if r.get(c) is None else str(r[c]) for c in columns} for r in rows]
    widths = {c: max([len(c)] + [len(r[c]) for r in rows]) for c in columns}
    print("  ".join(c.upper().ljust(widths[c]) for c in columns))
    for row in rows:
        print("  ".join(row[c].ljust(widths[c]) for c in columns).rstrip())


def list_recordings(conn, _args):
    rows = conn.execute(
        "SELECT r.id, r.status, r.current_step AS step, COALESCE(a.attempts, 0) AS attempts, r.duplicate_of, "
        "r.last_error AS error "
        "FROM recordings r LEFT JOIN recording_steps a "
        "ON a.tenant_id = r.tenant_id AND a.recording_id = r.id AND a.step = r.current_step "
        "ORDER BY r.recorded_at, r.id"
    ).fetchall()
    _print_table(rows, ["id", "status", "step", "attempts", "duplicate_of", "error"])
    counts = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    print("\n" + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) + f" (total {len(rows)})")


def show_transcript(conn, args):
    # raw_encrypted is deliberately not selected: there is no command that returns it.
    row = conn.execute(
        "SELECT r.id, r.status, r.duplicate_of, r.current_step, COALESCE(t.masked_text, o.masked_text) AS masked_text, "
        "COALESCE(t.pii_counts, o.pii_counts) AS pii_counts "
        "FROM recordings r "
        "LEFT JOIN transcripts t ON t.tenant_id = r.tenant_id AND t.recording_id = r.id "
        "LEFT JOIN transcripts o ON o.tenant_id = r.tenant_id AND o.recording_id = r.duplicate_of "
        "WHERE r.id = %s",
        (args.recording_id,),
    ).fetchone()
    if row is None:
        # The same answer as for an id that exists at another tenant.
        print(f"recording {args.recording_id} not found", file=sys.stderr)
        return 1
    if row["masked_text"] is None:
        print(f"no masked transcript yet: status={row['status']} step={row['current_step']}", file=sys.stderr)
        return 1
    if row["duplicate_of"]:
        print(f"[same audio as {row['duplicate_of']}]")
    print(row["masked_text"])
    print(f"\n[masked: {json.dumps(row['pii_counts'], ensure_ascii=False)}]")
    return 0


def list_meetings(conn, _args):
    rows = conn.execute(
        "SELECT recording_id, status, requested_start, window_start, window_end, booked_slot, crm_booking_id, "
        "follow_up_reason, requested_text FROM meetings ORDER BY recording_id"
    ).fetchall()
    _print_table(rows, ["recording_id", "status", "requested_start", "window_start", "window_end", "booked_slot",
                        "crm_booking_id", "follow_up_reason", "requested_text"])


def list_complaints(conn, _args):
    rows = conn.execute(
        "SELECT recording_id, status, crm_complaint_id, summary FROM complaints ORDER BY recording_id"
    ).fetchall()
    _print_table(rows, ["recording_id", "status", "crm_complaint_id", "summary"])


def show_events(conn, args):
    rows = conn.execute(
        "SELECT at, step, event, detail, worker FROM recording_events WHERE recording_id = %s ORDER BY id",
        (args.recording_id,),
    ).fetchall()
    _print_table(rows, ["at", "step", "event", "detail", "worker"])


def reprocess(conn, args):
    if not args.recording_id and not args.all_failed:
        print("give a recording id or --all-failed", file=sys.stderr)
        return 2
    queued = queue.reprocess(conn, args.tenant, args.recording_id)
    print(f"queued {len(queued)} recording(s): {', '.join(queued)}" if queued else "nothing to reprocess")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="callpipe", description=__doc__)
    parser.add_argument("--tenant", required=True, help="the tenant you act as")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("recordings", help="recordings and their status").set_defaults(func=list_recordings)
    transcript = commands.add_parser("transcript", help="masked transcript of a recording")
    transcript.add_argument("recording_id")
    transcript.set_defaults(func=show_transcript)
    commands.add_parser("meetings", help="meeting requests and bookings").set_defaults(func=list_meetings)
    commands.add_parser("complaints", help="complaints").set_defaults(func=list_complaints)
    events = commands.add_parser("events", help="processing history of a recording")
    events.add_argument("recording_id")
    events.set_defaults(func=show_events)
    again = commands.add_parser("reprocess", help="resume failed recordings from the failed step")
    again.add_argument("recording_id", nargs="?")
    again.add_argument("--all-failed", action="store_true")
    again.set_defaults(func=reprocess)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    db = Database(config.load().app_dsn)
    try:
        with db.tenant_tx(args.tenant) as conn:
            # Show times on the tenant's clock; the database stores them in UTC.
            conn.execute("SELECT set_config('TimeZone', timezone, true) FROM tenants WHERE id = %s", (args.tenant,))
            return args.func(conn, args) or 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
