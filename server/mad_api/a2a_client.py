"""MAD as an A2A client (phase 11.6): the `remote` agent delegates to external agents the
operator lists in `MAD_A2A_AGENTS` (JSON). Protocol v1.0, JSON-RPC binding.

    {
      "agents": {
        "legal": {
          "card": "https://legal.internal/.well-known/agent-card.json",
          "auth": "env:LEGAL_A2A_TOKEN",          // sent as Bearer; never inline
          "departments": ["*"],
          "class": "EXTERNAL_SIDE_EFFECT",        // or READ for agents that only answer questions
          "timeoutS": 300
        }
      }
    }

- Each call goes through the policy: `READ` agents run at once, anything else waits for an
  approval `remote` bound to the exact message. Results pass the Safety Guard and arrive as data.
- The HTTP client is sealed to the agent's card host and its JSON-RPC host; remote URL parts in
  answers are listed, never fetched.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, field_validator

from .llm import redact
from .mcp_config import resolve
from .policy import ActionClass
from .seal import SealedTransport

TERMINAL = {"TASK_STATE_COMPLETED", "TASK_STATE_FAILED", "TASK_STATE_CANCELED", "TASK_STATE_REJECTED"}
STOPS = TERMINAL | {"TASK_STATE_INPUT_REQUIRED", "TASK_STATE_AUTH_REQUIRED"}


class RemoteError(Exception):
    pass


class RemoteConfig(BaseModel):
    card: str
    auth: str | None = None
    departments: list[str] = Field(default_factory=lambda: ["*"])
    cls: ActionClass = Field(default=ActionClass.EXTERNAL_SIDE_EFFECT, alias="class")
    timeout_s: int = Field(default=300, ge=5, le=3_600, alias="timeoutS")

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @field_validator("card")
    @classmethod
    def _https(cls, url: str) -> str:
        if urlsplit(url).scheme not in ("http", "https"):
            raise ValueError("the agent card must be an http(s) URL")
        return url

    @field_validator("auth")
    @classmethod
    def _env(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("env:"):
            raise ValueError('auth must be "env:VARIABLE" (no inline secrets)')
        return value

    def allowed_for(self, department_id: str) -> bool:
        return "*" in self.departments or department_id in self.departments


class AgentsConfig(BaseModel):
    agents: dict[str, RemoteConfig] = Field(default_factory=dict)


def load(path: str | None) -> AgentsConfig:
    if not path or not Path(path).is_file():
        return AgentsConfig()
    return AgentsConfig.model_validate(json.loads(Path(path).read_text(encoding="utf-8") or "{}"))


@dataclass
class RemoteAgent:
    name: str
    description: str
    skills: list[str]
    rpc_url: str
    cls: ActionClass


@dataclass
class RemoteAnswer:
    state: str
    text: str
    task_id: str


class RemoteAgents:
    def __init__(self, config: AgentsConfig):
        self.config = config
        self.cards: dict[str, RemoteAgent] = {}
        self.errors: dict[str, str] = {}

    def _client(self, cfg: RemoteConfig, hosts: set[str]) -> httpx.AsyncClient:
        headers = {"A2A-Version": "1.0"}
        if cfg.auth:
            headers["Authorization"] = f"Bearer {resolve(cfg.auth)}"
        return httpx.AsyncClient(
            transport=SealedTransport(httpx.AsyncHTTPTransport(), frozenset(hosts)),
            headers=headers,
            timeout=httpx.Timeout(30.0, read=float(cfg.timeout_s)),
        )

    async def refresh(self) -> None:
        """Reads every agent card (failures are kept as errors, the agent is just unavailable)."""
        for name, cfg in self.config.agents.items():
            try:
                self.cards[name] = await self._read_card(name, cfg)
                self.errors.pop(name, None)
            except Exception as e:
                self.cards.pop(name, None)
                self.errors[name] = redact(f"{type(e).__name__}: {e}")[:300]

    async def _read_card(self, name: str, cfg: RemoteConfig) -> RemoteAgent:
        host = urlsplit(cfg.card).hostname or ""
        async with self._client(cfg, {host}) as http:
            async with http.stream("GET", cfg.card) as response:
                response.raise_for_status()
                content = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65_536):
                    content.extend(chunk)
                    if len(content) > 1_048_576:
                        raise RemoteError("the agent card exceeds the size limit")
                card = json.loads(content)
        iface = next(
            (
                i
                for i in card.get("supportedInterfaces") or []
                if i.get("protocolBinding") == "JSONRPC" and str(i.get("protocolVersion", "")).startswith("1.")
            ),
            None,
        )
        if iface is None:
            raise RemoteError("no A2A 1.0 JSON-RPC interface in the agent card")
        rpc = urlsplit(str(iface["url"]))
        if rpc.scheme not in ("http", "https") or not rpc.hostname:
            raise RemoteError("invalid JSON-RPC URL in the agent card")
        return RemoteAgent(
            name=name,
            description=str(card.get("description", ""))[:500],
            skills=[str(s.get("name") or s.get("id")) for s in card.get("skills") or []][:20],
            rpc_url=str(iface["url"]),
            cls=cfg.cls,
        )

    async def health(self) -> bool:
        """Read configured cards only; do not send tasks, refresh routing, or expose card content."""
        slots = asyncio.Semaphore(8)

        async def check(name: str, cfg: RemoteConfig) -> bool:
            async with slots:
                try:
                    async with asyncio.timeout(4):
                        await self._read_card(name, cfg)
                    return True
                except Exception:
                    return False

        results = await asyncio.gather(*(check(name, cfg) for name, cfg in self.config.agents.items()))
        return bool(results) and all(results)

    def available(self, department_id: str) -> list[RemoteAgent]:
        return [a for n, a in self.cards.items() if self.config.agents[n].allowed_for(department_id)]

    def status(self, department_id: str) -> list[dict[str, Any]]:
        out = []
        for name, cfg in self.config.agents.items():
            if not cfg.allowed_for(department_id):
                continue
            card = self.cards.get(name)
            out.append(
                {
                    "name": name,
                    "available": card is not None,
                    "description": card.description if card else "",
                    "skills": card.skills if card else [],
                    "class": cfg.cls.value,
                    "error": self.errors.get(name),
                }
            )
        return out

    async def ask(self, name: str, text: str, cancelled: Any) -> RemoteAnswer:
        agent = self.cards.get(name)
        if agent is None:
            raise RemoteError(f"remote agent {name} is unavailable")
        cfg = self.config.agents[name]
        hosts = {urlsplit(cfg.card).hostname or "", urlsplit(agent.rpc_url).hostname or ""}
        message = {"messageId": f"mad-{uuid.uuid4().hex}", "role": "ROLE_USER", "parts": [{"text": text}]}
        async with self._client(cfg, hosts) as http:

            async def call(method: str, params: dict[str, Any]) -> dict[str, Any]:
                r = await http.post(
                    agent.rpc_url, json={"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method, "params": params}
                )
                data = r.json()
                if "error" in data:
                    raise RemoteError(f"{name}: {data['error'].get('message', 'error')}")
                return data["result"]

            result = await call("SendMessage", {"message": message, "configuration": {"returnImmediately": True}})
            if "message" in result:
                return RemoteAnswer("TASK_STATE_COMPLETED", _text(result["message"].get("parts")), "")
            task = result["task"]
            deadline = time.monotonic() + cfg.timeout_s
            while task["status"]["state"] not in STOPS:
                if cancelled():
                    await call("CancelTask", {"id": task["id"]})
                    raise RemoteError("cancelled")
                if time.monotonic() > deadline:
                    raise RemoteError(f"{name} took more than {cfg.timeout_s}s")
                await asyncio.sleep(1.0)
                task = await call("GetTask", {"id": task["id"]})
        return RemoteAnswer(task["status"]["state"], _task_text(task), task["id"])


def _text(parts: list[dict[str, Any]] | None) -> str:
    out = []
    for p in parts or []:
        if "text" in p:
            out.append(str(p["text"]))
        elif "data" in p:
            out.append(json.dumps(p["data"], ensure_ascii=False)[:20_000])
        elif "url" in p:
            out.append(f"[remote file {p.get('filename') or ''} at {p['url']} (not fetched)]")
        elif "raw" in p:
            out.append(f"[inline file {p.get('filename') or ''} {p.get('mediaType') or ''} omitted]")
    return "\n".join(out)


def _task_text(task: dict[str, Any]) -> str:
    parts = []
    status_msg = (task.get("status") or {}).get("message")
    completed = (task.get("status") or {}).get("state") == "TASK_STATE_COMPLETED"
    if status_msg and not (completed and task.get("artifacts")):
        parts.append(_text(status_msg.get("parts")))
    for a in task.get("artifacts") or []:
        parts.append(f"## {a.get('name') or a.get('artifactId')}\n{_text(a.get('parts'))}")
    return "\n\n".join(p for p in parts if p.strip())
