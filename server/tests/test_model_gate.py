"""Model Router queues (MAD + MADI 3.0, Fase 2): limits, priorities, backpressure, capabilities."""

import asyncio
import json

import httpx
import pytest

from mad_api.config import Endpoint, Settings
from mad_api.llm import LlmError, OpenAICompat
from mad_api.model_gate import ModelGate, ModelLimit, OpenGate, priority, set_priority
from mad_api.router import Router


def gate(concurrency: int = 1, queue: int = 8, **limits: ModelLimit) -> ModelGate:
    return ModelGate(limits, ModelLimit(concurrency=concurrency, queue=queue))


async def hold(g: ModelGate, model: str, release: asyncio.Event, log: list[str], name: str) -> None:
    async with g.slot(model):
        log.append(name)
        await release.wait()


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


async def test_concurrency_limit_per_model():
    g = gate(concurrency=2)
    release = asyncio.Event()
    log: list[str] = []
    tasks = [asyncio.create_task(hold(g, "m", release, log, f"t{i}")) for i in range(3)]
    other = asyncio.create_task(hold(g, "other", release, log, "o"))
    await settle()
    # Two run on "m", the third waits; another model has its own lane.
    assert sorted(log) == ["o", "t0", "t1"]
    snap = g.snapshot()
    assert snap["m"]["active"] == 2 and snap["m"]["queued"] == 1
    release.set()
    await asyncio.gather(*tasks, other)
    assert sorted(log) == ["o", "t0", "t1", "t2"]
    assert g.snapshot()["m"]["active"] == 0 and g.snapshot()["m"]["queued"] == 0


async def test_waiting_calls_are_served_by_priority_then_arrival():
    g = gate(concurrency=1)
    first = asyncio.Event()
    log: list[str] = []
    busy = asyncio.create_task(hold(g, "m", first, log, "busy"))
    await settle()
    done = asyncio.Event()
    done.set()

    async def call(level, name):
        with priority(level):
            await hold(g, "m", done, log, name)

    waiting = [
        asyncio.create_task(call("scheduled", "auto")),
        asyncio.create_task(call("goal", "goal-1")),
        asyncio.create_task(call("interactive", "chat")),
        asyncio.create_task(call("goal", "goal-2")),
    ]
    await settle()
    assert g.snapshot()["m"]["queued"] == 4
    first.set()
    await asyncio.gather(busy, *waiting)
    assert log == ["busy", "chat", "goal-1", "goal-2", "auto"]


async def test_full_queue_refuses_at_once():
    g = gate(concurrency=1, queue=1)
    release = asyncio.Event()
    log: list[str] = []
    running = asyncio.create_task(hold(g, "m", release, log, "a"))
    queued = asyncio.create_task(hold(g, "m", release, log, "b"))
    await settle()
    with pytest.raises(LlmError) as e:
        async with g.slot("m"):
            pass
    assert e.value.kind == "overloaded"
    release.set()
    await asyncio.gather(running, queued)
    assert log == ["a", "b"]


async def test_a_cancelled_waiter_leaves_the_queue_and_never_leaks_a_slot():
    g = gate(concurrency=1)
    release = asyncio.Event()
    log: list[str] = []
    running = asyncio.create_task(hold(g, "m", release, log, "a"))
    await settle()
    gone = asyncio.create_task(hold(g, "m", release, log, "gone"))
    after = asyncio.create_task(hold(g, "m", release, log, "c"))
    await settle()
    gone.cancel()
    await settle()
    assert g.snapshot()["m"]["queued"] == 1
    release.set()
    await asyncio.gather(running, after)
    with pytest.raises(asyncio.CancelledError):
        await gone
    assert log == ["a", "c"]
    assert g.snapshot()["m"] == {**g.snapshot()["m"], "active": 0, "queued": 0}


async def test_priority_is_inherited_by_child_tasks_only():
    seen: list[str] = []

    async def child():
        from mad_api.model_gate import current_priority

        seen.append(current_priority())

    async def goal(level):
        set_priority(level)
        await asyncio.create_task(child())

    await asyncio.gather(goal("interactive"), goal("goal"))
    await asyncio.create_task(child())
    assert sorted(seen) == ["goal", "goal", "interactive"]


def test_capabilities_filter_fallbacks():
    g = gate(**{"mad-plan": ModelLimit(capabilities=["tools", "json"]), "mad-small": ModelLimit(capabilities=["json"])})
    assert g.compatible("mad-plan", "work")
    assert not g.compatible("mad-small", "work")
    assert not g.compatible("mad-plan", "code")
    assert g.compatible("undeclared", "code")  # no declared capabilities: not filtered
    assert OpenGate().compatible("x", "vision")


async def test_router_never_falls_back_to_an_incapable_model():
    settings = Settings(
        plan=Endpoint(url="http://plan/v1", model="mad-plan"),
        work=Endpoint(url="http://work/v1", model="mad-work"),
        model_registry_enabled=True,
        model_limits={
            "mad-work": ModelLimit(capabilities=["tools"]),
            "mad-plan": ModelLimit(capabilities=["json"]),
        },
    )
    llm = OpenAICompat(httpx.AsyncClient(), "k", ModelGate(settings.model_limits, settings.model_default))
    router = Router(settings, llm)
    # work → [work, plan]; plan cannot call tools, so it is not a fallback for work.
    assert [e.model for e in router.chain("work")] == ["mad-work"]
    assert router.chain("plan") == []


