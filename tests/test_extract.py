"""The conversations here follow the real dataset: all calls took place on Friday 30 October 2026."""

from datetime import datetime, timedelta, timezone

import pytest

from callpipe.extract import extract_actions

TR = timezone(timedelta(hours=3))
CALL = datetime(2026, 10, 30, 11, 0, tzinfo=TR)


def at(month, day, hour, minute=0):
    return datetime(2026, month, day, hour, minute, tzinfo=TR)


def meeting(text, when=CALL):
    return extract_actions(text, when).meeting


ASK = "Temsilci: Hangi gün ve saat size uygun?\n"


@pytest.mark.parametrize("answer, expected", [
    ("Yarın saat 12'de yapabiliriz.", at(10, 31, 12)),          # relative to the call, not to today
    ("Pazartesi saat 12 olsun.", at(11, 2, 12)),
    ("Bugün saat 1'de olabilir.", at(10, 30, 13)),              # bare 1 means 13:00
    ("Yarın 4 diyebiliriz.", at(10, 31, 16)),
    ("Cuma akşam 6 olsun.", at(10, 30, 18)),                    # "Friday" on a Friday is today
    ("Bugün sabah 10 olabilir.", at(10, 30, 10)),
    ("Salı sabah 9'da.", at(11, 3, 9)),
    ("5 Kasım saat 15'te uygun.", at(11, 5, 15)),
])
def test_exact_times(answer, expected):
    assert meeting(ASK + f"Müşteri: {answer}").requested_start == expected


def test_a_later_answer_replaces_an_earlier_one():
    text = ASK + ("Müşteri: Cumartesi akşam 8 bana uygun.\n"
                  "Temsilci: Toplantılar hafta içi sabah 9 ile akşam 6 arasında yapılıyor.\n"
                  "Müşteri: O zaman Cuma akşam 6 olsun.\nTemsilci: Cuma saat akşam 6 olarak not aldım.")
    assert meeting(text).requested_start == at(10, 30, 18)


def test_the_rules_the_agent_recites_are_not_the_request():
    text = ASK + "Temsilci: Toplantılarımız hafta içi sabah 9 ile akşam 6 arasında yapılır.\nMüşteri: Yarın saat 11."
    assert meeting(text).requested_start == at(10, 31, 11)


def test_a_new_time_keeps_the_day_said_before():
    text = ASK + "Müşteri: Yarın akşam saat 8'de olabilir.\nMüşteri: Akşam 6'da olsun o zaman."
    assert meeting(text).requested_start == at(10, 31, 18)


def test_a_new_day_keeps_the_time_said_before():
    text = ASK + "Müşteri: Yarın 4 diyebiliriz.\nTemsilci: Hangi gün olduğunu belirtir misiniz?\nMüşteri: Cumartesi."
    assert meeting(text).requested_start == at(10, 31, 16)


def test_a_day_without_a_time_is_a_window_of_that_day():
    result = meeting(ASK + "Müşteri: Pazartesi olur.")
    assert result.requested_start is None
    assert (result.window_start, result.window_end) == (at(11, 2, 0), at(11, 3, 0))


def test_a_day_part_narrows_the_window():
    result = meeting(ASK + "Müşteri: Salı öğleden sonra uygun.")
    assert (result.window_start, result.window_end) == (at(11, 3, 12), at(11, 3, 18))


def test_a_meeting_without_any_time_is_open_from_the_call_on():
    result = meeting("Müşteri: Bir toplantı ayarlayabilir miyiz?\nTemsilci: Online toplantı talebinizi not ediyorum.")
    assert result.requested_start is None and result.window_start == CALL and result.window_end is None


def test_the_agent_offering_a_meeting_is_not_a_meeting_request():
    text = ("Temsilci: Size özel farkları ekibimiz toplantıda netleştirsin mi?\nMüşteri: Patronun adı ne?\n"
            "Temsilci: Kısa bir toplantı ister misiniz?")
    assert meeting(text) is None


def test_declining_the_offer_means_no_meeting():
    text = ("Temsilci: Ekibimizle demo toplantısı ayarlayalım mı?\n"
            "Müşteri: Ben sadece bakıyordum, şimdilik toplantıya gerek yok.")
    assert meeting(text) is None


def test_a_caller_who_backs_out_needs_a_person_not_a_slot():
    text = ASK + ("Müşteri: Bugün saat 14 olur.\nMüşteri: Ben vazgeçtim ya. Talebimle tam kesin değil.\n"
                  "Temsilci: Talebinizi kesinleştirmeden ekibimizin size ulaşmasını not ediyorum.")
    assert meeting(text).unresolved


def test_times_in_a_complaint_are_not_a_meeting():
    text = "Temsilci: Yaşadığınız durum için üzgünüm.\nMüşteri: Bu sabah saat 10 gibi yaşandı."
    actions = extract_actions(text, CALL)
    assert actions.meeting is None and actions.complaint_summary


def test_complaint_summary_uses_the_read_back_and_a_topic():
    text = ("Müşteri: Bu ayın faturasını kesmişsiniz, paramı iade edin.\n"
            "Temsilci: Yaşadığınız durum için üzgünüm.\n"
            "Temsilci: Az kullanım olmasına rağmen fatura kesilmesi ve iade talebinizi kayda alıyorum.")
    summary = extract_actions(text, CALL).complaint_summary
    assert summary.startswith("Fatura itirazı:") and "iade talebinizi" in summary


def test_complaint_without_a_read_back_quotes_the_caller():
    summary = extract_actions("Müşteri: Sistem bir gündür çalışmıyor.", CALL).complaint_summary
    assert summary == "Ürün arızası: Sistem bir gündür çalışmıyor."


def test_an_empty_read_back_is_replaced_by_the_callers_words():
    text = ("Müşteri: Bu ayın faturasını niye kestiniz?\nTemsilci: Yaşadığınız durum için üzgünüm.\n"
            "Temsilci: Talebinizi kayda alıyorum.")
    assert "faturasını niye kestiniz" in extract_actions(text, CALL).complaint_summary


def test_a_call_can_contain_both():
    text = (ASK + "Müşteri: Yarın saat 11 olsun. Bir de şikayetim var, sistem çalışmıyor.")
    actions = extract_actions(text, CALL)
    assert actions.meeting.requested_start == at(10, 31, 11) and actions.complaint_summary


def test_a_call_can_contain_neither():
    actions = extract_actions("Temsilci: Luron şirketlerin iletişimini yönetir.\nMüşteri: Teşekkürler, iyi günler.", CALL)
    assert actions.meeting is None and actions.complaint_summary is None


def test_summary_is_short():
    text = "Temsilci: Yaşadığınız durum için üzgünüm.\nMüşteri: Sistem çalışmıyor " + "çok uzun anlatıyorum " * 100
    assert len(extract_actions(text, CALL).complaint_summary) <= 240
