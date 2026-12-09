"""Local dictation: audio goes only to this server, and nothing is saved."""

import io
import math
import struct
import wave

import pytest

from backend.core.config import get_settings
from backend.services import voice


def _wav(seconds: float = 0.5, rate: int = 8000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(rate)
        frames = (int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(seconds * rate)))
        file.writeframes(b"".join(struct.pack("<h", f) for f in frames))
    return buffer.getvalue()


def test_status_reports_whether_local_dictation_is_set_up(client, monkeypatch):
    monkeypatch.setattr(voice, "available", lambda: False)
    assert client.get("/api/v1/voice/status").json() == {"local_dictation": False}
    monkeypatch.setattr(voice, "available", lambda: True)
    assert client.get("/api/v1/voice/status").json() == {"local_dictation": True}


def test_no_model_folder_means_unavailable_not_a_download(monkeypatch):
    monkeypatch.setattr(get_settings(), "whisper_model_dir", "does/not/exist")
    assert voice.available() is False
    monkeypatch.setattr(get_settings(), "whisper_model_dir", "")
    assert voice.available() is False


def test_transcribe_refuses_when_not_set_up(client, monkeypatch):
    monkeypatch.setattr(voice, "available", lambda: False)
    response = client.post("/api/v1/voice/transcribe", content=b"audio", headers={"Content-Type": "audio/webm"})
    assert response.status_code == 503


def test_transcribe_returns_text_and_passes_the_language(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(voice, "available", lambda: True)

    def fake(audio, language):
        seen.update(audio=audio, language=language)
        return "call the doctor"

    monkeypatch.setattr(voice, "transcribe", fake)
    response = client.post("/api/v1/voice/transcribe?language=en-IN", content=b"abc",
                           headers={"Content-Type": "audio/webm"})
    assert response.json() == {"text": "call the doctor"}
    assert seen == {"audio": b"abc", "language": "en"}


def test_empty_too_long_and_unreadable_audio_are_rejected(client, monkeypatch):
    monkeypatch.setattr(voice, "available", lambda: True)
    monkeypatch.setattr(voice, "MAX_AUDIO_BYTES", 10)

    def broken(_audio, _language):
        raise ValueError("bad container")

    monkeypatch.setattr(voice, "transcribe", broken)
    post = lambda body: client.post("/api/v1/voice/transcribe", content=body)
    assert post(b"").status_code == 400
    assert post(b"x" * 11).status_code == 413
    assert post(b"x" * 5).status_code == 400


def test_decode_gives_16k_mono_samples():
    pytest.importorskip("av")
    samples = voice.decode(_wav(0.5, 8000))
    assert samples.dtype.name == "float32"
    assert abs(len(samples) - 8000) < 400  # 0.5 s at 16 kHz
    assert 0.1 < float(abs(samples).max()) <= 1.0


@pytest.mark.skipif(not voice.available(), reason="local speech model not installed")
def test_real_model_hears_no_words_in_a_tone():
    assert voice.transcribe(_wav(1.0, 16000), "en") == ""
