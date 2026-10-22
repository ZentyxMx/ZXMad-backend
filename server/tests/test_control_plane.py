"""Phase 11.1 Control Plane: policy, durable approvals, budgets, verification with correction,
resume after restart, sandbox, network seal and the event fabric."""

import asyncio
import json
from dataclasses import replace

import httpx
import pytest

from mad_api import approvals, audit, registry
from mad_api.brain import Brain
from mad_api.budget import Budget
from mad_api.config import Endpoint, Price, Settings
from mad_api.events import EventBus, domain_subject
from mad_api.guard import SafetyGuard
from mad_api.models import Goal, Task, Usage, now_ms
from mad_api.plan import PlanError, parse_plan
from mad_api.policy import Action, ActionClass, Decision, Risk, decide
from mad_api.router import Router
from mad_api.sandbox import SandboxError, Workspace
from mad_api.seal import SealedTransport, SealViolation, allowed_hosts

from .conftest import wait_done
from .test_brain import setup_people

# ---- policy -----------------------------------------------------------------------------------


def test_policy_by_autonomy_and_risk():
    read = Action("task", ActionClass.READ, "retriever", "r1", "buscar")
    write = Action("task", ActionClass.WRITE, "docs", "d1", "escribir")
    external = Action("tool", ActionClass.EXTERNAL_SIDE_EFFECT, "mcp", "send", "enviar", detail={"permissions": ["x"]})
    destructive = Action("tool", ActionClass.DESTRUCTIVE, "mcp", "rm", "borrar")
    deploy = Action("tool", ActionClass.READ, "ops", "deploy", "desplegar", tags=frozenset({"production"}))
    assert decide(read, "advisor") == Decision.ALLOW
    assert decide(write, "advisor") == Decision.DENY
    assert decide(write, "assistant") == Decision.ALLOW
    assert decide(external, "assistant") == Decision.ASK
    assert decide(external, "autonomous") == Decision.ASK
    assert decide(external, "autonomous", frozenset({"x"})) == Decision.ALLOW
    # Critical actions always ask, at every level.
    for level in ("advisor", "assistant", "autonomous"):
        assert decide(destructive, level, frozenset({"x"})) == Decision.ASK
        assert decide(deploy, level) == Decision.ASK
    assert deploy.effective_risk == Risk.CRITICAL


def test_action_hash_binds_the_exact_action():
    a = Action("task", ActionClass.WRITE, "docs", "d1", "escribir el informe")
    assert a.hash("g-1") == a.hash("g-1")
    assert a.hash("g-1") != a.hash("g-2")
    assert a.hash("g-1") != replace(a, summary="escribir otro informe").hash("g-1")


def test_registry_declares_the_agent_contract():
    infos = {a["id"]: a for a in registry.agent_infos()}
    assert infos["retriever"]["risk"] == "low" and infos["retriever"]["approval"] == "never"
    assert infos["docs"]["risk"] == "medium" and "artifact:write" in infos["docs"]["permissions"]
    assert infos["code"]["guardOutput"] is True
    assert infos["docs"]["tools"] == ["kb_search"]  # the artifact is written by MAD, not a tool call


# ---- plan limits ------------------------------------------------------------------------------


def test_plan_depth_and_task_timeouts_are_validated():
    chain = {
        "tasks": [
            {"id": "a", "agent": "analyst", "title": "1"},
            {"id": "b", "agent": "analyst", "title": "2", "dependsOn": ["a"]},
            {"id": "c", "agent": "analyst", "title": "3", "dependsOn": ["b"], "timeoutS": 99_999},
        ]
    }
    with pytest.raises(PlanError, match="3 levels deep"):
        parse_plan(json.dumps(chain), ["analyst"], 10, max_depth=2)
    plan = parse_plan(json.dumps(chain), ["analyst"], 10, max_depth=3, max_timeout_s=600)
    assert plan.tasks[2].timeout_s == 600
    assert len(plan.hash()) == 64


# ---- budget -----------------------------------------------------------------------------------


