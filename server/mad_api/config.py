"""Settings from the environment (prefix `MAD_`, nested with `__`).

Example: `MAD_PLAN__URL=http://vllm-plan:8000/v1`, `MAD_PLAN__MODEL=nemotron-3-super`.
Secrets (`MAD_VLLM_API_KEY`, `MAD_QDRANT_API_KEY`, the database password inside
`MAD_DATABASE_URL`) come from the environment / Docker secrets, never from files in the repo.
"""

from __future__ import annotations

import os
import socket
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from .model_gate import ModelLimit


class Endpoint(BaseModel):
    """One OpenAI-compatible model: a vLLM server of the pool, or NVIDIA's hosted API
    (`api="nvidia"`, https://integrate.api.nvidia.com/v1) when there is no GPU server."""

    url: str  # base URL ending in /v1
    model: str  # --served-model-name, or the catalog id on NVIDIA
    # Request dialect. "nvidia": embeddings take `input_type`/`truncate`, and the hosted
    # Safety Guard builds its own prompt template from plain user/assistant messages.
    api: Literal["vllm", "nvidia"] = "vllm"
    # Reasoning switch: Nemotron/vLLM style (chat_template_kwargs.enable_thinking), or Ollama's
    # OpenAI API (`reasoning_effort: "none"` turns it off; MAD 3.0 local models).
    thinking_switch: bool = False
    thinking_param: Literal["template", "reasoning_effort"] = "template"
    max_tokens: int = 8_192


