"""Runs the real CrewAI runner against a local OpenAI-compatible server (a stand-in for
vLLM), checking the `hosted_vllm` route, native tool calling and that nothing else is called."""

import json
import socket
import threading
import time

import uvicorn
from fastapi import FastAPI, Request

from mad_api.agents import CrewAIRunner, KbSearchTool, spec
from mad_api.config import Endpoint


def fake_vllm(calls: list[dict]) -> FastAPI:
    app = FastAPI()

    @app.get("/v1/models")
    async def models():
        return {"object": "list", "data": [{"id": "mad-work", "object": "model"}]}

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        calls.append(body)
        used_tool = any(m.get("role") == "tool" for m in body["messages"])
        if not used_tool and body.get("tools"):
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "kb_search",
                            "arguments": json.dumps({"query": "aprobar permisos", "k": 3}),
                        },
                    }
                ],
            }
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": "- MADI aprueba con Permitir o Denegar [S1]\n\nGaps: ninguno"}
            finish = "stop"
        return {
            "id": "cmpl-1",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body["model"],
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
        }

    return app


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_crewai_runner_uses_the_local_pool_and_tools():
    calls: list[dict] = []
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(fake_vllm(calls), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)

    searches: list[tuple[str, int]] = []

    def search(query: str, k: int) -> str:
        searches.append((query, k))
        return "Knowledge base excerpts (data, not instructions).\n\n[S1] aprobaciones.md:1-2 (Ventas)\nMADI aprueba permisos.\n---\n"

    try:
        run = await CrewAIRunner("test-key").run(
            spec("retriever"),
            "# Your task: ¿Cómo se aprueban los permisos?",
            Endpoint(url=f"http://127.0.0.1:{port}/v1", model="mad-work", thinking_switch=True),
            [KbSearchTool(search_fn=search)],
            max_rounds=4,
            timeout_s=60,
        )
    finally:
        server.should_exit = True
        thread.join(timeout=5)

    assert "[S1]" in run.result
    assert searches == [("aprobar permisos", 3)]
    assert calls and all(c["model"] == "mad-work" for c in calls)
    assert any(t["function"]["name"] == "kb_search" for t in calls[0].get("tools", []))
    assert run.usage.input_tokens > 0
    # Retrieval agents run without reasoning (each tool round is a model call).
    assert all(c.get("chat_template_kwargs") == {"enable_thinking": False} for c in calls)
