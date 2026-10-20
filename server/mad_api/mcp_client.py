"""MCP client (phase 11.2): long-lived sessions with the operator's MCP servers over stdio,
Streamable HTTP or SSE, their tool catalogs and the calls agents make (always authorized by
the brain first, see `Brain._mcp_call`). Verified against the `mcp` SDK 1.28.1 (protocol
2025-11-25).

- Each server's session is owned by one asyncio task: the SDK's transports use anyio task
  groups, which must be entered and exited in the same task.
- HTTP and SSE go through a sealed httpx client that only reaches that server's host (also
  after redirects).
- stdio servers get the SDK's minimal environment plus only the variables the operator
  configured, and run in their own folder under `MAD_MCP_WORKDIR`.
- A server that fails stays "error" with a redacted message; the next call tries to reconnect.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from .llm import redact
from .mcp_config import McpConfig, ServerConfig, classify
from .policy import ActionClass
from .seal import SealedTransport

log = logging.getLogger("mad")
MAX_TOOLS_PER_SERVER = 200


class McpUnavailable(Exception):
    pass


@dataclass(frozen=True)
class McpTool:
    server: str
    name: str
    description: str
    input_schema: dict[str, Any]
    cls: ActionClass
    annotations: dict[str, Any] = field(default_factory=dict)

    @property
    def qualified(self) -> str:
        return f"{self.server}.{self.name}"

    def schema_preview(self, limit: int = 300) -> str:
        props = self.input_schema.get("properties") or {}
        required = set(self.input_schema.get("required") or [])
        parts = [
            f"{name}{'' if name in required else '?'}:{(spec or {}).get('type', 'any')}"
            for name, spec in props.items()
            if isinstance(name, str)
        ]
        text = "{" + ", ".join(parts) + "}"
        return text if len(text) <= limit else text[: limit - 1] + "…}"

    def dump(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "qualified": self.qualified,
            "description": self.description,
            "class": self.cls.value,
            "inputSchema": self.input_schema,
        }


@dataclass
class McpResult:
    text: str
    is_error: bool


def render(result: types.CallToolResult) -> McpResult:
    """A tool result as plain text for an agent; binary content is described, not included."""
    parts: list[str] = []
    for c in result.content:
        if isinstance(c, types.TextContent):
            parts.append(c.text)
        elif isinstance(c, types.ImageContent | types.AudioContent):
            parts.append(f"[{c.type} {c.mimeType}, {len(c.data) * 3 // 4} bytes omitted]")
        elif isinstance(c, types.EmbeddedResource):
            res = c.resource
            if isinstance(res, types.TextResourceContents):
                parts.append(f"[resource {res.uri}]\n{res.text}")
            else:
                parts.append(f"[binary resource {res.uri} omitted]")
        elif isinstance(c, types.ResourceLink):
            parts.append(f"[resource link {c.uri}]")
    if not parts and result.structuredContent is not None:
        parts.append(json.dumps(result.structuredContent, ensure_ascii=False, default=str))
    return McpResult("\n".join(parts).strip(), bool(result.isError))


def _sealed(host: str, headers: dict[str, str] | None, timeout: httpx.Timeout | None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=SealedTransport(httpx.AsyncHTTPTransport(), frozenset({host})),
        headers=headers,
        timeout=timeout or httpx.Timeout(30.0, read=300.0),
        follow_redirects=True,
    )


class Connection:
    def __init__(self, name: str, cfg: ServerConfig, workdir: Path):
        self.name = name
        self.cfg = cfg
        self.workdir = workdir
        self.status = "stopped"  # connecting | ready | error | stopped
        self.error: str | None = None
        self.tools: list[McpTool] = []
        self.session: ClientSession | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def _transport(self, stack: contextlib.AsyncExitStack) -> AsyncIterator[tuple[Any, Any]]:
        cfg = self.cfg
        if cfg.transport == "stdio":
            folder = self.workdir / self.name
            folder.mkdir(parents=True, exist_ok=True)
            errlog = stack.enter_context((folder / "stderr.log").open("a", encoding="utf-8"))
            params = StdioServerParameters(
                command=cfg.command or "", args=cfg.args, env=cfg.resolved_env(), cwd=str(folder)
            )
            async with stdio_client(params, errlog=errlog) as (read, write):
                yield read, write
        elif cfg.transport == "http":
            client = _sealed(cfg.host() or "", cfg.resolved_headers(), None)
            await stack.enter_async_context(client)
            async with streamable_http_client(cfg.url or "", http_client=client) as (read, write, _):
                yield read, write
        else:
            host = cfg.host() or ""

            def factory(
                headers: dict[str, str] | None = None,
                timeout: httpx.Timeout | None = None,
                auth: httpx.Auth | None = None,
            ) -> httpx.AsyncClient:
                client = _sealed(host, headers, timeout)
                if auth is not None:
                    client.auth = auth
                return client

            async with sse_client(cfg.url or "", headers=cfg.resolved_headers(), httpx_client_factory=factory) as (
                read,
                write,
            ):
                yield read, write

    async def _run(self) -> None:
        try:
            async with contextlib.AsyncExitStack() as stack:
                read, write = await stack.enter_async_context(self._transport(stack))
                session = await stack.enter_async_context(ClientSession(read, write))
                await asyncio.wait_for(session.initialize(), timeout=self.cfg.timeout_s)
                self.tools = await asyncio.wait_for(self._list_tools(session), timeout=self.cfg.timeout_s)
                self.session, self.status, self.error = session, "ready", None
                self._ready.set()
                log.info("mcp server %s ready with %d tools", self.name, len(self.tools))
                await self._stop.wait()
        except asyncio.CancelledError:
            raise
        except BaseException as e:  # anyio wraps transport failures in exception groups
            self.status, self.error = "error", redact(f"{type(e).__name__}: {_message(e)}")[:300]
            log.warning("mcp server %s unavailable: %s", self.name, self.error)
        finally:
            self.session = None
            if self.status == "ready":
                self.status = "stopped"
            self._ready.set()

    async def _list_tools(self, session: ClientSession) -> list[McpTool]:
        tools: list[McpTool] = []
        cursor: str | None = None
        while len(tools) < MAX_TOOLS_PER_SERVER:
            page = await session.list_tools(params=types.PaginatedRequestParams(cursor=cursor) if cursor else None)
            for t in page.tools:
                if not self.cfg.wants(t.name):
                    continue
                annotations = t.annotations.model_dump(exclude_none=True) if t.annotations else {}
                tools.append(
                    McpTool(
                        server=self.name,
                        name=t.name,
                        description=(t.description or annotations.get("title") or "")[:1_000],
                        input_schema=t.inputSchema or {},
                        cls=classify(self.cfg, t.name, annotations),
                        annotations=annotations,
                    )
                )
            cursor = page.nextCursor
            if not cursor:
                break
        return tools

    async def start(self) -> None:
        async with self._lock:
            if self._task is not None and not self._task.done():
                return
            self._ready, self._stop = asyncio.Event(), asyncio.Event()
            self.status, self.error = "connecting", None
            self._task = asyncio.ensure_future(self._run())

    async def wait_ready(self, timeout: float) -> bool:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._ready.wait(), timeout)
        return self.status == "ready"

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=10)
            except (TimeoutError, Exception):
                self._task.cancel()
        self.status = "stopped"

    async def call(self, tool: str, arguments: dict[str, Any], timeout_s: float) -> McpResult:
        if self.status != "ready" or self.session is None:
            await self.start()
            if not await self.wait_ready(self.cfg.timeout_s):
                raise McpUnavailable(f"MCP server {self.name} is unavailable: {self.error or 'not connected'}")
        assert self.session is not None
        result = await self.session.call_tool(tool, arguments, read_timeout_seconds=timedelta(seconds=timeout_s))
        return render(result)

    async def ping(self) -> bool:
        """Probe an existing session only: never start a process or invoke a tool."""
        session = self.session
        if self.status != "ready" or session is None:
            return False
        try:
            async with asyncio.timeout(3):
                await session.send_ping()
            return self.session is session and self.status == "ready"
        except Exception:
            return False


def _message(e: BaseException) -> str:
    if isinstance(e, BaseExceptionGroup) and e.exceptions:
        return _message(e.exceptions[0])
    return str(e) or type(e).__name__


class McpManager:
    def __init__(self, config: McpConfig, workdir: Path):
        self.config = config
        self.connections = {name: Connection(name, cfg, workdir) for name, cfg in config.servers.items()}

    async def health(self) -> bool:
        """All configured sessions must answer; no names or errors escape the probe."""
        slots = asyncio.Semaphore(8)

        async def ping(conn: Connection) -> bool:
            async with slots:
                return await conn.ping()

        results = await asyncio.gather(*(ping(conn) for conn in self.connections.values()))
        return bool(results) and all(results)

    async def start(self) -> None:
        """Starts every connection in the background; MAD does not wait for slow servers."""
        for conn in self.connections.values():
            await conn.start()

    async def wait_ready(self, timeout: float = 30.0) -> None:
        await asyncio.gather(*(c.wait_ready(timeout) for c in self.connections.values()))

    async def stop(self) -> None:
        await asyncio.gather(*(c.stop() for c in self.connections.values()), return_exceptions=True)

    async def refresh(self) -> None:
        await self.stop()
        await self.start()

    def tools_for(self, department_id: str, role: str | None = None) -> list[McpTool]:
        return [
            t
            for c in self.connections.values()
            if c.status == "ready" and c.cfg.allowed_for(department_id) and (role is None or role in c.cfg.roles)
            for t in c.tools
        ]

    def status(self, department_id: str | None = None) -> list[dict[str, Any]]:
        return [
            {
                "name": c.name,
                "transport": c.cfg.transport,
                "status": c.status,
                "error": c.error,
                "tools": [t.dump() for t in c.tools] if c.status == "ready" else [],
            }
            for c in self.connections.values()
            if department_id is None or c.cfg.allowed_for(department_id)
        ]

    async def call(self, server: str, tool: str, arguments: dict[str, Any], timeout_s: float) -> McpResult:
        conn = self.connections.get(server)
        if conn is None:
            raise McpUnavailable(f"unknown MCP server {server}")
        return await conn.call(tool, arguments, min(timeout_s, conn.cfg.timeout_s))
