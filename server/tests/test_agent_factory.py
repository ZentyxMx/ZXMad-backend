"""Approved teams reuse MAD's DAG and cannot turn role descriptions into permissions."""

import asyncio

import pytest
from pydantic import ValidationError

from mad_api.agent_factory import TEMPLATES, TeamTask, compile_team, instantiate, resolve_task
from mad_api.brain import GoalError
from mad_api.capabilities import inventory
from mad_api.models import Task
from mad_api.plan import PlanError
from mad_api.registry import spec

from .conftest import wait_done
from .test_brain import setup_people


def request(tid="a1", template="architect", **kw):
    return TeamTask(id=tid, template_id=template, title="Plan", **kw)


def compile_requests(tasks, **limits):
    return compile_team(tasks, lambda _: True, **{"max_tasks": 4, "max_depth": 3, "timeout_s": 300, **limits})


@pytest.mark.parametrize(
    "extra",
    [
        {"allowedTools": ["shell"]},
        {"modelRole": "code"},
        {"scope": {"repo": "other"}},
        {"permissions": ["admin"]},
        {"departmentId": "other"},
    ],
)
def test_requests_cannot_supply_privileges(extra):
    with pytest.raises(ValidationError):
        TeamTask.model_validate({"id": "a1", "templateId": "architect", "title": "Plan", **extra})


@pytest.mark.parametrize(
    "tasks,limits",
    [
        ([request(template="unknown")], {}),
        ([request(), request()], {}),
        ([request(depends_on=["missing"])], {}),
        ([request(depends_on=["b1"]), request("b1", depends_on=["a1"])], {}),
        ([request(), request("b1", depends_on=["a1"])], {"max_depth": 1}),
        ([request(), request("b1")], {"max_tasks": 1}),
        ([request(timeout_s=600)], {}),
        ([request(template="code-reviewer")], {}),
    ],
)
def test_invalid_team_has_no_partial_instantiation(tasks, limits):
    with pytest.raises(PlanError):
        compile_requests(tasks, **limits)


def test_templates_preserve_registered_privileges_and_pin_versions():
    for template in TEMPLATES.values():
        resolved, base = template.resolve(), spec(template.agent)
        assert set(resolved.tools) <= set(base.tools)
        assert set(resolved.permissions) <= set(base.permissions)
        assert resolved.model_role == base.model_role
        assert resolved.effective_risk <= base.effective_risk
    assert TEMPLATES["code-reviewer"].resolve().tools == []
    plan = compile_requests([request("b1", "backend", depends_on=["a1"]), request()])
    tasks = instantiate(plan)
    assert [t.id for t in tasks] == ["a1", "b1"]
    assert tasks[1].agent == "code" and resolve_task(tasks[1]).role_name == "backend"
    tasks[1].template_version = 999
    assert resolve_task(tasks[1]) is None
    assert (
        plan.hash()
        != compile_requests([request(template="reviewer"), request("b1", "backend", depends_on=["a1"])]).hash()
    )


def test_multiple_repository_writers_require_the_handoff_flag_and_one_integration_writer():
    with pytest.raises(PlanError, match="one repository writer"):
        compile_requests([request("b", "backend"), request("f", "frontend", depends_on=["b"])])

    branches = [
        request("left", "backend"),
        request("right", "frontend"),
        request("integrate", "backend", depends_on=["left", "right"]),
    ]
    with pytest.raises(PlanError, match="one repository writer"):
        compile_requests(branches)
    plan = compile_requests(branches, allow_writer_chain=True)
    tasks = {task.id: task for task in instantiate(plan)}
    assert tasks["left"].repository_parent_task_ids == []
    assert tasks["right"].repository_parent_task_ids == []
    assert tasks["integrate"].repository_parent_task_ids == ["left", "right"]
    assert tasks["integrate"].repository_parent_task_id is None

    with pytest.raises(PlanError, match="final writer task"):
        compile_requests(
            [request("left", "backend"), request("right", "frontend")],
            allow_writer_chain=True,
        )


def test_legacy_single_parent_tasks_normalize_to_the_new_parent_list():
    task = Task(id="next", agent="code", title="Continue", repository_parent_task_id="previous")
    assert task.repository_parent_task_ids == ["previous"]


async def test_capabilities_distinguish_department_permissions_and_configuration(env):
    dept, ana = await setup_people(env)
    other = env.store.create_department("Otro")
    bob, _ = env.store.create_employee(other.id, "Bob")
    env.store.set_department_policy(dept.id, {"disabledAgents": ["code"]}, ana.id)
    first = {c.id: c for c in inventory(env.brain, ana).capabilities}
    second = {c.id: c for c in inventory(env.brain, bob).capabilities}
    assert first["code"].configured and not first["code"].authorized and not first["code"].available
    assert second["code"].available
    env.settings.code_enabled = False
    assert not next(c for c in inventory(env.brain, bob).capabilities if c.id == "code").configured


async def test_factory_is_opt_in_and_department_policy_is_authoritative(env):
    dept, ana = await setup_people(env)
    with pytest.raises(GoalError, match="disabled"):
        await env.brain.submit(ana, "Planifica", [], None, "es", team=[request()])
    assert env.brain.goals(ana) == []
    env.settings.agent_factory_enabled = True
    env.store.set_department_policy(dept.id, {"disabledAgents": ["analyst"]}, ana.id)
    with pytest.raises(GoalError, match="unavailable"):
        await env.brain.submit(ana, "Planifica", [], None, "es", team=[request()])
    env.store.set_department_policy(dept.id, {"disabledAgents": []}, ana.id)
    with pytest.raises(GoalError, match="documents mode"):
        await env.brain.submit(ana, "Planifica", [], None, "es", mode="chat", team=[request()])


async def test_team_is_persisted_and_revocation_blocks_proposed_execution(env):
    dept, ana = await setup_people(env)
    env.settings.agent_factory_enabled = True
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Planifica", [], "advisor", "es", team=[request()])
    async with asyncio.timeout(10):
        while env.brain.goal(ana, gid).state != "proposed":
            await q.get()
    stored = env.store.load_goal(gid)
    assert stored.team[0]["templateId"] == "architect"
    assert stored.task("a1").template_version == 1
    assert stored.token_budget == env.settings.goal_token_budget
    env.store.set_department_policy(dept.id, {"disabledAgents": ["architect"]}, ana.id)
    env.brain.execute(ana, gid)
    await wait_done(q)
    assert env.brain.goal(ana, gid).task("a1").state == "failed"
