"""Request bodies of the `/v1` routes."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from ..agent_factory import TeamTask
from ..models import Attachment, Camel, ChatModel, LocalProject

MAX_DOC_CHARS = 1_000_000


class ClientToolIn(Camel):
    name: str = Field(min_length=3, max_length=64)
    description: str = Field(default="", max_length=1_000)
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    access: Literal["read", "write"] = "write"
    critical: bool = False


class SubmitIn(Camel):
    text: str
    team: list[TeamTask] = Field(default_factory=list, max_length=30)
    team_mode: Literal["manual", "auto"] = "manual"
    workflow: Literal["coding-v1", "project-v1"] | None = None
    attachments: list[Attachment] = Field(default_factory=list, max_length=5)
    autonomy: str | None = None
    # Unset: the employee's preference, else Spanish.
    locale: str | None = None
    # Phase 11.7: the goal this one continues (its question and answer become context).
    follow_up: str | None = Field(default=None, max_length=64)
    # One of the operator's repositories (GET /v1/repos) for code tasks.
    repo: str | None = Field(default=None, max_length=40)
    # "documents" (plan of agents over the knowledge base) or "chat" (general, with PC actions).
    mode: Literal["documents", "chat"] = "documents"
    local_project: LocalProject | None = None
    chat_model: ChatModel = "auto"
    # Chat: the employee's integrations and MCP tools MADI can run for it (chat_mode.ClientTool).
    client_tools: list[ClientToolIn] = Field(default_factory=list, max_length=80)


class ClientResultIn(Camel):
    """What MADI did with a PC action: done (`ok`), failed, or denied by the employee."""

    ok: bool = False
    denied: bool = False
    output: str = Field(default="", max_length=60_000)


class ReplyIn(Camel):
    text: str = Field(max_length=4_000)


class ApproveIn(Camel):
    allow: bool
    # The hash shown on the card: required when the card has an action, which is the only one decided.
    action_hash: str | None = Field(default=None, max_length=64)


class DeploymentPlanIn(Camel):
    repo: str = Field(min_length=1, max_length=64)
    environment: Literal["development", "staging", "production"]
    commit: str = Field(min_length=40, max_length=64)


class DeploymentIn(DeploymentPlanIn):
    pass


class ProjectIn(Camel):
    """A new project from one of MAD's architecture templates (code/projects.py)."""

    name: str = Field(min_length=2, max_length=40)
    architecture: str = Field(min_length=1, max_length=40)
    # The employee's own architecture (template ), or notes for a ready-made one.
    custom_architecture: str | None = Field(default=None, max_length=8_000)


class DocumentIn(Camel):
    name: str = Field(min_length=1, max_length=300)
    text: str = ""
    # Phase 11.4: a PDF or DOCX as base64 instead of `text` (its text is indexed).
    data: str | None = None
    mime_type: str | None = None


class PreferencesIn(Camel):
    locale: Literal["es", "en"] | None = None
    autonomy: Literal["advisor", "assistant", "autonomous"] | None = None
    style: Literal["concise", "detailed"] | None = None


class RememberIn(Camel):
    scope: Literal["me", "department"] = "me"


class TokenIn(Camel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1)
    ttl_days: int = Field(default=30, ge=1, le=365)


class SearchIn(Camel):
    query: str = Field(min_length=1, max_length=500)
    k: int = Field(8, ge=1, le=30)
