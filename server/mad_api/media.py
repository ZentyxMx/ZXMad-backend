"""Image and video generation on NVIDIA's hosted API (phase 11.4, user's decision 2026-10-06).
Verified against docs.api.nvidia.com on 2026-10-07:

- Images: FLUX.1-dev, `POST https://ai.api.nvidia.com/v1/genai/black-forest-labs/flux.1-dev`
  `{prompt, width, height, cfg_scale, mode: "base", samples: 1, seed, steps}` →
  `{artifacts: [{base64 (JPEG), finishReason: SUCCESS | CONTENT_FILTERED | ERROR, seed}]}`.
  Editing user images is not available on the hosted preview (only sample images), so MAD
  only generates.
- Video: Stable Video Diffusion, `POST …/genai/stabilityai/stable-video-diffusion`
  `{image: data URL (< 200 KB, scaled to 1024x576), cfg_scale, seed, motion_bucket_id: 127}`
  → `{video: base64 MP4, finish_reason, seed}`. It may answer 202 with `NVCF-REQID`: then MAD
  polls `https://api.nvcf.nvidia.com/v2/nvcf/pexec/status/<id>` until 200, and stops when the
  goal is cancelled.

Vision (understanding images) uses the `vision` role through the OpenAI-compatible API.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

import httpx

from .llm import redact
from .models import now_ms

log = logging.getLogger("mad.media")
OBSERVATION_TTL_MS = 300_000

VIDEO_INPUT_LIMIT = 190_000  # bytes, under NVIDIA's 200 KB inline limit
SIZES = (768, 832, 896, 960, 1024, 1088, 1152, 1216, 1280, 1344)


class MediaError(Exception):
    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind  # filtered | error | unavailable | timeout | cancelled


@dataclass
class Generated:
    data: bytes
    mime_type: str
    seed: int


@dataclass(frozen=True)
class MediaObservation:
    status: Literal["ready", "unavailable", "unknown"]
    checked_at: int
    valid_until: int
    deadline: float


def nearest_size(value: int) -> int:
    return min(SIZES, key=lambda s: abs(s - value))


def video_input(image: bytes) -> str:
    """The image as a JPEG data URL of 1024x576 (cover crop) under the inline limit."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(image)) as im:
        frame = ImageOps.fit(im.convert("RGB"), (1024, 576))
    for quality in (90, 80, 70, 60, 50, 40):
        buf = io.BytesIO()
        frame.save(buf, "JPEG", quality=quality, optimize=True)
        if buf.tell() <= VIDEO_INPUT_LIMIT:
            return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    raise MediaError("error", "the image could not be compressed under 200 KB")


def image_data_url(image: bytes, mime_type: str, max_side: int = 1536) -> str:
    """An image for the vision model, scaled down when large."""
    from PIL import Image

    with Image.open(io.BytesIO(image)) as im:
        if max(im.size) <= max_side and len(image) <= 1_500_000:
            return f"data:{mime_type};base64," + base64.b64encode(image).decode()
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


class ObservedMedia:
    """What every media provider shares: passive health observations of real invocations, kept
    per process and shared with the other processes through the database (store.py)."""

    # The provider can turn an image into a video (`video`).
    supports_video = False

    def __init__(self, store=None):
        # None: this process only.
        self.store = store
        self._observations: dict[str, MediaObservation] = {}
        self._shared: dict[str, MediaObservation] = {}

    async def image(self, prompt: str, width: int, height: int, seed: int, cancelled: Callable[[], bool]) -> Generated:
        raise NotImplementedError

    async def video(self, image: bytes, seed: int, cancelled: Callable[[], bool]) -> Generated:
        raise MediaError("unavailable", "this media provider does not generate video")

    def health(self, capability: Literal["image", "video"]) -> MediaObservation | None:
        """Passive receipt of an actual invocation; never invokes the provider for readiness. The
        newest of this process's and the other processes' observations (`load_shared`)."""
        candidates = [o for o in (self._observations.get(capability), self._shared.get(capability)) if o]
        observation = max(candidates, key=lambda o: o.checked_at) if candidates else None
        if observation is not None and time.monotonic() >= observation.deadline:
            return MediaObservation("unknown", observation.checked_at, observation.valid_until, observation.deadline)
        return observation

    def load_shared(self) -> None:
        """Reads the observations every process shared (blocking: call it off the event loop)."""
        if self.store is None:
            return
        now = now_ms()
        shared = {}
        for row in self.store.observations("media."):
            capability = row.key.removeprefix("media.")
            if capability in ("image", "video") and row.status in ("ready", "unavailable", "unknown"):
                remaining = max(0.0, (row.valid_until - now) / 1_000)
                shared[capability] = MediaObservation(
                    row.status, row.checked_at, row.valid_until, time.monotonic() + remaining
                )
        self._shared = shared

    async def _observe(self, capability: str, operation: Awaitable[Generated]) -> Generated:
        def record(status: Literal["ready", "unavailable", "unknown"]) -> None:
            checked = now_ms()
            self._observations[capability] = MediaObservation(
                status, checked, checked + OBSERVATION_TTL_MS, time.monotonic() + OBSERVATION_TTL_MS / 1_000
            )
            if self.store is not None:
                try:
                    self.store.save_observation(f"media.{capability}", status, checked, checked + OBSERVATION_TTL_MS)
                except Exception:
                    log.warning("could not share the media observation", exc_info=True)

        try:
            result = await operation
            if not result.data:
                raise MediaError("error", "the media provider returned an empty artifact")
        except MediaError as e:
            # Cancellation is not an outage; content rejection does not prove generation works.
            if e.kind != "cancelled":
                record("unknown" if e.kind == "filtered" else "unavailable")
            raise
        except (ValueError, TypeError, KeyError, IndexError, AttributeError) as e:
            record("unavailable")
            raise MediaError("error", "the media provider returned an invalid artifact") from e
        else:
            record("ready")
            return result


