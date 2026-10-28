"""MAD 3.0 Brain, Bloque A: intent engine, server tools through the Action Gate, the Brain API and
its isolation. Models are the simulated pool (conftest); `docs/mad-madi-3/MAD_BRAIN_IMPLEMENTATION_STATUS.md`
records the runs against a real Ollama."""

import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient

from mad_api.chat_execution import execution_receipts, execution_summary
from mad_api.chat_mode import needs_execution_review
from mad_api.config import Endpoint, Settings
from mad_api.intent import classify, classify_rules
from mad_api.llm import OpenAICompat
from mad_api.main import build_services, create_app
from mad_api.ollama import inventory
from mad_api.server_tools import TOOLS, NoteSearchArgs, ToolContext, ToolError, evaluate

from .conftest import POOL, FakeRunner, Pool, wait_done
from .test_brain import setup_people
from .test_chat_mode import call, chat_calls


def test_rules_place_obvious_requests():
    simple = classify_rules("¿Qué es una API REST?")
    assert (simple.category, simple.complexity, simple.tools, simple.dots) == ("general_question", "simple", [], [])
    note = classify_rules("Astra, crea una nota con mis pendientes.")
    assert (note.category, note.dots) == ("note_operation", ["astra"]) and "notes_create" in note.tools
    big = classify_rules(
        "Analiza el proyecto Atlas, consulta Jira, detecta los bloqueos, genera un reporte y prepara un correo."
    )
    assert big.category == "multiagent_goal" and big.complexity == "multi"
    assert {"orion", "nova", "echo"} <= set(big.dots)
    assert set(big.missing) == {"jira", "email"}  # not configured: reported, never faked
    send = classify_rules("Envía el correo a Lucía con el resumen")
    assert send.needs_approval and send.risk == "high" and "email_send" in send.tools
    assert classify_rules("Prepara la propuesta comercial para Grupo Andino con alcance y precios").category == (
        "document_generation"
    )
    assert classify_rules("Lorem ipsum " * 40) is None  # long and without keywords: the model decides


async def test_model_classification_is_validated_and_falls_back():
    text = "Lorem ipsum " * 40

    async def good(messages):
        return '{"categories": ["data_analysis"]}'

    async def bad(messages):
        return '{"categories": ["delete_everything"]}'

    async def broken(messages):
        raise RuntimeError("model down")

    assert (await classify(text, good)).model_dump()["source"] == "model"
    for ask in (bad, broken):
        fallback = await classify(text, ask)
        assert (fallback.category, fallback.source, fallback.tools) == ("general_question", "fallback", [])


def test_calculator_is_arithmetic_only():
    assert evaluate("(1200*0.16)+45") == pytest.approx(237.0)
    assert evaluate("2^10") == 1024
    assert evaluate("round(sqrt(2), 3)") == 1.414
    for bad in ("__import__('os')", "a.b", "[1]*3", "2**1000000", "1/0", "open('x')", "lambda: 1"):
        with pytest.raises(ToolError):
            evaluate(bad)


def test_tool_arguments_are_validated_before_anything_runs():
    with pytest.raises(ToolError) as e:
        TOOLS["notes_create"].parse({"title": "", "body": "x"})
    assert e.value.code == "invalid_arguments"
    with pytest.raises(ToolError):
        TOOLS["tasks_create"].parse({"title": "x", "due": "mañana"})
    with pytest.raises(ToolError):
        TOOLS["calculator"].parse({"expression": "1+1", "shell": "rm -rf /"})  # unknown fields refused


def test_execution_review_is_skipped_only_when_nothing_was_asked_done_or_claimed():
    assert not needs_execution_review("¿Qué es una API REST?", "Permite crear y leer recursos por HTTP.", False)
    assert needs_execution_review("¿Qué es una API REST?", "He creado el archivo api.md.", False)
    assert needs_execution_review("Crea una nota con mis pendientes", "Listo.", False)
    assert needs_execution_review("¿Qué hora es?", "Son las 10.", True)


