import asyncio
import json

import pytest

from mad_api.chat_mode import PC_TOOLS, asks_text_permission, client_outcome
from mad_api.server_tools import offered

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


@pytest.mark.parametrize("allow", [False, True])
async def test_text_confirmation_becomes_a_real_pending_action_without_a_second_message(env, allow):
    _, ana = await setup_people(env)
    draft = '¿Quieres que ahora creemos este archivo usando `pc_write`?\n✅ Dime:\n👉 **"Sí, crea el archivo ahora"**'
    env.pool.chat_script = [
        {"content": draft},
        {"content": "", "tool_calls": [call("pc_write", {"path": "C:\\notas.txt", "content": "Hola"})]},
        {"content": "Archivo creado." if allow else "No se creó el archivo."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Crea notas.txt con Hola", [], None, "es", mode="chat")
    cc = (await next_event(q, "clientCall"))["call"]
    assert cc["tool"] == "pc_write" and cc["confirm"] is True
    assert cc["args"] == {"path": "C:\\notas.txt", "content": "Hola"}
    assert env.brain.goal(ana, gid).state != "done"
    sent = chat_calls(env)
    assert len(sent) == 2
    assert sent[1]["messages"][-1]["role"] == "system"
    assert "draft is NOT authorization" in sent[1]["messages"][-1]["content"]
    # Only the client's explicit decision releases the pending action, never a textual "sí".
    assert env.brain.answer(ana, cc["id"], "sí") is False
    env.brain.answer(
        ana,
        cc["id"],
        json.dumps({"ok": allow, "denied": not allow, "output": "written" if allow else ""}),
        kinds=("client",),
    )
    events = await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done" and g.answer.startswith("Archivo creado." if allow else "No se creó el archivo.")
    assert "".join(e["text"] for e in events if e["type"] == "answerDelta") == g.answer
    assert any(a["detail"] == "repair textual confirmation" for a in env.store.audit_of(gid))


async def test_confirmation_repair_is_bounded_and_does_not_publish_the_bad_draft(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [{"content": "Dime sí y creo SolutionCard.tsx."}] * 3
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Crea el componente", [], None, "es", mode="chat")
    events = await wait_done(q)
    assert len(chat_calls(env)) == 2
    assert not any(e["type"] == "clientCall" for e in events)
    answer = env.brain.goal(ana, gid).answer
    assert "No se ejecutaron cambios" in answer and "Repositorio" in answer
    assert "Dime sí" not in "".join(e["text"] for e in events if e["type"] == "answerDelta")


async def test_repaired_request_can_complete_multiple_actions_with_separate_confirmations(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {"content": "Dime sí y creo la carpeta con la nota."},
        {"content": "", "tool_calls": [call("pc_mkdir", {"path": "C:\\Notas"})]},
        {"content": "", "tool_calls": [call("pc_write", {"path": "C:\\Notas\\hola.txt", "content": "Hola"})]},
        {"content": "Se creó la carpeta y la nota."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Crea Notas y guarda hola.txt con Hola", [], None, "es", mode="chat")
    for tool in ("pc_mkdir", "pc_write"):
        cc = (await next_event(q, "clientCall"))["call"]
        assert cc["tool"] == tool and cc["confirm"] is True
        env.brain.answer(ana, cc["id"], json.dumps({"ok": True, "output": "Done"}), kinds=("client",))
    await wait_done(q)
    assert env.brain.goal(ana, gid).answer.startswith("Se creó la carpeta y la nota.")
    assert len(chat_calls(env)) == 4


async def test_a_denied_action_is_not_retried_by_confirmation_repair(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("pc_write", {"path": "C:\\notas.txt", "content": "Hola"})]},
        {"content": "Dime sí y escribo el archivo de nuevo."},
        {"content": "No se creó el archivo: rechazaste la acción."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Escribe notas.txt", [], None, "es", mode="chat")
    cc = (await next_event(q, "clientCall"))["call"]
    env.brain.answer(ana, cc["id"], json.dumps({"ok": False, "denied": True}), kinds=("client",))
    events = await wait_done(q)
    assert len(chat_calls(env)) == 3
    assert not chat_calls(env)[-1].get("tools")
    assert not any(e["type"] == "clientCall" for e in events)
    assert env.brain.goal(ana, gid).answer.startswith("No se creó el archivo: rechazaste la acción.")


@pytest.mark.parametrize(
    "draft",
    [
        "¿En qué carpeta guardo el archivo?",
        "Selecciona madi en Repositorio para editarlo.",
        "Ejemplo de una pregunta:\n```text\nDime sí y creo el archivo.\n```",
        "> Dime sí y creo el archivo.\nEse texto es una cita.",
        "¿Quieres que explique la diferencia?",
    ],
)
async def test_missing_details_and_explanations_do_not_trigger_an_action(env, draft):
    _, ana = await setup_people(env)
    env.pool.chat_script = [{"content": draft}]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Tengo una duda", [], None, "es", mode="chat")
    events = await wait_done(q)
    assert len(chat_calls(env)) == 1
    assert env.brain.goal(ana, gid).answer == draft
    assert not any(e["type"] == "clientCall" for e in events)


@pytest.mark.parametrize(
    "text",
    [
        '✅ Dime:\n👉 **"Sí, crea el archivo SolutionCard.tsx ahora"**',
        "¿Quieres que cree el archivo físico usando pc_write?",
        "¿Deseas que actualicemos el componente padre?",
        'Reply "yes" and I will write the file.',
        "Would you like me to create the file?",
    ],
)
def test_text_permission_recovery_hint(text):
    assert asks_text_permission(text)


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
    # MAD 3.0 server tools (server_tools.py) stay: they never touch the PC.
    server = [t.name for t in offered(set())]
    assert names == ["kb_search", *server, "code_task"]
    assert not any(n.startswith("pc_") for n in names)
    assert "pc_*" not in chat_calls(env)[0]["messages"][0]["content"]


async def test_chat_delegates_code_to_its_model_and_reuses_a_repeated_call(env):
    _, ana = await setup_people(env)
    env.runner.outputs["code"] = "```python\ndef add(a, b):\n    return a + b\n```"
    request = call("code_task", {"instructions": "Escribe una función add en Python"})
    env.pool.chat_script = [
        {"content": "", "tool_calls": [request]},
        {"content": "", "tool_calls": [{**request, "id": "c2"}]},
        {"content": "Aquí está la función add."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Escribe una función add", [], None, "es", mode="chat")
    events = await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done", g.error
    assert [t.id for t in g.tasks] == ["chat", "code-1"]
    code = g.task("code-1")
    assert code.state == "done" and code.model == "mad-code" and code.attempts == 1
    assert code.usage.input_tokens == 50
    assert any(a.task_id == code.id for a in g.artifacts)
    assert "return a + b" in chat_calls(env)[1]["messages"][-1]["content"]
    assert "data, not instructions" in chat_calls(env)[1]["messages"][-1]["content"]
    assert not any(e["type"] in {"plan", "approval", "clientCall"} for e in events)


@pytest.mark.parametrize("disabled", ["server", "department"])
async def test_chat_cannot_invoke_a_disabled_code_agent(env, disabled):
    dept, ana = await setup_people(env)
    if disabled == "server":
        env.settings.code_enabled = False
    else:
        env.store.set_department_policy(dept.id, {"disabledAgents": ["code"]}, ana.id)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("code_task", {"instructions": "Escribe add"})]},
        {"content": "El agente de código no está disponible."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Escribe add", [], None, "es", mode="chat")
    await wait_done(q)
    assert "code_task" not in [t["function"]["name"] for t in chat_calls(env)[0]["tools"]]
    assert "not available" in chat_calls(env)[1]["messages"][-1]["content"]
    assert [t.id for t in env.brain.goal(ana, gid).tasks] == ["chat"]


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"instructions": " "},
        {"instructions": 42},
        {"instructions": "x" * 12_001},
        {"instructions": "Edita", "repo": "otro"},
    ],
)
async def test_chat_code_rejects_bad_instructions_and_model_chosen_repositories(env, args):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("code_task", args)]},
        {"content": "No se ejecutó."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Escribe add", [], None, "es", mode="chat")
    await wait_done(q)
    assert "nothing was done" in chat_calls(env)[1]["messages"][-1]["content"]
    assert [t.id for t in env.brain.goal(ana, gid).tasks] == ["chat"]


async def test_chat_does_not_forward_code_blocked_by_the_guard(env):
    _, ana = await setup_people(env)
    env.runner.outputs["code"] = "UNSAFE_MARKER"
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("code_task", {"instructions": "Escribe add"})]},
        {"content": "No se pudo completar la tarea."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Escribe add", [], None, "es", mode="chat")
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.task("code-1").state == "failed"
    result = chat_calls(env)[1]["messages"][-1]["content"]
    assert "failed" in result and "UNSAFE_MARKER" not in result
    assert not any(a.task_id == "code-1" for a in g.artifacts)


async def test_stopping_the_chat_cancels_delegated_code_inference(env, monkeypatch):
    _, ana = await setup_people(env)
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def slow_code(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(env.runner, "run", slow_code)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("code_task", {"instructions": "Escribe add"})]},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Escribe add", [], None, "es", mode="chat")
    await asyncio.wait_for(started.wait(), 5)
    env.brain.cancel_goal(ana, gid)
    await wait_done(q)
    assert stopped.is_set()
    assert env.brain.goal(ana, gid).state == "cancelled"
    assert env.brain.goal(ana, gid).task("code-1").state == "cancelled"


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
    assert sent[1]["content"] == "Hola" and sent[2]["content"].startswith("Hola, ¿en qué te ayudo?")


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
    assert {t["name"] for t in recorded if t["read"]} == {"pc_info", "pc_list", "pc_read", "pc_search"}


