"""Providers without calling them: what matters is how answers and failures are read."""

import types
import wave

import pytest
import requests

from callpipe import stt
from callpipe.errors import PermanentError, TransientError


def response(status, json_body=None, headers=None):
    return types.SimpleNamespace(status_code=status, headers=headers or {}, json=lambda: json_body)


def word(text, start):
    return {"text": text, "type": "word", "start": start}


def test_channels_become_labelled_turns_in_spoken_order():
    text = stt.merge_channels([
        (1, 0.0, "Luron'a hoş geldiniz."), (0, 2.0, "Merhaba."), (0, 3.0, "Şikayetim var."), (1, 5.0, "Dinliyorum."),
    ])
    assert text == "Temsilci: Luron'a hoş geldiniz.\nMüşteri: Merhaba. Şikayetim var.\nTemsilci: Dinliyorum."


def test_the_agent_is_recognised_by_the_greeting_not_by_the_channel_number():
    text = stt.merge_channels([(0, 0.0, "Luron'a hoş geldiniz."), (1, 2.0, "Merhaba.")])
    assert text.startswith("Temsilci: Luron'a")


def test_invented_whisper_lines_are_removed():
    text = stt.merge_channels([(1, 0.0, "Hoş geldiniz."), (1, 9.0, "İzlediğiniz için teşekkür ederim.")])
    assert "İzlediğiniz" not in text


def test_silence_gives_an_empty_transcript():
    assert stt.merge_channels([]) == ""


def test_multichannel_answer_is_merged_whatever_order_the_channels_come_in():
    payload = {"transcripts": [
        {"channel_index": 1, "words": [word("Hoş", 0.0), {"text": " ", "type": "spacing", "start": 0.1},
                                       word("geldiniz.", 0.2)]},
        {"channel_index": 0, "words": [word("Merhaba.", 1.0)]},
    ]}
    result = stt.ElevenLabsProvider("key")._parse(response(200, payload))
    assert result.text == "Temsilci: Hoş geldiniz.\nMüşteri: Merhaba."
    assert result.provider == "elevenlabs"


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
def test_key_and_service_failures_can_be_retried(status):
    with pytest.raises(TransientError):
        stt.ElevenLabsProvider("key")._parse(response(status))


def test_bad_audio_cannot_be_retried():
    with pytest.raises(PermanentError):
        stt.ElevenLabsProvider("key")._parse(response(422))


def test_a_rejected_key_is_named_in_the_error_without_the_key():
    with pytest.raises(TransientError) as caught:
        stt.ElevenLabsProvider("sk_very_secret")._parse(response(401))
    assert "API key" in str(caught.value) and "sk_very_secret" not in str(caught.value)


def test_network_failure_is_retryable_and_does_not_leak_details(tmp_path, monkeypatch):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"x")

    def boom(*_args, **_kwargs):
        raise requests.ConnectionError("https://user:secret@host failed")

    monkeypatch.setattr(stt.requests, "post", boom)
    with pytest.raises(TransientError) as caught:
        stt.ElevenLabsProvider("key").transcribe(audio, "tr")
    assert "secret" not in str(caught.value)


def test_channels_are_split_and_resampled(tmp_path):
    path = tmp_path / "stereo.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(2)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes((b"\x00\x40" + b"\x00\x00") * 8000)  # left loud, right silent
    left, right = stt.read_channels(path)
    assert len(left) == len(right) == 16000
    assert abs(left.max() - 0.5) < 0.01 and right.max() == 0


def _settings(choice="auto"):
    return types.SimpleNamespace(stt_provider=choice, whisper_model="tiny")


def test_a_key_selects_elevenlabs(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "x")
    assert stt.build_provider(_settings()).name == "elevenlabs"


def test_no_key_falls_back_to_the_local_model(monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    assert stt.build_provider(_settings()).name == "faster-whisper"


def test_an_unknown_provider_is_refused(monkeypatch):
    with pytest.raises(ValueError):
        stt.build_provider(_settings("nonsense"))
