"""Settings from the environment (prefix `MAD_`, nested with `__`).

Example: `MAD_PLAN__URL=http://vllm-plan:8000/v1`, `MAD_PLAN__MODEL=nemotron-3-super`.
Secrets (`MAD_VLLM_API_KEY`, `MAD_QDRANT_API_KEY`, the database password inside
`MAD_DATABASE_URL`) come from the environment / Docker secrets, never from files in the repo.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Endpoint(BaseModel):
    """One OpenAI-compatible model: a vLLM server of the pool, or NVIDIA's hosted API
    (`api="nvidia"`, https://integrate.api.nvidia.com/v1) when there is no GPU server."""

    url: str  # base URL ending in /v1
    model: str  # --served-model-name, or the catalog id on NVIDIA
    # Request dialect. "nvidia": embeddings take `input_type`/`truncate`, and the hosted
    # Safety Guard builds its own prompt template from plain user/assistant messages.
    api: Literal["vllm", "nvidia"] = "vllm"
    # Nemotron-style reasoning switch (chat_template_kwargs.enable_thinking).
    thinking_switch: bool = False
    max_tokens: int = 8_192


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MAD_", env_nested_delimiter="__", extra="ignore")

    database_url: str = "postgresql+psycopg://mad:mad@postgres:5432/mad"
    qdrant_url: str = "http://qdrant:6333"
    # Embedded Qdrant on disk instead of a server (single process; for running on a PC).
    qdrant_path: str | None = None
    qdrant_api_key: SecretStr | None = None
    qdrant_collection: str = "mad_chunks"
    vllm_api_key: SecretStr | None = None
    artifacts_dir: str = "/data/artifacts"

    # The local model pool, one vLLM server per role.
    plan: Endpoint = Endpoint(url="http://vllm-plan:8000/v1", model="mad-plan", thinking_switch=True)
    work: Endpoint | None = None  # retrieval agents; defaults to `plan`
    # The code agent only ever runs on this model (owner's decision, 2026-10-06);
    # `MAD_CODE_ENABLED=false` turns the agent off, e.g. on NVIDIA's hosted API.
    code: Endpoint = Endpoint(url="http://vllm-code:8000/v1", model="mad-code")
    code_enabled: bool = True
    vision: Endpoint | None = None
    guard: Endpoint = Endpoint(url="http://vllm-guard:8000/v1", model="mad-guard", max_tokens=100)
    embed: Endpoint | None = None  # dense vectors for Qdrant; sparse BM25 works without it

    # Safety Guard is mandatory and fails closed: no verdict, no progress.
    guard_required: bool = True

    # Limits.
    concurrency: int = Field(default=4, ge=1, le=16)
    max_tasks: int = Field(default=12, ge=1, le=30)
    max_rounds: int = Field(default=8, ge=1, le=20)
    max_retries: int = Field(default=1, ge=0, le=3)
    task_timeout_s: int = Field(default=600, ge=30, le=3_600)
    goal_token_budget: int = Field(default=400_000, ge=1_000)
    daily_token_budget: int = Field(default=4_000_000, ge=1_000)
    # Internal chargeback for local GPUs, USD per million tokens (0 = free).
    usd_per_mtok: float = Field(default=0.0, ge=0)

    cors_origins: list[str] = ["tauri://localhost", "http://tauri.localhost", "http://localhost:1420"]

    def work_endpoint(self) -> Endpoint:
        return self.work or self.plan

    def vllm_key(self) -> str:
        return self.vllm_api_key.get_secret_value() if self.vllm_api_key else "unused"


def harden_crewai_env() -> None:
    """CrewAI sends anonymous telemetry by default and falls back to OpenAI models; MAD
    disables both. Called before CrewAI is imported."""
    os.environ["CREWAI_DISABLE_TELEMETRY"] = "true"
    os.environ["CREWAI_DISABLE_TRACKING"] = "true"
    os.environ["CREWAI_TRACING_ENABLED"] = "false"
    os.environ["CREWAI_DISABLE_VERSION_CHECK"] = "true"
    os.environ["OTEL_SDK_DISABLED"] = "true"
    # No accidental OpenAI fallback: an empty key makes any such call fail loudly.
    os.environ.setdefault("OPENAI_API_KEY", "")


@lru_cache
def get_settings() -> Settings:
    return Settings()
