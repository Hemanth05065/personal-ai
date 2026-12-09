"""Local speech-to-text with faster-whisper. Audio never leaves this computer.

faster-whisper is optional (``pip install faster-whisper``) and the model folder is
downloaded once, by hand (see readme). Only a local folder is ever loaded, so a
missing model is reported instead of being fetched.
"""

import io
import threading
from pathlib import Path

from backend.core.config import get_settings

MAX_AUDIO_BYTES = 15_000_000  # about 15 minutes of browser Opus audio

_lock = threading.Lock()
_model = None


class VoiceUnavailable(RuntimeError):
    pass


def _model_dir() -> Path | None:
    configured = get_settings().whisper_model_dir
    if not configured:
        return None
    path = Path(configured)
    return path if (path / "model.bin").exists() else None


def available() -> bool:
    if _model_dir() is None:
        return False
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def _load():
    global _model
    with _lock:
        if _model is None:
            directory = _model_dir()
            if directory is None:
                raise VoiceUnavailable("The local speech model isn't installed.")
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise VoiceUnavailable("faster-whisper isn't installed.") from exc
            _model = WhisperModel(str(directory), device="cpu", compute_type="int8", local_files_only=True)
        return _model


def decode(audio: bytes, rate: int = 16_000):
    """Recorded audio (webm/ogg/wav, as browsers record it) to mono float32 at 16 kHz.

    Done here because faster-whisper's own decoder passes an option newer PyAV removed.
    """
    import av
    import numpy as np

    resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
    chunks = []
    with av.open(io.BytesIO(audio), mode="r") as container:
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def transcribe(audio: bytes, language: str | None = None) -> str:
    """Turn recorded audio (any format the browser records: webm/ogg/wav) into text."""
    model = _load()
    samples = decode(audio)
    if not samples.size:
        return ""
    segments, _info = model.transcribe(samples, language=language or None,
                                       beam_size=1, vad_filter=True)
    return " ".join(segment.text.strip() for segment in segments).strip()
