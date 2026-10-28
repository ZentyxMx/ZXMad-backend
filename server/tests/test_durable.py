"""MAD 3.0 Bloque C1: the employee pauses and resumes a goal (never cutting what runs; the pause
survives a restart), and a turn that runs again after a restart never repeats a side effect."""

import asyncio

import pytest
from sqlalchemy import func, select

from mad_api.brain import Brain, GoalError
from mad_api.events import EventBus
from mad_api.models import Goal
from mad_api.store import NoteRow

from .conftest import wait_done
from .test_brain import setup_people
from .test_chat_mode import call


async def next_goal_state(q: asyncio.Queue, state: str, timeout: float = 10.0) -> dict:
    async with asyncio.timeout(timeout):
        while True:
            ev = await q.get()
            if ev["type"] == "goal" and ev["goal"]["state"] == state:
                return ev["goal"]


def fresh_brain(env, tmp_path, bus: EventBus) -> Brain:
    return Brain(
        env.settings.model_copy(update={"instance_id": "fresh-process"}),
        env.store,
        env.kb,
        env.brain.llm,
        env.brain.router,
        env.brain.guard,
        env.runner,
        bus,
        tmp_path / "artifacts",
    )


def notes(env) -> int:
    with env.store.session() as s:
        return s.scalar(select(func.count()).select_from(NoteRow))


async def test_a_paused_goal_waits_and_resumes_where_it_was(env):
    _, ana = await setup_people(env, docs=False)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("calculator", {"expression": "6*7"})]},
        {"content": "Son 42."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Calcula 6*7", [], None, "es", mode="chat")
    env.brain.pause_goal(ana, gid)
    paused = await next_goal_state(q, "paused")
    assert paused["pauseReason"] == "employee"
    await asyncio.sleep(0.2)
    g = env.brain.goal(ana, gid)
    assert (g.state, g.pause_reason) == ("paused", "employee")
    assert not [c for c in env.pool.calls if "capable general assistant" in c["messages"][0]["content"]]  # no round ran
    env.brain.pause_goal(ana, gid)  # twice is harmless
    env.brain.resume_goal(ana, gid)
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done" and "42" in g.answer and g.pause_reason is None
    details = [e["detail"] for e in env.store.audit_of(gid)]
    assert "paused by the employee" in details and "resumed by the employee" in details


async def test_only_active_goals_pause_and_only_paused_ones_resume(env):
    _, ana = await setup_people(env, docs=False)
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Hola", [], None, "es", mode="chat")
    await wait_done(q)
    with pytest.raises(GoalError):
        env.brain.pause_goal(ana, gid)
    with pytest.raises(GoalError):
        env.brain.resume_goal(ana, gid)


async def test_the_employees_pause_survives_a_restart(env, tmp_path):
    _, ana = await setup_people(env, docs=False)
    goal = Goal(
        id="g-held",
        title="Pausado",
        text="Calcula 6*7",
        owner_id=ana.id,
        department_id=ana.department_id,
        token_budget=env.settings.goal_token_budget,
        state="paused",
        pause_reason="employee",
        mode="chat",
    )
    env.store.save_goal(goal)
    assert env.store.claim_goal(goal.id, "old-process", ttl_ms=-1) == (True, None)
    bus = EventBus()
    fresh = fresh_brain(env, tmp_path, bus)
    q = bus.subscribe(ana.id)
    fresh.start()
    try:
        await asyncio.sleep(0.5)
        g = fresh.goal(ana, "g-held")
        assert (g.state, g.pause_reason) == ("paused", "employee")  # adopted, still waiting
        env.pool.chat_script = [{"content": "Son 42."}]
        fresh.resume_goal(ana, "g-held")
        await wait_done(q)
        assert fresh.goal(ana, "g-held").state == "done"
    finally:
        await fresh.stop()


async def test_a_turn_that_runs_again_after_a_restart_does_not_repeat_its_side_effects(env, tmp_path):
    _, ana = await setup_people(env, docs=False)
    create = call("notes_create", {"title": "Pendientes", "body": "Llamar a Diego"})
    env.pool.chat_script = [{"content": "", "tool_calls": [create]}, {"content": "Nota creada."}]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Crea una nota con mis pendientes", [], None, "es", mode="chat")
    await wait_done(q)
    assert notes(env) == 1
    # The process died after the note was written but before the turn was recorded as finished.
    g = env.store.load_goal(gid)
    g.state, g.answer = "running", None
    env.store.save_goal(g)
    assert env.store.claim_goal(gid, "old-process", ttl_ms=-1)[0]
    env.pool.chat_script = [{"content": "", "tool_calls": [create]}, {"content": "Nota creada."}]
    bus = EventBus()
    fresh = fresh_brain(env, tmp_path, bus)
    q2 = bus.subscribe(ana.id)
    fresh.start()
    try:
        await wait_done(q2)
    finally:
        await fresh.stop()
    assert notes(env) == 1  # the same call in the same goal was not done twice
    details = [e["detail"] for e in env.store.audit_of(gid)]
    assert "mad.notes_create: replayed (already done)" in details
    assert any("resumed after a restart" in d for d in details)
    assert fresh.goal(ana, gid).state == "done"
