"""Optional ComfyUI adapter (P6-02): the operator's workflow, filled without changing its graph,
queued, followed, downloaded and checked before anyone sees the image."""

import io
import json

import httpx
import pytest
from PIL import Image

from mad_api.media import MediaError
from mad_api.media_comfy import ComfyMedia, WorkflowError, fill, image_type, load_workflow

WORKFLOW = {
    "3": {"class_type": "KSampler", "inputs": {"seed": "{{seed}}", "steps": 20, "model": ["4", 0]}},
    "5": {"class_type": "EmptyLatentImage", "inputs": {"width": "{{width}}", "height": "{{height}}", "batch_size": 1}},
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{prompt}}", "clip": ["4", 1]}},
    "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0]}},
}


def png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "PNG")
    return buf.getvalue()


class FakeComfy:
    def __init__(self, image: bytes, fail: bool = False, polls_before_done: int = 1):
        self.image = image
        self.fail = fail
        self.polls = polls_before_done
        self.queued: list[dict] = []
        self.deleted: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/prompt":
            self.queued.append(json.loads(request.content)["prompt"])
            return httpx.Response(200, json={"prompt_id": "p-1", "number": 1})
        if path == "/history/p-1":
            if self.polls > 0:
                self.polls -= 1
                return httpx.Response(200, json={})
            status = {"status_str": "error" if self.fail else "success", "completed": not self.fail}
            outputs = {"9": {"images": [{"filename": "MAD_0001.png", "subfolder": "", "type": "output"}]}}
            return httpx.Response(200, json={"p-1": {"status": status, "outputs": outputs}})
        if path == "/view":
            assert request.url.params["filename"] == "MAD_0001.png"
            return httpx.Response(200, content=self.image)
        if path == "/queue":
            self.deleted += json.loads(request.content)["delete"]
            return httpx.Response(200, json={})
        return httpx.Response(404)


def comfy(fake: FakeComfy, **kw) -> ComfyMedia:
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    return ComfyMedia(http, "http://comfyui:8188", WORKFLOW, poll_interval_s=0.01, **kw)


def test_placeholders_are_filled_in_the_parsed_graph_only():
    hostile = 'a cat"}}, "99": {"class_type": "Exec", "inputs": {}'
    graph = fill(WORKFLOW, {"{{prompt}}": hostile, "{{width}}": 512, "{{height}}": 768, "{{seed}}": 7})
    assert set(graph) == set(WORKFLOW) and graph["6"]["inputs"]["text"] == hostile
    assert graph["5"]["inputs"] == {"width": 512, "height": 768, "batch_size": 1}
    assert WORKFLOW["6"]["inputs"]["text"] == "{{prompt}}"  # the operator's workflow is untouched


def test_the_workflow_must_be_api_format_with_a_prompt(tmp_path):
    good = tmp_path / "wf.json"
    good.write_text(json.dumps(WORKFLOW))
    assert load_workflow(str(good)) == WORKFLOW
    for bad in ([], {"1": "x"}, {"1": {"inputs": {"text": "fixed"}}}):
        (tmp_path / "bad.json").write_text(json.dumps(bad))
        with pytest.raises(WorkflowError):
            load_workflow(str(tmp_path / "bad.json"))
    with pytest.raises(WorkflowError, match="cannot read"):
        load_workflow(str(tmp_path / "missing.json"))


async def test_an_image_is_queued_followed_downloaded_and_checked():
    fake = FakeComfy(png())
    media = comfy(fake)
    out = await media.image("un gato rojo", 512, 512, 7, lambda: False)
    assert out.mime_type == "image/png" and out.seed == 7 and image_type(out.data) == "image/png"
    assert fake.queued[0]["6"]["inputs"]["text"] == "un gato rojo"
    assert media.health("image").status == "ready" and not media.supports_video
    with pytest.raises(MediaError, match="does not generate video"):
        await media.video(b"x", 0, lambda: False)


@pytest.mark.parametrize(
    "image,match",
    [
        (b"<html>not an image</html>", "not a PNG, JPEG or WebP"),
        (b"\x89PNG\r\n\x1a\n" + b"broken", "damaged"),
        (b"", "empty or too large"),
    ],
)
async def test_what_comfyui_returns_must_be_a_real_image(image, match):
    media = comfy(FakeComfy(image))
    with pytest.raises(MediaError, match=match):
        await media.image("x", 64, 64, 0, lambda: False)
    assert media.health("image").status == "unavailable"


async def test_failures_and_cancellation():
    with pytest.raises(MediaError, match="workflow failed"):
        await comfy(FakeComfy(png(), fail=True)).image("x", 64, 64, 0, lambda: False)
    fake = FakeComfy(png(), polls_before_done=100)
    with pytest.raises(MediaError) as cancelled:
        await comfy(fake).image("x", 64, 64, 0, lambda: True)
    assert cancelled.value.kind == "cancelled" and fake.deleted == ["p-1"]
    big = comfy(FakeComfy(png()), max_bytes=10)
    with pytest.raises(MediaError, match="too large"):
        await big.image("x", 64, 64, 0, lambda: False)


def test_services_use_comfyui_when_enabled(tmp_path):
    from qdrant_client import AsyncQdrantClient

    from mad_api.config import Endpoint, Settings
    from mad_api.main import build_services
    from mad_api.seal import allowed_hosts

    from .conftest import POOL, FakeRunner, Pool

    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps(WORKFLOW))
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'a.db'}",
        guard=Endpoint(url=POOL, model="mad-guard"),
        comfyui_enabled=True,
        comfyui_workflow=str(wf),
    )
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    assert isinstance(svc.brain.media, ComfyMedia) and "comfyui" in allowed_hosts(settings)
    with pytest.raises(RuntimeError, match="MAD_COMFYUI_WORKFLOW"):
        build_services(
            settings.model_copy(update={"comfyui_workflow": None}),
            tmp_path / "b",
            qdrant=AsyncQdrantClient(location=":memory:"),
        )