async def test_a_note_tool_call_persists_audits_and_is_proven_by_receipts(env):
    _, ana = await setup_people(env, docs=False)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("notes_create", {"title": "Pendientes", "body": "Llamar a Diego"})]},
        {"content": "Nota creada."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Crea una nota con mis pendientes", [], None, "es", mode="chat")
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done", g.error
    receipts = execution_receipts(env.store, g)
    assert [(a["tool"], a["title"]) for a in receipts["serverActions"]] == [("notes_create", "Pendientes")]
    assert "Nota guardada: Pendientes" in g.answer
    tool_messages = [m for m in chat_calls(env)[1]["messages"] if m["role"] == "tool"]
    assert '"created"' in tool_messages[0]["content"]
    assert any(e["detail"] == "mad.notes_create: ok" for e in env.store.audit_of(gid))
    # Only its owner finds it.
    other = env.store.create_department("RRHH")
    eva, _ = env.store.create_employee(other.id, "Eva")
    mine = await TOOLS["notes_search"].run(ToolContext(env.store, ana.id, ana.department_id, None), NoteSearchArgs())
    theirs = await TOOLS["notes_search"].run(ToolContext(env.store, eva.id, eva.department_id, None), NoteSearchArgs())
    assert mine["count"] == 1 and theirs["count"] == 0


async def test_invalid_unavailable_and_advisor_denied_tools_return_typed_errors(env):
    _, ana = await setup_people(env, docs=False)
    env.pool.chat_script = [
        {
            "content": "",
            "tool_calls": [
                call("tasks_create", {"title": "x", "due": "mañana"}, "c1"),
                call("jira_search", {"jql": "project = ATLAS"}, "c2"),
                call("calculator", {"expression": "6*7"}, "c3"),
            ],
        },
        {"content": "Hecho lo posible."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Crea una tarea, busca en Jira y calcula 6*7", [], None, "es", mode="chat")
    await wait_done(q)
    results = [
        json.loads(m["content"].split("\n", 1)[1]) for m in chat_calls(env)[1]["messages"] if m["role"] == "tool"
    ]
    assert results[0]["error"] == "invalid_arguments"
    assert results[1]["error"] == "capability_unavailable"
    assert results[2]["result"] == 42
    assert env.brain.goal(ana, gid).state == "done"

    # Advisor autonomy only reads: a write tool is denied by the Policy Engine, nothing stored.
    env.pool.calls.clear()
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("notes_create", {"title": "N", "body": "B"})]},
        {"content": "No pude."},
    ]
    gid = await env.brain.submit(ana, "Crea una nota", [], "advisor", "es", mode="chat")
    await wait_done(q)
    denied = next(m for m in chat_calls(env)[1]["messages"] if m["role"] == "tool")["content"]
    assert '"denied"' in denied
    assert execution_receipts(env.store, env.brain.goal(ana, gid))["serverActions"] == []


def test_server_actions_appear_in_the_deterministic_summary():
    receipts = {
        "clientCalls": [],
        "codeTasks": [],
        "serverActions": [{"tool": "tasks_create", "title": "Revisar", "due": "2026-10-30"}],
    }
    assert execution_summary(receipts, "es") == "Tarea creada: Revisar (vence 2026-10-30)"


def test_reasoning_effort_dialect_turns_thinking_off():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    llm = OpenAICompat(httpx.AsyncClient(transport=httpx.MockTransport(handler)), "k")
    ollama = Endpoint(url="http://o/v1", model="m", thinking_switch=True, thinking_param="reasoning_effort")
    vllm = Endpoint(url="http://v/v1", model="m", thinking_switch=True)

    async def go():
        await llm.chat(ollama, [], enable_thinking=False)
        await llm.chat(ollama, [], enable_thinking=True)
        await llm.chat(vllm, [], enable_thinking=False)

    asyncio.run(go())
    assert bodies[0]["reasoning_effort"] == "none" and "chat_template_kwargs" not in bodies[0]
    assert "reasoning_effort" not in bodies[1]
    assert bodies[2]["chat_template_kwargs"] == {"enable_thinking": False}


