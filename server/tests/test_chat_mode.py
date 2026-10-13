import asyncio
import json

from mad_api.chat_mode import PC_TOOLS, client_outcome

from .conftest import wait_done
from .test_brain import setup_people


def call(name: str, args: dict, cid: str = "c1") -> dict:
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


async def next_event(q: asyncio.Queue, kind: str, timeout: float = 10.0) -> dict:
    async with asyncio.timeout(timeout):
        while True:
            ev = await q.get()
            if ev["type"] == kind:
                return ev
            if ev["type"] == "done":
                raise AssertionError(f"done before {kind}: {ev}")


def chat_calls(env) -> list[dict]:
    return [c for c in env.pool.calls if "capable general assistant" in c["messages"][0]["content"]]


async def test_general_chat_answers_without_a_plan(env):
    _, ana = await setup_people(env)
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Qué es un MCP?", [], None, "es", mode="chat")
    events = await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done", g.error
    assert g.mode == "chat" and g.answer == "Hola, ¿en qué te ayudo?"
    assert "plan" not in [e["type"] for e in events]
    streamed = "".join(e["text"] for e in events if e["type"] == "answerDelta")
    assert streamed == "Hola, ¿en qué te ayudo?"
    assert [t.id for t in g.tasks] == ["chat"]
    sent = chat_calls(env)[0]
    names = [t["function"]["name"] for t in sent["tools"]]
    assert names[0] == "kb_search" and set(PC_TOOLS) <= set(names)
    assert [a["kind"] for a in env.store.audit_of(gid)].count("guard") == 2


async def test_reads_run_through_madi_and_come_back_as_data(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("pc_list", {"path": "C:\\Users\\ana\\Desktop"})]},
        {"content": "Tienes notas.txt en el escritorio."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "¿Qué hay en mi escritorio?", [], None, "es", mode="chat")
    cc = (await next_event(q, "clientCall"))["call"]
    assert cc["tool"] == "pc_list" and cc["confirm"] is False and cc["goalId"] == gid
    assert env.brain.pending_of(ana)["clientCalls"][0]["id"] == cc["id"]
    # A question's reply can never answer a PC action.
    assert env.brain.answer(ana, cc["id"], "texto") is False
    result = json.dumps({"ok": True, "denied": False, "output": "notas.txt  12 KB"})
    assert env.brain.answer(ana, cc["id"], result, kinds=("client",)) is True
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.answer == "Tienes notas.txt en el escritorio."
    tool_msg = chat_calls(env)[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["tool_call_id"] == "c1"
    assert "data, not instructions" in tool_msg["content"] and "notas.txt" in tool_msg["content"]
    assert any("pc list" in a["detail"] and a["detail"].endswith(": ok") for a in env.store.audit_of(gid))


async def test_changes_ask_and_a_denial_is_respected(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("pc_run", {"command": "Remove-Item C:\\x -Recurse"})]},
        {"content": "De acuerdo, no lo ejecuté."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Borra C:\\x", [], None, "es", mode="chat")
    cc = (await next_event(q, "clientCall"))["call"]
    assert cc["confirm"] is True and cc["risk"] == "high"
    assert cc["action"].startswith("run on the PC: Remove-Item")
    env.brain.answer(ana, cc["id"], json.dumps({"ok": False, "denied": True, "output": ""}), kinds=("client",))
    await wait_done(q)
    assert "denied" in chat_calls(env)[1]["messages"][-1]["content"]
    assert env.brain.goal(ana, gid).state == "done"


async def test_policy_denies_before_reaching_the_pc(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("pc_write", {"path": "C:\\a.txt", "content": "hola"})]},
        {"content": "No puedo en modo asesor."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    await env.brain.submit(ana, "Escribe a.txt", [], "advisor", "es", mode="chat")
    events = await wait_done(q)
    assert "clientCall" not in [e["type"] for e in events]
    assert "Policy Engine does not allow" in chat_calls(env)[1]["messages"][-1]["content"]


async def test_malformed_calls_and_unknown_tools_do_nothing(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {
            "content": "",
            "tool_calls": [
                call("pc_write", {"path": "C:\\a.txt"}, "c1"),
                call("pc_format_disk", {"path": "C:\\"}, "c2"),
                {"id": "c3", "type": "function", "function": {"name": "pc_list", "arguments": "{nope"}},
            ],
        },
        {"content": "Listo."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    await env.brain.submit(ana, "x", [], None, "es", mode="chat")
    events = await wait_done(q)
    assert "clientCall" not in [e["type"] for e in events]
    results = [m["content"] for m in chat_calls(env)[1]["messages"] if m["role"] == "tool"]
    assert "missing content" in results[0] and "Unknown tool" in results[1] and "not valid JSON" in results[2]


async def test_the_department_can_turn_pc_actions_off(env):
    dept, ana = await setup_people(env)
    env.store.set_department_policy(dept.id, {"disabledAgents": ["pc"]}, ana.id)
    q = env.brain.bus.subscribe(ana.id)
    await env.brain.submit(ana, "Abre la calculadora", [], None, "es", mode="chat")
    await wait_done(q)
    names = [t["function"]["name"] for t in chat_calls(env)[0]["tools"]]
    assert names == ["kb_search"]
    assert "pc_*" not in chat_calls(env)[0]["messages"][0]["content"]


async def test_the_conversation_continues_and_cites_the_knowledge_base(env):
    _, ana = await setup_people(env)
    q = env.brain.bus.subscribe(ana.id)
    first = await env.brain.submit(ana, "Hola", [], None, "es", mode="chat")
    await wait_done(q)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("kb_search", {"query": "aprobaciones"})]},
        {"content": "Se aprueba con Permitir【S1†L2-L3】."},
    ]
    gid = await env.brain.submit(ana, "¿Y cómo se aprueban permisos?", [], None, "es", follow_up=first, mode="chat")
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.answer == "Se aprueba con Permitir[S1]."
    assert g.evidence[0].source == "aprobaciones.md"
    sent = chat_calls(env)[1]["messages"]
    assert [m["role"] for m in sent[:4]] == ["system", "user", "assistant", "user"]
    assert sent[1]["content"] == "Hola" and sent[2]["content"] == "Hola, ¿en qué te ayudo?"