def test_cost_uses_model_prices_and_cached_tokens(tmp_path):
    from mad_api.store import Store

    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'b.db'}",
        prices={"m": Price(input=1.0, output=2.0, cached=0.1)},
        usd_per_mtok=0.5,
    )
    b = Budget(settings, Store(settings.database_url))
    usage = Usage(input_tokens=1_000_000, output_tokens=500_000, cache_read_tokens=400_000)
    assert b.cost("m", usage) == pytest.approx(0.6 + 0.04 + 1.0)
    assert b.cost("other", usage) == pytest.approx(1.5 * 0.5)


def test_an_approved_daily_overrun_only_raises_the_ceiling_it_showed(tmp_path):
    from mad_api.store import Store

    settings = Settings(database_url=f"sqlite:///{tmp_path / 'b.db'}", daily_token_budget=10_000)
    store = Store(settings.database_url)
    store.create_all()
    dept = store.create_department("Ventas")
    _, ana_token = store.create_employee(dept.id, "Ana")
    ana = store.employee_by_token(ana_token)
    b = Budget(settings, store)
    goal = Goal(id="g-1", title="t", text="t", owner_id=ana.id, department_id=dept.id, token_budget=10**9)
    store.add_usage(ana.id, dept.id, 12_000, 0.0)
    over = b.over(goal)
    assert over is not None and over.scope == "daily" and over.budget == 10_000
    proposed = b.proposed(over)
    b.raise_limit(goal, over)
    assert goal.daily_token_allowance == proposed and b.over(goal) is None
    # Spending past the approved ceiling asks again instead of running without a daily limit.
    store.add_usage(ana.id, dept.id, proposed, 0.0)
    again = b.over(goal)
    assert again is not None and again.scope == "daily" and again.budget == proposed


async def test_department_budget_is_hard(env):
    _, ana = await setup_people(env)
    env.settings.department_daily_token_budget = 1_000
    env.store.add_usage(ana.id, ana.department_id, 5_000, 0.0)
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    events = await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "failed" and "department daily tokens budget" in g.error
    assert not any(e["type"] == "approval" for e in events)


async def test_estimate_over_budget_asks_before_running(env):
    _, ana = await setup_people(env)
    env.settings.goal_token_budget = 50_000  # the default estimate for 3 tasks is 130 000
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    while True:
        ev = await asyncio.wait_for(q.get(), 10)
        if ev["type"] == "approval":
            assert ev["approval"]["scope"] == "estimate"
            assert ev["approval"]["proposedTokens"] >= 130_000
            assert env.brain.answer(ana, ev["approval"]["id"], False)
        if ev["type"] == "done":
            break
    g = env.brain.goal(ana, gid)
    assert g.state == "failed" and "estimated cost" in g.error
    assert g.estimated_tokens == 130_000
    assert not any(t.state == "done" for t in g.tasks)


# ---- approvals --------------------------------------------------------------------------------


@pytest.fixture
def risky_agent(monkeypatch):
    """A test agent whose tasks are high risk (they ask for approval in assistant mode)."""
    agent = registry.AgentSpec(
        id="publisher",
        description="Publishes a summary outside the department.",
        color="#000000",
        role_name="Publisher",
        goal="Publish",
        backstory="You publish.",
        expected_output="What was published.",
        model_role="plan",
        kb=False,
        risk=Risk.HIGH,
        permissions=("publish:summary",),
    )
    specs = [*registry.SPECS, agent]
    monkeypatch.setattr(registry, "SPECS", specs)
    return agent


