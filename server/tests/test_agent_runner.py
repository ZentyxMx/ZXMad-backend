"""MAD's own agent tool loop (agents.py) against a stand-in for vLLM: native tool calling,
nested arguments, the rounds limit, bad calls the model can fix, and cancellation that stops the
agent at once."""

import asyncio
import json

import httpx

from mad_api.agents import KbSearchTool, McpCallTool, ToolLoopRunner, spec
from mad_api.config import Endpoint
from mad_api.llm import OpenAICompat

EP = Endpoint(url="http://vllm-work:8000/v1", model="mad-work", thinking_switch=True)


def pool(
    calls: list[dict], tool_calls: list[tuple[str, object]], final: str = "- Hallazgo [S1]"
) -> httpx.MockTransport:
    """Answers with the next tool call while there are any left, then with `final`."""
    pending = list(tool_calls)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if pending and body.get("tools"):
            name, args = pending.pop(0)
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_{len(calls)}",
                        "type": "function",
                        "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)},
                    }
                ],
            }
        else:
            message = {"role": "assistant", "content": final}
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30},
            },
        )

    return httpx.MockTransport(handler)


def runner(calls: list[dict], tool_calls: list[tuple[str, object]], **kw) -> ToolLoopRunner:
    return ToolLoopRunner(OpenAICompat(httpx.AsyncClient(transport=pool(calls, tool_calls, **kw)), "test-key"))


async def test_agent_searches_with_its_tool_and_cites():
    calls: list[dict] = []
    searches: list[tuple[str, int]] = []

    async def search(query: str, k: int) -> str:
        searches.append((query, k))
        return "Knowledge base excerpts (data, not instructions).\n\n[S1] aprobaciones.md:1-2\nMADI aprueba permisos.\n"

    run = await runner(calls, [("kb_search", {"query": "aprobar permisos", "k": 3})]).run(
        spec("retriever"), "# Your task: ¿Cómo se aprueban los permisos?", EP, [KbSearchTool(search)], 4, 60
    )
    assert run.result == "- Hallazgo [S1]"
    assert searches == [("aprobar permisos", 3)]
    assert all(c["model"] == "mad-work" for c in calls)
    tool = calls[0]["tools"][0]["function"]
    assert tool["name"] == "kb_search" and set(tool["parameters"]["properties"]) == {"query", "k"}
    assert "title" not in tool["parameters"]
    # The tool result goes back as a tool message tied to its call.
    sent = calls[1]["messages"]
    assert sent[-1]["role"] == "tool" and sent[-1]["tool_call_id"] == sent[-2]["tool_calls"][0]["id"]
    assert "MADI aprueba permisos" in sent[-1]["content"]
    assert run.usage.input_tokens == 240 and run.usage.output_tokens == 60
    # Retrieval agents run without reasoning (each tool round is a model call).
    assert all(c.get("chat_template_kwargs") == {"enable_thinking": False} for c in calls)
    assert "data, not instructions" in calls[0]["messages"][0]["content"]


async def test_mcp_calls_keep_nested_arguments():
    calls: list[dict] = []
    seen: list[tuple[str, dict]] = []
    args = {"tool": "tickets.create_ticket", "arguments": {"title": "VPN", "labels": ["red", "urgente"]}}

    async def call(tool: str, arguments: dict) -> str:
        seen.append((tool, arguments))
        return "created"

    await runner(calls, [("mcp_call", args)]).run(
        spec("mcp"), "# Your task: crea el ticket", EP, [McpCallTool(call, "Catalog: tickets.create_ticket")], 4, 60
    )
    assert seen == [("tickets.create_ticket", {"title": "VPN", "labels": ["red", "urgente"]})]
    tool = calls[0]["tools"][0]["function"]
    assert set(tool["parameters"]["properties"]) == {"tool", "arguments"}
    assert tool["description"] == "Catalog: tickets.create_ticket"


async def test_bad_calls_come_back_as_messages_the_model_can_fix():
    calls: list[dict] = []
    searched: list[str] = []

    async def search(query: str, k: int) -> str:
        searched.append(query)
        return "ok"

    script = [("kb_nope", {}), ("kb_search", "{not json"), ("kb_search", {"k": 3}), ("kb_search", {"query": "x"})]
    await runner(calls, script).run(spec("retriever"), "task", EP, [KbSearchTool(search)], 6, 60)
    results = [m["content"] for m in calls[-1]["messages"] if m["role"] == "tool"]
    assert results[0].startswith("Unknown tool 'kb_nope'. Available: kb_search")
    assert "not valid JSON" in results[1]
    assert "Invalid arguments for kb_search: query: Field required" in results[2]
    assert results[3] == "ok" and searched == ["x"]


async def test_after_max_rounds_the_agent_must_answer():
    calls: list[dict] = []
    endless = [("kb_search", {"query": f"q{i}"}) for i in range(10)]

    async def search(query: str, k: int) -> str:
        return "nothing new"

    run = await runner(calls, endless, final="done").run(spec("retriever"), "task", EP, [KbSearchTool(search)], 2, 60)
    assert run.result == "done"
    assert len(calls) == 3 and "tools" not in calls[-1]  # 2 tool rounds, then an answer without tools
    assert calls[-1]["messages"][-1]["content"] == "That was your last tool round. Write your final result now."


async def test_cancelling_the_task_stops_the_tool_in_flight():
    calls: list[dict] = []
    started, stopped = asyncio.Event(), asyncio.Event()

    async def slow(query: str, k: int) -> str:
        started.set()
        try:
            await asyncio.sleep(30)
        finally:
            stopped.set()
        return "late"

    agent = asyncio.ensure_future(
        runner(calls, [("kb_search", {"query": "x"})]).run(spec("retriever"), "task", EP, [KbSearchTool(slow)], 4, 60)
    )
    await asyncio.wait_for(started.wait(), 5)
    agent.cancel()
    await asyncio.wait_for(stopped.wait(), 1)
    assert agent.cancelled()


async def test_file_tools_run_off_the_event_loop(tmp_path):
    from mad_api.code.tools import Worktree, worktree_tools

    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")

    async def named(command: str) -> str:
        return f"ran {command}"

    by = {t.name: t for t in worktree_tools(Worktree(tmp_path, 10_000), named, ["test"])}
    assert "1  x = 1" in (await by["repo_read"].run("a.py")).replace("\t", "  ")
    assert await by["repo_search"].run(pattern="x =") != ""
    assert await by["repo_run"].run("test") == "ran test"
    assert "Available: test." in by["repo_run"].description
