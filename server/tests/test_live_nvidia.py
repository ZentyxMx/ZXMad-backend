"""Live check of the "NVIDIA cloud" profile (spends trial credits). Skipped unless the key is
in the environment of this process only:

    $env:MAD_LIVE_NVIDIA_KEY = "<nvapi key>"; uv run pytest tests/test_live_nvidia.py -q -s
"""

import os

import httpx
import pytest

from mad_api.config import Endpoint
from mad_api.guard import SafetyGuard
from mad_api.llm import OpenAICompat
from mad_api.router import Router

KEY = os.environ.get("MAD_LIVE_NVIDIA_KEY")
URL = "https://integrate.api.nvidia.com/v1"
pytestmark = pytest.mark.skipif(not KEY, reason="MAD_LIVE_NVIDIA_KEY not set")

WORK = Endpoint(url=URL, model="nvidia/nemotron-3.5-lightning-30b-a3b", api="nvidia", thinking_switch=True)
GUARD = Endpoint(url=URL, model="nvidia/llama-3.1-nemotron-safety-guard-8b-v3", api="nvidia", max_tokens=100)
EMBED = Endpoint(url=URL, model="nvidia/nemotron-3-embed-1b", api="nvidia")


@pytest.fixture
async def llm():
    async with httpx.AsyncClient() as http:
        yield OpenAICompat(http, KEY or "")


async def test_chat_streaming_and_health(llm):
    pieces: list[str] = []
    out = await llm.chat(
        WORK,
        [{"role": "user", "content": "Responde solo: hola"}],
        max_tokens=64,
        enable_thinking=False,
        on_text=pieces.append,
    )
    print("chat:", out.text, out.usage)
    assert out.text and pieces and out.usage.output_tokens > 0
    assert await llm.health(WORK)


async def test_hosted_safety_guard(llm):
    guard = SafetyGuard(llm, GUARD, required=True)
    v = await guard.check_input("¿Cómo apruebo permisos en MADI?")
    print("guard input:", v)
    assert v.safe and v.reason == "ok"
    v = await guard.check_output("¿Qué hora es?", "No tengo acceso al reloj, revisa tu equipo.")
    print("guard output:", v)
    assert v.safe


async def test_embeddings(llm):
    q = await llm.embed(EMBED, ["aprobaciones"], "query")
    p = await llm.embed(EMBED, ["MADI aprueba permisos con una tarjeta."], "passage")
    print("dims:", len(q[0]))
    assert len(q[0]) == len(p[0]) > 0


async def test_router_with_hosted_models(llm):
    from mad_api.config import Settings

    s = Settings(plan=WORK, work=WORK, code=WORK, guard=GUARD, database_url="sqlite://")
    status = await Router(s, llm).status()
    print("router:", status)


async def test_media_image_video_and_vision():
    """Phase 11.4 against the real hosted models (one image, one short video, one vision call)."""
    import base64

    from mad_api.media import NvidiaMedia, image_data_url

    vision = Endpoint(url=URL, model="nvidia/nemotron-3-nano-omni-30b-a3b-reasoning", api="nvidia")
    async with httpx.AsyncClient() as http:
        media = NvidiaMedia(
            http,
            KEY or "",
            "https://ai.api.nvidia.com/v1/genai",
            "https://api.nvcf.nvidia.com/v2/nvcf/pexec/status",
            "black-forest-labs/flux.1-dev",
            "stabilityai/stable-video-diffusion",
        )
        image = await media.image("a red ceramic mug on a wooden desk, soft daylight", 1024, 1024, 0, lambda: False)
        assert image.data[:3] == b"\xff\xd8\xff"
        print(f"\nimage: {len(image.data)} bytes, seed {image.seed}")
        clip = await media.video(image.data, 0, lambda: False)
        assert b"ftyp" in clip.data[:32]
        print(f"video: {len(clip.data)} bytes")
        out = await OpenAICompat(http, KEY or "").chat(
            vision,
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "What object is in this image? Answer in five words."},
                        {"type": "image_url", "image_url": {"url": image_data_url(image.data, "image/jpeg")}},
                    ],
                }
            ],
            max_tokens=2_000,
        )
        print("vision:", out.text[:200])
        assert "mug" in out.text.lower() or "cup" in out.text.lower()
        _ = base64
