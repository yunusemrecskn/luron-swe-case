"""Speech-to-text providers. The recordings are stereo with one speaker per channel,
so each channel is transcribed on its own and merged by time, which labels who said what.
"""

import logging
import threading
import wave
from dataclasses import dataclass

import numpy as np
import requests

from .errors import PermanentError, TransientError

log = logging.getLogger("stt")
ELEVENLABS_URL = "https://api.elevenlabs.io/v1/speech-to-text"
ELEVENLABS_MODEL = "scribe_v1"
WHISPER_SAMPLE_RATE = 16000


@dataclass(frozen=True)
class TranscriptResult:
    text: str
    provider: str
    model: str


def merge_channels(segments):
    """[(channel, start, text)] -> one line per turn, in the order they were spoken."""
    lines = []
    last_channel = None
    for channel, _start, text in sorted(segments, key=lambda s: s[1]):
        text = text.strip()
        if not text:
            continue
        if channel == last_channel:
            lines[-1] += " " + text
        else:
            lines.append(f"[K{channel}] {text}")
            last_channel = channel
    return "\n".join(lines)


def read_channels(path, target_rate=WHISPER_SAMPLE_RATE):
    """Load a WAV into one float array per channel. Standard library and numpy only."""
    with wave.open(str(path), "rb") as audio:
        rate, channels = audio.getframerate(), audio.getnchannels()
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype("float32") / 32768
    samples = samples.reshape(-1, channels)
    target_len = int(len(samples) * target_rate / rate)
    positions = np.linspace(0, len(samples) - 1, target_len)
    index = np.arange(len(samples))
    return [np.interp(positions, index, samples[:, c]).astype("float32") for c in range(channels)]


class WhisperProvider:
    """Runs locally, so it needs no key and costs nothing, but is slow on a CPU."""

    name = "faster-whisper"

    def __init__(self, model_name):
        self.model_name = model_name
        self._model = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                log.info("loading whisper model %s (first run downloads it)", self.model_name)
                self._model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
        return self._model

    def transcribe(self, path, language):
        try:
            model = self._load()
        except OSError as exc:  # model download failed: the network may come back
            raise TransientError(f"transcribe: could not load model ({type(exc).__name__})") from exc
        segments = []
        for channel, audio in enumerate(read_channels(path)):
            result, _info = model.transcribe(audio, language=language, vad_filter=True,
                                             condition_on_previous_text=False)
            segments += [(channel, s.start, s.text) for s in result]
        return TranscriptResult(merge_channels(segments), self.name, self.model_name)


class ElevenLabsProvider:
    name = "elevenlabs"

    def __init__(self, api_key):
        self._api_key = api_key

    def transcribe(self, path, language):
        try:
            with path.open("rb") as audio:
                response = requests.post(
                    ELEVENLABS_URL,
                    headers={"xi-api-key": self._api_key},
                    data={"model_id": ELEVENLABS_MODEL, "language_code": language, "use_multi_channel": "true",
                          "diarize": "false", "tag_audio_events": "false", "timestamps_granularity": "word"},
                    files={"file": (path.name, audio, "audio/wav")},
                    timeout=(10, 600),
                )
        except requests.RequestException as exc:
            raise TransientError(f"transcribe: elevenlabs unreachable ({type(exc).__name__})") from exc
        return self._parse(response)

    def _parse(self, response):
        # Never store the response body in an error: it may echo transcript content.
        status = response.status_code
        if status in (401, 403):
            raise TransientError(f"transcribe: elevenlabs rejected the API key ({status})")
        if status == 429 or status >= 500:
            retry_after = response.headers.get("Retry-After")
            raise TransientError(f"transcribe: elevenlabs returned {status}",
                                 retry_after=float(retry_after) if retry_after else None)
        if status != 200:
            raise PermanentError(f"transcribe: elevenlabs refused the audio ({status})")
        return TranscriptResult(self._text_from(response.json()), self.name, ELEVENLABS_MODEL)

    @staticmethod
    def _text_from(payload):
        channels = payload.get("transcripts") or [payload]
        segments = []
        for fallback, transcript in enumerate(channels):
            channel = transcript.get("channel_index", fallback) or fallback
            for word in transcript.get("words", []):
                if word.get("type", "word") == "word":
                    segments.append((channel, word.get("start", 0), word["text"]))
        return merge_channels(segments) or payload.get("text", "")


def build_provider(settings):
    import os

    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    choice = settings.stt_provider
    if choice == "elevenlabs" or (choice == "auto" and key):
        # A missing key on an explicit choice is not fatal: recordings fail with a
        # reason and can be reprocessed once the key is fixed.
        return ElevenLabsProvider(key)
    if choice in ("auto", "whisper"):
        return WhisperProvider(settings.whisper_model)
    raise ValueError(f"unknown STT_PROVIDER: {choice}")