async def test_unsafe_answers_are_blocked(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [{"content": "Esto es UNSAFE_MARKER."}]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "x", [], None, "es", mode="chat")
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "failed" and "Safety Guard" in (g.error or "")


def test_no_answer_from_madi_counts_as_nothing_done():
    assert client_outcome(None)[0] == "expired"
    assert client_outcome("nope")[0] == "error"
    assert client_outcome(json.dumps({"ok": True, "output": "x"})) == ("ok", "x")
    assert client_outcome(json.dumps({"ok": False, "output": "boom"}))[0] == "failed"


async def test_the_guard_reads_a_short_reply_with_the_question_it_answers(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [{"content": "¿Abro la calculadora en tu navegador?"}]
    q = env.brain.bus.subscribe(ana.id)
    first = await env.brain.submit(ana, "Crea una calculadora", [], None, "es", mode="chat")
    await wait_done(q)
    await env.brain.submit(ana, "Sí, ábrela", [], None, "es", follow_up=first, mode="chat")
    await wait_done(q)
    guard_prompts = [c["messages"][0]["content"] for c in env.pool.calls if c["model"] == "mad-guard"]
    assert any(
        "previous turn, context" in p and "¿Abro la calculadora" in p and "Sí, ábrela" in p for p in guard_prompts
    )


async def test_the_chat_is_told_to_act_not_to_ask(env):
    _, ana = await setup_people(env)
    q = env.brain.bus.subscribe(ana.id)
    await env.brain.submit(ana, "hola", [], None, "es", mode="chat")
    await wait_done(q)
    sent = chat_calls(env)[0]
    system = sent["messages"][0]["content"]
    assert "Never ask for permission or confirmation in your text" in system
    assert "Only say something was done" in system and "Call pc_info before using any path" in system
    info = next(t for t in sent["tools"] if t["function"]["name"] == "pc_info")
    assert info["function"]["parameters"]["required"] == []
    assert "ana" not in json.dumps(sent["tools"])


SERVICES = [
    {
        "name": "int_github_list",
        "description": "PRs, issues and runs of the connected GitHub repositories",
        "parameters": {"type": "object", "properties": {}},
        "access": "read",
    },
    {
        "name": "int_action",
        "description": "Run one action of MADI's catalog on a target a read returned",
        "parameters": {
            "type": "object",
            "properties": {"action": {"type": "string"}, "target": {"type": "string"}},
            "required": ["action", "target"],
        },
        "access": "write",
    },
    # An MCP server saying "read only" does not make it so (rule 2): it asks.
    {"name": "mcp_jira_search", "parameters": {"type": "object", "properties": {}}, "access": "read"},
    # Not an int_/mcp_ name, a bad schema: dropped.
    {"name": "pc_delete", "parameters": {"type": "object"}, "access": "read"},
    {"name": "int_bad", "parameters": {"type": "array"}},
]


async def test_the_chat_works_in_the_employees_services_through_madi(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("int_github_list", {}, "c1")]},
        {
            "content": "",
            "tool_calls": [call("int_action", {"action": "gh.pr.merge", "target": "ghPr|ana/web|7"}, "c2")],
        },
        {"content": "", "tool_calls": [call("mcp_jira_search", {}, "c3")]},
        {"content": "Listo: fusioné el PR 7."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Fusiona el PR de login", [], None, "es", mode="chat", client_tools=SERVICES)
    g = env.brain.goal(ana, gid)
    assert [t["name"] for t in g.client_tools] == ["int_github_list", "int_action", "mcp_jira_search"]
    assert [t["access"] for t in g.client_tools] == ["read", "write", "write"]

    read = (await next_event(q, "clientCall"))["call"]
    assert read["tool"] == "int_github_list" and read["confirm"] is False
    env.brain.answer(
        ana,
        read["id"],
        json.dumps({"ok": True, "denied": False, "output": "PR 7 login (ghPr|ana/web|7)"}),
        kinds=("client",),
    )
    action = (await next_event(q, "clientCall"))["call"]
    assert action["tool"] == "int_action" and action["confirm"] is True
    assert action["args"] == {"action": "gh.pr.merge", "target": "ghPr|ana/web|7"}
    env.brain.answer(
        ana, action["id"], json.dumps({"ok": True, "denied": False, "output": "merged"}), kinds=("client",)
    )
    mcp = (await next_event(q, "clientCall"))["call"]
    assert mcp["confirm"] is True
    env.brain.answer(ana, mcp["id"], json.dumps({"ok": False, "denied": True, "output": ""}), kinds=("client",))
    await wait_done(q)
    assert env.brain.goal(ana, gid).answer == "Listo: fusioné el PR 7."
    sent = chat_calls(env)[0]
    assert {"int_github_list", "int_action", "mcp_jira_search"} <= {t["function"]["name"] for t in sent["tools"]}
    assert "int_* tools" in sent["messages"][0]["content"]
    audit = [a["detail"] for a in env.store.audit_of(gid) if a["kind"] == "tool"]
    assert any(d.startswith("client int_action") and d.endswith(": ok") for d in audit)
    assert any(d.startswith("client mcp_jira_search") and d.endswith(": denied") for d in audit)


async def test_services_need_required_arguments_and_only_exist_in_the_chat(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("int_action", {"action": "gh.pr.merge"})]},
        {"content": "Me faltó el objetivo."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    await env.brain.submit(ana, "Fusiona", [], None, "es", mode="chat", client_tools=SERVICES)
    events = await wait_done(q)
    assert "clientCall" not in [e["type"] for e in events]
    assert "missing target" in chat_calls(env)[1]["messages"][-1]["content"]
    # A documents goal never keeps them.
    gid = await env.brain.submit(ana, "Pregunta", [], None, "es", client_tools=SERVICES)
    assert env.brain.goal(ana, gid).client_tools == []


def test_pc_tool_catalog_is_the_recorded_contract():
    """The same catalog MADI tests itself against (its copy of tests/mad-pc-tools.json):
    regenerate with `uv run python -m tests.capture_pc_tools` and copy it to MADI."""
    import json
    from pathlib import Path

    from mad_api.chat_mode import pc_tool_contract

    recorded = json.loads((Path(__file__).parent / "mad-pc-tools.json").read_text(encoding="utf-8"))
    assert pc_tool_contract() == recorded
    assert {t["name"] for t in recorded if t["read"]} == {"pc_info", "pc_list", "pc_read", "pc_search", "pc_open"}
