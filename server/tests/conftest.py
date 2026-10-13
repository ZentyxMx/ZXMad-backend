import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest
from qdrant_client import AsyncQdrantClient

from mad_api.agents import AgentRun
from mad_api.brain import Brain
from mad_api.config import Endpoint, Settings
from mad_api.events import EventBus
from mad_api.guard import SafetyGuard
from mad_api.llm import OpenAICompat
from mad_api.models import Usage
from mad_api.rag import KnowledgeBase
from mad_api.router import Router
from mad_api.store import Store

POOL = "http://pool/v1"
MODELS = ["mad-plan", "mad-work", "mad-code", "mad-guard"]

PLAN = {
    "summary": "Buscar en paralelo y combinar",
    "tasks": [
        {"id": "r1", "agent": "retriever", "title": "Aprobaciones", "instructions": "Busca cómo se aprueban permisos"},
        {"id": "r2", "agent": "retriever", "title": "Respuesta tardía", "instructions": "Qué pasa si nadie responde"},
        {"id": "a1", "agent": "analyst", "title": "Combinar", "instructions": "Combina", "dependsOn": ["r1", "r2"]},
    ],
}


@dataclass
class Pool:
    """Scripted vLLM pool behind httpx.MockTransport."""

    plan: dict = field(default_factory=lambda: PLAN)
    guard_down: bool = False
    # The fake guard flags any text containing this marker.
    unsafe_words: tuple[str, ...] = ("UNSAFE_MARKER",)
    calls: list[dict] = field(default_factory=list)
    # Verifier answers to use in order (then the default "supported" one).
    verdicts: list[str] = field(default_factory=list)
    # General chat (chat_mode.py): replies in order, each {"content": …} or {"tool_calls": […]}.
    chat_script: list[dict] = field(default_factory=list)
    execution_reviews: list[dict] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": m} for m in MODELS]})
        body = json.loads(request.content)
        self.calls.append(body)
        model = body["model"]
        text = json.dumps(body["messages"], ensure_ascii=False)
        if model == "mad-guard":
            if self.guard_down:
                return httpx.Response(503, text="down")
            prompt = body["messages"][0]["content"]
            field_name = "Response Safety" if "response: agent:" in prompt else "User Safety"
            unsafe = any(w in prompt for w in self.unsafe_words)
            verdict = {field_name: "unsafe" if unsafe else "safe"}
            if unsafe:
                verdict["Safety Categories"] = "Violence"
            return self._chat(json.dumps(verdict))
        system = body["messages"][0]["content"] if body["messages"][0]["role"] == "system" else ""
        if "Execution reviewer of MAD" in system:
            review = self.execution_reviews.pop(0) if self.execution_reviews else {"status": "ok", "reason": ""}
            return self._chat(json.dumps(review))
        if "planner of MAD" in system:
            return self._chat(json.dumps(self.plan))
        if "Verifier of MAD" in system:
            if self.verdicts:
                return self._chat(self.verdicts.pop(0))
            return self._chat(
                '{"claims":[{"claim":"MADI aprueba permisos","status":"supported","sources":["S1"]}],"summary":"Respaldado."}'
            )
        if "capable general assistant" in system:
            reply = self.chat_script.pop(0) if self.chat_script else {"content": "Hola, ¿en qué te ayudo?"}
            if body.get("stream"):
                return self._stream(reply.get("content", ""), reply.get("tool_calls"))
            return self._chat(reply.get("content", ""), reply.get("tool_calls"))
        if "orchestrator of a multi-agent RAG" in system:
            answer = "MADI aprueba permisos con Permitir o Denegar [S1]."
            if "FLAG_ANSWER" in text:
                answer = "Respuesta con UNSAFE_MARKER."
            if "could not ground" in text:
                answer = "MADI aprueba permisos [S1]. Lo demás no está confirmado por los documentos."
            return self._stream(answer) if body.get("stream") else self._chat(answer)
        return self._chat("?")

    @staticmethod
    def _chat(content: str, tool_calls: list | None = None) -> httpx.Response:
        message: dict = {"content": content}
        if tool_calls:
            message["tool_calls"] = tool_calls
        return httpx.Response(
            200,
            json={
                "model": "x",
                "choices": [{"message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        )

    @staticmethod
    def _stream(content: str, tool_calls: list | None = None) -> httpx.Response:
        pieces = [content[i : i + 10] for i in range(0, len(content), 10)]
        lines: list[dict] = [{"choices": [{"delta": {"content": p}}]} for p in pieces]
        for i, call in enumerate(tool_calls or []):
            # As OpenAI streams them: the name first, the arguments in two fragments.
            args = call["function"]["arguments"]
            head = {"index": i, "id": call["id"], "type": "function", "function": {"name": call["function"]["name"]}}
            lines.append({"choices": [{"delta": {"tool_calls": [head]}}]})
            for frag in (args[: len(args) // 2], args[len(args) // 2 :]):
                lines.append({"choices": [{"delta": {"tool_calls": [{"index": i, "function": {"arguments": frag}}]}}]})
        lines.append({"choices": [{"delta": {}, "finish_reason": "tool_calls" if tool_calls else "stop"}]})
        lines.append({"choices": [], "usage": {"prompt_tokens": 200, "completion_tokens": 40}})
        body = "".join(f"data: {json.dumps(x)}\n\n" for x in lines) + "data: [DONE]\n\n"
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


class FakeRunner:
    """Stands in for the agents' tool loop: retrievers search the knowledge base through their
    tool, other agents answer from their prompt."""

    def __init__(self) -> None:
        self.outputs: dict[str, str] = {}
        self.search_log: list[str] = []

    async def run(self, spec, prompt, endpoint, tools, max_rounds, timeout_s):
        usage = Usage(input_tokens=50, output_tokens=10)
        if spec.id == "retriever":
            kb = next(t for t in tools if t.name == "kb_search")
            if "SEARCH_MANY" in prompt:
                # An agent that keeps rephrasing the same search.
                for _ in range(6):
                    self.search_log.append(await kb.run("aprobaciones permisos", 4))
            found = await kb.run("aprobaciones permisos", 4)
            ids = [line.split("]")[0][1:] for line in found.splitlines() if line.startswith("[S")]
            return AgentRun(f"- Hallazgo [{ids[0]}]" if ids else "Nada.", usage, endpoint.model)
        if spec.id in self.outputs:
            return AgentRun(self.outputs[spec.id], usage, endpoint.model)
        return AgentRun("Análisis combinado [S1].", usage, endpoint.model)


@dataclass
class Env:
    brain: Brain
    store: Store
    kb: KnowledgeBase
    pool: Pool
    runner: FakeRunner
    settings: Settings


@pytest.fixture
async def env(tmp_path: Path):
    pool = Pool()
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'mad.db'}",
        plan=Endpoint(url=POOL, model="mad-plan", thinking_switch=True),
        work=Endpoint(url=POOL, model="mad-work"),
        code=Endpoint(url=POOL, model="mad-code"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
    )
    store = Store(settings.database_url)
    store.create_all()
    llm = OpenAICompat(httpx.AsyncClient(transport=httpx.MockTransport(pool.handler)), "k")
    kb = KnowledgeBase(AsyncQdrantClient(location=":memory:"), "mad_chunks")
    runner = FakeRunner()
    brain = Brain(
        settings,
        store,
        kb,
        llm,
        Router(settings, llm),
        SafetyGuard(llm, settings.guard, True),
        runner,
        EventBus(),
        tmp_path / "artifacts",
    )
    brain.start()
    yield Env(brain, store, kb, pool, runner, settings)
    await brain.stop()


async def wait_done(q: asyncio.Queue, timeout: float = 10.0) -> list[dict]:
    seen: list[dict] = []
    async with asyncio.timeout(timeout):
        while True:
            ev = await q.get()
            seen.append(ev)
            if ev["type"] == "done":
                return seen