async def test_high_risk_task_waits_for_a_bound_approval(env, risky_agent):
    _, ana = await setup_people(env)
    env.pool.plan = {
        "tasks": [
            {"id": "r1", "agent": "retriever", "title": "Buscar"},
            {"id": "p1", "agent": "publisher", "title": "Publicar resumen", "dependsOn": ["r1"]},
        ]
    }
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Publica un resumen de aprobaciones", [], None, "es")
    approval = None
    while approval is None:
        ev = await asyncio.wait_for(q.get(), 10)
        if ev["type"] == "plan":
            p1 = next(t for t in ev["tasks"] if t["id"] == "p1")
            assert p1["risk"] == "high" and p1["requiresApproval"] is True
        if ev["type"] == "approval":
            approval = ev["approval"]
    assert approval["kind"] == "task" and approval["risk"] == "high" and approval["taskId"] == "p1"
    assert len(approval["actionHash"]) == 64 and approval["expiresAt"] > approval["createdAt"]
    g = env.brain.goal(ana, gid)
    assert g.state == "paused" and g.pause_reason == "approval"
    assert g.task("p1").state == "waitingApproval"
    assert [a["id"] for a in env.brain.pending_of(ana)["approvals"]] == [approval["id"]]
    # Only the owner, only for that exact action, only once.
    luis, _ = env.store.create_employee(ana.department_id, "Luis")
    assert not env.brain.answer(luis, approval["id"], True)
    assert not env.brain.answer(ana, approval["id"], True, action_hash="0" * 64)
    assert env.brain.answer(ana, approval["id"], True, action_hash=approval["actionHash"])
    assert not env.brain.answer(ana, approval["id"], False)
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done" and g.task("p1").state == "done"
    kinds = [(e["kind"], e["detail"]) for e in env.store.audit_of(gid)]
    assert any(k == "approval" and "approved by the employee" in d for k, d in kinds)
    assert audit.verify(env.store.audit_of(gid))["ok"]


async def test_unanswered_approval_expires_as_denied(env, risky_agent):
    _, ana = await setup_people(env)
    env.settings.approval_ttl_s = 1
    env.pool.plan = {"tasks": [{"id": "p1", "agent": "publisher", "title": "Publicar"}]}
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Publica algo", [], None, "es")
    events = await wait_done(q, timeout=15)
    g = env.brain.goal(ana, gid)
    assert g.task("p1").state == "cancelled" and "expired" in g.task("p1").error
    assert g.state == "failed"  # no task finished
    pid = next(e["approval"]["id"] for e in events if e["type"] == "approval")
    assert env.store.pending_item(pid).status == "expired"
    assert not env.brain.answer(ana, pid, True)


async def test_autonomous_level_runs_high_risk_only_with_granted_permissions(env, risky_agent):
    _, ana = await setup_people(env)
    env.pool.plan = {"tasks": [{"id": "p1", "agent": "publisher", "title": "Publicar"}]}
    q = env.brain.bus.subscribe(ana.id)
    await env.brain.submit(ana, "Publica algo", [], "autonomous", "es")
    ev = None
    while ev is None or ev["type"] != "approval":
        ev = await asyncio.wait_for(q.get(), 10)
    assert ev["approval"]["kind"] == "task"  # nothing was pre-authorized
    env.brain.answer(ana, ev["approval"]["id"], False)
    await wait_done(q)


async def test_approval_decided_by_another_process_is_seen(env, risky_agent, monkeypatch):
    monkeypatch.setattr(approvals, "DECISION_POLL_S", 0.05)
    _, ana = await setup_people(env)
    env.pool.plan = {"tasks": [{"id": "p1", "agent": "publisher", "title": "Publicar"}]}
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Publica algo", [], None, "es")
    ev = None
    while ev is None or ev["type"] != "approval":
        ev = await asyncio.wait_for(q.get(), 10)
    # Another API process writes the decision straight to the database.
    assert env.store.decide_pending(ev["approval"]["id"], ana.id, "approved")
    await wait_done(q)
    assert env.brain.goal(ana, gid).task("p1").state == "done"


# ---- verification with correction -------------------------------------------------------------


