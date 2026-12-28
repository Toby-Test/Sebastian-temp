"""Optional speech recognition. Audio is transcribed on this machine."""

from __future__ import annotations

import io
import json
import wave
from pathlib import Path
from typing import Protocol

TARGET_RATE = 16000
MAX_SECONDS = 30


class ListenError(RuntimeError):
    pass


class Listener(Protocol):
    name: str

    def transcribe(self, wav: bytes) -> str: ...


def pcm16_mono_16k(data: bytes) -> bytes:
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ListenError("Please send a WAV recording.")
    try:
        with wave.open(io.BytesIO(data)) as audio:
            channels = audio.getnchannels()
            width = audio.getsampwidth()
            rate = audio.getframerate()
            frames = audio.getnframes()
            raw = audio.readframes(frames)
    except wave.Error as exc:
        raise ListenError("I could not read that recording.") from exc
    if width != 2 or channels not in (1, 2) or rate < 8000 or frames <= 0:
        raise ListenError("Please send a short mono or stereo WAV recording.")
    if frames / rate > MAX_SECONDS:
        raise ListenError("Please keep spoken messages under 30 seconds.")
    samples = memoryview(raw).cast("h")
    if channels == 2:
        samples = [((samples[i] + samples[i + 1]) // 2) for i in range(0, len(samples) - 1, 2)]
    else:
        samples = list(samples)
    if rate != TARGET_RATE:
        ratio = rate / TARGET_RATE
        length = max(1, int(len(samples) / ratio))
        samples = [samples[min(len(samples) - 1, int(i * ratio))] for i in range(length)]
    return b"".join(int(sample).to_bytes(2, "little", signed=True) for sample in samples)


class MockListener:
    name = "mock"

    def __init__(self, text: str = "Good morning"):
        self.text = text

    def transcribe(self, wav: bytes) -> str:
        pcm16_mono_16k(wav)
        text = self.text.strip()
        if not text:
            raise ListenError("I could not make out any speech.")
        return text


class VoskListener:
    name = "vosk"

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self._model = None

    def _load(self):
        if self._model is None:
            if not (self.folder / "am").is_dir() and not (self.folder / "conf").is_dir():
                raise ListenError("Speech recognition is not switched on.")
            try:
                from vosk import Model, SetLogLevel
            except ImportError as exc:
                raise ListenError("Speech recognition is not switched on.") from exc
            SetLogLevel(-1)
            self._model = Model(str(self.folder))
        return self._model

    def transcribe(self, wav: bytes) -> str:
        from vosk import KaldiRecognizer

        pcm = pcm16_mono_16k(wav)
        recognizer = KaldiRecognizer(self._load(), TARGET_RATE)
        recognizer.AcceptWaveform(pcm)
        result = json.loads(recognizer.FinalResult())
        text = str(result.get("text") or "").strip()
        if not text:
            raise ListenError("I could not make out any speech.")
        return text


def build_listener(config) -> Listener | None:
    engine = getattr(config, "listen_engine", "")
    if not engine:
        return None
    if engine == "mock":
        return MockListener()
    if engine == "vosk":
        return VoskListener(config.listen_dir)
    raise ValueError(f"Unknown speech engine {engine!r}. Available: vosk")
