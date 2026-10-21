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

    (tmp_path / "a.py").write_text(
        "class Service:\n    async def run(self, value: int) -> str:\n        return str(value)\n\ndef helper():\n    pass\n",
        encoding="utf-8",
    )
    (tmp_path / "broken.py").write_text("def invalid(:\n", encoding="utf-8")
    (tmp_path / "readme.txt").write_text("not python", encoding="utf-8")
    (tmp_path / "service.ts").write_text(
        "export interface User { id: string }\n"
        "export class UserService {\n"
        "  async findUser(id: string): Promise<User> { return this.lookup(id); }\n"
        "}\n"
        "export const createUser = (id: string) => ({ id });\n"
        "const displayName = 'UserService';\n"
        "export const identity = <T,>(value: T): T => value;\n"
        "const load = async <T extends User>(id: string): Promise<T> => fetchUser(id);\n"
        "export async function* iterateUsers(): AsyncGenerator<User> {}\n",
        encoding="utf-8",
    )

    async def named(command: str) -> str:
        return f"ran {command}"

    by = {t.name: t for t in worktree_tools(Worktree(tmp_path, 10_000), named, ["test"])}
    assert "1  class Service" in (await by["repo_read"].run("a.py")).replace("\t", "  ")
    assert await by["repo_search"].run(pattern="x =") != ""
    symbols = await by["repo_symbols"].run(path=".")
    assert "a.py:1: class Service" in symbols
    assert "a.py:2: function Service.run(self, value: int) -> str" in symbols
    assert "a.py:5: function helper()" in symbols
    assert "broken.py:1: syntax error" in symbols
    assert "readme.txt" not in symbols
    assert "repo_symbols" in {tool.name for tool in by.values()}
    assert "Python AST outline" in by["repo_symbols"].description
    assert "supports Python, JavaScript, and TypeScript" in await by["repo_symbols"].run(path="readme.txt")
    (tmp_path / "consumer.py").write_text(
        "from a import Service as Worker\n"
        "def call(worker):\n"
        "    return worker.run('value')\n"
        "name = 'Service'  # Service is documentation, not a reference\n",
        encoding="utf-8",
    )
    references = await by["repo_symbols"].run(path=".", symbol="run")
    assert "a.py:2: definition run" in references
    assert "consumer.py:3: attribute run" in references
    assert "Syntactic matches for 'run' (not semantic resolution)" in references
    assert "is documentation" not in references
    assert "consumer.py:1: import Service" in await by["repo_symbols"].run(path=".", symbol="Service")
    assert "identifier" in await by["repo_symbols"].run(path=".", symbol="not-valid")
    ts_outline = await by["repo_symbols"].run(path="service.ts")
    assert "service.ts:1: interface User" in ts_outline
    assert "service.ts:2: class UserService" in ts_outline
    assert "service.ts:5: function createUser" in ts_outline
    assert "service.ts:7: function identity" in ts_outline
    assert "service.ts:8: function load" in ts_outline
    assert "service.ts:9: function iterateUsers" in ts_outline
    ts_references = await by["repo_symbols"].run(path="service.ts", symbol="UserService")
    assert "service.ts:2: token UserService" in ts_references
    assert "service.ts:6: token UserService" in ts_references
    assert "not semantic resolution" in ts_references
    assert await by["repo_run"].run("test") == "ran test"
    assert "Available: test." in by["repo_run"].description


