"""MAD 3.0 Bloque F: the Voice Engine routes (a stub engine) and, when the models are on this machine,
a real round trip: Piper speaks an instruction, faster-whisper (Silero VAD) hears it back.

    $env:MAD_LIVE_VOICE_DIR = "<folder with whisper-small/ and piper/es/es_MX/claude/high/>"
    uv run pytest tests/test_voice.py -q
"""

import asyncio
import io
import os
import time
import wave

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient

from mad_api.config import Endpoint, Settings
from mad_api.main import build_services, create_app
from mad_api.voice import VoiceEngine, VoiceError

from .conftest import POOL, FakeRunner, Pool

LIVE = os.environ.get("MAD_LIVE_VOICE_DIR")


class StubVoice:
    enabled = True

    def __init__(self, text: str):
        self.text = text
        self.heard: list[bytes] = []

    def status(self):
        return {"enabled": True, "installed": True, "storesAudio": False}

    async def transcribe(self, audio, language="es"):
        if len(audio) > 1000:
            raise VoiceError("audio larger than 1000 bytes")
        self.heard.append(audio)
        return {
            "text": self.text,
            "language": language,
            "durationS": 1.0,
            "speechS": 0.8 if self.text else 0,
            "segments": [],
        }

    async def speak(self, text):
        return b"RIFF....WAVE" + text.encode()


@pytest.fixture
def api(tmp_path):
    pool = Pool()
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'v.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        work=Endpoint(url=POOL, model="mad-work"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
    )
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(pool.handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        _, ana = svc.store.create_employee(dept.id, "Ana")
        yield c, svc, {"Authorization": f"Bearer {ana}"}


def test_voice_is_off_by_default_and_says_so(api):
    c, _, h = api
    assert c.get("/v1/voice", headers=h).json()["enabled"] is False
    assert c.post("/v1/voice/transcribe", content=b"RIFF", headers=h).status_code == 503
    assert c.post("/v1/voice/speak", json={"text": "hola"}, headers=h).status_code == 503
    assert c.post("/v1/voice/transcribe", content=b"RIFF").status_code == 401


def test_a_dictation_becomes_a_brain_run_only_when_asked(api):
    c, svc, h = api
    svc.voice = StubVoice("¿Qué es una API REST?")
    only = c.post("/v1/voice/transcribe", content=b"RIFF-audio", headers=h).json()
    assert only["transcript"]["text"] == "¿Qué es una API REST?" and "run" not in only
    ran = c.post("/v1/voice/transcribe?run=true", content=b"RIFF-audio", headers=h).json()
    assert ran["run"]["intent"]["category"] == "general_question" and ran["run"]["modelRole"] == "work"
    goal = c.get(f"/v1/goals/{ran['run']['runId']}", headers=h).json()
    assert goal["origin"] == "voice"
    assert c.post("/v1/voice/transcribe?run=true", content=b"x" * 2000, headers=h).status_code == 422
    svc.voice = StubVoice("")
    assert c.post("/v1/voice/transcribe?run=true", content=b"RIFF", headers=h).status_code == 422  # no speech
    svc.voice = StubVoice("x")
    spoken = c.post("/v1/voice/speak", json={"text": "Listo."}, headers=h)
    assert spoken.status_code == 200 and spoken.headers["content-type"] == "audio/wav"
    assert c.post("/v1/voice/speak", json={"text": "x" * 3000}, headers=h).status_code == 422


async def test_the_engine_refuses_when_off_and_bounds_audio():
    off = VoiceEngine(Settings(voice_enabled=False))
    assert off.status()["storesAudio"] is False
    with pytest.raises(VoiceError):
        await VoiceEngine(Settings(voice_enabled=True, voice_max_bytes=1_000)).transcribe(b"x" * 2_000)
    with pytest.raises(VoiceError):
        await VoiceEngine(Settings(voice_enabled=True)).transcribe(b"")


@pytest.mark.skipif(not LIVE, reason="MAD_LIVE_VOICE_DIR not set (real Whisper and Piper models)")
async def test_live_round_trip_with_real_models():
    voice = VoiceEngine(
        Settings(
            voice_enabled=True,
            whisper_model=f"{LIVE}/whisper-small",
            piper_voice=f"{LIVE}/piper/es/es_MX/claude/high/es_MX-claude-high.onnx",
        )
    )
    started = time.monotonic()
    wav = await voice.speak("Crea una tarea para revisar el contrato de Grupo Andino antes del viernes.")
    heard = await voice.transcribe(wav, "es")
    assert heard["language"] == "es"
    text = heard["text"].lower()
    assert all(word in text for word in ("tarea", "contrato", "andino", "viernes")), text
    silence = io.BytesIO()
    with wave.open(silence, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16_000)
        w.writeframes(bytes(32_000 * 3))
    quiet = await voice.transcribe(silence.getvalue(), "es")
    assert quiet["text"] == "" and quiet["speechS"] == 0  # Silero VAD: silence is never transcribed
    print(f"live voice round trip: {time.monotonic() - started:.1f} s -> {heard['text']!r}")
    await asyncio.sleep(0)
