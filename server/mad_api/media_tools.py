"""CrewAI tools of the media agents (phase 11.4). Each tool only forwards to a function the
brain gives it; the brain applies the Safety Guard, limits, budget and audit."""

from __future__ import annotations

from collections.abc import Callable

from .agents import BaseModel, BaseTool, ConfigDict, Field


class _ImageArgs(BaseModel):
    prompt: str = Field(..., description="Detailed description of the image: subject, composition, style, colors.")
    width: int = Field(1024, ge=768, le=1344, description="Width in pixels (768-1344).")
    height: int = Field(1024, ge=768, le=1344, description="Height in pixels (768-1344).")


class _VideoArgs(BaseModel):
    source: str = Field(..., description="Name of the source image (from the list of available images).")


class _LookArgs(BaseModel):
    source: str = Field(..., description="Name of the image to look at (from the list of available images).")
    question: str = Field(..., description="What you want to know about the image.")


class _FnTool(BaseTool):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    fn: Callable[..., str] | None = None


class ImageGenerateTool(_FnTool):
    name: str = "image_generate"
    description: str = "Generate one image from a detailed prompt; it is saved as an artifact of the goal."
    args_schema: type[BaseModel] = _ImageArgs

    def _run(self, prompt: str, width: int = 1024, height: int = 1024) -> str:
        return self.fn(prompt, width, height) if self.fn else "Image generation is not available."


class VideoGenerateTool(_FnTool):
    name: str = "video_generate"
    description: str = "Animate one image into a short video clip (a few seconds); it is saved as an artifact."
    args_schema: type[BaseModel] = _VideoArgs

    def _run(self, source: str) -> str:
        return self.fn(source) if self.fn else "Video generation is not available."


class LookTool(_FnTool):
    name: str = "look"
    description: str = "Ask the vision model a question about one image (attached by the user or generated)."
    args_schema: type[BaseModel] = _LookArgs

    def _run(self, source: str, question: str) -> str:
        return self.fn(source, question) if self.fn else "Vision is not available."