async def test_python_security_scan_reports_risky_patterns_without_flagging_safe_variants(tmp_path):
    from mad_api.code.tools import Worktree, worktree_tools

    (tmp_path / "review.py").write_text(
        "import subprocess as sp\n"
        "from pickle import loads as decode\n"
        "import yaml\n"
        "import tempfile\n"
        "import os as operating_system\n"
        "from os import popen as open_pipe\n"
        "sp.run('echo ' + value, shell=True)\n"
        "decode(payload)\n"
        "yaml.load(payload)\n"
        "tempfile.mktemp()\n"
        "eval(expression)\n"
        "sp.run(['echo', value], shell=False)\n"
        "yaml.load(payload, Loader=yaml.SafeLoader)\n"
        "yaml.safe_load(payload)\n"
        "operating_system.system(command)\n"
        "open_pipe(command)\n"
        "operating_system.getpid()\n"
        "open('scanner-executed.txt', 'w').write('should not run')\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text("documentation", encoding="utf-8")
    (tmp_path / "broken.py").write_text("def invalid(:\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "vendor.py").write_text("eval(payload)\n", encoding="utf-8")

    async def named(command: str) -> str:
        return command

    tools = {tool.name: tool for tool in worktree_tools(Worktree(tmp_path, 10_000), named, [])}
    scan = await tools["repo_security_scan"].run(path=".")
    assert "PYSEC001 review.py:7" in scan
    assert "PYSEC002 review.py:11" in scan
    assert "PYSEC003 review.py:8" in scan
    assert "PYSEC004 review.py:9" in scan
    assert "PYSEC005 review.py:10" in scan
    assert "PYSEC006 review.py:15" in scan
    assert "PYSEC007 review.py:16" in scan
    assert "PYSEC001 review.py:12" not in scan
    assert "PYSEC004 review.py:13" not in scan
    assert "vendor.py" not in scan
    assert "ANALYSIS_ERROR broken.py:1" in scan
    assert "1 analysis errors" in scan
    assert "does not certify safety" in scan
    assert not (tmp_path / "scanner-executed.txt").exists()

    assert "supports Python, JavaScript, and TypeScript" in await tools["repo_security_scan"].run(path="README.md")


async def test_script_security_scan_reports_dynamic_code_patterns(tmp_path):
    from mad_api.code.tools import Worktree, worktree_tools

    (tmp_path / "review.ts").write_text(
        "eval(userInput);\n"
        "const compile = new Function(source);\n"
        "object.eval(value);\n"
        "// eval(userInput) is mentioned in a comment\n"
        "target.innerHTML = userInput;\n"
        "target.textContent = userInput;\n"
        "container.insertAdjacentHTML('beforeend', trustedMarkup);\n"
        "const html = target.innerHTML;\n"
        "// target.outerHTML = content; comment-only potential match\n",
        encoding="utf-8",
    )

    async def named(command: str) -> str:
        return command

    tools = {tool.name: tool for tool in worktree_tools(Worktree(tmp_path, 10_000), named, [])}
    scan = await tools["repo_security_scan"].run(path="review.ts")
    assert "1 files analyzed, 6 potential findings" in scan
    assert "JSSEC001 review.ts:1" in scan
    assert "JSSEC002 review.ts:2" in scan
    assert "JSSEC001 review.ts:4" in scan
    assert "JSSEC003 review.ts:5" in scan
    assert "JSSEC003 review.ts:7" in scan
    assert "JSSEC003 review.ts:9" in scan
    assert "JSSEC003 review.ts:6" not in scan
    assert "JSSEC003 review.ts:8" not in scan
    assert "JSSEC001 review.ts:3" not in scan
    assert "Heuristics only" in scan


async def test_dependency_inventory_reads_supported_manifests_without_network(tmp_path):
    from mad_api.code.tools import Worktree, worktree_tools

    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies = ["httpx>=0.28", "pydantic==2.11"]\n'
        '[project.optional-dependencies]\ntest = ["pytest>=8"]\n',
        encoding="utf-8",
    )
    (tmp_path / "requirements-dev.txt").write_text(
        "ruff==0.13\n# comment\n-r base.txt\nprivate @ https://user:secret@example.invalid/pkg\n",
        encoding="utf-8",
    )
    (tmp_path / "Pipfile.lock").write_text(
        '{"_meta":{},"default":{"requests":{"version":"==2.32.0"},'
        '"internal":{"git":"https://user:secret@example.invalid/team/internal.git","ref":"main"}},'
        '"develop":{"pytest":{"version":"==8.0.0"}}}',
        encoding="utf-8",
    )
    (tmp_path / "package.json").write_text(
        '{"dependencies":{"svelte":"^5.0.0"},"devDependencies":{"vitest":"^5.0.0"}}',
        encoding="utf-8",
    )
    (tmp_path / "package-lock.json").write_text(
        '{"lockfileVersion":3,"packages":{"":{"name":"sample"},'
        '"node_modules/svelte":{"version":"5.1.0"},'
        '"node_modules/@scope/tool":{"version":"1.2.3"}}}',
        encoding="utf-8",
    )
    (tmp_path / "legacy").mkdir()
    (tmp_path / "legacy" / "package-lock.json").write_text(
        '{"dependencies":{"parent":{"version":"1.0.0","dependencies":{"child":{"version":"2.0.0"}}}}}',
        encoding="utf-8",
    )
    (tmp_path / "Cargo.toml").write_text(
        '[dependencies]\nserde = "1"\n[target."cfg(windows)".dependencies]\nwindows-sys = "0.61"\n',
        encoding="utf-8",
    )
    (tmp_path / "Cargo.lock").write_text(
        'version = 4\n[[package]]\nname = "serde"\nversion = "1.0.0"\n'
        '[[package]]\nname = "serde_core"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "package.json").write_text("{invalid", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "package.json").write_text('{"dependencies":{"ignored":"1"}}', encoding="utf-8")

    async def named(command: str) -> str:
        return command

    tools = {tool.name: tool for tool in worktree_tools(Worktree(tmp_path, 10_000), named, [])}
    assert "repo_dependency_inventory" in tools
    inventory = await tools["repo_dependency_inventory"].run(path=".")
    for expected in (
        "pyproject.toml: runtime httpx>=0.28",
        "pyproject.toml: optional:test pytest>=8",
        "requirements-dev.txt: line 1 ruff ==0.13",
        "requirements-dev.txt: line 3 requirements include/constraint not expanded",
        "requirements-dev.txt: line 4 private <non-registry source>",
        "Pipfile.lock: default requests ==2.32.0",
        "Pipfile.lock: default internal <non-registry source>",
        "Pipfile.lock: develop pytest ==8.0.0",
        "package.json: dependencies svelte@^5.0.0",
        "package-lock.json: @scope/tool==1.2.3",
        "legacy/package-lock.json: parent > child==2.0.0",
        "Cargo.toml: dependencies serde 1",
        "Cargo.lock: serde_core==1.0.0",
        "ANALYSIS_ERROR bad/package.json",
        "not checked against vulnerability advisories",
        "no network access",
    ):
        assert expected in inventory
    assert "ignored" not in inventory
    assert "user:secret" not in inventory


def test_security_scan_reports_file_and_result_limits(tmp_path, monkeypatch):
    import mad_api.code.tools as code_tools

    (tmp_path / "one.py").write_text("eval(value)\n", encoding="utf-8")
    (tmp_path / "two.py").write_text("exec(value)\n", encoding="utf-8")
    monkeypatch.setattr(code_tools, "MAX_SECURITY_FILES", 1)

    output = code_tools.Worktree(tmp_path, 1_000).security_scan()
    assert "1 files analyzed" in output
    assert "results are limited" in output
    assert "two.py" not in output


def test_dependency_inventory_reports_truncated_entry_limit(tmp_path, monkeypatch):
    import mad_api.code.tools as code_tools

    (tmp_path / "pyproject.toml").write_text(
        '[project]\ndependencies = ["first>=1", "second>=2"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(code_tools, "MAX_DEPENDENCIES", 1)

    output = code_tools.Worktree(tmp_path, 1_000).dependency_inventory()
    assert "1 entries" in output
    assert "first>=1" in output
    assert "second>=2" not in output
    assert "results are limited" in output