async def test_ollama_inventory_reports_what_is_installed_and_loaded():
    def handler(request):
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "qwen3.5:4b-q4_K_M",
                            "size": 3_300_000_000,
                            "details": {"parameter_size": "4B", "quantization_level": "Q4_K_M"},
                            "capabilities": ["completion", "tools", "thinking"],
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"models": [{"name": "qwen3.5:4b-q4_K_M", "size_vram": 4_100_000_000}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    got = await inventory(http, "http://ollama:11434")
    assert got["reachable"] and got["models"]["qwen3.5:4b-q4_K_M"] == {
        "capabilities": ["completion", "tools", "thinking"],
        "parameterSize": "4B",
        "quantization": "Q4_K_M",
        "sizeGB": 3.3,
        "loaded": True,
        "vramGB": 4.1,
    }
    down = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    assert (await inventory(down, "http://ollama:11434"))["reachable"] is False


@pytest.fixture
def api(tmp_path):
    pool = Pool()
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'api.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        work=Endpoint(url=POOL, model="mad-work"),
        code=Endpoint(url=POOL, model="mad-code"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
    )
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(pool.handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        _, ana = svc.store.create_employee(dept.id, "Ana")
        other = svc.store.create_department("RRHH")
        _, eva = svc.store.create_employee(other.id, "Eva")
        yield c, pool, {"ana": {"Authorization": f"Bearer {ana}"}, "eva": {"Authorization": f"Bearer {eva}"}}


def wait_run(c, headers, run_id, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = c.get(f"/v1/brain/runs/{run_id}", headers=headers).json()
        if run["status"] in ("done", "failed", "cancelled"):
            return run
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_brain_execute_answers_a_simple_question_on_the_light_model(api):
    c, pool, h = api
    assert c.post("/v1/brain/execute", json={"goal": "¿Qué es una API REST?"}).status_code == 401
    r = c.post("/v1/brain/execute", json={"goal": "¿Qué es una API REST?"}, headers=h["ana"])
    assert r.status_code == 202
    body = r.json()
    assert (body["mode"], body["modelRole"], body["selectedDots"]) == ("chat", "work", [])
    assert body["intent"]["category"] == "general_question" and body["intent"]["source"] == "rules"
    assert body["eventsUrl"] == f"/v1/brain/runs/{body['runId']}/events"
    run = wait_run(c, h["ana"], body["runId"])
    assert run["status"] == "done" and run["answer"]
    chats = [p for p in pool.calls if "capable general assistant" in p["messages"][0]["content"]]
    assert chats and all(p["model"] == "mad-work" for p in chats)


def test_brain_rejects_client_identity_and_keeps_runs_private(api):
    c, _, h = api
    spoofed = c.post(
        "/v1/brain/execute", json={"goal": "Hola", "organizationId": "o-1", "userId": "e-1"}, headers=h["ana"]
    )
    assert spoofed.status_code == 422  # identity only ever comes from the token
    run_id = c.post("/v1/brain/execute", json={"goal": "¿Qué es MCP?"}, headers=h["ana"]).json()["runId"]
    wait_run(c, h["ana"], run_id)
    assert c.get(f"/v1/brain/runs/{run_id}", headers=h["eva"]).status_code == 404
    assert c.get(f"/v1/brain/runs/{run_id}/events", headers=h["eva"]).status_code == 404
    assert c.post(f"/v1/brain/runs/{run_id}/cancel", headers=h["eva"]).status_code == 404


def test_knowledge_questions_go_to_the_cited_documents_pipeline(api):
    c, _, h = api
    body = c.post(
        "/v1/brain/execute", json={"goal": "Según mis documentos, ¿cómo se aprueban permisos?"}, headers=h["ana"]
    ).json()
    assert (body["mode"], body["intent"]["category"], body["suggestedDots"]) == (
        "documents",
        "knowledge_question",
        ["vera"],
    )
    wait_run(c, h["ana"], body["runId"])


def test_tools_route_lists_availability(api):
    c, _, h = api
    tools = {t["name"]: t for t in c.get("/v1/tools", headers=h["ana"]).json()["tools"]}
    assert tools["notes_create"]["available"] and tools["calculator"]["actionClass"] == "READ"
    assert not tools["jira_search"]["available"] and tools["jira_search"]["needs"] == "jira"
    assert tools["email_send"]["approval"] is True
