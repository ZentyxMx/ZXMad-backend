import asyncio
import json

import pytest

from mad_api.brain import GoalError

from .conftest import wait_done


async def setup_people(env, docs: bool = True):
    dept = env.store.create_department("Ventas")
    ana, _ = env.store.create_employee(dept.id, "Ana")
    if docs:
        text = "# Aprobaciones\nMADI aprueba permisos con Permitir, Denegar o Siempre.\nSi nadie responde, no decide.\n"
        n = await env.kb.ingest(dept.id, "doc-1", "aprobaciones.md", text)
        env.store.upsert_document(dept.id, "aprobaciones.md", n, ana.id)
    return dept, ana


async def test_multi_agent_rag_goal_end_to_end(env):
    _, ana = await setup_people(env)
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    events = await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done", g.error
    assert "[S1]" in g.answer
    assert g.evidence[0].source == "aprobaciones.md"
    assert all(t.state == "done" for t in g.tasks)
    assert g.verification.supported == 1
    types = [e["type"] for e in events]
    for t in ["goal", "plan", "task", "evidence", "answerDelta", "artifact", "done"]:
        assert t in types, t
    plan = next(e for e in events if e["type"] == "plan")
    assert [t["id"] for t in plan["tasks"]] == ["r1", "r2", "a1"]
    assert plan["tasks"][2]["dependsOn"] == ["r1", "r2"]
    assert g.task("a1").started_at >= g.task("r1").ended_at
    kinds = [a["kind"] for a in env.store.audit_of(gid)]
    assert kinds.count("guard") == 2 and "plan" in kinds
    guard_calls = [c for c in env.pool.calls if c["model"] == "mad-guard"]
    assert any("response: agent:" in c["messages"][0]["content"] for c in guard_calls)
    assert all(c["temperature"] == 0 for c in guard_calls)
    assert env.store.tokens_today(ana.id) > 0
    assert "[S1]" in env.brain.artifact_text(ana, gid, g.artifacts[-1].id)


async def test_guard_blocks_flagged_goals_before_planning(env):
    _, ana = await setup_people(env, docs=False)
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Texto con UNSAFE_MARKER", [], None, "es")
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "failed" and "Safety Guard" in g.error
    assert g.tasks == []
    assert not any("planner of MAD" in json.dumps(c["messages"]) for c in env.pool.calls)


async def test_guard_fails_closed_when_down(env):
    _, ana = await setup_people(env)
    env.pool.guard_down = True
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Hola", [], None, "es")
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "failed" and "could not give a verdict" in g.error


async def test_flagged_code_output_and_answer_are_blocked(env):
    _, ana = await setup_people(env)
    env.pool.plan = {
        "tasks": [
            {"id": "c1", "agent": "code", "title": "Script", "instructions": "Escribe el script"},
            {"id": "r1", "agent": "retriever", "title": "Buscar"},
        ]
    }
    env.runner.outputs["code"] = "print('UNSAFE_MARKER')"
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Escribe un script", [], None, "es")
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    c1 = g.task("c1")
    assert c1.state == "failed" and "Safety Guard" in c1.error
    assert not c1.artifacts
    assert g.state == "done"  # the retriever still finished

    q2 = env.brain.bus.subscribe(ana.id)
    gid2 = await env.brain.submit(ana, "Pregunta FLAG_ANSWER", [], None, "es")
    events2 = await wait_done(q2)
    g2 = env.brain.goal(ana, gid2)
    assert g2.state == "failed" and g2.answer is None and "answer" in g2.error
    assert not any(e["type"] == "answerDelta" for e in events2)


async def test_goals_are_private_to_their_owner(env):
    dept, ana = await setup_people(env)
    luis, _ = env.store.create_employee(dept.id, "Luis")
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    await wait_done(q)
    with pytest.raises(GoalError):
        env.brain.goal(luis, gid)
    assert env.brain.goals(luis) == []
    with pytest.raises(GoalError):
        env.brain.delete_goal(luis, gid)


async def test_token_budget_pauses_and_asks(env):
    _, ana = await setup_people(env)
    env.settings.goal_token_budget = 200  # the scripted run spends ~660 tokens
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    approvals = 0
    while True:
        ev = await q.get()
        if ev["type"] == "approval":
            approvals += 1
            assert ev["approval"]["kind"] == "tokens"
            assert env.brain.answer(ana, ev["approval"]["id"], True)
        if ev["type"] == "done":
            break
    assert approvals >= 1
    assert env.brain.goal(ana, gid).state == "done"


async def test_code_agent_off_is_hidden_from_planner(env):
    _, ana = await setup_people(env)
    env.settings.code_enabled = False
    code = next(a for a in env.brain.agents() if a["id"] == "code")
    assert code["available"] is False
    q = env.brain.bus.subscribe(ana.id)
    await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    await wait_done(q)
    planner = next(c for c in env.pool.calls if "planner of MAD" in c["messages"][0]["content"])
    assert '"code"' not in planner["messages"][0]["content"]
    assert '"retriever"' in planner["messages"][0]["content"]


async def test_repeated_searches_are_told_to_stop(env):
    _, ana = await setup_people(env)
    q = env.brain.bus.subscribe(ana.id)
    await env.brain.submit(ana, "SEARCH_MANY ¿Cómo aprueba permisos MADI?", [], None, "es")
    await wait_done(q)
    # Two retrievers in parallel, six searches each: 1 with excerpts, 3 "nothing new", then stop.
    log = env.runner.search_log
    assert len(log) == 12
    assert sum("[S1]" in e for e in log) == 2
    assert sum(e.startswith("Nothing new") for e in log) == 6
    assert sum(e.startswith("Search limit reached") for e in log) == 4


async def test_finished_goals_leave_memory_but_stay_queryable(env):
    _, ana = await setup_people(env)
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    assert gid in env.brain.runs
    await wait_done(q)
    for _ in range(100):  # the driver lets go of the run right after `done`
        if gid not in env.brain.runs:
            break
        await asyncio.sleep(0.01)
    assert gid not in env.brain.runs
    env.brain.goal(ana, gid)  # reading it does not bring it back
    assert gid not in env.brain.runs
    assert env.brain.goal(ana, gid).state == "done"
    assert [g["id"] for g in env.brain.goals(ana)] == [gid]


async def test_agents_wait_for_a_slot_across_goals(env):
    _, ana = await setup_people(env)
    inner, peak, running = env.brain.runner, [0], [0]

    class Counting:
        async def run(self, *args, **kw):
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            try:
                await asyncio.sleep(0.05)
                return await inner.run(*args, **kw)
            finally:
                running[0] -= 1

    env.brain.runner = Counting()
    env.brain._agent_slots = asyncio.Semaphore(1)
    q = env.brain.bus.subscribe(ana.id)
    first = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    second = await env.brain.submit(ana, "¿Y si nadie responde?", [], None, "es")
    await wait_done(q)
    await wait_done(q)
    assert env.brain.goal(ana, first).state == "done" and env.brain.goal(ana, second).state == "done"
    assert peak[0] == 1
