"""Voice Engine of MAD 3.0 (Bloque F): speech to text (faster-whisper, with its bundled Silero VAD so
silence is never transcribed) and text to speech (Piper), on the own server.

- Optional: the `voice` extra (`uv sync --extra voice`) and `MAD_VOICE_ENABLED=true`. Without them the
  routes answer 503 and MAD keeps working by text.
- Audio lives only in memory for the request: it is never written to disk, logged or kept. Transcripts
  are returned to the caller; they become a run only when the caller asks (`?run=true`).
- One voice job at a time per process (`MAD_VOICE_CONCURRENCY`), on CPU by default, so a burst of
  dictations cannot take the GPU from the language models; the models load on first use.
"""

from __future__ import annotations

import asyncio
import io
import threading
import time
import wave
from typing import Any

from .config import Settings


class VoiceUnavailable(Exception):
    pass


class VoiceError(Exception):
    pass


class VoiceEngine:
    def __init__(self, settings: Settings):
        self.s = settings
        self._whisper: Any = None
        self._piper: Any = None
        self._lock = threading.Lock()
        self._slots = asyncio.Semaphore(max(1, settings.voice_concurrency))

    @property
    def enabled(self) -> bool:
        return self.s.voice_enabled

    def status(self) -> dict[str, Any]:
        try:
            import faster_whisper  # noqa: F401
            import piper  # noqa: F401

            installed = True
        except ImportError:
            installed = False
        return {
            "enabled": self.enabled,
            "installed": installed,
            "stt": {
                "model": self.s.whisper_model,
                "device": self.s.whisper_device,
                "loaded": self._whisper is not None,
            },
            "tts": {"voice": bool(self.s.piper_voice), "loaded": self._piper is not None},
            "storesAudio": False,
        }

    def _stt(self) -> Any:
        if not self.enabled:
            raise VoiceUnavailable("voice is turned off (MAD_VOICE_ENABLED)")
        with self._lock:
            if self._whisper is None:
                try:
                    from faster_whisper import WhisperModel
                except ImportError as e:
                    raise VoiceUnavailable("the voice extra is not installed") from e
                self._whisper = WhisperModel(
                    self.s.whisper_model,
                    device=self.s.whisper_device,
                    compute_type=self.s.whisper_compute,
                    download_root=self.s.whisper_dir,
                )
            return self._whisper

    def _tts(self) -> Any:
        if not self.enabled:
            raise VoiceUnavailable("voice is turned off (MAD_VOICE_ENABLED)")
        if not self.s.piper_voice:
            raise VoiceUnavailable("no Piper voice configured (MAD_PIPER_VOICE)")
        with self._lock:
            if self._piper is None:
                try:
                    from piper import PiperVoice
                except ImportError as e:
                    raise VoiceUnavailable("the voice extra is not installed") from e
                self._piper = PiperVoice.load(self.s.piper_voice)
            return self._piper

    def _transcribe(self, audio: bytes, language: str | None) -> dict[str, Any]:
        model = self._stt()
        started = time.monotonic()
        try:
            segments, info = model.transcribe(
                io.BytesIO(audio),
                language=language,
                vad_filter=True,
                beam_size=5,
                condition_on_previous_text=False,
            )
            parts = [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()} for s in segments]
        except Exception as e:  # undecodable or empty audio
            raise VoiceError(f"the audio could not be transcribed ({type(e).__name__})") from e
        if info.duration > self.s.voice_max_seconds:
            raise VoiceError(f"audio longer than {self.s.voice_max_seconds} s")
        return {
            "text": " ".join(p["text"] for p in parts if p["text"]).strip(),
            "language": info.language,
            "languageProbability": round(info.language_probability, 3),
            "durationS": round(info.duration, 2),
            "speechS": round(sum(p["end"] - p["start"] for p in parts), 2),
            "segments": parts,
            "seconds": round(time.monotonic() - started, 2),
        }

    def _speak(self, text: str) -> bytes:
        voice = self._tts()
        out = io.BytesIO()
        with wave.open(out, "wb") as wav:
            voice.synthesize_wav(text, wav)
        return out.getvalue()

    async def transcribe(self, audio: bytes, language: str | None = "es") -> dict[str, Any]:
        if len(audio) > self.s.voice_max_bytes:
            raise VoiceError(f"audio larger than {self.s.voice_max_bytes} bytes")
        if not audio:
            raise VoiceError("empty audio")
        async with self._slots:
            return await asyncio.to_thread(self._transcribe, audio, language)

    async def speak(self, text: str) -> bytes:
        async with self._slots:
            return await asyncio.to_thread(self._speak, text)