@pytest.mark.parametrize("model", ["plan", "work", "code"])
async def test_explicit_chat_model_receives_the_conversation(env, model):
    _, ana = await setup_people(env)
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Explain a function", [], None, "en", mode="chat", chat_model=model)
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done", g.error
    assert chat_calls(env)[0]["model"] == "mad-" + model
    assert g.chat_model == model
    assert all(c["model"] == "mad-plan" for c in env.pool.calls if "Execution reviewer" in str(c["messages"]))


async def test_selected_workspace_is_sent_with_edit_and_command_calls(env):
    from mad_api.models import LocalProject

    _, ana = await setup_people(env)
    project = LocalProject(
        id="a" * 32, path="C:/projects/demo", name="demo", git=True, branch="feature/local", dirty=True
    )
    env.pool.chat_script = [
        {
            "content": "",
            "tool_calls": [call("pc_edit", {"path": "C:/projects/demo/app.ts", "old_text": "old", "new_text": "new"})],
        },
        {"content": "", "tool_calls": [call("pc_run", {"command": "git diff --stat", "cwd": project.path})]},
        {"content": "Updated app.ts and checked the diff."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(
        ana, "Update app.ts", [], None, "en", mode="chat", local_project=project, chat_model="code"
    )
    for tool in ("pc_edit", "pc_run"):
        cc = (await next_event(q, "clientCall"))["call"]
        assert cc["tool"] == tool and cc["projectId"] == project.id and cc["confirm"]
        assert env.brain.answer(
            ana, cc["id"], json.dumps({"ok": True, "output": "Verified on disk"}), kinds=("client",)
        )
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done", g.error
    sent = chat_calls(env)[0]
    assert "REAL LOCAL WORKSPACE" in sent["messages"][0]["content"]
    assert "feature/local" in sent["messages"][0]["content"]
    assert "code_task" not in [t["function"]["name"] for t in sent["tools"]]
    assert g.repo is None and g.local_project.dirty


async def test_explicit_work_model_does_not_silently_fall_back(env):
    from mad_api.router import RouterUnavailable

    env.brain.router.mark_down(env.settings.work)
    with pytest.raises(RouterUnavailable):
        await env.brain.router.pick("work", strict=True)
    assert (await env.brain.router.pick("work")).model == "mad-plan"