class NvidiaMedia(ObservedMedia):
    supports_video = True

    def __init__(
        self,
        http: httpx.AsyncClient,
        api_key: str,
        base_url: str,
        status_url: str,
        image_model: str,
        video_model: str,
        poll_timeout_s: float = 600,
        store=None,
    ):
        super().__init__(store)
        self.http = http
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.status_url = status_url.rstrip("/")
        self.image_model = image_model
        self.video_model = video_model
        self.poll_timeout_s = poll_timeout_s

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"}

    async def _invoke(self, model: str, body: dict, cancelled: Callable[[], bool]) -> dict:
        try:
            r = await self.http.post(f"{self.base_url}/{model}", json=body, headers=self._headers(), timeout=300)
            deadline = time.monotonic() + self.poll_timeout_s
            while r.status_code == 202:
                request_id = r.headers.get("NVCF-REQID", "")
                if not request_id:
                    raise MediaError("error", "the provider answered 202 without a request id")
                if cancelled():
                    raise MediaError("cancelled", "cancelled while the provider was generating")
                if time.monotonic() > deadline:
                    raise MediaError("timeout", f"the generation took more than {self.poll_timeout_s:.0f}s")
                await asyncio.sleep(2)
                r = await self.http.get(f"{self.status_url}/{request_id}", headers=self._headers(), timeout=300)
        except httpx.HTTPError as e:
            raise MediaError("unavailable", f"the media provider is unavailable ({type(e).__name__})") from e
        if r.status_code != 200:
            raise MediaError("error", f"the media provider answered {r.status_code}: {redact(r.text[:200])}")
        try:
            return r.json()
        except ValueError as e:
            raise MediaError("error", "the media provider sent an invalid answer") from e

    async def image(self, prompt: str, width: int, height: int, seed: int, cancelled: Callable[[], bool]) -> Generated:
        body = {
            "prompt": prompt[:10_000],
            "width": nearest_size(width),
            "height": nearest_size(height),
            "cfg_scale": 3.5,
            "mode": "base",
            "samples": 1,
            "seed": seed,
            "steps": 50,
        }
        return await self._observe("image", self._image(body, seed, cancelled))

    async def _image(self, body: dict, seed: int, cancelled: Callable[[], bool]) -> Generated:
        data = await self._invoke(self.image_model, body, cancelled)
        art = (data.get("artifacts") or [{}])[0]
        reason = str(art.get("finishReason", "ERROR"))
        if reason == "CONTENT_FILTERED":
            raise MediaError("filtered", "the provider's content filter blocked this image")
        if reason != "SUCCESS" or not art.get("base64"):
            raise MediaError("error", "the provider could not generate the image")
        return Generated(base64.b64decode(art["base64"], validate=True), "image/jpeg", int(art.get("seed", seed)))

    async def video(self, image: bytes, seed: int, cancelled: Callable[[], bool]) -> Generated:
        body = {"image": video_input(image), "cfg_scale": 1.8, "seed": seed, "motion_bucket_id": 127}
        return await self._observe("video", self._video(body, seed, cancelled))

    async def _video(self, body: dict, seed: int, cancelled: Callable[[], bool]) -> Generated:
        data = await self._invoke(self.video_model, body, cancelled)
        reason = str(data.get("finish_reason", "ERROR"))
        if reason == "CONTENT_FILTERED":
            raise MediaError("filtered", "the provider's content filter blocked this video")
        if reason != "SUCCESS" or not data.get("video"):
            raise MediaError("error", "the provider could not generate the video")
        return Generated(base64.b64decode(data["video"], validate=True), "video/mp4", int(data.get("seed", seed)))
