"""Phase 11.7: memory of verified answers, shared decisions, preferences and follow-ups."""

import asyncio
import json

import pytest

from mad_api.brain import GoalError
from mad_api.memory import Memory

from .conftest import wait_done
from .test_brain import setup_people

QUESTION = "¿Cómo aprueba permisos MADI?"


class RecallRunner:
    """Retrievers also search MAD's memory when the tool is there."""

    def __init__(self, inner):
        self.inner = inner
        self.recalls: list[str] = []

    async def run(self, spec, prompt, endpoint, tools, max_rounds, timeout_s):
        tool = next((t for t in tools if t.name == "memory_search"), None)
        if tool is not None and spec.id == "retriever" and not self.recalls:
            self.recalls.append(await tool.run("aprobar permisos", 3))
        return await self.inner.run(spec, prompt, endpoint, tools, max_rounds, timeout_s)


@pytest.fixture
def mem_env(env):
    env.brain.memory = Memory(env.kb.client, env.store)
    return env


async def finish(env, emp, text, **kw):
    q = env.brain.bus.subscribe(emp.id)
    gid = await env.brain.submit(emp, text, [], kw.pop("autonomy", None), kw.pop("locale", ""), **kw)
    await wait_done(q)
    return env.brain.goal(emp, gid)


async def test_verified_answers_are_remembered_and_recalled_with_provenance(mem_env):
    env = mem_env
    dept, ana = await setup_people(env)
    first = await finish(env, ana, QUESTION)
    assert first.state == "done" and first.verification.supported == 1
    rows = env.store.memories_of(ana.id, dept.id)
    assert [(r.goal_id, r.scope) for r in rows] == [(first.id, "me")]
    assert any(e["kind"] == "memory" for e in env.store.audit_of(first.id))

    runner = RecallRunner(env.brain.runner)
    env.brain.runner = runner
    second = await finish(env, ana, "Recuérdame cómo se aprueban permisos")
    assert "Memory excerpts" in runner.recalls[0] and "may be outdated" in runner.recalls[0]
    memo = [e for e in second.evidence if e.trust == "memory"]
    assert memo and memo[0].source.startswith("memoria:")
    # The synthesizer is told what memory excerpts are.
    synth = [c for c in env.pool.calls if "orchestrator of a multi-agent RAG" in json.dumps(c["messages"])][-1]
    assert "from MAD's memory: a past answer" in json.dumps(synth["messages"], ensure_ascii=False)

    # Another employee does not see Ana's memory; deleting the goal forgets it.
    luis, _ = env.store.create_employee(dept.id, "Luis")
    assert env.store.memories_of(luis.id, dept.id) == []
    assert await env.brain.memory.search(luis.id, dept.id, "aprobar permisos") == []
    env.brain.delete_goal(ana, first.id)
    await asyncio.sleep(0.2)
    assert all(r.goal_id != first.id for r in env.store.memories_of(ana.id, dept.id))


async def test_department_decisions_need_the_kb_permission(mem_env):
    env = mem_env
    dept, ana = await setup_people(env)
    g = await finish(env, ana, QUESTION)
    env.settings.kb_write_role = "admin"
    with pytest.raises(GoalError, match="admins"):
        await env.brain.remember(ana, g.id, "department")
    env.store.set_role(ana.id, "admin")
    ana = env.store.employee(ana.id)
    shared = await env.brain.remember(ana, g.id, "department")
    assert shared["scope"] == "department"
    luis, _ = env.store.create_employee(dept.id, "Luis")
    assert [r.scope for r in env.store.memories_of(luis.id, dept.id)] == ["department"]
    hits = await env.brain.memory.search(luis.id, dept.id, "aprobar permisos")
    assert hits and hits[0].trust == "memory" and hits[0].collection_name == "decisiones"
    # Luis cannot forget it; an admin of the department can.
    with pytest.raises(GoalError):
        await env.brain.forget(luis, shared["id"])
    await env.brain.forget(ana, shared["id"])
    assert await env.brain.memory.search(luis.id, dept.id, "aprobar permisos") == []


async def test_only_finished_goals_are_remembered_and_contradictions_are_not(mem_env):
    env = mem_env
    _, ana = await setup_people(env)
    env.pool.verdicts = [
        json.dumps({"claims": [{"claim": "x", "status": "contradicted", "sources": ["S1"]}], "summary": "No."}),
        json.dumps({"claims": [{"claim": "x", "status": "contradicted", "sources": ["S1"]}], "summary": "No."}),
    ]
    g = await finish(env, ana, QUESTION)
    assert g.verification.contradicted == 1
    assert env.store.memories_of_goal(g.id) == []
    q = await env.brain.submit(ana, "UNSAFE_MARKER", [], None, "es")
    await asyncio.sleep(0.5)
    with pytest.raises(GoalError, match="only finished goals"):
        await env.brain.remember(ana, q, "me")


