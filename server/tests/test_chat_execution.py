import json

import pytest

from mad_api.chat_execution import execution_receipts, execution_summary
from mad_api.chat_mode import PC_TOOLS, check_args

from .conftest import wait_done
from .test_brain import setup_people
from .test_chat_mode import call, chat_calls, next_event


async def test_false_success_is_repaired_into_a_real_edit(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {"content": "Listo. El archivo notas.md ha sido actualizado exitosamente."},
        {
            "content": "",
            "tool_calls": [call("pc_edit", {"path": "C:\\notas.md", "old_text": "viejo", "new_text": "nuevo"})],
        },
        {"content": "Se guardó la nota."},
    ]
    env.pool.execution_reviews = [{"status": "needs_action", "reason": "No edit was executed"}, {"status": "ok"}]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Actualiza notas.md", [], None, "es", mode="chat")
    cc = (await next_event(q, "clientCall"))["call"]
    assert cc["tool"] == "pc_edit" and cc["confirm"] is True
    env.brain.answer(
        ana,
        cc["id"],
        json.dumps({"ok": True, "output": "Edited C:\\notas.md; verified by readback"}),
        kinds=("client",),
    )
    events = await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done"
    assert "Acción confirmada por MADI" in g.answer and "C:\\notas.md" in g.answer
    assert "actualizado exitosamente" not in "".join(e["text"] for e in events if e["type"] == "answerDelta")
    facts = execution_receipts(env.store, g)
    assert facts["clientCalls"][0]["outcome"] == "ok"
    assert "viejo" not in json.dumps(facts) and "nuevo" not in json.dumps(facts)


async def test_repeated_fabrications_fall_back_to_the_execution_record(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [{"content": "Actualicé content.ts. Recarga tu navegador."}] * 2
    env.pool.execution_reviews = [{"status": "unsupported", "reason": "No write"}] * 2
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Aplica el cambio para verlo", [], None, "es", mode="chat")
    await wait_done(q)
    answer = env.brain.goal(ana, gid).answer
    assert "No hay escrituras de archivos confirmadas" in answer
    assert "Recarga" not in answer and len(chat_calls(env)) == 2


async def test_failed_edit_cannot_be_reported_as_saved_or_retried(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("pc_edit", {"path": "C:\\notas.md", "old_text": "a", "new_text": "b"})]},
        {"content": "Archivo actualizado."},
        {"content": "El archivo cambió mientras esperaba aprobación; no se aplicó esta edición."},
    ]
    env.pool.execution_reviews = [{"status": "unsupported", "reason": "The edit failed"}, {"status": "ok"}]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Cambia a por b", [], None, "es", mode="chat")
    cc = (await next_event(q, "clientCall"))["call"]
    env.brain.answer(
        ana, cc["id"], json.dumps({"ok": False, "output": "file changed while awaiting approval"}), kinds=("client",)
    )
    events = await wait_done(q)
    assert not chat_calls(env)[-1].get("tools")
    assert not any(e["type"] == "clientCall" for e in events)
    assert "Acción no completada" in env.brain.goal(ana, gid).answer


async def test_invalid_execution_review_never_publishes_a_success_claim(env):
    _, ana = await setup_people(env)
    env.pool.chat_script = [{"content": "Ya escribí todo."}]
    env.pool.execution_reviews = [{"status": "maybe"}]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Guarda la nota", [], None, "es", mode="chat")
    await wait_done(q)
    assert "No pude verificar" in env.brain.goal(ana, gid).answer
    assert "Ya escribí" not in env.brain.goal(ana, gid).answer


async def test_history_labels_legacy_success_without_actions_and_is_owner_scoped(env):
    _, ana = await setup_people(env)
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "hola", [], None, "es", mode="chat")
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    g.answer = "Listo, actualicé content.ts"  # A legacy model-only success claim.
    env.store.save_goal(g)
    other, _ = env.store.create_employee(g.department_id, "Other")
    env.store.open_pending(
        "cc-other",
        gid,
        other.id,
        None,
        "client",
        {"tool": "pc_write", "args": {"path": "private.txt"}},
        9999999999999,
        "",
    )
    facts = execution_receipts(env.store, g)
    assert facts["clientCalls"] == []
    await env.brain.submit(ana, "No veo el cambio", [], None, "es", follow_up=gid, mode="chat")
    await wait_done(q)
    historical = chat_calls(env)[-1]["messages"][2]["content"]
    assert "Execution receipts" in historical and '"clientCalls": []' in historical
    assert "private.txt" not in historical


def test_code_summary_distinguishes_branch_from_local_files():
    facts = {"clientCalls": [], "codeTasks": [{"commit": "a" * 40, "branch": "mad/g/code-1", "pushed": True}]}
    summary = execution_summary(facts, "es")
    assert "rama aislada" in summary and "no modifica tu carpeta" in summary and "falta integrarla" in summary


@pytest.mark.parametrize("offset", [0, -1, "401", True, 1.5])
def test_pc_read_rejects_offsets_that_would_silently_repeat_page_one(offset):
    assert check_args(PC_TOOLS["pc_read"], {"path": "C:\\x", "offset": offset})


def test_exact_edit_supports_deleting_text():
    assert check_args(PC_TOOLS["pc_edit"], {"path": "C:\\x", "old_text": "remove", "new_text": ""}) is None