async def test_unsupported_claims_get_one_correction_round(env):
    _, ana = await setup_people(env)
    env.pool.verdicts = [
        json.dumps(
            {
                "claims": [
                    {"claim": "MADI aprueba permisos", "status": "supported", "sources": ["S1"]},
                    {"claim": "Los permisos caducan en 1 hora", "status": "unsupported", "note": "no aparece"},
                ],
                "summary": "Una afirmación sin respaldo.",
            }
        )
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Cómo aprueba permisos MADI?", [], None, "es")
    events = await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done"
    assert "no está confirmado" in g.answer
    assert g.verification.unsupported == 0 and g.verification.supported == 1
    assert g.task("correction").state == "done"
    assert events[-1]["answer"] == g.answer
    assert sum(a.name.startswith("respuesta") for a in g.artifacts) == 2
    correction = next(c for c in env.pool.calls if "could not ground" in json.dumps(c["messages"]))
    assert "Los permisos caducan en 1 hora" in json.dumps(correction["messages"], ensure_ascii=False)


# ---- restart ----------------------------------------------------------------------------------


async def test_goals_resume_after_a_restart(env, tmp_path):
    _, ana = await setup_people(env)
    goal = Goal(
        id="g-resume",
        title="Reanudar",
        text="¿Cómo aprueba permisos MADI?",
        owner_id=ana.id,
        department_id=ana.department_id,
        token_budget=env.settings.goal_token_budget,
        state="running",
        plan_summary="x",
        tasks=[
            Task(id="r1", agent="retriever", title="Buscar", state="done", result="- Hallazgo [S1]"),
            Task(id="a1", agent="analyst", title="Combinar", depends_on=["r1"], state="running"),
        ],
    )
    env.store.save_goal(goal)
    # The process that ran it died: its lease is still there, expired.
    assert env.store.claim_goal(goal.id, "old-process", ttl_ms=-1) == (True, None)
    env.store.open_pending("ap-old", goal.id, ana.id, None, "approval", {"id": "ap-old"}, now_ms() + 60_000)
    bus = EventBus()
    fresh = Brain(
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
    q = bus.subscribe(ana.id)
    fresh.start()
    await wait_done(q)
    g = fresh.goal(ana, "g-resume")
    assert g.state == "done" and g.task("a1").state == "done" and g.task("r1").attempts == 0
    assert env.store.pending_item("ap-old").status == "expired"
    assert any("resumed after a restart" in e["detail"] for e in env.store.audit_of("g-resume"))


async def test_restart_opt_out_fails_interrupted_goals(env, tmp_path):
    _, ana = await setup_people(env)
    goal = Goal(
        id="g-no-resume",
        title="No reanudar",
        text="Terminar de forma segura",
        owner_id=ana.id,
        department_id=ana.department_id,
        token_budget=env.settings.goal_token_budget,
        state="running",
        tasks=[Task(id="a1", agent="analyst", title="Analizar", state="running")],
    )
    env.store.save_goal(goal)
    assert env.store.claim_goal(goal.id, "old-process", ttl_ms=-1) == (True, None)
    settings = env.settings.model_copy(update={"instance_id": "no-resume", "resume_on_restart": False})
    fresh = Brain(
        settings,
        env.store,
        env.kb,
        env.brain.llm,
        env.brain.router,
        env.brain.guard,
        env.runner,
        EventBus(),
        tmp_path / "artifacts",
    )

    fresh.start()

    interrupted = env.store.load_goal(goal.id)
    assert interrupted is not None
    assert interrupted.state == "failed"
    assert interrupted.task("a1").state == "cancelled"
    assert env.store.lease_of(goal.id) is None


# ---- sandbox and seal -------------------------------------------------------------------------


def test_workspace_refuses_escapes_big_files_and_other_types(tmp_path):
    ws = Workspace(tmp_path / "root", max_bytes=100)
    path = ws.write(("g-1",), "informe.md", "hola")
    assert path == "g-1/informe.md" and ws.read(path) == "hola"
    assert ws.write(("g-1",), "informe.md", "otra") == "g-1/informe-2.md"
    for bad in ("../x.md", "/etc/passwd", "C:/x.md", "g-1/../../x.md", "g-1//x.md"):
        with pytest.raises(SandboxError):
            ws.read(bad)
    with pytest.raises(SandboxError, match="too large"):
        ws.write(("g-1",), "big.md", "x" * 101)
    with pytest.raises(SandboxError, match="not allowed"):
        ws.write(("g-1",), "run.sh", "echo")
    with pytest.raises(SandboxError):
        ws.write(("..",), "x.md", "x")
    (tmp_path / "root" / "g-1" / ".tmp.md.tmp").write_text("x")
    assert ws.clean_temp() == 1
    ws.remove("g-1")
    assert not (tmp_path / "root" / "g-1").exists()


async def test_network_seal_only_allows_configured_hosts():
    settings = Settings(
        plan=Endpoint(url="http://vllm-plan:8000/v1", model="p"),
        guard=Endpoint(url="https://integrate.api.nvidia.com/v1", model="g"),
        seal_extra_hosts=["litellm"],
    )
    hosts = allowed_hosts(settings)
    assert {"vllm-plan", "integrate.api.nvidia.com", "litellm", "vllm-code"} <= hosts
    inner = httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": True}))
    client = httpx.AsyncClient(transport=SealedTransport(inner, hosts))
    assert (await client.get("http://vllm-plan:8000/v1/models")).status_code == 200
    with pytest.raises(SealViolation, match=r"evil.example"):
        await client.get("https://evil.example/steal?data=x")


# ---- events -----------------------------------------------------------------------------------


def drain(q):
    return [q.get_nowait() for _ in range(q.qsize())]


async def test_event_bus_replays_after_an_id():
    bus = EventBus(replay=3)
    first = bus.subscribe("e-1")
    for i in range(5):
        bus.publish("e-1", {"type": "log", "n": i})
    bus.publish("e-2", {"type": "log", "n": 99})
    ids = [e.seq for e in drain(first)]
    assert ids == sorted(ids) and len(set(ids)) == 5
    got = drain(bus.subscribe("e-1", after=ids[2]))
    assert [e["n"] for e in got] == [3, 4] and [e.seq for e in got] == ids[3:]


async def test_a_replay_that_may_have_a_gap_starts_with_resync():
    bus = EventBus(replay=3)
    first = bus.subscribe("e-1")
    for i in range(5):
        bus.publish("e-1", {"type": "log", "n": i})
    ids = [e.seq for e in drain(first)]
    # Only the last 3 are kept: resuming from the first one would miss the second.
    gap = drain(bus.subscribe("e-1", after=ids[0]))
    assert gap[0] == {"type": "resync"} and gap[0].seq == 0 and [e["n"] for e in gap[1:]] == [2, 3, 4]
    # Resuming within the buffer, or with nothing missed, needs no reload.
    assert drain(bus.subscribe("e-1", after=ids[1]))[0]["n"] == 2
    assert drain(bus.subscribe("e-1", after=ids[-1])) == []
    # After a restart the old ids are older than the new process: its events are gone.
    restarted = EventBus(replay=3)
    assert drain(restarted.subscribe("e-1", after=ids[-1])) == [{"type": "resync"}]
    assert restarted.subscribe("e-1", after=ids[-1] * 2).get_nowait() == {"type": "resync"}  # an id from the future


def test_domain_subjects_follow_the_plan():
    assert domain_subject({"type": "goal", "goal": {"state": "planning"}}) == "mad.objective.created"
    assert domain_subject({"type": "task", "task": {"state": "running"}}) == "mad.task.started"
    assert domain_subject({"type": "task", "task": {"state": "failed"}}) == "mad.task.completed"
    assert domain_subject({"type": "approval"}) == "mad.approval.required"
    assert domain_subject({"type": "log"}) is None


def test_guard_and_router_are_unchanged_by_the_seal():
    # The seal wraps transports; components keep working with any client (as in the other tests).
    settings = Settings()
    assert Router(settings, None).chain("work") == [settings.plan]  # type: ignore[arg-type]
    assert SafetyGuard(None, None, True).required  # type: ignore[arg-type]


async def test_nats_replay_gap_is_conservative():
    from types import SimpleNamespace

    from mad_api.events import NatsEventBus

    bus = NatsEventBus("nats://x", None, replay=1_000)

    def stream(first: int, last: int, held: int):
        state = SimpleNamespace(first_seq=first, last_seq=last, subjects={"mad.ui.e-1": held})

        async def info(name, subjects_filter=None):
            assert subjects_filter == "mad.ui.e-1"
            return SimpleNamespace(state=state)

        bus.js = SimpleNamespace(stream_info=info)

    stream(100, 500, 40)
    assert not await bus._gap("mad.ui.e-1", 300)  # inside the stream, subject below its limit
    assert await bus._gap("mad.ui.e-1", 50)  # older than the stream: purged
    assert await bus._gap("mad.ui.e-1", 900)  # newer than anything: another stream
    stream(100, 500, 1_000)
    assert await bus._gap("mad.ui.e-1", 300)  # at its per-subject limit: the oldest may be gone

    async def down(name, subjects_filter=None):
        raise ConnectionError

    bus.js = SimpleNamespace(stream_info=down)
    assert await bus._gap("mad.ui.e-1", 300)  # unsure counts as a gap