async def test_partially_supported_answer_is_not_saved_automatically(mem_env):
    env = mem_env
    _, ana = await setup_people(env)
    env.settings.verify_rounds = 0
    env.pool.verdicts = [
        json.dumps(
            {
                "claims": [
                    {"claim": "x", "status": "supported", "sources": ["S1"]},
                    {"claim": "y", "status": "unsupported", "sources": []},
                ],
                "summary": "Parcial",
            }
        )
    ]
    g = await finish(env, ana, QUESTION)
    assert g.verification.supported == 1 and g.verification.unsupported == 1
    assert env.store.memories_of_goal(g.id) == []


async def test_preferences_and_follow_ups(mem_env):
    env = mem_env
    _, ana = await setup_people(env)
    env.store.set_preferences(ana.id, {"locale": "en", "autonomy": "advisor", "style": "concise"})
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, QUESTION, [], None, "")
    while env.brain.goal(ana, gid).state != "proposed":
        await asyncio.wait_for(q.get(), 10)
    g = env.brain.goal(ana, gid)
    assert (g.locale, g.autonomy, g.style) == ("en", "advisor", "concise")
    env.brain.execute(ana, gid)
    await wait_done(q)
    synth = [c for c in env.pool.calls if "orchestrator of a multi-agent RAG" in json.dumps(c["messages"])][-1]
    assert "short, direct answers" in synth["messages"][0]["content"]

    follow = await finish(env, ana, "¿Y si nadie responde?", autonomy="assistant", follow_up=gid)
    context = follow.attachments[0]
    assert context.name == "objetivo-anterior.md" and "MADI aprueba permisos" in context.text
    luis, _ = env.store.create_employee(ana.department_id, "Luis")
    with pytest.raises(GoalError):
        await env.brain.submit(luis, "x", [], None, "es", follow_up=gid)


def test_memory_and_preferences_routes(tmp_path):
    import time

    import httpx
    from fastapi.testclient import TestClient
    from qdrant_client import AsyncQdrantClient

    from mad_api.config import Endpoint, Settings
    from mad_api.main import build_services, create_app

    from .conftest import POOL, FakeRunner, Pool

    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'm.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        work=Endpoint(url=POOL, model="mad-work"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
        code_enabled=False,
        memory_auto=False,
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
        _, t = svc.store.create_employee(dept.id, "Ana")
        h = {"Authorization": f"Bearer {t}"}
        c.post("/v1/kb/documents", headers=h, json={"name": "a.md", "text": "# Aprobaciones\nMADI aprueba permisos.\n"})
        assert (
            c.put("/v1/me/preferences", headers=h, json={"style": "concise", "locale": "es"}).json()["style"]
            == "concise"
        )
        assert c.put("/v1/me/preferences", headers=h, json={"style": "verbose"}).status_code == 422
        assert c.get("/v1/me/preferences", headers=h).json()["locale"] == "es"
        gid = c.post("/v1/goals", headers=h, json={"text": QUESTION}).json()["id"]
        for _ in range(100):
            if c.get(f"/v1/goals/{gid}", headers=h).json()["state"] == "done":
                break
            time.sleep(0.05)
        assert c.get("/v1/memory", headers=h).json() == []  # auto memory off
        r = c.post(f"/v1/goals/{gid}/remember", headers=h, json={"scope": "me"})
        assert r.status_code == 200, r.text
        listed = c.get("/v1/memory", headers=h).json()
        assert listed[0]["goalId"] == gid and listed[0]["mine"] and listed[0]["scope"] == "me"
        assert c.post("/v1/goals/g-nope/remember", headers=h, json={}).status_code == 404
        assert c.delete(f"/v1/memory/{listed[0]['id']}", headers=h).status_code == 200
        assert c.get("/v1/memory", headers=h).json() == []
        # Deleting the document the answer rests on revokes what was learned from it (P5-10).
        assert c.post(f"/v1/goals/{gid}/remember", headers=h, json={"scope": "me"}).status_code == 200
        doc = c.get("/v1/kb/documents", headers=h).json()[0]["id"]
        assert c.delete(f"/v1/kb/documents/{doc}", headers=h).status_code == 200
        assert c.get("/v1/memory", headers=h).json() == []
        trail = [e["detail"] for e in c.get("/v1/kb/audit", headers=h).json()]
        assert any("memories derived from 'a.md' revoked" in d for d in trail)
        follow = c.post("/v1/goals", headers=h, json={"text": "¿Y luego?", "followUp": gid})
        assert follow.status_code == 200
        assert c.post("/v1/goals", headers=h, json={"text": "x", "followUp": "g-nope"}).status_code == 422


