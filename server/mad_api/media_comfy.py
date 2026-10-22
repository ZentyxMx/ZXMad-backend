"""Optional ComfyUI adapter for image generation (P6-02), behind MAD_COMFYUI_ENABLED.

The operator exports a workflow in ComfyUI's API format (MAD_COMFYUI_WORKFLOW) and marks its inputs
with placeholders: `"{{prompt}}"`, `"{{width}}"`, `"{{height}}"` and `"{{seed}}"`. MAD fills them in
the parsed workflow (never by editing text, so a prompt cannot change the graph), queues it with
`POST /prompt`, follows it in `/history/<id>`, downloads the first output image through `/view` and
checks it is a real PNG, JPEG or WebP within the size limit before anyone sees it. Cancelling removes
the job from ComfyUI's queue. Video is not offered with this provider.
"""

from __future__ import annotations

import asyncio
import copy
import io
import json
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from .media import Generated, MediaError, ObservedMedia

PLACEHOLDERS = ("{{prompt}}", "{{width}}", "{{height}}", "{{seed}}")
SIGNATURES = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"))


class WorkflowError(ValueError):
    pass


def load_workflow(path: str) -> dict[str, Any]:
    try:
        graph = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise WorkflowError(f"cannot read the ComfyUI workflow: {e}") from e
    if not isinstance(graph, dict) or not graph or not all(isinstance(n, dict) for n in graph.values()):
        raise WorkflowError("the ComfyUI workflow must be in API format: an object of nodes")
    if "{{prompt}}" not in json.dumps(graph):
        raise WorkflowError('the ComfyUI workflow needs a "{{prompt}}" input')
    return graph


def fill(graph: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """The workflow with each placeholder value replaced, structure untouched."""

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        if isinstance(node, str) and node in values:
            return values[node]
        return node

    return walk(copy.deepcopy(graph))


def image_type(data: bytes) -> str | None:
    for magic, mime in SIGNATURES:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class ComfyMedia(ObservedMedia):
    def __init__(
        self,
        http: httpx.AsyncClient,
        base_url: str,
        workflow: dict[str, Any],
        *,
        poll_timeout_s: float = 600,
        max_bytes: int = 50_000_000,
        poll_interval_s: float = 1.0,
        store=None,
    ):
        super().__init__(store)
        self.http = http
        self.base_url = base_url.rstrip("/")
        self.workflow = workflow
        self.poll_timeout_s = poll_timeout_s
        self.max_bytes = max_bytes
        self.poll_interval_s = poll_interval_s

    async def image(self, prompt: str, width: int, height: int, seed: int, cancelled: Callable[[], bool]) -> Generated:
        graph = fill(
            self.workflow,
            {"{{prompt}}": prompt[:10_000], "{{width}}": int(width), "{{height}}": int(height), "{{seed}}": int(seed)},
        )
        return await self._observe("image", self._image(graph, seed, cancelled))

    async def _image(self, graph: dict[str, Any], seed: int, cancelled: Callable[[], bool]) -> Generated:
        try:
            queued = await self.http.post(
                f"{self.base_url}/prompt", json={"prompt": graph, "client_id": uuid.uuid4().hex}, timeout=60
            )
            if queued.status_code != 200:
                raise MediaError("error", f"ComfyUI refused the workflow ({queued.status_code})")
            prompt_id = str(queued.json().get("prompt_id") or "")
            if not prompt_id:
                raise MediaError("error", "ComfyUI did not return a prompt id")
            outputs = await self._wait(prompt_id, cancelled)
            image = next(
                (
                    img
                    for out in outputs.values()
                    for img in (out or {}).get("images", [])
                    if img.get("type") == "output"
                ),
                None,
            )
            if image is None:
                raise MediaError("error", "the ComfyUI workflow produced no output image")
            view = await self.http.get(
                f"{self.base_url}/view",
                params={
                    "filename": image.get("filename", ""),
                    "subfolder": image.get("subfolder", ""),
                    "type": "output",
                },
                timeout=120,
            )
        except httpx.HTTPError as e:
            raise MediaError("unavailable", f"ComfyUI is unavailable ({type(e).__name__})") from e
        if view.status_code != 200:
            raise MediaError("error", f"ComfyUI did not serve the image ({view.status_code})")
        return Generated(self._checked(view.content), image_type(view.content) or "", seed)

    async def _wait(self, prompt_id: str, cancelled: Callable[[], bool]) -> dict[str, Any]:
        deadline = time.monotonic() + self.poll_timeout_s
        while True:
            if cancelled():
                await self._cancel(prompt_id)
                raise MediaError("cancelled", "cancelled while ComfyUI was generating")
            if time.monotonic() > deadline:
                await self._cancel(prompt_id)
                raise MediaError("timeout", f"the generation took more than {self.poll_timeout_s:.0f}s")
            r = await self.http.get(f"{self.base_url}/history/{prompt_id}", timeout=30)
            entry = r.json().get(prompt_id) if r.status_code == 200 else None
            if entry:
                status = entry.get("status") or {}
                if status.get("status_str") == "error":
                    raise MediaError("error", "the ComfyUI workflow failed")
                if status.get("completed", True):
                    return entry.get("outputs") or {}
            await asyncio.sleep(self.poll_interval_s)

    async def _cancel(self, prompt_id: str) -> None:
        try:
            await self.http.post(f"{self.base_url}/queue", json={"delete": [prompt_id]}, timeout=10)
        except httpx.HTTPError:
            pass

    def _checked(self, data: bytes) -> bytes:
        """A real image within the limit: its bytes, not the server's word for it."""
        if not data or len(data) > self.max_bytes:
            raise MediaError("error", "the ComfyUI image is empty or too large")
        if image_type(data) is None:
            raise MediaError("error", "ComfyUI returned something that is not a PNG, JPEG or WebP image")
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data)) as im:
                im.verify()
        except Exception as e:
            raise MediaError("error", "ComfyUI returned a damaged image") from e
        return data
