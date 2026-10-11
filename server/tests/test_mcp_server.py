"""Phase 11.5: MAD as an MCP server, over Streamable HTTP and through the stdio bridge."""

import json
import os
import socket
import sys
import threading
import time

import httpx
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from qdrant_client import AsyncQdrantClient

from mad_api.config import Endpoint, Settings
from mad_api.main import build_services, create_app

from .conftest import POOL, FakeRunner, Pool

DOC = {"name": "aprobaciones.md", "text": "# Aprobaciones\nMADI aprueba permisos con Permitir o Denegar.\n"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'm.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        work=Endpoint(url=POOL, model="mad-work"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
        code_enabled=False,
    )
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(create_app(svc), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    url = f"http://127.0.0.1:{port}"
    dept = svc.store.create_department("Ventas")
    _, token = svc.store.create_employee(dept.id, "Ana")
    httpx.post(f"{url}/v1/kb/documents", json=DOC, headers={"Authorization": f"Bearer {token}"}, timeout=30)
    yield url, token, svc
    srv.should_exit = True
    thread.join(timeout=10)


def scoped_token(url: str, token: str, scopes: list[str]) -> dict:
    r = httpx.post(
        f"{url}/v1/tokens",
        json={"name": "claude-code", "scopes": scopes, "ttlDays": 7},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def call(session: ClientSession, name: str, args: dict) -> dict:
    result = await session.call_tool(name, args)
    return json.loads(result.content[0].text)


async def open_session(url: str, token: str):
    client = httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=httpx.Timeout(30, read=300))
    return client, streamable_http_client(f"{url}/mcp/", http_client=client)


async def test_mcp_over_http_with_scopes(server):
    url, token, _ = server
    assert httpx.post(f"{url}/mcp/", json={}).status_code == 401
    assert httpx.post(f"{url}/mcp/", json={}, headers={"Authorization": "Bearer mcp_nope"}).status_code == 401
    assert (
        httpx.post(
            f"{url}/v1/tokens", json={"name": "x", "scopes": ["mad:root"]}, headers={"Authorization": f"Bearer {token}"}
        ).status_code
        == 422
    )
    planner = scoped_token(url, token, ["mad:read", "mad:plan"])
    assert planner["token"].startswith("mcp_") and planner["expiresAt"]

    client, transport = await open_session(url, planner["token"])
    async with client, transport as (read, write, _), ClientSession(read, write) as session:
        await session.initialize()
        names = {t.name for t in (await session.list_tools()).tools}
        assert {
            "mad.plan",
            "mad.execute",
            "mad.research",
            "mad.code",
            "mad.status",
            "mad.cancel",
            "mad.artifacts",
            "mad.pending",
            "mad.approve",
        } <= names
        plan = await call(session, "mad.plan", {"goal": "¿Cómo aprueba permisos MADI?"})
        assert plan["state"] == "proposed" and [t["id"] for t in plan["tasks"]] == ["r1", "r2", "a1"]
        # This token cannot run or approve anything.
        denied = await call(session, "mad.execute", {"goal_id": plan["goalId"]})
        assert "lacks the scope mad:execute" in denied["error"]
        assert (
            "lacks the scope mad:approve"
            in (await call(session, "mad.approve", {"approval_id": "ap-x", "allow": True, "action_hash": "0" * 64}))[
                "error"
            ]
        )

    # The employee's own token has every scope: run it and read the result.
    client, transport = await open_session(url, token)
    async with client, transport as (read, write, _), ClientSession(read, write) as session:
        await session.initialize()
        done = await call(session, "mad.execute", {"goal_id": plan["goalId"], "wait_s": 30})
        assert done["state"] == "done" and "[S1]" in done["answer"]
        arts = await call(session, "mad.artifacts", {"goal_id": plan["goalId"]})
        text = await call(
            session, "mad.artifacts", {"goal_id": plan["goalId"], "artifact_id": arts["artifacts"][-1]["id"]}
        )
        assert "[S1]" in text["text"]
        assert (await call(session, "mad.pending", {})) == {"approvals": [], "questions": [], "clientCalls": []}
        bad = await call(session, "mad.approve", {"approval_id": "ap-x", "allow": True, "action_hash": "short"})
        assert bad["ok"] is False and "actionHash is required" in bad["error"]
        research = await call(session, "mad.research", {"question": "¿Cómo aprueba permisos MADI?", "wait_s": 30})
        assert research["state"] == "done" and research["verification"]["supported"] == 1

    # Revoked tokens stop working; the audit records who acted.
    listed = httpx.get(f"{url}/v1/tokens", headers={"Authorization": f"Bearer {token}"}).json()
    assert listed["tokens"][0]["lastUsedAt"] and "mad:approve" in listed["scopes"]
    assert (
        httpx.delete(f"{url}/v1/tokens/{planner['id']}", headers={"Authorization": f"Bearer {token}"}).status_code
        == 200
    )
    assert (
        httpx.post(f"{url}/mcp/", json={}, headers={"Authorization": f"Bearer {planner['token']}"}).status_code == 401
    )


async def test_stdio_bridge_for_local_clients(server):
    url, token, _ = server
    scoped = scoped_token(url, token, ["mad:read", "mad:execute"])
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mad_api.mcp_server", "--url", url],
        env={"MAD_MCP_TOKEN": scoped["token"]},
        cwd=os.getcwd(),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        assert "mad.research" in {t.name for t in (await session.list_tools()).tools}
        out = await call(session, "mad.research", {"question": "¿Cómo aprueba permisos MADI?", "wait_s": 30})
        assert out["state"] == "done" and "[S1]" in out["answer"]
