"""Optional speech. ZONOS3-Mini is the default engine, with Phonon as its backup."""

from __future__ import annotations

import base64
import http.client
import io
import json
import re
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

DEFAULT_ENGINE = "zonos3"
DEFAULT_VOICE = "Rupert"
ZONOS_VOICES = {"rupert": "Rupert_en-British_M_1"}
BACKUP_VOICE = "Hugh"
MIN_SPEED = 1.0  # seconds of audio made per second of work
COOLDOWN = 15 * 60  # how long to stay on the backup after a fallback
MAX_SPEECH = 3000
CHUNK_CHARS = 280
PART_CHARS = 120  # the page plays one part while the next is made, so sound starts early
MAX_AUDIO = 60 * 1024 * 1024
MAX_CLONE = 20 * 1024 * 1024
REPO_ROOT = Path(__file__).resolve().parent.parent


class VoiceError(RuntimeError):
    pass


class VoiceTooSlow(VoiceError):
    pass


class VoiceEngine(Protocol):
    """Anything that turns text into audio. Swap this to change engines."""

    name: str
    content_type: str

    def speak(self, text: str) -> bytes: ...


def speakable(text: str) -> str:
    text = re.sub(r"[*_#`>•]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > MAX_SPEECH:
        cut = text[:MAX_SPEECH]
        end = cut.rfind(". ")
        text = cut[: end + 1] if end > MAX_SPEECH // 2 else cut
    if not text:
        raise VoiceError("There is nothing to read aloud.")
    return text


def chunks(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Split text at sentence ends so each piece stays within the model's limit."""
    pieces: list[str] = []
    current = ""
    for sentence in re.split(r"(?<=[.!?;:])\s+", text):
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            if current:
                pieces.append(current)
                current = ""
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if current and len(current) + 1 + len(sentence) > limit:
            pieces.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        pieces.append(current)
    return pieces


def parts(text: str) -> list[str]:
    return chunks(speakable(text), PART_CHARS)


def to_wav(pcm: bytes, rate: int) -> bytes:
    if len(pcm) < 2:
        raise VoiceError("The voice engine returned no audio.")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm[: len(pcm) - len(pcm) % 2])
    return buf.getvalue()


def wav_seconds(data: bytes) -> float:
    with wave.open(io.BytesIO(data)) as audio:
        return audio.getnframes() / audio.getframerate()


def load_clone(path: str | Path) -> bytes:
    """Read a consented reference clip for a cloned ZONOS3 voice.

    The clip must live outside this repository, and a consent note named
    <clip>.consent must sit beside it.
    """
    clip = Path(path).expanduser().resolve()
    if (REPO_ROOT / ".git").exists() and clip.is_relative_to(REPO_ROOT):
        raise ValueError("SEBASTIAN_VOICE_CLONE must be outside the code checkout")
    if clip.suffix.lower() not in (".wav", ".mp3") or not clip.is_file():
        raise ValueError("SEBASTIAN_VOICE_CLONE must be a .wav or .mp3 file")
    consent = clip.with_name(clip.name + ".consent")
    if not consent.is_file() or not consent.read_text(errors="replace").strip():
        raise ValueError(f"A cloned voice needs a consent note at {consent}")
    if clip.stat().st_size > MAX_CLONE:
        raise ValueError("SEBASTIAN_VOICE_CLONE is too large")
    return clip.read_bytes()


class ZonosVoice:
    """ZONOS3-Mini served by llama-server on the same machine."""

    content_type = "audio/wav"

    def __init__(self, url: str, name: str = DEFAULT_VOICE, clone: bytes | None = None,
                 key: str = "", timeout: float = 20):
        parts = urlsplit(url)
        if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("SEBASTIAN_VOICE_URL must be a local http address on this machine")
        self.host = parts.hostname
        self.port = parts.port or 80
        self.key = key
        self.timeout = timeout
        self.min_speed = 0.0
        self._lock = threading.Lock()
        if clone is not None:
            self.name = "cloned voice"
            self._speaker = {"speaker_ref_b64": base64.b64encode(clone).decode()}
        else:
            voice = ZONOS_VOICES.get(name.lower())
            if voice is None:
                raise ValueError(f"Unknown ZONOS3 voice {name!r}. Available: {DEFAULT_VOICE}")
            self.name = DEFAULT_VOICE
            self._speaker = {"voice": voice}

    def _piece(self, text: str) -> tuple[bytes, int]:
        body = json.dumps({"input": text, "lang": "en", "response_format": "pcm16", "stream": True,
                           **self._speaker})
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        response = None
        started = time.monotonic()
        try:
            conn.request("POST", "/tts", body, headers)
            response = conn.getresponse()
            if response.status != 200:
                raise VoiceError("ZONOS3 could not read that aloud.")
            match = re.search(r"rate=(\d+)", response.getheader("Content-Type", ""))
            if not match:
                raise VoiceError("ZONOS3 returned an unexpected audio format.")
            rate = int(match.group(1))
            pcm = bytearray()
            first = None
            first_len = 0
            while True:
                block = response.read1(65536)
                if not block:
                    break
                now = time.monotonic()
                if first is None:
                    first, first_len = now, len(block)
                pcm += block
                if len(pcm) > MAX_AUDIO:
                    raise VoiceError("That passage is too long to read aloud.")
                elapsed = now - first
                if self.min_speed and elapsed >= 3:
                    speed = (len(pcm) - first_len) / 2 / rate / elapsed
                    if speed < self.min_speed:
                        raise VoiceTooSlow(f"ZONOS3 is running at {speed:.2f}x real time.")
                if now - started > 120:
                    raise VoiceTooSlow("ZONOS3 took too long.")
            return bytes(pcm), rate
        except TimeoutError:
            raise VoiceTooSlow("ZONOS3 stopped responding.") from None
        except (OSError, http.client.HTTPException):
            raise VoiceError("ZONOS3 is unavailable just now.") from None
        finally:
            # Closing the connection cancels any generation still running.
            if response is not None:
                response.close()
            conn.close()

    def speak(self, text: str) -> bytes:
        text = speakable(text)
        with self._lock:
            audio = bytearray()
            rate = 44100
            for piece in chunks(text):
                pcm, rate = self._piece(piece)
                if not pcm:
                    raise VoiceError("ZONOS3 returned no audio.")
                audio += pcm
                if len(audio) > MAX_AUDIO:
                    raise VoiceError("That passage is too long to read aloud.")
            return to_wav(bytes(audio), rate)


class PhononVoice:
    """Phonon 31m, run inside Sebastian from a local model folder."""

    content_type = "audio/wav"

    def __init__(self, folder: str | Path, name: str = BACKUP_VOICE, loader=None):
        self.folder = Path(folder)
        self.name = name
        self._loader = loader or self._load
        self._tts = None
        self._lock = threading.Lock()

    def _load(self):
        import ptts

        if not (self.folder / "config.json").is_file():
            raise VoiceError("The Phonon model files are missing.")
        ptts.set_num_threads(2)
        tts = ptts.TTS(str(self.folder), device="cpu", quant="q8_0", lang="en")
        if self.name not in tts.voices:
            raise VoiceError(f"The Phonon voice {self.name} is missing.")
        return tts

    def speak(self, text: str) -> bytes:
        text = speakable(text)
        with self._lock:
            try:
                if self._tts is None:
                    self._tts = self._loader()
                samples = self._tts.synth(text, voice=self.name)
                pcm = (samples.clip(-1.0, 1.0) * 32767).astype("<i2").tobytes()
                return to_wav(pcm, self._tts.sample_rate)
            except VoiceError:
                raise
            except Exception:  # noqa: BLE001
                raise VoiceError("Phonon could not read that aloud.") from None


class FallbackVoice:
    """Use the main voice, and switch to the backup when it is slow or fails."""

    def __init__(self, primary: VoiceEngine, backup: VoiceEngine, min_speed: float = MIN_SPEED,
                 cooldown: float = COOLDOWN, clock: Callable[[], float] = time.monotonic,
                 on_fallback: Callable[[str], None] | None = None):
        self.primary = primary
        self.backup = backup
        self.min_speed = min_speed
        self.cooldown = cooldown
        self.clock = clock
        self.on_fallback = on_fallback
        self.content_type = primary.content_type
        self.last_used = primary.name
        self._resume_at = 0.0
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self.primary.name

    def speak(self, text: str) -> bytes:
        return self._speak(text, use_primary=self.clock() >= self._resume_at, min_speed=self.min_speed)

    def carry_on(self, text: str) -> bytes:
        """Speak a later part of a passage in the voice that began it, unless that voice fails."""
        return self._speak(text, use_primary=self.last_used == self.primary.name, min_speed=0.0)

    def _speak(self, text: str, use_primary: bool, min_speed: float) -> bytes:
        text = speakable(text)
        with self._lock:
            if use_primary:
                if hasattr(self.primary, "min_speed"):
                    self.primary.min_speed = min_speed
                started = self.clock()
                try:
                    audio = self.primary.speak(text)
                    elapsed = self.clock() - started
                    if elapsed >= 3 and wav_seconds(audio) / elapsed < min_speed:
                        raise VoiceTooSlow("too slow")
                    self.last_used = self.primary.name
                    self.content_type = self.primary.content_type
                    return audio
                except Exception as exc:  # noqa: BLE001
                    reason = "slow" if isinstance(exc, VoiceTooSlow) else "failed"
                    self._resume_at = self.clock() + self.cooldown
                    if self.on_fallback:
                        self.on_fallback(reason)
            try:
                audio = self.backup.speak(text)
            except Exception:  # noqa: BLE001
                self._resume_at = 0.0
                raise VoiceError("My voice is unavailable just now.") from None
            self.last_used = self.backup.name
            self.content_type = self.backup.content_type
            return audio


def _phonon(config, name: str = BACKUP_VOICE) -> PhononVoice:
    return PhononVoice(Path(config.voice_dir) / "phonon", name)


def _zonos(config) -> FallbackVoice:
    clone = load_clone(config.voice_clone) if config.voice_clone else None
    primary = ZonosVoice(config.voice_url, config.voice_name or DEFAULT_VOICE, clone=clone,
                         key=config.voice_key)
    return FallbackVoice(primary, _phonon(config), min_speed=config.voice_min_speed)


# Register another engine here to replace the defaults.
ENGINES: dict[str, Callable[..., VoiceEngine]] = {
    "zonos3": _zonos,
    "phonon": lambda config: _phonon(config, config.voice_name or BACKUP_VOICE),
}


def build_voice(config) -> VoiceEngine | None:
    if not config.voice_engine:
        return None
    factory = ENGINES.get(config.voice_engine)
    if factory is None:
        raise ValueError(f"Unknown voice engine {config.voice_engine!r}. Available: {', '.join(ENGINES)}")
    return factory(config)
