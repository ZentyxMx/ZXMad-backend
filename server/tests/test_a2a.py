"""Phase 11.6: MAD as an A2A v1.0 agent (JSON-RPC binding)."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient

from mad_api.config import Endpoint, Settings
from mad_api.main import build_services, create_app

from .conftest import POOL, FakeRunner, Pool

DOC = {"name": "aprobaciones.md", "text": "# Aprobaciones\nMADI aprueba permisos con Permitir o Denegar.\n"}


@pytest.fixture
def a2a(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'a.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        work=Endpoint(url=POOL, model="mad-work"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
        code_enabled=False,
        public_url="https://mad.example.com",
    )
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        emp, token = svc.store.create_employee(dept.id, "Ana")
        c.post("/v1/kb/documents", json=DOC, headers={"Authorization": f"Bearer {token}"})
        _, reader = svc.store.create_api_token(emp.id, "lector", ["mad:read"], 7)
        yield c, token, reader, svc


def rpc(c, token, method, params, rid=1, headers=None):
    h = {"Authorization": f"Bearer {token}", "A2A-Version": "1.0", **(headers or {})}
    r = c.post("/a2a", json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params}, headers=h)
    return r.status_code, r.json()


def message(text, **extra):
    return {"message": {"messageId": "m-1", "role": "ROLE_USER", "parts": [{"text": text}], **extra}}


def test_agent_card_is_public_and_v1(a2a):
    c, *_ = a2a
    card = c.get("/.well-known/agent-card.json").json()
    assert card["name"] == "MAD" and card["capabilities"]["streaming"] is True
    assert card["supportedInterfaces"] == [
        {"url": "https://mad.example.com/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    ]
    assert card["securitySchemes"]["bearer"]["httpAuthSecurityScheme"]["scheme"] == "Bearer"
    assert {s["id"] for s in card["skills"]} == {"research", "documents"}


def test_send_message_runs_a_goal_and_returns_the_task(a2a):
    c, token, reader, svc = a2a
    code, body = rpc(c, token, "SendMessage", message("¿Cómo aprueba permisos MADI?", contextId="ctx-9"))
    assert code == 200, body
    task = body["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED" and task["contextId"] == "ctx-9"
    answer = next(a for a in task["artifacts"] if a["name"] == "answer")
    assert "[S1]" in answer["parts"][0]["text"]
    assert answer["parts"][1]["data"]["evidence"][0]["source"] == "aprobaciones.md"
    goal = svc.store.load_goal(task["id"])
    assert goal.origin == "a2a" and any("origin=a2a" in e["detail"] for e in svc.store.audit_of(goal.id))
    # Read-only token: it can read the task but cannot send.
    code, got = rpc(c, reader, "GetTask", {"id": task["id"], "historyLength": 1})
    assert got["result"]["history"][0]["parts"][0]["text"] == "¿Cómo aprueba permisos MADI?"
    _, denied = rpc(c, reader, "SendMessage", message("otra"))
    assert "lacks the scope mad:execute" in denied["error"]["message"]
    _, listed = rpc(c, reader, "ListTasks", {"contextId": "ctx-9"})
    assert [t["id"] for t in listed["result"]["tasks"]] == [task["id"]] and listed["result"]["totalSize"] == 1
    for bad in ("abc", "-1"):
        code, broken = rpc(c, reader, "ListTasks", {"pageToken": bad})
        assert code == 200 and broken["error"]["code"] == -32602
    _, cancel = rpc(c, token, "CancelTask", {"id": task["id"]})
    assert cancel["error"]["code"] == -32002
    _, missing = rpc(c, token, "GetTask", {"id": "g-nope"})
    assert missing["error"]["code"] == -32001


def test_protocol_errors(a2a):
    c, token, *_ = a2a
    assert c.post("/a2a", json={"jsonrpc": "2.0", "id": 1, "method": "GetTask", "params": {}}).status_code == 401
    _, old = rpc(c, token, "GetTask", {"id": "x"}, headers={"A2A-Version": "0.3"})
    assert "A2A 1.0 only" in old["error"]["message"]
    _, unknown = rpc(c, token, "tasks/get", {"id": "x"})
    assert unknown["error"]["code"] == -32601
    _, url = rpc(
        c,
        token,
        "SendMessage",
        {
            "message": {
                "messageId": "m",
                "role": "ROLE_USER",
                "parts": [{"text": "lee"}, {"url": "https://evil.example/x"}],
            }
        },
    )
    assert url["error"]["code"] == -32005
    _, push = rpc(c, token, "CreateTaskPushNotificationConfig", {})
    assert push["error"]["code"] == -32003
    bad = c.post("/a2a", content=b"{not json", headers={"Authorization": f"Bearer {token}"})
    assert bad.json()["error"]["code"] == -32700


def test_streaming_sends_task_then_updates(a2a):
    c, token, *_ = a2a
    body = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "SendStreamingMessage",
        "params": message("¿Cómo aprueba permisos MADI?"),
    }
    events = []
    with c.stream("POST", "/a2a", json=body, headers={"Authorization": f"Bearer {token}"}) as s:
        for line in s.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    assert all(e["jsonrpc"] == "2.0" and e["id"] == 7 for e in events)
    assert "task" in events[0]["result"]
    finals = [e["result"]["statusUpdate"]["status"]["state"] for e in events if "statusUpdate" in e["result"]]
    assert finals[-1] == "TASK_STATE_COMPLETED"
    assert any(
        "artifactUpdate" in e["result"] and e["result"]["artifactUpdate"]["artifact"]["name"] == "answer"
        for e in events
    )


# ---- the remote agent: MAD asking another A2A agent (here, a second MAD) ------------------------


@pytest.fixture
def remote_mad(tmp_path):
    import socket
    import threading
    import time

    import uvicorn

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'remote.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        work=Endpoint(url=POOL, model="mad-work"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
        code_enabled=False,
        public_url=url,
    )
    svc = build_services(
        settings,
        tmp_path / "remote-artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    server = uvicorn.Server(uvicorn.Config(create_app(svc), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    dept = svc.store.create_department("Legal")
    emp, token = svc.store.create_employee(dept.id, "Servicio MAD")
    httpx.post(f"{url}/v1/kb/documents", json=DOC, headers={"Authorization": f"Bearer {token}"}, timeout=30)
    _, scoped = svc.store.create_api_token(emp.id, "mad-central", ["mad:read", "mad:execute"], 7)
    yield url, scoped
    server.should_exit = True
    thread.join(timeout=10)


class RemoteRunner:
    def __init__(self, inner, calls):
        self.inner, self.calls, self.outputs = inner, calls, []

    async def run(self, spec, prompt, endpoint, tools, max_rounds, timeout_s):

        from mad_api.agents import AgentRun
        from mad_api.models import Usage

        if spec.id != "remote":
            return await self.inner.run(spec, prompt, endpoint, tools, max_rounds, timeout_s)
        tool = next(t for t in tools if t.name == "remote_ask")
        assert "legal [" in tool.description
        for agent, text in self.calls:
            self.outputs.append(await tool.run(agent, text))
        return AgentRun(" | ".join(o[:100] for o in self.outputs), Usage(input_tokens=5), endpoint.model)


@pytest.mark.parametrize("cls", ["EXTERNAL_SIDE_EFFECT", "READ"])
async def test_remote_agent_asks_another_a2a_agent(env, remote_mad, monkeypatch, cls):
    import asyncio

    from mad_api.a2a_client import AgentsConfig, RemoteAgents

    from .conftest import wait_done
    from .test_brain import setup_people

    url, token = remote_mad
    monkeypatch.setenv("MAD_TEST_A2A_TOKEN", token)
    remote = RemoteAgents(
        AgentsConfig.model_validate(
            {
                "agents": {
                    "legal": {
                        "card": f"{url}/.well-known/agent-card.json",
                        "auth": "env:MAD_TEST_A2A_TOKEN",
                        "class": cls,
                        "timeoutS": 60,
                    }
                }
            }
        )
    )
    await remote.refresh()
    assert remote.status("d-any")[0]["available"], remote.errors
    env.brain.remote = remote
    _, ana = await setup_people(env)
    assert next(a for a in env.brain.agents(ana) if a["id"] == "remote")["available"]
    env.pool.plan = {"tasks": [{"id": "x1", "agent": "remote", "title": "Preguntar a legal"}]}
    runner = RemoteRunner(env.brain.runner, [("legal", "¿Cómo aprueba permisos MADI?"), ("nadie", "hola")])
    env.brain.runner = runner
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Pregunta a legal cómo se aprueban permisos", [], None, "es")
    approvals = []
    while True:
        ev = await asyncio.wait_for(q.get(), 60)
        if ev["type"] == "approval":
            approvals.append(ev["approval"])
            env.brain.answer(ana, ev["approval"]["id"], True, ev["approval"]["actionHash"])
        if ev["type"] == "done":
            break
    answer, unknown = runner.outputs
    assert "Answer of the external agent legal (TASK_STATE_COMPLETED" in answer and "[S1]" in answer
    assert unknown.startswith('Unknown agent "nadie"')
    if cls == "READ":
        assert approvals == []
    else:
        assert [a["kind"] for a in approvals] == ["remote"] and approvals[0]["risk"] == "high"
    assert any("a2a legal task=" in e["detail"] for e in env.store.audit_of(gid))
    _ = wait_done
