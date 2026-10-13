"""Tools of the media agents (phase 11.4). Each tool only forwards to a function the brain gives
it; the brain applies the Safety Guard, limits, budget and audit."""

from __future__ import annotations

from pydantic import BaseModel, Field

from .agents import Tool


class _ImageArgs(BaseModel):
    prompt: str = Field(..., description="Detailed description of the image: subject, composition, style, colors.")
    width: int = Field(1024, ge=768, le=1344, description="Width in pixels (768-1344).")
    height: int = Field(1024, ge=768, le=1344, description="Height in pixels (768-1344).")


class _VideoArgs(BaseModel):
    source: str = Field(..., description="Name of the source image (from the list of available images).")


class _LookArgs(BaseModel):
    source: str = Field(..., description="Name of the image to look at (from the list of available images).")
    question: str = Field(..., description="What you want to know about the image.")


class ImageGenerateTool(Tool):
    name = "image_generate"
    args_schema = _ImageArgs
    default_description = "Generate one image from a detailed prompt; it is saved as an artifact of the goal."

    async def _call(self, prompt: str, width: int = 1024, height: int = 1024) -> str:
        return await self._forward("Image generation is not available.", prompt, width, height)


class VideoGenerateTool(Tool):
    name = "video_generate"
    args_schema = _VideoArgs
    default_description = "Animate one image into a short video clip (a few seconds); it is saved as an artifact."

    async def _call(self, source: str) -> str:
        return await self._forward("Video generation is not available.", source)


class LookTool(Tool):
    name = "look"
    args_schema = _LookArgs
    default_description = "Ask the vision model a question about one image (attached by the user or generated)."

    async def _call(self, source: str, question: str) -> str:
        return await self._forward("Vision is not available.", source, question)