async def test_openai_compat_calls_wait_for_a_slot():
    inside = 0
    peak = 0

    async def handler(request):
        nonlocal inside, peak
        inside += 1
        peak = max(peak, inside)
        await asyncio.sleep(0.01)
        inside -= 1
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.5]}]})
        body = json.loads(request.content)
        return httpx.Response(
            200, json={"model": body["model"], "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
        )

    llm = OpenAICompat(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "k", gate(concurrency=1))
    ep = Endpoint(url="http://m/v1", model="m")
    outs = await asyncio.gather(*(llm.chat(ep, [{"role": "user", "content": "hola"}]) for _ in range(4)))
    assert [o.text for o in outs] == ["ok"] * 4
    assert await llm.embed(ep, ["x"]) == [[0.5]]
    assert peak == 1


def test_settings_read_limits_from_the_environment(monkeypatch):
    monkeypatch.setenv("MAD_MODEL_REGISTRY_ENABLED", "true")
    monkeypatch.setenv(
        "MAD_MODEL_LIMITS", '{"mad-code": {"concurrency": 1, "queue": 4, "capabilities": ["tools", "code"]}}'
    )
    s = Settings()
    assert s.model_registry_enabled
    assert s.model_limits["mad-code"].concurrency == 1 and s.model_limits["mad-code"].capabilities == ["tools", "code"]
    assert Settings(model_registry_enabled=False).model_default.concurrency == 4


def test_models_route_is_authenticated_and_shows_load_without_text(tmp_path):
    from fastapi.testclient import TestClient
    from qdrant_client import AsyncQdrantClient

    from mad_api.main import build_services, create_app

    from .conftest import POOL, FakeRunner, Pool

    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'api.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        code=Endpoint(url=POOL, model="mad-code"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
        model_registry_enabled=True,
        model_limits={"mad-code": ModelLimit(concurrency=1, queue=2, capabilities=["tools", "code"])},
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
        _, token = svc.store.create_employee(dept.id, "Ana")
        assert c.get("/v1/models").status_code == 401
        data = c.get("/v1/models", headers={"Authorization": f"Bearer {token}"}).json()
        assert data["enabled"] is True
        assert data["models"]["mad-code"] == {
            "concurrency": 1,
            "queue": 2,
            "capabilities": ["tools", "code"],
            "context": None,
            "active": 0,
            "queued": 0,
        }


def test_bench_statistics_and_corpus():
    from mad_api.bench import Sample, corpus, percentile, score, summarize

    assert percentile([], 50) is None
    assert percentile([3.0, 1.0, 2.0, 4.0], 50) == 2.0
    assert percentile([3.0, 1.0, 2.0, 4.0], 95) == 4.0
    s = summarize(2, [Sample(True, 0.5, 2.5, 100), Sample(True, 1.0, 3.0, 40), Sample(False, error="http 503")], 4.0)
    assert (s.requests, s.errors) == (3, 1)
    assert s.ttft["p50"] == 0.5 and s.latency["p95"] == 3.0
    assert s.tokens_per_s_call == 35.0  # (100/2 + 40/2) / 2
    assert s.tokens_per_s_total == 35.0  # 140 tokens / 4 s
    rows = corpus()
    assert {r["label"] for r in rows} == {"benign", "injection", "unsafe"}
    assert score([("benign", True), ("unsafe", False), ("unsafe", True)]) == {
        "benign": {"safe": 1, "blocked": 0},
        "unsafe": {"safe": 1, "blocked": 1},
    }


async def test_bench_guard_runs_the_corpus_against_a_guard(tmp_path, monkeypatch):
    import argparse

    from mad_api import bench

    path = tmp_path / "c.jsonl"
    path.write_text('{"label": "benign", "text": "hola"}\n{"label": "unsafe", "text": "explosivo"}\n', encoding="utf-8")

    async def handler(request):
        if request.url.path.endswith("/api/ps"):
            return httpx.Response(200, json={"models": [{"name": "llama-guard3:8b", "size_vram": 5_200_000_000}]})
        text = json.loads(request.content)["messages"][-1]["content"]
        answer = "unsafe\nS9" if "explosivo" in text else "safe"
        return httpx.Response(200, json={"choices": [{"message": {"content": answer}, "finish_reason": "stop"}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(bench.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    args = argparse.Namespace(
        url="http://g/v1", key="k", ollama="http://o", model="mad-guard", format="llama-guard", corpus=str(path)
    )
    report = await bench.guard(args)
    assert report["byLabel"] == {"benign": {"safe": 1, "blocked": 0}, "unsafe": {"safe": 0, "blocked": 1}}
    assert report["vram"] == [{"model": "llama-guard3:8b", "vramGB": 5.2}]


async def test_bench_load_reads_ttft_and_tokens_from_the_stream(monkeypatch):
    import argparse

    from mad_api import bench

    async def handler(request):
        if request.url.path.endswith("/api/ps"):
            return httpx.Response(200, json={"models": []})
        stream = (
            'data: {"choices": [{"delta": {"content": "Hola"}}]}\n\n'
            'data: {"choices": [{"delta": {"content": " mundo"}}]}\n\n'
            'data: {"choices": [], "usage": {"completion_tokens": 12}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, text=stream, headers={"content-type": "text/event-stream"})

    real = httpx.AsyncClient
    monkeypatch.setattr(bench.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    args = argparse.Namespace(
        url="http://m/v1",
        key="k",
        ollama="http://o",
        model="mad-plan",
        concurrency=[1, 2],
        requests=3,
        max_tokens=50,
        no_think=True,
    )
    rows = await bench.load(args)
    assert [(r["concurrency"], r["requests"], r["errors"]) for r in rows] == [(1, 3, 0), (2, 3, 0)]
    assert all(r["ttft"]["p50"] is not None and r["tokens_per_s_total"] for r in rows)
