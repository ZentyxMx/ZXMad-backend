"""Operator configuration of MCP servers (`MAD_MCP_CONFIG`, JSON) and tool classification.

Only the operator decides which MCP servers exist, which departments may use them and how
their tools are classified. Secrets are never written in the file: values like
`"env:GITHUB_TOKEN"` are read from MAD's environment when connecting.

    {
      "servers": {
        "tickets": {
          "transport": "http",                       // http (Streamable HTTP) | sse | stdio
          "url": "https://tickets.internal/mcp",
          "headers": {"Authorization": "env:TICKETS_MCP_AUTH"},
          "departments": ["*"],                      // or department ids
          "timeoutS": 60,
          "trustAnnotations": false,                 // true: use the server's readOnlyHint etc.
          "tools": {
            "include": [],                           // empty = all
            "exclude": ["delete_ticket"],
            "classes": {"search_tickets": "READ", "create_ticket": "EXTERNAL_SIDE_EFFECT"}
          }
        },
        "local-files": {"transport": "stdio", "command": "uvx", "args": ["some-mcp-server"],
                        "env": {"API_KEY": "env:SOME_KEY"}}
      }
    }

Classification (docs/plan-maestro.md §15): the operator's `classes` win. Otherwise, MCP tool
annotations are untrusted hints, so they are only used when the operator sets
`trustAnnotations`; without them every tool counts as EXTERNAL_SIDE_EFFECT, which asks for
approval in the assistant level. Only READ tools run without asking.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

from .policy import ActionClass

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


class McpConfigError(Exception):
    pass


class ToolRules(BaseModel):
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    classes: dict[str, ActionClass] = Field(default_factory=dict)


class ServerConfig(BaseModel):
    transport: Literal["http", "sse", "stdio"]
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    departments: list[str] = Field(default_factory=lambda: ["*"])
    timeout_s: int = Field(default=60, ge=1, le=900, alias="timeoutS")
    trust_annotations: bool = Field(default=False, alias="trustAnnotations")
    tools: ToolRules = Field(default_factory=ToolRules)
    # Phase 11.8: specialist agents that also use this server ("scrum" for the backlog, "ops" for
    # CI/CD and integrations). The generic `mcp` agent always sees every server of the department.
    roles: list[str] = Field(default_factory=list)

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def _shape(self) -> ServerConfig:
        if self.transport in ("http", "sse"):
            if not self.url or urlsplit(self.url).scheme not in ("http", "https"):
                raise ValueError("http and sse servers need an http(s) url")
        elif not self.command:
            raise ValueError("stdio servers need a command")
        return self

    @field_validator("headers", "env")
    @classmethod
    def _no_inline_secrets(cls, values: dict[str, str]) -> dict[str, str]:
        for key, value in values.items():
            if _looks_secret(key) and not value.startswith("env:"):
                raise ValueError(f'{key!r} looks like a secret: write it as "env:VARIABLE", not inline')
        return values

    def allowed_for(self, department_id: str) -> bool:
        return "*" in self.departments or department_id in self.departments

    def host(self) -> str | None:
        return (urlsplit(self.url).hostname or "").lower() if self.url else None

    def resolved_headers(self) -> dict[str, str]:
        return {k: resolve(v) for k, v in self.headers.items()}

    def resolved_env(self) -> dict[str, str]:
        return {k: resolve(v) for k, v in self.env.items()}

    def wants(self, tool: str) -> bool:
        if tool in self.tools.exclude:
            return False
        return not self.tools.include or tool in self.tools.include


class McpConfig(BaseModel):
    servers: dict[str, ServerConfig] = Field(default_factory=dict)

    @field_validator("servers")
    @classmethod
    def _names(cls, servers: dict[str, ServerConfig]) -> dict[str, ServerConfig]:
        for name in servers:
            if not _NAME.match(name):
                raise ValueError(f"invalid server name {name!r}: 1-40 lowercase letters, digits, '-' or '_'")
        return servers

    def hosts(self) -> set[str]:
        return {h for s in self.servers.values() if (h := s.host())}


def _looks_secret(key: str) -> bool:
    return bool(re.search(r"auth|token|key|secret|password|cookie", key, re.IGNORECASE))


def resolve(value: str) -> str:
    """`env:NAME` → the value of NAME in MAD's environment (empty if unset)."""
    if value.startswith("env:"):
        return os.environ.get(value[4:], "")
    return value


def load(path: str | None) -> McpConfig:
    if not path:
        return McpConfig()
    file = Path(path)
    if not file.is_file():
        return McpConfig()
    try:
        return McpConfig.model_validate(json.loads(file.read_text(encoding="utf-8") or "{}"))
    except (ValueError, json.JSONDecodeError) as e:
        raise McpConfigError(f"invalid MCP configuration in {path}: {e}") from e


def classify(server: ServerConfig, tool: str, annotations: dict[str, Any] | None) -> ActionClass:
    """The action class of one tool (see the module docstring)."""
    if tool in server.tools.classes:
        return server.tools.classes[tool]
    if not server.trust_annotations:
        return ActionClass.EXTERNAL_SIDE_EFFECT
    annotations = annotations or {}
    if annotations.get("readOnlyHint") is True:
        return ActionClass.READ
    # Spec defaults for non-read-only tools: destructiveHint=true, openWorldHint=true.
    if annotations.get("destructiveHint", True):
        return ActionClass.DESTRUCTIVE
    if annotations.get("openWorldHint", True):
        return ActionClass.EXTERNAL_SIDE_EFFECT
    return ActionClass.WRITE
