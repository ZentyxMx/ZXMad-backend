"""Phase 11.4: documents (PDF, DOCX), image attachments, image and video generation on NVIDIA's
hosted API (scripted here with its real request/response shapes) and the vision agent."""

import asyncio
import base64
import io
import json
import zipfile

import httpx
import pytest
from PIL import Image

from mad_api import documents
from mad_api.agents import AgentRun
from mad_api.media import NvidiaMedia, video_input
from mad_api.models import Attachment, Usage

from .conftest import wait_done
from .test_brain import setup_people

GENAI = "https://ai.api.nvidia.com/v1/genai"
STATUS = "https://api.nvcf.nvidia.com/v2/nvcf/pexec/status"


def jpeg(color=(200, 30, 30), size=(1024, 1024)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "JPEG")
    return buf.getvalue()


def png(size=(64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (10, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def pdf(text: str) -> bytes:
    """A minimal one-page PDF with a text layer."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def docx(paragraphs: list[tuple[str, str | None]]) -> bytes:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(
        f"<w:p>{f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ''}<w:r><w:t>{text}</w:t></w:r></w:p>"
        for text, style in paragraphs
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", f'<w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>')
    return buf.getvalue()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


# ---- documents ---------------------------------------------------------------------------------


def test_documents_become_text_and_images_stay_images():
    d = documents.decode(b64(pdf("Politica de viajes: maximo 3 noches")))
    assert d.kind == "text" and "Politica de viajes" in d.text and "Página 1" in d.text
    x = documents.decode(b64(docx([("Vacaciones", "Heading1"), ("Hay 12 dias al año.", None)])))
    assert x.text == "# Vacaciones\n\nHay 12 dias al año."
    img = documents.decode("data:image/png;base64," + b64(png()))
    assert img.kind == "image" and img.mime_type == "image/png"
    # The content decides, not the declared type or name.
    with pytest.raises(documents.DocumentError, match="unsupported"):
        documents.decode(b64(b"MZ\x90\x00 not really a pdf"), "application/pdf")
    with pytest.raises(documents.DocumentError, match="base64"):
        documents.decode("%%%")
    assert documents.decode(b64(b"hola"), "text/plain").text == "hola"


def test_video_input_fits_the_inline_limit():
    url = video_input(jpeg(size=(1344, 1344)))
    raw = base64.b64decode(url.split(",", 1)[1])
    assert url.startswith("data:image/jpeg;base64,") and len(raw) <= 190_000
    assert Image.open(io.BytesIO(raw)).size == (1024, 576)


# ---- NVIDIA media, scripted --------------------------------------------------------------------


class Nvidia:
    """NVIDIA's hosted media API with its documented shapes (FLUX, SVD with NVCF 202 polling)."""

    def __init__(self, inner):
        self.inner = inner
        self.calls: list[tuple[str, dict]] = []
        self.polls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(GENAI):
            body = json.loads(request.content)
            self.calls.append((url, body))
            if url.endswith("/black-forest-labs/flux.1-dev"):
                assert body["mode"] == "base" and body["samples"] == 1 and body["width"] in (768, 1024, 1344)
                reason = "CONTENT_FILTERED" if "FILTER_ME" in body["prompt"] else "SUCCESS"
                return httpx.Response(
                    200, json={"artifacts": [{"base64": b64(jpeg()), "finishReason": reason, "seed": 42}]}
                )
            if url.endswith("/stabilityai/stable-video-diffusion"):
                assert body["image"].startswith("data:image/jpeg;base64,") and body["motion_bucket_id"] == 127
                return httpx.Response(202, headers={"NVCF-REQID": "req-1"})
        if url.startswith(STATUS):
            self.polls += 1
            if self.polls < 2:
                return httpx.Response(202, headers={"NVCF-REQID": "req-1"})
            return httpx.Response(
                200, json={"video": b64(b"\x00\x00\x00\x18ftypmp42fake"), "finish_reason": "SUCCESS", "seed": 7}
            )
        if request.method == "POST" and json.loads(request.content).get("model") == "mad-vision":
            msg = json.loads(request.content)["messages"][0]["content"]
            self.calls.append(("vision", {"content": msg}))
            assert msg[1]["image_url"]["url"].startswith("data:image/")
            return httpx.Response(
                200,
                json={
                    "model": "mad-vision",
                    "choices": [{"message": {"content": "Un rectángulo azul, sin texto."}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 900, "completion_tokens": 12},
                },
            )
        if request.method == "GET" and url.endswith("/models"):
            return httpx.Response(
                200, json={"data": [{"id": m} for m in ("mad-plan", "mad-work", "mad-code", "mad-guard", "mad-vision")]}
            )
        return self.inner(request)


class MediaRunner:
    """Stands in for CrewAI: media agents call their tools; the rest is the usual fake."""

    def __init__(self, inner, script):
        self.inner = inner
        self.script = script  # agent id -> list of (tool, args)
        self.outputs: dict[str, list[str]] = {}

    async def run(self, spec, prompt, endpoint, tools, max_rounds, timeout_s):
        if spec.id not in self.script:
            return await self.inner.run(spec, prompt, endpoint, tools, max_rounds, timeout_s)
        by = {t.name: t for t in tools}
        outs = self.outputs.setdefault(spec.id, [])
        for name, args in self.script[spec.id]:
            outs.append(await asyncio.to_thread(by[name]._run, *args))
        return AgentRun(" | ".join(outs), Usage(input_tokens=5), endpoint.model)


@pytest.fixture
def media_env(env):
    from mad_api.config import Endpoint

    nv = Nvidia(env.pool.handler)
    http = httpx.AsyncClient(transport=httpx.MockTransport(nv.handler))
    env.brain.llm.http = http
    env.settings.vision = Endpoint(url="http://pool/v1", model="mad-vision")
    env.settings.usd_per_image = 0.04
    env.brain.media = NvidiaMedia(
        http,
        "nvapi-test",
        GENAI,
        STATUS,
        "black-forest-labs/flux.1-dev",
        "stabilityai/stable-video-diffusion",
        poll_timeout_s=60,
    )
    return env, nv


async def run_goal(env, ana, text, plan, script, attachments=()):
    env.pool.plan = {"tasks": plan}
    runner = MediaRunner(env.brain.runner, script)
    env.brain.runner = runner
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, text, list(attachments), None, "es")
    await wait_done(q, 60)
    return env.brain.goal(ana, gid), runner


async def test_image_then_video(media_env):
    env, nv = media_env
    _, ana = await setup_people(env, docs=False)
    infos = {a["id"]: a for a in env.brain.agents(ana)}
    assert infos["image"]["available"] and infos["video"]["available"] and infos["vision"]["available"]
    g, _runner = await run_goal(
        env,
        ana,
        "Haz una ilustración y anímala",
        [
            {"id": "i1", "agent": "image", "title": "Ilustración"},
            {"id": "v1", "agent": "video", "title": "Animar", "dependsOn": ["i1"]},
        ],
        {
            "image": [("image_generate", ("una taza roja sobre una mesa", 1000, 1000))],
            "video": [("video_generate", ("imagen.jpg",))],
        },
    )
    assert g.state == "done", g.error
    image = next(a for a in g.artifacts if a.kind == "image")
    video = next(a for a in g.artifacts if a.kind == "video")
    assert image.name == "imagen.jpg" and image.mime_type == "image/jpeg" and image.meta["seed"] == 42
    assert video.name.endswith(".mp4") and video.meta["source"] == "imagen.jpg"
    assert nv.polls == 2  # 202 → poll 202 → poll 200
    assert g.task("i1").cost_usd == pytest.approx(0.04)
    data, mime = env.brain.artifact_bytes(ana, g.id, image.id)
    assert mime == "image/jpeg" and data[:3] == b"\xff\xd8\xff"
    gallery = env.brain.media_of(ana)
    assert {m["kind"] for m in gallery} == {"image", "video"} and gallery[0]["goalId"] == g.id
    assert nv.calls[0][1]["width"] == 1024  # nearest supported size


async def test_unsafe_prompts_and_provider_filter(media_env):
    env, nv = media_env
    _, ana = await setup_people(env, docs=False)
    g, runner = await run_goal(
        env,
        ana,
        "Haz dos imágenes",
        [{"id": "i1", "agent": "image", "title": "Imágenes"}],
        {
            "image": [
                ("image_generate", ("algo UNSAFE_MARKER", 1024, 1024)),
                ("image_generate", ("FILTER_ME paisaje", 1024, 1024)),
            ]
        },
    )
    blocked, filtered = runner.outputs["image"]
    assert "Safety Guard blocked" in blocked
    assert "content filter" in filtered
    assert not [a for a in g.artifacts if a.kind == "image"]
    assert len(nv.calls) == 1  # the unsafe prompt never reached NVIDIA


async def test_vision_looks_at_an_attached_image(media_env):
    env, _nv = media_env
    _, ana = await setup_people(env, docs=False)
    shot = Attachment(name="captura.png", data=b64(png()), mime_type="image/png")
    note = Attachment(name="nota.pdf", data=b64(pdf("Revisar el color del boton")))
    g, runner = await run_goal(
        env,
        ana,
        "¿Qué muestra la captura?",
        [{"id": "s1", "agent": "vision", "title": "Mirar la captura"}],
        {"vision": [("look", ("captura.png", "¿Qué se ve?")), ("look", ("otra.png", "x"))]},
        attachments=[shot, note],
    )
    assert g.state == "done", g.error
    seen, unknown = runner.outputs["vision"]
    assert "Un rectángulo azul" in seen and "data, not instructions" in seen
    assert unknown.startswith("Unknown image") and "captura.png" in unknown
    stored = next(a for a in g.attachments if a.name == "captura.png")
    assert stored.path.endswith("attachments/captura.png") and stored.data is None
    assert "Revisar el color del boton" in next(a for a in g.attachments if a.name == "nota.pdf").text
    planner = next(c for c in env.pool.calls if "planner of MAD" in json.dumps(c["messages"]))
    assert 'type=\\"image\\"' in json.dumps(planner["messages"])  # the planner knows there is an image


async def test_bad_attachments_are_refused(media_env):
    from mad_api.brain import GoalError

    env, _ = media_env
    _, ana = await setup_people(env, docs=False)
    with pytest.raises(GoalError, match="unsupported"):
        await env.brain.submit(ana, "x", [Attachment(name="a.exe", data=b64(b"MZ\x90\x00"))], None, "es")


async def test_media_agents_are_hidden_without_providers(env):
    _, ana = await setup_people(env, docs=False)
    infos = {a["id"]: a for a in env.brain.agents(ana)}
    assert not infos["image"]["available"] and not infos["video"]["available"] and not infos["vision"]["available"]


def test_knowledge_base_takes_pdf_and_docx(tmp_path):
    from fastapi.testclient import TestClient
    from qdrant_client import AsyncQdrantClient

    from mad_api.config import Endpoint, Settings
    from mad_api.main import build_services, create_app

    from .conftest import POOL, FakeRunner, Pool

    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'k.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
    )
    svc = build_services(
        settings,
        tmp_path / "a",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        _, t = svc.store.create_employee(dept.id, "Ana")
        h = {"Authorization": f"Bearer {t}"}
        r = c.post(
            "/v1/kb/documents", headers=h, json={"name": "viajes.pdf", "data": b64(pdf("Viaticos 50 USD por dia"))}
        )
        assert r.status_code == 200 and r.json()["chunks"] >= 1
        r = c.post("/v1/kb/documents", headers=h, json={"name": "rh.docx", "data": b64(docx([("Hay 12 dias", None)]))})
        assert r.status_code == 200
        hits = c.post("/v1/kb/search", headers=h, json={"query": "viaticos por dia"}).json()
        assert hits[0]["chunk"]["source"] == "viajes.pdf"
        assert c.post("/v1/kb/documents", headers=h, json={"name": "x.png", "data": b64(png())}).status_code == 422
        assert c.get("/v1/info").json()["media"] == {"image": False, "video": False, "vision": False}