async def test_memories_derived_from_a_document_are_revoked_with_it(mem_env):
    env = mem_env
    dept, ana = await setup_people(env)
    goal = await finish(env, ana, QUESTION)
    assert len(env.store.memories_of(ana.id, dept.id)) == 1
    assert await env.brain.memory.forget_derived(dept.id, "doc-other", actor=ana.id, reason="x") == 0
    assert await env.brain.memory.forget_derived(dept.id, "doc-1", actor=ana.id, reason="document deleted") == 1
    assert env.store.memories_of(ana.id, dept.id) == []
    assert any("revoked (me): document deleted" in e["detail"] for e in env.store.audit_of(goal.id))


def set_provenance(store, row_id, **values):
    from mad_api.store import MemoryRow

    with store.session.begin() as s:
        row = s.get(MemoryRow, row_id)
        row.provenance = {**row.provenance, **values}


async def test_recall_ranks_the_goals_own_project_first_and_drops_expired_memories(mem_env):
    from mad_api.memory import project_of
    from mad_api.models import LocalProject, now_ms

    env = mem_env
    env.brain.memory = Memory(env.kb.client, env.store, ttl_days=30)
    dept, ana = await setup_people(env)
    first = await finish(env, ana, QUESTION)
    second = await finish(env, ana, "¿Cómo aprueba permisos MADI en la tienda?")
    rows = {r.goal_id: r for r in env.store.memories_of(ana.id, dept.id)}
    assert rows[first.id].provenance["project"] is None  # neither goal had a repository
    assert rows[first.id].provenance["expiresAt"] > now_ms()
    set_provenance(env.store, rows[second.id].id, project="repo:tienda")
    memory = env.brain.memory
    same = await memory.search(ana.id, dept.id, "aprobar permisos", 5, project="repo:tienda")
    assert same[0].text.startswith("[Memoria histórica; tipo=verified; proyecto=repo:tienda")
    other = await memory.search(ana.id, dept.id, "aprobar permisos", 5, project="repo:otra")
    # The same memory weighs three times more in its own project (x1.5) than in another one (x0.5).
    own_score = next(h.score for h in same if f"objetivo={second.id}" in h.text)
    elsewhere = next(h.score for h in other if f"objetivo={second.id}" in h.text)
    assert own_score == pytest.approx(elsewhere * 3, rel=1e-3)
    general = [h.score for h in same if f"objetivo={first.id}" in h.text]
    assert general and set(general) <= {h.score for h in other if f"objetivo={first.id}" in h.text}  # unchanged
    # Old memories weigh less, and expired ones are never recalled.
    set_provenance(env.store, rows[first.id].id, expiresAt=now_ms() - 1)
    left = await memory.search(ana.id, dept.id, "aprobar permisos", 5)
    assert left and all(f"objetivo={first.id}" not in h.text for h in left)
    assert project_of(first) is None
    first.repo = "tienda"
    assert project_of(first) == "repo:tienda"
    first.repo, first.local_project = None, LocalProject(id="a" * 32, path="C:/x", name="x")
    assert project_of(first) == "local:" + "a" * 32


def test_recency_and_project_weights():
    from mad_api.memory import DAY_MS, MIN_RECENCY
    from mad_api.store import MemoryRow

    memory = Memory.__new__(Memory)
    memory.half_life_days = 30
    now = 1_000 * DAY_MS
    row = MemoryRow(created_at=now - 30 * DAY_MS, provenance={"project": "repo:a"})
    assert memory.weight(row, None, now) == pytest.approx(0.5)
    assert memory.weight(row, "repo:a", now) == pytest.approx(0.75)
    assert memory.weight(row, "repo:b", now) == pytest.approx(0.25)
    ancient = MemoryRow(created_at=0, provenance={})
    assert memory.weight(ancient, "repo:a", now) == pytest.approx(MIN_RECENCY)
    memory.half_life_days = 0
    assert memory.weight(ancient, None, now) == 1.0
    assert Memory.expired(MemoryRow(provenance={"expiresAt": now}), now)
    assert not Memory.expired(MemoryRow(provenance={"expiresAt": None}), now)
