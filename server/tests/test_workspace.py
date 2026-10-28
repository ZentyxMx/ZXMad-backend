"""MAD 3.0 Bloque D: notes and tasks API, Document Engine (real files, reopened), cron and the
Automation Engine (durable, claimed once, webhooks with their own secret)."""

import hashlib
import io
import time
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient

from mad_api import cron
from mad_api.config import Endpoint, Settings
from mad_api.document_engine import RENDERERS, DocumentError, DocumentSpec, validate
from mad_api.main import build_services, create_app

from .conftest import POOL, FakeRunner, Pool, wait_done
from .test_brain import setup_people
from .test_chat_mode import call, chat_calls

SPEC = {
    "title": "Informe de bloqueos — Atlas",
    "subtitle": "Sprint 24",
    "sections": [
        {"heading": "Resumen", "text": ["Seis tickets están bloqueados."], "bullets": ["Mover al sprint 25"]},
        {
            "heading": "Tickets",
            "table": {"columns": ["Clave", "Estado"], "rows": [["PORTAL-212", "Bloqueado"], ["PORTAL-219", None]]},
        },
    ],
}


@pytest.fixture
def ws(tmp_path):
    pool = Pool()
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'ws.db'}",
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
        yield c, svc, {"ana": {"Authorization": f"Bearer {ana}"}, "eva": {"Authorization": f"Bearer {eva}"}}


def test_notes_keep_the_original_and_belong_to_their_owner(ws):
    c, _, h = ws
    note = c.post(
        "/v1/notes", json={"title": "Comité", "body": "Texto dictado", "tags": ["voz"]}, headers=h["ana"]
    ).json()
    edited = c.patch(f"/v1/notes/{note['id']}", json={"body": "Texto corregido"}, headers=h["ana"]).json()
    assert (edited["body"], edited["original"], edited["edited"]) == ("Texto corregido", "Texto dictado", True)
    assert [n["id"] for n in c.get("/v1/notes?q=corregido", headers=h["ana"]).json()] == [note["id"]]
    assert c.get("/v1/notes", headers=h["eva"]).json() == []
    assert c.patch(f"/v1/notes/{note['id']}", json={"body": "x"}, headers=h["eva"]).status_code == 404
    assert c.delete(f"/v1/notes/{note['id']}", headers=h["eva"]).status_code == 404
    assert c.delete(f"/v1/notes/{note['id']}", headers=h["ana"]).status_code == 204


def test_tasks_list_open_first_by_due_and_close(ws):
    c, _, h = ws
    late = c.post("/v1/tasks", json={"title": "Presupuesto", "due": "2026-11-30"}, headers=h["ana"]).json()
    soon = c.post(
        "/v1/tasks", json={"title": "Contrato", "due": "2026-10-30", "priority": "high"}, headers=h["ana"]
    ).json()
    assert [t["title"] for t in c.get("/v1/tasks", headers=h["ana"]).json()] == ["Contrato", "Presupuesto"]
    c.patch(f"/v1/tasks/{soon['id']}", json={"status": "done"}, headers=h["ana"])
    assert [t["id"] for t in c.get("/v1/tasks", headers=h["ana"]).json()] == [late["id"]]
    assert len(c.get("/v1/tasks?status=all", headers=h["ana"]).json()) == 2
    assert c.post("/v1/tasks", json={"title": "x", "due": "viernes"}, headers=h["ana"]).status_code == 422
    assert c.get("/v1/tasks", headers=h["eva"]).json() == []


@pytest.mark.parametrize("fmt", list(RENDERERS))
def test_every_format_renders_and_opens_again(fmt):
    spec = DocumentSpec(**SPEC, format=fmt)
    data = RENDERERS[fmt](spec)
    check = validate(data, fmt, spec.title)
    assert check and (b"PORTAL-212" in data or fmt in ("docx", "xlsx", "pptx", "pdf"))


def test_a_broken_file_is_never_accepted():
    with pytest.raises(DocumentError):
        validate(b"not a zip", "docx", "x")
    with pytest.raises(DocumentError):
        validate(b"%PDF-1.4 broken", "pdf", "x")
    with pytest.raises(DocumentError):
        RENDERERS["csv"](DocumentSpec(title="t", format="csv", sections=[{"heading": "h", "text": ["sin tabla"]}]))


def test_documents_are_versioned_downloadable_and_private(ws):
    c, _, h = ws
    doc = c.post("/v1/documents/generate", json={**SPEC, "format": "docx"}, headers=h["ana"]).json()
    v1 = doc["versions"][0]
    assert (doc["currentVersion"], v1["check"]["tables"]) == (1, 1)
    got = c.get(v1["url"], headers=h["ana"])
    assert got.status_code == 200 and hashlib.sha256(got.content).hexdigest() == v1["sha256"]
    from docx import Document

    assert Document(io.BytesIO(got.content)).paragraphs[0].text == SPEC["title"]
    v2 = c.post(
        "/v1/documents/generate", json={**SPEC, "format": "docx", "documentId": doc["id"]}, headers=h["ana"]
    ).json()
    assert [v["version"] for v in v2["versions"]] == [1, 2]
    other_format = c.post(
        "/v1/documents/generate", json={**SPEC, "format": "pdf", "documentId": doc["id"]}, headers=h["ana"]
    )
    assert other_format.status_code == 422
    assert c.get(v1["url"], headers=h["eva"]).status_code == 404
    assert (
        c.post(
            "/v1/documents/generate", json={**SPEC, "format": "pdf", "documentId": doc["id"]}, headers=h["eva"]
        ).status_code
        == 404
    )
    assert c.get("/v1/documents", headers=h["eva"]).json() == []


