"""Names and emails come from the conversation, numbers from their shape.
Examples are modelled on the real calls, including how speech-to-text mangles them."""

import pytest

from callpipe.masking import mask_text


def masked(text):
    return mask_text(text)[0]


@pytest.mark.parametrize("value, placeholder", [
    ("TR33 0006 1005 1978 6457 8413 26", "[IBAN]"),
    ("TR330006100519786457841326", "[IBAN]"),
    ("4111 1111 1111 1111", "[KART_NO]"),
    ("4111-1111-1111-1111", "[KART_NO]"),
    ("12345678901", "[KIMLIK_NO]"),
    ("0532 123 45 67", "[TELEFON]"),
    ("+90 532 123 45 67", "[TELEFON]"),
    ("0212 555 12 34", "[TELEFON]"),
    ("tuna.avci@gmail.com", "[E-POSTA]"),
])
def test_values_with_a_shape_are_masked_anywhere(value, placeholder):
    result = masked(f"Müşteri: Bilgim şöyle {value} tamam mı")
    assert placeholder in result
    assert value not in result
    assert value.split()[-1] not in result


def test_a_number_that_fails_the_card_check_is_still_masked():
    result = masked("Müşteri: Numaram 1234 5678 9012 3456 olarak yazın")
    assert "5678" not in result


def test_spoken_digits_are_masked():
    result = masked("Müşteri: Numaram beş üç iki bir iki üç dört beş altı")
    assert "üç dört" not in result and "[NUMARA]" in result


def test_times_and_durations_survive_masking():
    """Masking must not eat what the booking step needs."""
    text = "Müşteri: Cuma akşam 6 olsun, saat 12.30 da olur, 24 saattir çalışmıyor, 10 bin dakika."
    assert masked(text) == text


@pytest.mark.parametrize("answer", ["Tuna Avcı.", "İsmim Tuna Avcı.", "tuna avcı", "Şu na avcı adım."])
def test_answer_to_the_name_question_is_masked_however_it_was_transcribed(answer):
    result = masked(f"Temsilci: Adınızı ve soyadınızı öğrenebilir miyim?\nMüşteri: {answer}")
    assert "avcı" not in result.lower()
    assert "tuna" not in result.lower()


def test_the_end_of_a_sentence_is_not_an_email_domain():
    text = "Temsilci: Aramalar kuruma özel fiyatlandırılır. Net teklif için ekibimiz arar."
    assert masked(text) == text


def test_the_company_name_is_not_learned_as_a_person():
    text = "Temsilci: Ad soyadınızı alabilir miyim?\nMüşteri: Luron\nTemsilci: Luron hakkında bilgi vereyim."
    assert "Luron hakkında" in masked(text)


def test_a_long_turn_after_the_name_question_teaches_no_words():
    text = ("Temsilci: Adınızı alabilir miyim?\nMüşteri: Bu numaradan bana mutlaka hemen geri dönüş yapılsın lütfen\n"
            "Temsilci: Size dönüş yapacağız.")
    assert "Size dönüş yapacağız" in masked(text)


def test_a_month_in_an_answer_is_not_learned_as_a_name():
    text = "Temsilci: Adınızı alabilir miyim?\nMüşteri: Ekim ayına ait\nTemsilci: Ekim faturasında sorun var."
    assert "Ekim faturasında" in masked(text)


def test_a_learned_name_is_masked_everywhere_in_the_call():
    text = ("Temsilci: Ad soyadınızı alabilir miyim?\nMüşteri: Zeynep Karakoç\n"
            "Temsilci: Teşekkürler Zeynep Hanım.\nMüşteri: karakoç diye yazın, Karakoç'la görüşün.")
    result = masked(text)
    assert "zeynep" not in result.lower() and "karakoç" not in result.lower()


def test_names_near_an_honorific_are_masked_without_any_question():
    assert "Yusuf" not in masked("Temsilci: Anladım Yusuf Bey, kaydettim.")


def test_listed_name_is_masked_but_the_same_everyday_word_in_lower_case_is_not():
    result = masked("Müşteri: Umut Şahin aradı, biz umut ediyoruz ki bugün olur.")
    assert "Umut" not in result and "Şahin" not in result and "umut ediyoruz" in result


def test_company_word_stays_but_a_name_inside_a_company_does_not():
    text = "Temsilci: Adınızı alabilir miyim?\nMüşteri: Utku Sönmez\nMüşteri: Utku Yazılım."
    result = masked(text)
    assert "Utku" not in result and "Yazılım" in result


@pytest.mark.parametrize("spoken", [
    "Utku et loron eyal.", "yunus et demirel nokta kom", "Kerem.luron.ai", "Tuna.avcı.atgmail.com",
    "Yunus Emre Demirel 5709 at gmail.com",
])
def test_email_spelled_out_after_the_question_is_masked(spoken):
    text = f"Temsilci: Daveti hangi e-posta adresine gönderelim?\nMüşteri: {spoken}"
    result = masked(text)
    assert "[E-POSTA]" in result
    for word in ("utku", "loron", "demirel", "kerem", "avcı", "gmail", "5709"):
        assert word not in result.lower()


def test_a_spelled_email_said_before_the_question_is_masked():
    """Real case: channel timing put the answer ahead of the agent's question."""
    text = ("Temsilci: Yunus Emre Demirel, doğru mudur?\nMüşteri: yunus\n"
            "Temsilci: E-posta adresinizi alabilir miyim?\nMüşteri: et demirel nokta kom")
    result = masked(text).lower()
    assert "yunus" not in result and "demirel" not in result and "kom" not in result


def test_spoken_domain_without_any_question_is_masked():
    assert "demirel" not in masked("Müşteri: adresim yunus et demirel nokta kom olacak").lower()


def test_agent_reading_an_email_back_is_masked():
    result = masked("Temsilci: E-posta adresinizi yunuseddemirel.com olarak not ettim.")
    assert "demirel" not in result.lower() and "[E-POSTA]" in result


def test_refusing_to_give_an_email_is_not_treated_as_an_email():
    text = "Temsilci: E-posta adresinizi alayım mı?\nMüşteri: e-posta ne alaka?"
    assert "ne alaka" in masked(text)


def test_counts_report_types_only():
    _text, counts = mask_text("Müşteri: IBAN TR330006100519786457841326 ve 0532 123 45 67")
    assert counts == {"IBAN": 1, "PHONE": 1}
