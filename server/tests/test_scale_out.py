"""Scale-out: goal leases (one runner per goal), failover, API and runner processes, commands
across processes, the shared request limit and usage counters that never lose an increment."""

import asyncio
import threading

from mad_api.brain import Brain
from mad_api.events import EventBus

from .conftest import wait_done
from .test_brain import setup_people
from .test_control_plane import risky_agent  # noqa: F401  (fixture)


def other(env, tmp_path, instance: str, role: str = "all", bus: EventBus | None = None) -> Brain:
    """A second MAD process over the same database (same in-memory bus stands in for NATS)."""
    return Brain(
        env.settings.model_copy(update={"instance_id": instance, "role": role, "sweep_s": 0.05}),
        env.store,
        env.kb,
        env.brain.llm,
        env.brain.router,
        env.brain.guard,
        env.runner,
        bus or env.brain.bus,
        tmp_path / "artifacts",
    )


async def test_a_goal_runs_in_only_one_process(env, tmp_path):
    _, ana = await setup_people(env)
    b = other(env, tmp_path, "process-b")
    b.start()
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    b._sweep()
    assert gid not in b.runs  # the lease belongs to the process that took the goal
    await wait_done(q)
    await asyncio.sleep(0.2)
    assert gid not in b.runs and env.brain.goal(ana, gid).state == "done"
    assert env.store.lease_of(gid) is None  # released when the goal ended
    await b.stop()


async def test_api_process_hands_goals_to_a_runner(env, tmp_path):
    _, ana = await setup_people(env)
    await env.brain.stop()  # only the API and the worker below take part
    bus = EventBus()
    api = other(env, tmp_path, "api-1", role="api", bus=bus)
    worker = other(env, tmp_path, "worker-1", role="worker", bus=bus)
    api.start()
    worker.start()
    q = bus.subscribe(ana.id)
    gid = await api.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    assert gid not in api.runs
    events = await wait_done(q)
    assert api.goal(ana, gid).state == "done"
    assert "[S1]" in api.goal(ana, gid).answer
    assert {e["type"] for e in events} >= {"plan", "task", "done"}
    resumed = [e["detail"] for e in env.store.audit_of(gid) if "resumed" in e["detail"]]
    assert resumed == []  # a hand-off is not an interruption
    await api.stop()
    await worker.stop()


async def test_cancel_reaches_the_process_that_runs_the_goal(env, tmp_path, risky_agent):  # noqa: F811
    _, ana = await setup_people(env)
    await env.brain.stop()  # only the API and the worker below take part
    bus = EventBus()
    api = other(env, tmp_path, "api-1", role="api", bus=bus)
    worker = other(env, tmp_path, "worker-1", role="worker", bus=bus)
    api.start()
    worker.start()
    env.pool.plan = {"tasks": [{"id": "p1", "agent": "publisher", "title": "Publicar"}]}
    q = bus.subscribe(ana.id)
    gid = await api.submit(ana, "Publica algo", [], None, "es")
    ev = None
    while ev is None or ev["type"] != "approval":
        ev = await asyncio.wait_for(q.get(), 10)
    assert gid in worker.runs
    api.cancel_goal(ana, gid)  # the API process does not run it: it leaves a command
    await wait_done(q)
    g = api.goal(ana, gid)
    assert g.state == "cancelled"
    assert env.store.pending_item(ev["approval"]["id"]).status == "cancelled"
    details = [e["detail"] for e in env.store.audit_of(gid)]
    assert "cancellation requested by the employee" in details and "cancelled by the employee" in details
    await api.stop()
    await worker.stop()


async def test_a_dead_runner_s_goal_moves_to_another_process(env, tmp_path, risky_agent):  # noqa: F811
    _, ana = await setup_people(env)
    env.pool.plan = {"tasks": [{"id": "p1", "agent": "publisher", "title": "Publicar"}]}
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Publica algo", [], None, "es")
    ev = None
    while ev is None or ev["type"] != "approval":
        ev = await asyncio.wait_for(q.get(), 10)
    await env.brain.stop()  # the runner dies while the goal waits for the employee
    env.store.claim_goal(gid, env.settings.instance_id, ttl_ms=-1)  # ...and its lease runs out
    b = other(env, tmp_path, "process-b")
    b.start()
    assert gid in b.runs
    assert env.store.pending_item(ev["approval"]["id"]).status == "cancelled"
    ev = None
    while ev is None or ev["type"] != "approval":
        ev = await asyncio.wait_for(q.get(), 10)
    b.answer(ana, ev["approval"]["id"], True)  # asked again, now approved
    await wait_done(q)
    assert b.goal(ana, gid).state == "done"
    assert any("resumed after a restart" in e["detail"] for e in env.store.audit_of(gid))
    await b.stop()


def test_shared_request_limit_counts_across_processes(env):
    assert all(env.store.hit("e-ana", 3) for _ in range(3))
    assert not env.store.hit("e-ana", 3)
    assert env.store.hit("e-luis", 3)


def test_usage_from_many_processes_is_never_lost(env):
    dept = env.store.create_department("Ventas")
    ana, _ = env.store.create_employee(dept.id, "Ana")

    def spend() -> None:
        for _ in range(25):
            env.store.add_usage(ana.id, dept.id, 10, 0.5)

    threads = [threading.Thread(target=spend) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert env.store.usage_today(ana.id) == (1_000, 50.0)
    assert env.store.department_usage_today(dept.id) == (1_000, 50.0)
