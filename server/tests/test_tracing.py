"""Optional OpenTelemetry traces: a goal leaves one tree of spans (goal → tasks → agents, model
calls, gate decisions, guard verdicts) with ids and decisions, never its content."""

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from mad_api import tracing

from .conftest import wait_done
from .test_brain import setup_people


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    assert tracing.setup(None, "test-instance", "all", exporter=exporter)
    yield exporter
    tracing.shutdown()


async def test_a_goal_leaves_a_tree_of_spans_without_its_content(env, spans):
    _, ana = await setup_people(env)
    q = env.brain.bus.subscribe(ana.id)
    secret_question = "¿Cómo aprueba permisos MADI? código-interno-7781"
    gid = await env.brain.submit(ana, secret_question, [], None, "es")
    await wait_done(q)
    done = spans.get_finished_spans()
    names = [s.name for s in done]
    for name in ("mad.goal", "mad.task", "mad.agent", "mad.model", "mad.gate", "mad.guard"):
        assert name in names, name
    goal = next(s for s in done if s.name == "mad.goal")
    assert goal.attributes["mad.goal"] == gid and goal.attributes["mad.state"] == "done"
    tasks = [s for s in done if s.name == "mad.task"]
    assert {s.attributes["mad.task"] for s in tasks} == {"r1", "r2", "a1"}
    assert all(s.parent is not None and s.parent.span_id == goal.context.span_id for s in tasks)
    assert all(s.context.trace_id == goal.context.trace_id for s in done if s.name != "mad.goal")
    gate = next(s for s in done if s.name == "mad.gate")
    assert gate.attributes["mad.outcome"] == "allowed" and gate.attributes["mad.scope"] == "task"
    assert all(s.resource.attributes["service.name"] == "mad" for s in done)
    for s in done:  # ids, models and decisions only
        assert not any("código-interno-7781" in str(v) for v in s.attributes.values()), s.name


def test_without_the_endpoint_tracing_stays_off():
    assert tracing.setup(None, "x", "all") is False
    with tracing.span("mad.goal", goal="g-1") as s:
        assert s is None
