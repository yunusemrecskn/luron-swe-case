"""Every command a caller is told about, run for real."""

import pytest

from callpipe import cli
from conftest import FakeStt, drain

CALL = ("Temsilci: Yaşadığınız durum için üzgünüm. Adınızı alabilir miyim?\nMüşteri: Tuna Avcı\n"
        "Temsilci: Hangi gün ve saat size uygun?\nMüşteri: Salı saat 10, iade de istiyorum, IBAN TR330006100519786457841326.")


@pytest.fixture
def processed(settings, tenants, make_worker, crm_server, monkeypatch):
    monkeypatch.setattr(cli.config, "load", lambda: settings)
    tenant = tenants.create(crm_server)
    tenants.add_recording(tenant, "rec_a", "2026-10-30T09:00:00+03:00")
    tenants.add_recording(tenant, "rec_b", "2026-10-30T10:00:00+03:00", duplicate_of="rec_a")
    drain(make_worker(FakeStt(default=CALL)))
    return tenant


def test_recordings_lists_status_and_summary(processed, capsys):
    assert cli.main(["--tenant", processed, "recordings"]) == 0
    output = capsys.readouterr().out
    assert "rec_a" in output and "done" in output and "rec_a" in output.split("rec_b")[1]
    assert "done: 2 (total 2)" in output


def test_transcript_is_masked(processed, capsys):
    assert cli.main(["--tenant", processed, "transcript", "rec_a"]) == 0
    output = capsys.readouterr().out
    assert "[AD]" in output and "[IBAN]" in output
    assert "Tuna" not in output and "TR33" not in output


def test_transcript_of_a_duplicate_shows_the_original(processed, capsys):
    assert cli.main(["--tenant", processed, "transcript", "rec_b"]) == 0
    output = capsys.readouterr().out
    assert "same audio as rec_a" in output and "[AD]" in output


def test_meetings_shows_asked_and_booked(processed, capsys):
    assert cli.main(["--tenant", processed, "meetings"]) == 0
    output = capsys.readouterr().out
    assert "rec_a" in output and "booked" in output and "rec_b" not in output
    assert "2026-11-03 10:00:00+03:00" in output, "times are shown on the tenant's clock"


def test_complaints(processed, capsys):
    assert cli.main(["--tenant", processed, "complaints"]) == 0
    output = capsys.readouterr().out
    assert "rec_a" in output and "sent" in output and "Tuna" not in output


def test_events_show_the_history(processed, capsys):
    assert cli.main(["--tenant", processed, "events", "rec_a"]) == 0
    output = capsys.readouterr().out
    assert "step_started" in output and "step_succeeded" in output


def test_reprocess_needs_a_target(processed, capsys):
    assert cli.main(["--tenant", processed, "reprocess"]) == 2


def test_reprocess_with_nothing_failed_says_so(processed, capsys):
    assert cli.main(["--tenant", processed, "reprocess", "--all-failed"]) == 0
    assert "nothing to reprocess" in capsys.readouterr().out
