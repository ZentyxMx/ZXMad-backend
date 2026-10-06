import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient

from mad_api.config import Endpoint, Settings
from mad_api.main import build_services, create_app

from .conftest import POOL, FakeRunner, Pool


@pytest.fixture
def client(tmp_path):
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
        _, luis = svc.store.create_employee(dept.id, "Luis")
        other = svc.store.create_department("RRHH")
        _, eva = svc.store.create_employee(other.id, "Eva")
        yield c, {"ana": ana, "luis": luis, "eva": eva}


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_auth_is_required(client):
    c, _ = client
    assert c.get("/healthz").status_code == 200
    assert c.get("/v1/goals").status_code == 401
    assert c.get("/v1/goals", headers=auth("mad_nope")).status_code == 401


def test_documents_search_and_department_isolation(client):
    c, t = client
    r = c.post(
        "/v1/kb/documents",
        headers=auth(t["ana"]),
        json={"name": "aprobaciones.md", "text": "# Aprobaciones\nMADI aprueba permisos con Permitir o Denegar.\n"},
    )
    assert r.status_code == 200 and r.json()["chunks"] == 1
    hits = c.post("/v1/kb/search", headers=auth(t["luis"]), json={"query": "aprobar permisos"}).json()
    assert hits[0]["chunk"]["source"] == "aprobaciones.md"
    assert c.post("/v1/kb/search", headers=auth(t["eva"]), json={"query": "aprobar permisos"}).json() == []
    kb = c.get("/v1/kb", headers=auth(t["ana"])).json()
    assert kb[0]["files"] == 1 and kb[0]["name"] == "Ventas"
    doc_id = c.get("/v1/kb/documents", headers=auth(t["ana"])).json()[0]["id"]
    assert c.delete(f"/v1/kb/documents/{doc_id}", headers=auth(t["eva"])).status_code == 404
    assert c.delete(f"/v1/kb/documents/{doc_id}", headers=auth(t["ana"])).status_code == 200


def wait_state(c, headers, gid, states, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        goal = c.get(f"/v1/goals/{gid}", headers=headers).json()
        if goal["state"] in states:
            return goal
        time.sleep(0.05)
    raise AssertionError(f"goal stuck in {goal['state']}")


def test_goal_flow_over_http_and_sse(client):
    c, t = client
    h = auth(t["ana"])
    c.post(
        "/v1/kb/documents",
        headers=h,
        json={"name": "aprobaciones.md", "text": "# Aprobaciones\nMADI aprueba permisos con Permitir o Denegar.\n"},
    )
    # Advisor level stops at the proposed plan, so the stream is open before the goal runs.
    gid = c.post("/v1/goals", headers=h, json={"text": "¿Cómo aprueba permisos MADI?", "autonomy": "advisor"}).json()[
        "id"
    ]
    wait_state(c, h, gid, {"proposed"})
    events: list[dict] = []

    def listen() -> None:
        with c.stream("GET", f"/v1/events?goal={gid}", headers=h) as s:
            for line in s.iter_lines():
                if line.startswith("data: "):
                    events.append(json.loads(line[6:]))

    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    time.sleep(0.3)
    assert c.post(f"/v1/goals/{gid}/execute", headers=h).status_code == 200
    listener.join(timeout=15)
    assert not listener.is_alive()
    assert events[-1]["type"] == "done" and events[-1]["state"] == "done"
    assert any(e["type"] == "answerDelta" for e in events)
    goal = c.get(f"/v1/goals/{gid}", headers=auth(t["ana"])).json()
    assert goal["state"] == "done" and "[S1]" in goal["answer"]
    assert "ownerId" not in goal and "departmentId" not in goal
    assert c.get(f"/v1/goals/{gid}", headers=auth(t["luis"])).status_code == 404
    assert [g["id"] for g in c.get("/v1/goals", headers=auth(t["ana"])).json()] == [gid]
    assert c.get(f"/v1/goals/{gid}/audit", headers=auth(t["ana"])).json()
    art = goal["artifacts"][-1]["id"]
    assert "[S1]" in c.get(f"/v1/goals/{gid}/artifacts/{art}", headers=auth(t["ana"])).json()["text"]
    assert c.post(f"/v1/goals/{gid}/execute", headers=auth(t["ana"])).status_code == 409
    assert c.delete(f"/v1/goals/{gid}", headers=auth(t["ana"])).status_code == 200


def test_validation(client):
    c, t = client
    assert c.post("/v1/goals", headers=auth(t["ana"]), json={"text": "   "}).status_code == 422
    assert c.post("/v1/kb/search", headers=auth(t["ana"]), json={"query": ""}).status_code == 422