class Price(BaseModel):
    """USD per million tokens for one model (`MAD_PRICES='{"model": {"input": 0.3, "output": 0.6}}'`)."""

    input: float = Field(default=0.0, ge=0)
    output: float = Field(default=0.0, ge=0)
    cached: float = Field(default=0.0, ge=0)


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
    advisory_dir: Path | None = None

    # The local model pool, one vLLM server per role.
    plan: Endpoint = Endpoint(url="http://vllm-plan:8000/v1", model="mad-plan", thinking_switch=True)
    work: Endpoint | None = None  # retrieval agents; defaults to `plan`
    # The code agent only ever runs on this model (owner's decision, 2026-10-06);
    # `MAD_CODE_ENABLED=false` turns the agent off, e.g. on NVIDIA's hosted API.
    code: Endpoint = Endpoint(url="http://vllm-code:8000/v1", model="mad-code")
    code_enabled: bool = True
    # The code agent on a cloud model (owner's decision, 2026-10-14; exception to rule 3): only on the
    # repositories the operator marks `cloudCode` (or MAD's new projects with MAD_CODE_CLOUD_PROJECTS),
    # only when there is no own code model, and only after the employee approves each task (the code
    # leaves the organization: critical approval `cloudCode`). Reached through LiteLLM like the rest.
    code_cloud: Endpoint = Endpoint(url="http://litellm:4000/v1", model="mad-code-cloud", api="nvidia")
    code_cloud_enabled: bool = False
    code_cloud_projects: bool = False
    code_cloud_provider: str = "NVIDIA"
    vision: Endpoint | None = None
    guard: Endpoint = Endpoint(url="http://vllm-guard:8000/v1", model="mad-guard", max_tokens=100)
    embed: Endpoint | None = None  # dense vectors for Qdrant; sparse BM25 works without it

    # Safety Guard is mandatory and fails closed: no verdict, no progress.
    guard_required: bool = True
    # Seconds to wait for each Safety Guard verdict (two tries).
    guard_timeout_s: float = 90.0
    # The guard's answer format: Nemotron (vLLM / NVIDIA), or a local guard in Ollama on the own
    # GPU server (MAD + MADI 3.0, ADR-004): Llama Guard 3 or Qwen3Guard.
    guard_format: Literal["nemotron", "llama-guard", "qwen3guard"] = "nemotron"

    # Model Router queues (MAD + MADI 3.0, Fase 2; model_gate.py): a slot per model alias with a
    # bounded queue served by priority, and capabilities so a fallback only goes to a capable model.
    # `model_limits` is keyed by the endpoints' model alias (mad-plan, mad-code…); others get
    # `model_default`. Off by default: calls go straight to the model as before.
    model_registry_enabled: bool = False
    # Automation Engine (automations.py): the scheduler runs in `all` and `worker` processes. Off by
    # default; manual and webhook runs work either way.
    automations_enabled: bool = False
    # Voice Engine (voice.py, `voice` extra): speech to text with faster-whisper (+ Silero VAD) and text
    # to speech with Piper, on CPU by default so dictation never takes the GPU from the LLMs.
    voice_enabled: bool = False
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute: str = "int8"
    whisper_dir: str | None = None
    piper_voice: str | None = None  # path to a Piper .onnx voice (its .onnx.json next to it)
    voice_concurrency: int = Field(default=1, ge=1, le=8)
    voice_max_bytes: int = Field(default=25_000_000, ge=1_000)
    voice_max_seconds: int = Field(default=300, ge=5, le=3_600)
    # Integration Hub (integrations.py): the key that encrypts employees' service credentials (32 bytes,
    # base64). Without it nothing can be connected. Extra hosts a connector may reach besides
    # *.atlassian.net (an own Jira Data Center, for instance).
    secrets_key: SecretStr | None = None
    integration_hosts: list[str] = Field(default_factory=list)
    automation_tick_s: float = Field(default=30.0, ge=1.0, le=3600.0)
    # The own GPU server's Ollama (native API, e.g. http://ollama:11434): `GET /v1/models` shows what
    # it really has installed and loaded (ollama.py). Read-only; None = not shown.
    ollama_url: str | None = None
    model_limits: dict[str, ModelLimit] = Field(default_factory=dict)
    model_default: ModelLimit = Field(default_factory=ModelLimit)

    # Limits of the task graph.
    concurrency: int = Field(default=4, ge=1, le=16)
    # Agents running at once across all the goals of this process, so a burst of goals does not
    # flood the model pool (a slot is held while one of its tools waits for an approval).
    agent_concurrency: int = Field(default=16, ge=1, le=64)
    max_tasks: int = Field(default=12, ge=1, le=30)
    agent_factory_enabled: bool = False
    coding_workflow_enabled: bool = False
    project_architect_enabled: bool = False
    team_writer_handoff_enabled: bool = False
    team_skills_enabled: bool = False
    team_allowed_skills: list[str] = Field(default_factory=list)
    ecc_enabled: bool = False
    ecc_skills_dir: str | None = None
    ecc_allowed_skills: list[str] = Field(default_factory=list)
    team_task_ttl_s: int = Field(default=86_400, ge=60, le=604_800)
    team_task_token_budget: int = Field(default=80_000, ge=1_000)
    team_task_usd_budget: float = Field(default=0.0, ge=0)
    max_depth: int = Field(default=6, ge=1, le=30)
    max_rounds: int = Field(default=8, ge=1, le=20)
    max_retries: int = Field(default=1, ge=0, le=3)
    task_timeout_s: int = Field(default=600, ge=30, le=3_600)
    # Rounds of "fix the unsupported claims" after the verifier (0 = only report).
    verify_rounds: int = Field(default=1, ge=0, le=3)
    # Active goals continue after a restart (finished tasks are kept).
    resume_on_restart: bool = True

    # Scale-out. `all` serves the API and runs goals (one process, the default); `api` only serves
    # it and leaves goals to `worker` processes, which only run them (both need NATS for events).
    role: Literal["all", "api", "worker"] = "all"
    # This process in goal leases; default host:pid (a container keeps it across restarts).
    instance_id: str = Field(default_factory=lambda: f"{socket.gethostname()}:{os.getpid()}")
    # A goal's lease lasts this long and is renewed every third of it; a dead runner's goals
    # move to another process after it expires. Free goals are looked for every `sweep_s`.
    lease_s: int = Field(default=30, ge=5, le=600)
    sweep_s: float = Field(default=2.0, gt=0, le=60)
    # Goals one process runs at once (the rest wait for a free runner).
    max_goals: int = Field(default=64, ge=1, le=1_000)

    # Budgets. Token budgets always apply; USD budgets only when > 0. Department budgets are
    # hard limits (an employee cannot approve going over them); 0 = no department limit.
    goal_token_budget: int = Field(default=400_000, ge=1_000)
    daily_token_budget: int = Field(default=4_000_000, ge=1_000)
    department_daily_token_budget: int = Field(default=0, ge=0)
    goal_usd_budget: float = Field(default=0.0, ge=0)
    daily_usd_budget: float = Field(default=0.0, ge=0)
    department_daily_usd_budget: float = Field(default=0.0, ge=0)
    # Prices: per model, else this flat rate (internal chargeback for local GPUs; 0 = free).
    prices: dict[str, Price] = Field(default_factory=dict)
    usd_per_mtok: float = Field(default=0.0, ge=0)
    # Estimation before running a plan: tokens per task and for planning + synthesis + checks.
    estimate_tokens_per_task: int = Field(default=30_000, ge=0)
    estimate_tokens_overhead: int = Field(default=40_000, ge=0)

    # Approvals expire (and then count as denied).
    approval_ttl_s: int = Field(default=3_600, ge=30, le=7 * 86_400)

    # Employee tokens: lifetime in days (0 = no expiry) and requests per minute.
    token_ttl_days: int = Field(default=90, ge=0)
    rate_limit_per_min: int = Field(default=240, ge=0)  # 0 = unlimited
    # Count requests in the database, so the limit holds across several API processes.
    rate_limit_shared: bool = False

    # Knowledge base: who may upload ("member" or "admin"); uploads pass the Safety Guard.
    kb_write_role: Literal["member", "admin"] = "member"
    kb_guard: bool = True

    # Event fabric: NATS JetStream when set, else an in-process bus. Both replay recent events.
    nats_url: str | None = None
    nats_token: SecretStr | None = None
    nats_stream: str = "MAD"
    event_replay: int = Field(default=1_000, ge=0, le=100_000)

    # Network seal: MAD only connects to the hosts of the configured endpoints plus these.
    seal_enabled: bool = True
    seal_extra_hosts: list[str] = Field(default_factory=list)
    # Web pages for the research agent (web.py): off by default, only HTTPS hosts on this allowlist
    # (exact host or "*.example.com"), at most `research_max_fetches` pages per task.
    research_web_enabled: bool = False
    research_domains: list[str] = Field(default_factory=list)
    research_max_fetches: int = Field(default=5, ge=1, le=20)

    # MCP client: operator file with the servers (see mcp_config.py), limits per call and task.
    mcp_config: str | None = None
    mcp_call_timeout_s: int = Field(default=60, ge=1, le=900)
    mcp_max_calls: int = Field(default=10, ge=1, le=100)
    mcp_max_result_chars: int = Field(default=20_000, ge=500, le=200_000)
    # Tool results come from other systems: they pass the Safety Guard before an agent uses them.
    mcp_guard_results: bool = True
    # Folder where stdio servers run (one subfolder each).
    mcp_workdir: str = "/data/mcp"

    # Code agent (phase 11.3): the operator's repositories (see code/repos.py), the workdir
    # shared with mad-runner, and the runner (unset URL = run commands in this process).
    code_repos: str | None = None
    code_workdir: str = "/work"
    # Folder of the host (mounted) where MAD creates new projects from its architecture templates
    # (code/projects.py); unset: no new projects.
    projects_root: str | None = None
    runner_url: str | None = None
    runner_token: SecretStr | None = None
    # Releases (releases.py): run the environments' deploy/healthCheck/rollback commands. Off by
    # default. They run in this runner (another mad-runner instance, with the network and the
    # credentials the deployments need); unset: the code runner above.
    deploy_enabled: bool = False
    deploy_runner_url: str | None = None
    deploy_runner_token: SecretStr | None = None
    code_max_fix_iterations: int = Field(default=5, ge=1, le=10)
    # A failed regression/verification check is run again on the same tree this many times; one that
    # then passes is "flaky". `fail` (default) still blocks and says so; `pass` accepts it, flagged.
    code_flaky_reruns: int = Field(default=1, ge=0, le=3)
    code_flaky_policy: Literal["fail", "pass"] = "fail"
    code_command_timeout_s: int = Field(default=600, ge=5, le=3_600)
    code_cpu_s: int = Field(default=900, ge=10)
    code_memory_mb: int = Field(default=4_096, ge=256)
    code_max_file_bytes: int = Field(default=1_000_000, ge=1_000)
    # Delegation to Claude Code (repositories with "claudeCode": true): the mad-claude service,
    # or the `claude` executable in this process when no URL is set.
    claude_url: str | None = None
    claude_token: SecretStr | None = None
    claude_executable: str | None = None
    claude_model: str = "sonnet"
    claude_max_turns: int = Field(default=40, ge=1, le=200)
    claude_timeout_s: int = Field(default=1_800, ge=60, le=7_200)

    # Media (phase 11.4) on NVIDIA's hosted API: image generation (FLUX) and image-to-video
    # (Stable Video Diffusion). The key comes from MAD_MEDIA_API_KEY (else MAD_VLLM_API_KEY).
    media_enabled: bool = False
    media_api_key: SecretStr | None = None
    media_url: str = "https://ai.api.nvidia.com/v1/genai"
    media_status_url: str = "https://api.nvcf.nvidia.com/v2/nvcf/pexec/status"
    image_model: str = "black-forest-labs/flux.1-dev"
    video_model: str = "stabilityai/stable-video-diffusion"
    media_poll_timeout_s: int = Field(default=600, ge=30, le=3_600)
    media_max_per_task: int = Field(default=4, ge=1, le=20)
    usd_per_image: float = Field(default=0.0, ge=0)
    usd_per_video: float = Field(default=0.0, ge=0)
    max_media_bytes: int = Field(default=50_000_000, ge=1_000_000)
    # Optional ComfyUI server for images instead of NVIDIA (media_comfy.py): its URL and a workflow
    # in API format with "{{prompt}}" (and optionally "{{width}}", "{{height}}", "{{seed}}").
    comfyui_enabled: bool = False
    comfyui_url: str = "http://comfyui:8188"
    comfyui_workflow: str | None = None
    comfyui_model: str = "comfyui"

    # Memory (phase 11.7): verified answers are remembered for their employee (auto) and agents
    # can search them; decisions can be shared with the department.
    memory_enabled: bool = True
    memory_auto: bool = True
    memory_collection: str = "mad_memory"
    # OCR of scanned PDF pages and of images uploaded to the knowledge base (documents.py).
    ocr_enabled: bool = False
    ocr_command: str = "tesseract"
    ocr_languages: str = "spa+eng"
    ocr_max_pages: int = Field(default=30, ge=1, le=300)
    # Days a new memory is recalled (0: always) and the half-life of its weight in recall (0: no fading).
    memory_ttl_days: int = Field(default=0, ge=0, le=3_650)
    memory_half_life_days: int = Field(default=180, ge=0, le=3_650)

    # External A2A agents the `remote` agent may use (see a2a_client.py).
    a2a_agents: str | None = None

    # Public base URL of this MAD (Agent Card, links in A2A artifacts); default: the request's.
    public_url: str | None = None

    # Sandbox for artifacts.
    max_artifact_bytes: int = Field(default=5_000_000, ge=1_000)

    # Observability: `/metrics` needs this bearer token (unset = route disabled); JSON logs.
    metrics_token: SecretStr | None = None
    log_json: bool = False
    # OpenTelemetry traces (extra `otel`): OTLP/HTTP collector, e.g. http://jaeger:4318. Unset = no traces.
    otel_endpoint: str | None = None

    cors_origins: list[str] = ["tauri://localhost", "http://tauri.localhost", "http://localhost:1420"]

    def work_endpoint(self) -> Endpoint:
        return self.work or self.plan

    def vllm_key(self) -> str:
        return self.vllm_api_key.get_secret_value() if self.vllm_api_key else "unused"

    def endpoints(self) -> list[Endpoint]:
        cloud = self.code_cloud if self.code_cloud_enabled else None
        return [
            e for e in (self.plan, self.work, self.code, cloud, self.vision, self.guard, self.embed) if e is not None
        ]

    def media_key(self) -> str:
        key = self.media_api_key or self.vllm_api_key
        return key.get_secret_value() if key else ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
