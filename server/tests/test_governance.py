"""Phase 11.8: scrum and ops agents on role-tagged MCP servers, department governance and the
department administration API."""

import asyncio
import sys

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient

from mad_api import audit
from mad_api.config import Endpoint, Settings
from mad_api.main import build_services, create_app
from mad_api.mcp_client import McpManager
from mad_api.mcp_config import McpConfig

from .conftest import POOL, FakeRunner, Pool, wait_done
from .test_brain import setup_people
from .test_mcp import SERVER

QUESTION = "¿Cómo aprueba permisos MADI?"


# ---- scrum and ops ----------------------------------------------------------------------------


@pytest.fixture
async def role_env(env, tmp_path, monkeypatch):
    monkeypatch.setenv("MAD_TEST_TICKETS_TOKEN", "tok")
    cfg = McpConfig.model_validate(
        {
            "servers": {
                "jira": {
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": [SERVER],
                    "roles": ["scrum"],
                    "trustAnnotations": True,
                    "timeoutS": 30,
                },
                "ci": {
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": [SERVER],
                    "roles": ["ops"],
                    "trustAnnotations": True,
                    "timeoutS": 30,
                },
            }
        }
    )
    m = McpManager(cfg, tmp_path / "mcp")
    await m.start()
    await m.wait_ready(60)
    env.brain.mcp = m
    yield env
    await m.stop()


async def test_scrum_and_ops_only_see_their_servers(role_env):
    env = role_env
    _, ana = await setup_people(env)
    infos = {a["id"]: a for a in env.brain.agents(ana)}
    assert infos["scrum"]["available"] and infos["ops"]["available"]
    assert {t.server for t in env.brain._mcp_tools(ana.department_id, "scrum")} == {"jira"}
    assert {t.server for t in env.brain._mcp_tools(ana.department_id, "ops")} == {"ci"}
    assert {t.server for t in env.brain._mcp_tools(ana.department_id)} == {"jira", "ci"}


async def test_ops_changes_are_critical_even_when_autonomous(role_env):
    env = role_env
    _, ana = await setup_people(env)
    env.pool.plan = {"tasks": [{"id": "o1", "agent": "ops", "title": "Revisar CI"}]}

    class OpsRunner:
        def __init__(self, inner):
            self.inner, self.outputs = inner, []

        async def run(self, spec, prompt, endpoint, tools, max_rounds, timeout_s):
            from mad_api.agents import AgentRun
            from mad_api.models import Usage

            if spec.id != "ops":
                return await self.inner.run(spec, prompt, endpoint, tools, max_rounds, timeout_s)
            tool = next(t for t in tools if t.name == "mcp_call")
            assert "ci.create_ticket" in tool.description and "jira." not in tool.description
            for name, args in (("ci.search_tickets", {"query": "build"}), ("ci.create_ticket", {"title": "rerun"})):
                self.outputs.append(await asyncio.to_thread(tool._run, name, args))
            return AgentRun("ok", Usage(input_tokens=5), endpoint.model)

    runner = OpsRunner(env.brain.runner)
    env.brain.runner = runner
    q = env.brain.bus.subscribe(ana.id)
    await env.brain.submit(ana, "Revisa la CI", [], "autonomous", "es")
    approvals = []
    while True:
        ev = await asyncio.wait_for(q.get(), 30)
        if ev["type"] == "approval":
            approvals.append(ev["approval"])
            env.brain.answer(ana, ev["approval"]["id"], False)
        if ev["type"] == "done":
            break
    assert [a["tool"] for a in approvals] == ["create_ticket"] and approvals[0]["risk"] == "critical"
    assert "TICKET-7" in runner.outputs[0]


# ---- department governance ----------------------------------------------------------------------


