"""Goal, task and event shapes of the `/v1` API (camelCase JSON). Clients such as MADI parse
them; new fields are allowed, breaking changes go to `/v2` (see docs/api.md)."""

from __future__ import annotations

import time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

GoalState = Literal[
    "planning", "proposed", "running", "paused", "synthesizing", "verifying", "done", "failed", "cancelled"
]
TaskState = Literal["queued", "running", "waitingApproval", "waitingUser", "done", "failed", "cancelled"]
TaskKind = Literal["planned", "synthesis", "verification"]
LogKind = Literal["info", "tool", "warn", "error"]
Autonomy = Literal["advisor", "assistant", "autonomous"]
ACTIVE: frozenset[str] = frozenset({"planning", "running", "paused", "synthesizing", "verifying"})
MAX_LOG = 200
MAX_LOG_CHARS = 500


def now_ms() -> int:
    return int(time.time() * 1000)


class Camel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    def dump(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, mode="json")


class Usage(Camel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


class LogLine(Camel):
    at: int
    kind: LogKind
    text: str


class ProviderReceipt(Camel):
    """One accounted response, not a claim that the user's requested action succeeded."""

    id: str
    task_id: str | None
    attempt: int | None
    provider: str
    model: str
    recorded_at: int
    cost_usd: float
    usage: Usage
    operation: Literal["response", "image", "video"] = "response"
    artifact_id: str | None = None


class SkillRef(Camel):
    model_config = ConfigDict(**Camel.model_config, extra="forbid", strict=True, frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")
    version: int = Field(ge=1)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class WorkflowStep(Camel):
    stage: Literal["initialChecks", "implementation", "review", "verification", "apply"]
    status: Literal["running", "completed", "failed", "skipped"]
    at: int
    reused: bool = False


class Task(Camel):
    id: str
    agent: str
    template_id: str | None = None
    template_version: int | None = None
    skills: list[SkillRef] = Field(default_factory=list, max_length=3)
    repository_parent_task_id: str | None = None
    repository_parent_task_ids: list[str] = Field(default_factory=list, max_length=30)
    repository_base_commit: str | None = None
    repository_merge_parents: list[str] = Field(default_factory=list, max_length=30)
    repository_result_commit: str | None = None
    instance_created_at: int | None = None
    expires_at: int | None = None
    token_budget: int | None = None
    budget_usd: float | None = None
    title: str
    instructions: str = ""
    depends_on: list[str] = Field(default_factory=list)
    kind: TaskKind = "planned"
    state: TaskState = "queued"
    attempts: int = 0
    provider: str | None = None
    model: str | None = None
    started_at: int | None = None
    ended_at: int | None = None
    cost_usd: float = 0.0
    usage: Usage = Field(default_factory=Usage)
    result: str | None = None
    error: str | None = None
    retry_context: str | None = None
    artifacts: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    log: list[LogLine] = Field(default_factory=list)
    # Policy: risk of the task (from its agent) and whether it waits for the employee's approval.
    risk: str = "low"
    requires_approval: bool = False
    # Per-task limit asked by the planner (never above MAD_TASK_TIMEOUT_S).
    timeout_s: int | None = None
    # Code tasks on a repository: every test run of the fix loop and the resulting diff
    # ({artifactId, branch, files, insertions, deletions, sha256, commit, pushed}).
    tests: list[dict[str, Any]] = Field(default_factory=list)
    diff: dict[str, Any] | None = None
    execution_environment: Literal["mad-runner", "mad-process", "unknown"] = "unknown"
    workflow_steps: list[WorkflowStep] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_repository_parents(self) -> Task:
        if not self.repository_parent_task_ids and self.repository_parent_task_id:
            self.repository_parent_task_ids = [self.repository_parent_task_id]
        return self

    def push_log(self, kind: LogKind, text: str) -> LogLine:
        line = LogLine(
            at=now_ms(), kind=kind, text=text if len(text) <= MAX_LOG_CHARS else text[: MAX_LOG_CHARS - 1] + "…"
        )
        self.log = [*self.log, line][-MAX_LOG:]
        return line

    def light(self) -> dict[str, Any]:
        """Task as sent in events: without its log (logs travel as `log` events)."""
        data = self.dump()
        data["log"] = []
        data.pop("retryContext", None)
        return data


class Evidence(Camel):
    id: str
    collection: str
    collection_name: str
    source: str
    start_line: int
    end_line: int
    heading: str | None = None
    excerpt: str
    task_id: str
    root: str = ""
    # Provenance of the excerpt's document: who uploaded it and how much it is trusted.
    doc_id: str = ""
    trust: str = "member"
    # Web excerpts (trust "web"): when MAD read the page; the URL is `source`.
    retrieved_at: int | None = None


class ClaimCheck(Camel):
    claim: str
    status: Literal["supported", "unsupported", "contradicted"]
    sources: list[str] = Field(default_factory=list)
    note: str = ""


class SourceConflict(Camel):
    """Two or more excerpts that disagree about the same point, whatever the answer says (P5-02)."""

    topic: str
    sources: list[str]
    note: str = ""


class Verification(Camel):
    supported: int
    unsupported: int
    contradicted: int
    claims: list[ClaimCheck]
    summary: str
    conflicts: list[SourceConflict] = Field(default_factory=list)


class Artifact(Camel):
    id: str
    task_id: str
    name: str
    kind: Literal["markdown", "text", "json", "image", "video"]
    size: int
    path: str
    created_at: int
    mime_type: str = "text/markdown"
    # How an image or video was made (prompt, seed, model) — shown in the gallery.
    meta: dict[str, Any] = Field(default_factory=dict)


class Attachment(Camel):
    name: str
    text: str = ""
    # Phase 11.4: files as base64 (`data`). PDF and DOCX become `text`; images are kept in the
    # goal's workspace (`path`) for the vision and video agents.
    data: str | None = None
    mime_type: str | None = None
    path: str | None = None


ChatModel = Literal["auto", "plan", "work", "code", "vision"]


class LocalProject(Camel):
    # Native MADI capability; MAD never accesses this path on its server.
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    path: str = Field(min_length=1, max_length=4096)
    name: str = Field(min_length=1, max_length=256)
    git: bool = False
    branch: str | None = Field(default=None, max_length=512)
    commit: str | None = Field(default=None, max_length=64)
    dirty: bool = False


class Goal(Camel):
    id: str
    title: str
    text: str
    attachments: list[Attachment] = Field(default_factory=list)
    project_root: str | None = None
    autonomy: Autonomy = "assistant"
    budget_usd: float = 0.0
    # Deprecated: an unbounded daily override. Kept so stored goals load; no longer honoured.
    allow_over_daily: bool = False
    # Daily ceilings the employee approved for this goal (0 = the normal daily limit).
    daily_token_allowance: int = 0
    daily_usd_allowance: float = 0.0
    locale: Literal["es", "en"] = "es"
    state: GoalState = "planning"
    created_at: int = Field(default_factory=now_ms)
    updated_at: int = Field(default_factory=now_ms)
    plan_summary: str = ""
    tasks: list[Task] = Field(default_factory=list)
    # Approved team request, persisted with the existing goal JSON for restart recovery.
    team: list[dict[str, Any]] = Field(default_factory=list)
    team_mode: Literal["manual", "auto"] = "manual"
    workflow: Literal["coding-v1", "project-v1"] | None = None
    project_blueprint: dict[str, Any] = Field(default_factory=dict)
    project_delivery: dict[str, Any] = Field(default_factory=dict)
    project_assessment: dict[str, Any] = Field(default_factory=dict)
    answer: str | None = None
    verification: Verification | None = None
    verification_answer_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    evidence: list[Evidence] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)
    spent_usd: float = 0.0
    usage: Usage = Field(default_factory=Usage)
    provider_receipts: list[ProviderReceipt] = Field(default_factory=list, max_length=500)
    provider_receipts_total: int = 0
    error: str | None = None
    # Repository the code agent works on (phase 11.3), one of the operator's.
    repo: str | None = None
    local_project: LocalProject | None = None
    chat_model: ChatModel = "auto"
    # Phase 11.7: the goal this one continues, and the answer style from the preferences.
    follow_up: str | None = None
    # "documents": plan of agents over the knowledge base, cited and checked (the default).
    # "chat": a general conversation with tools, PC actions through MADI (chat_mode.py).
    mode: Literal["documents", "chat"] = "documents"
    # Chat: tools MADI offers and runs (integrations int_*, MCP mcp_*; see chat_mode.ClientTool).
    client_tools: list[dict[str, Any]] = Field(default_factory=list)
    style: str | None = None
    # Where the goal came from (api, mcp, a2a) and the A2A context it belongs to.
    origin: str = "api"
    context_id: str | None = None
    # Why a `paused` goal waits: "approval" (a task or tool) or "budget".
    pause_reason: str | None = None
    # SHA-256 of the validated plan (also in the audit chain) and the estimate before running.
    plan_hash: str = ""
    estimated_tokens: int = 0
    estimated_usd: float = 0.0
    # Server-only fields (not part of the desktop schema; ignored by its parser).
    owner_id: str = ""
    department_id: str = ""
    token_budget: int = 0

    def task(self, task_id: str) -> Task | None:
        return next((t for t in self.tasks if t.id == task_id), None)

    def summary(self) -> dict[str, Any]:
        planned = [t for t in self.tasks if t.kind == "planned"]
        return {
            "id": self.id,
            "title": self.title,
            "state": self.state,
            "autonomy": self.autonomy,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "spentUsd": self.spent_usd,
            "budgetUsd": self.budget_usd,
            "tasks": len(planned),
            "done": sum(t.state == "done" for t in planned),
            "failed": sum(t.state == "failed" for t in planned),
            "error": self.error,
            "pauseReason": self.pause_reason,
        }

    def ready(self) -> list[str]:
        done = {t.id for t in self.tasks if t.state == "done"}
        return [
            t.id
            for t in self.tasks
            if t.kind == "planned" and t.state == "queued" and all(d in done for d in t.depends_on)
        ]

    def cascade_blocked(self) -> list[str]:
        """Cancels queued tasks that (transitively) depend on a failed or cancelled task."""
        changed: list[str] = []
        while True:
            dead = {t.id for t in self.tasks if t.state in ("failed", "cancelled")}
            blocked = [
                t
                for t in self.tasks
                if t.kind == "planned" and t.state == "queued" and any(d in dead for d in t.depends_on)
            ]
            if not blocked:
                return changed
            for t in blocked:
                t.state = "cancelled"
                t.ended_at = now_ms()
                t.error = "a task it depends on did not finish"
                changed.append(t.id)

    def planned_terminal(self) -> bool:
        return all(t.state in ("done", "failed", "cancelled") for t in self.tasks if t.kind == "planned")

    def reset_for_retry(self, task_id: str) -> list[str]:
        if self.workflow == "project-v1":
            self.project_delivery = {}
            self.project_assessment = {}
            if task_id == "design":
                self.project_blueprint = {}
        reset: list[str] = []
        frontier = [task_id]
        while frontier:
            current = frontier.pop()
            t = self.task(current)
            if t is None or t.state not in ("failed", "cancelled"):
                continue
            dependents = [x.id for x in self.tasks if current in x.depends_on and x.state == "cancelled"]
            t.retry_context = t.error[:1_000] if t.error else None
            t.state, t.error, t.ended_at, t.attempts = "queued", None, None, 0
            t.workflow_steps = []
            reset.append(current)
            frontier.extend(dependents)
        return reset


def event(kind: str, **fields: Any) -> dict[str, Any]:
    """A `madi:mad` event: `{"type": kind, ...camelCase fields}`."""
    out: dict[str, Any] = {"type": kind}
    for key, value in fields.items():
        out[to_camel(key)] = value.dump() if isinstance(value, Camel) else value
    return out