async def test_the_chat_generates_a_real_document_with_a_receipt(env):
    _, ana = await setup_people(env, docs=False)
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("documents_generate", {**SPEC, "format": "xlsx"})]},
        {"content": "Listo, generé el reporte."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(ana, "Genera un reporte en Excel de los bloqueos", [], None, "es", mode="chat")
    await wait_done(q)
    g = env.brain.goal(ana, gid)
    assert g.state == "done", g.error
    assert "Documento generado: Informe de bloqueos — Atlas (XLSX, v1)" in g.answer
    result = next(m for m in chat_calls(env)[1]["messages"] if m["role"] == "tool")["content"]
    assert '"sheets": 2' in result


def test_cron_next_runs():
    at = datetime(2026, 10, 28, 10, 7, tzinfo=UTC)  # a Wednesday
    assert cron.next_after("*/15 * * * *", at) == datetime(2026, 10, 28, 10, 15, tzinfo=UTC)
    # 09:00 on weekdays in Mexico City (UTC-6) is 15:00 UTC; Wednesday 10:07 UTC is 04:07 local.
    assert cron.next_after("0 9 * * mon-fri", at, "America/Mexico_City") == datetime(2026, 10, 28, 15, 0, tzinfo=UTC)
    assert cron.next_after("30 8 * * 7", at) == datetime(2026, 11, 1, 8, 30, tzinfo=UTC)  # Sunday as 7
    assert cron.next_after("0 0 1 jan *", at) == datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    # Both day fields restricted: either matches (the 1st, or a Friday).
    assert cron.next_after("0 12 1 * fri", at) == datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
    for bad in ("* * *", "61 * * * *", "0 0 30 feb *", "*/0 * * * *", "5-1 * * * *", "0 0 * * funday"):
        with pytest.raises(cron.CronError):
            cron.next_after(bad, at)


def test_automations_run_once_per_due_time_and_keep_history(ws):
    c, svc, h = ws
    created = c.post(
        "/v1/automations",
        json={"name": "Resumen", "instruction": "¿Qué es una API REST?", "kind": "interval", "intervalS": 3600},
        headers=h["ana"],
    ).json()
    assert created["status"] == "active" and created["nextRunAt"] and created["webhookToken"] is None
    due = created["nextRunAt"]
    started = c.portal.call(svc.automations.tick, due + 1)
    again = c.portal.call(svc.automations.tick, due + 1)
    assert len(started) == 1 and again == []  # claimed once
    after = c.get(f"/v1/automations/{created['id']}", headers=h["ana"]).json()
    assert after["nextRunAt"] == due + 1 + 3_600_000 and after["lastGoalId"] == started[0]
    deadline = time.monotonic() + 10
    while c.get(f"/v1/goals/{started[0]}", headers=h["ana"]).json()["state"] not in ("done", "failed"):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    goal = c.get(f"/v1/goals/{started[0]}", headers=h["ana"]).json()
    assert goal["state"] == "done" and goal["origin"] == "automation"
    runs = c.get(f"/v1/automations/{created['id']}/runs", headers=h["ana"]).json()
    assert [(r["trigger"], r["status"]) for r in runs] == [("schedule", "done")]
    # Paused: the scheduler skips it; manual runs still work.
    c.post(f"/v1/automations/{created['id']}/pause", headers=h["ana"])
    assert c.portal.call(svc.automations.tick, due + 10_000_000) == []
    assert c.post(f"/v1/automations/{created['id']}/run", headers=h["ana"]).status_code == 202
    # Someone else's automation does not exist for them.
    for path in ("", "/runs"):
        assert c.get(f"/v1/automations/{created['id']}{path}", headers=h["eva"]).status_code == 404
    assert c.post(f"/v1/automations/{created['id']}/run", headers=h["eva"]).status_code == 404


def test_webhooks_need_their_own_secret(ws):
    c, _, h = ws
    hook = c.post(
        "/v1/automations",
        json={"name": "Nuevo ticket", "instruction": "¿Qué es MCP?", "kind": "webhook"},
        headers=h["ana"],
    ).json()
    token = hook["webhookToken"]
    assert token.startswith("mwh_") and hook["nextRunAt"] is None
    assert c.post(hook["webhookUrl"], headers={"X-MAD-Webhook-Token": "mwh_wrong"}).status_code == 404
    assert c.post(hook["webhookUrl"]).status_code == 404
    ok = c.post(hook["webhookUrl"], headers={"X-MAD-Webhook-Token": token})
    assert ok.status_code == 202 and ok.json()["goalId"].startswith("g-")
    assert "webhookToken" not in c.get(f"/v1/automations/{hook['id']}", headers=h["ana"]).json()


def test_automation_definitions_are_validated(ws):
    c, _, h = ws
    base = {"name": "x", "instruction": "y"}
    for bad in (
        {"kind": "cron"},
        {"kind": "cron", "cron": "0 0 30 feb *"},
        {"kind": "interval", "intervalS": 5},
        {"kind": "cron", "cron": "0 9 * * *", "timezone": "Mars/Base"},
        {"kind": "manual", "ownerId": "e-1"},
    ):
        assert c.post("/v1/automations", json={**base, **bad}, headers=h["ana"]).status_code == 422, bad
    weekly = c.post(
        "/v1/automations",
        json={**base, "kind": "cron", "cron": "0 9 * * mon", "timezone": "America/Mexico_City"},
        headers=h["ana"],
    ).json()
    assert datetime.fromtimestamp(weekly["nextRunAt"] / 1000, UTC).hour == 15