async def test_department_policy_only_restricts(env):
    dept, ana = await setup_people(env)
    env.store.set_department_policy(
        dept.id,
        {"maxAutonomy": "assistant", "disabledAgents": ["analyst"], "dailyTokenBudget": 1_000, "kbWriteRole": "admin"},
        "admin",
    )
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, QUESTION, [], "autonomous", "es")
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.autonomy == "assistant"  # clamped
    assert not next(a for a in env.brain.agents(ana) if a["id"] == "analyst")["available"]
    planner = next(c for c in env.pool.calls if "planner of MAD" in c["messages"][0]["content"])
    assert "- analyst:" not in planner["messages"][0]["content"]
    assert env.brain.kb_write_role(dept.id) == "admin"
    # The department budget is hard and lower than the global one.
    env.store.add_usage(ana.id, dept.id, 2_000, 0)
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, QUESTION, [], None, "es")
    await wait_done(q)
    assert "department daily tokens budget" in env.brain.goal(ana, gid).error
    # A department can never loosen the global rules.
    env.settings.kb_write_role = "admin"
    env.store.set_department_policy(dept.id, {"kbWriteRole": "member"}, "admin")
    assert env.brain.kb_write_role(dept.id) == "admin"


# ---- administration API -----------------------------------------------------------------------


@pytest.fixture
def admin_api(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'adm.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
        token_ttl_days=30,
    )
    svc = build_services(
        settings,
        tmp_path / "a",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        boss, boss_t = svc.store.create_employee(dept.id, "Jefa", role="admin")
        ana, ana_t = svc.store.create_employee(dept.id, "Ana")
        other = svc.store.create_department("RRHH")
        eva, _ = svc.store.create_employee(other.id, "Eva")
        yield c, svc, {"boss": (boss, boss_t), "ana": (ana, ana_t), "eva": (eva, None)}


def test_department_admin_api(admin_api):
    c, svc, p = admin_api
    boss, boss_t = p["boss"]
    ana, ana_t = p["ana"]
    eva, _ = p["eva"]
    hb = {"Authorization": f"Bearer {boss_t}"}
    assert c.get("/v1/admin/policy", headers={"Authorization": f"Bearer {ana_t}"}).status_code == 403
    assert c.put("/v1/admin/policy", headers=hb, json={"maxAutonomy": "root"}).status_code == 422
    assert c.put("/v1/admin/policy", headers=hb, json={"unknown": 1}).status_code == 422
    put = c.put("/v1/admin/policy", headers=hb, json={"maxAutonomy": "advisor", "disabledAgents": ["code"]})
    assert put.status_code == 200 and c.get("/v1/admin/policy", headers=hb).json()["maxAutonomy"] == "advisor"
    created = c.post("/v1/admin/employees", headers=hb, json={"name": "Luis"}).json()
    assert created["token"].startswith("mad_") and created["tokenExpiresAt"]
    assert c.get("/v1/me", headers={"Authorization": f"Bearer {created['token']}"}).status_code == 200
    listed = c.get("/v1/admin/employees", headers=hb).json()
    assert {e["name"] for e in listed} == {"Jefa", "Ana", "Luis"}
    assert c.post(f"/v1/admin/employees/{eva.id}/revoke", headers=hb).status_code == 404  # other department
    assert c.post(f"/v1/admin/employees/{boss.id}/revoke", headers=hb).status_code == 409  # no lock-out
    assert c.post(f"/v1/admin/employees/{ana.id}/revoke", headers=hb).status_code == 200
    assert c.get("/v1/me", headers={"Authorization": f"Bearer {ana_t}"}).status_code == 401
    rotated = c.post(f"/v1/admin/employees/{ana.id}/rotate", headers=hb).json()
    c.post(f"/v1/admin/employees/{ana.id}/activate", headers=hb)
    assert c.get("/v1/me", headers={"Authorization": f"Bearer {rotated['token']}"}).status_code == 200
    assert c.put(f"/v1/admin/employees/{ana.id}/role", headers=hb, json={"role": "admin"}).json()["role"] == "admin"
    usage = c.get("/v1/admin/usage", headers=hb).json()
    assert usage["todayTokens"] == 0
    trail = c.get("/v1/admin/audit", headers=hb).json()
    assert len(trail) == 6 and audit.verify(trail)["ok"]
    # A goal asking for more autonomy than the policy allows is clamped.
    gid = c.post(
        "/v1/goals",
        headers={"Authorization": f"Bearer {rotated['token']}"},
        json={"text": "hola", "autonomy": "autonomous"},
    ).json()["id"]
    assert svc.store.load_goal(gid).autonomy == "advisor"
