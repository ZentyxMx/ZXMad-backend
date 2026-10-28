"""MAD 3.0 Bloque E: Credential Vault, Integration Hub and the Jira Cloud connector. Jira here is an
explicit simulation (FakeJira) of its documented REST v3 shapes; validation against a real Jira
site with authorized test credentials is still pending."""

import asyncio
import base64
import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient
from sqlalchemy import select

from mad_api.config import Endpoint, Settings
from mad_api.integrations import CredentialVault, IntegrationError, IntegrationManager, JiraClient, check_site
from mad_api.main import build_services, create_app
from mad_api.store import IntegrationCredentialRow

from .conftest import POOL, FakeRunner, Pool
from .test_brain import setup_people
from .test_chat_mode import call, chat_calls

KEY = base64.urlsafe_b64encode(os.urandom(32)).decode()
SITE = "https://zentyx.atlassian.net"
TOKEN = "ATATT-secret-token-123456"


class FakeJira:
    """Jira Cloud REST v3 as documented: /myself, /search/jql (nextPageToken, isLast), /issue."""

    def __init__(self, issues: int = 3, page: int = 2):
        self.issues = [
            {
                "key": f"ATLAS-{i}",
                "fields": {
                    "summary": f"Ticket {i}",
                    "status": {"name": "Blocked" if i % 2 else "In Progress"},
                    "labels": [],
                },
            }
            for i in range(1, issues + 1)
        ]
        self.page = page
        self.created: list[dict] = []
        self.throttle = 0
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(f"{request.method} {request.url.path}")
        auth = request.headers.get("Authorization", "")
        if base64.b64decode(auth.removeprefix("Basic ")).decode() != f"ana@zentyx.com:{TOKEN}":
            return httpx.Response(401, json={"errorMessages": ["Unauthorized"]})
        if self.throttle:
            self.throttle -= 1
            return httpx.Response(429, headers={"Retry-After": "0"})
        path = request.url.path
        if path == "/rest/api/3/myself":
            return httpx.Response(200, json={"accountId": "acc-1", "displayName": "Ana Pérez"})
        if path == "/rest/api/3/search/jql":
            jql = request.url.params["jql"]
            pool = self.issues
            if "labels =" in jql:
                label = jql.split('labels = "')[1].rstrip('"')
                pool = [i for i in self.issues if label in i["fields"]["labels"]]
            start = int(request.url.params.get("nextPageToken", "0"))
            chunk = pool[start : start + self.page]
            more = start + self.page < len(pool)
            body = {"issues": chunk, "isLast": not more}
            if more:
                body["nextPageToken"] = str(start + self.page)
            return httpx.Response(200, json=body)
        if path == "/rest/api/3/issue" and request.method == "POST":
            fields = json.loads(request.content)["fields"]
            key = f"{fields['project']['key']}-{100 + len(self.created)}"
            self.created.append(fields)
            self.issues.append({"key": key, "fields": {"summary": fields["summary"], "labels": fields["labels"]}})
            return httpx.Response(201, json={"id": "1", "key": key})
        return httpx.Response(404, json={"errorMessages": ["not found"]})


def test_vault_binds_secrets_to_their_integration_and_key():
    vault = CredentialVault(KEY)
    nonce, ct, key_id = vault.seal({"token": TOKEN}, "in-1")
    assert TOKEN not in ct and vault.open(nonce, ct, key_id, "in-1") == {"token": TOKEN}
    with pytest.raises(IntegrationError):
        vault.open(nonce, ct, key_id, "in-2")  # copied to another integration: does not decrypt
    with pytest.raises(IntegrationError):
        CredentialVault(base64.urlsafe_b64encode(os.urandom(32)).decode()).open(nonce, ct, key_id, "in-1")
    with pytest.raises(IntegrationError) as e:
        CredentialVault(None).seal({"token": "x"}, "in-1")
    assert e.value.code == "unavailable"
    with pytest.raises(ValueError):
        CredentialVault(base64.urlsafe_b64encode(b"short").decode())


def test_connectors_only_reach_allowed_https_sites():
    assert check_site("https://zentyx.atlassian.net/", frozenset()) == SITE
    assert check_site("https://jira.zentyx.local", frozenset({"jira.zentyx.local"})) == "https://jira.zentyx.local"
    for bad in (
        "http://zentyx.atlassian.net",
        "https://evil.com",
        "https://atlassian.net.evil.com",
        "https://user:pw@zentyx.atlassian.net",
        "https://zentyx.atlassian.net:8443",
        "https://169.254.169.254",
    ):
        with pytest.raises(IntegrationError):
            check_site(bad, frozenset())


async def test_search_follows_pages_retries_rate_limits_and_stops_on_a_repeated_token():
    jira = FakeJira(issues=5, page=2)
    jira.throttle = 1
    client = JiraClient(httpx.AsyncClient(transport=httpx.MockTransport(jira.handler)), SITE, "ana@zentyx.com", TOKEN)
    got = await client.search("project = ATLAS", 10)
    assert [i["key"] for i in got["issues"]] == [f"ATLAS-{i}" for i in range(1, 6)]
    assert got["issues"][0]["url"] == f"{SITE}/browse/ATLAS-1" and got["complete"]

    def looping(request):
        return httpx.Response(200, json={"issues": [{"key": "X-1", "fields": {}}], "nextPageToken": "same"})

    stuck = JiraClient(httpx.AsyncClient(transport=httpx.MockTransport(looping)), SITE, "a", "b")
    assert len((await stuck.search("x", 100))["issues"]) == 2  # the token repeated: stopped


async def test_creating_an_issue_is_reconciled_never_duplicated():
    jira = FakeJira(issues=0)
    client = JiraClient(httpx.AsyncClient(transport=httpx.MockTransport(jira.handler)), SITE, "ana@zentyx.com", TOKEN)
    first = await client.create_issue("ATLAS", "Revisar bloqueos", "Detalle", "Task", ["mad"], "k" * 64)
    again = await client.create_issue("ATLAS", "Revisar bloqueos", "Detalle", "Task", ["mad"], "k" * 64)
    assert first["created"] and not again["created"] and again["reconciled"]
    assert again["issue"]["key"] == first["issue"]["key"] and len(jira.created) == 1
    assert jira.created[0]["description"]["type"] == "doc"  # Atlassian Document Format


@pytest.fixture
def hub(tmp_path):
    pool = Pool()
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'hub.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
        secrets_key=KEY,
    )
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(pool.handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    jira = FakeJira()
    svc.integrations.http = httpx.AsyncClient(transport=httpx.MockTransport(jira.handler))
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        _, ana = svc.store.create_employee(dept.id, "Ana")
        other = svc.store.create_department("RRHH")
        _, eva = svc.store.create_employee(other.id, "Eva")
        yield c, svc, jira, {"ana": {"Authorization": f"Bearer {ana}"}, "eva": {"Authorization": f"Bearer {eva}"}}


def test_connecting_jira_verifies_and_stores_the_secret_encrypted(hub):
    c, svc, jira, h = hub
    listed = {i["provider"]: i for i in c.get("/v1/integrations", headers=h["ana"]).json()}
    assert listed["jira"]["available"] and not listed["jira"]["connected"] and not listed["outlook"]["available"]
    wrong = c.post(
        "/v1/integrations/jira/connect",
        json={"site": SITE, "email": "ana@zentyx.com", "apiToken": "wrong-token"},
        headers=h["ana"],
    )
    assert wrong.status_code == 422 and not c.get("/v1/integrations", headers=h["ana"]).json()[0]["connected"]
    evil = c.post(
        "/v1/integrations/jira/connect",
        json={"site": "https://evil.com", "email": "a@b.c", "apiToken": TOKEN},
        headers=h["ana"],
    )
    assert evil.status_code == 422 and "GET /rest/api/3/myself" in jira.calls  # evil.com never called
    ok = c.post(
        "/v1/integrations/jira/connect",
        json={"site": SITE, "email": "ana@zentyx.com", "apiToken": TOKEN},
        headers=h["ana"],
    )
    assert ok.status_code == 200 and ok.json()["connected"] and ok.json()["account"] == "Ana Pérez"
    assert TOKEN not in ok.text
    with svc.store.session() as s:
        stored = s.scalars(select(IntegrationCredentialRow)).one()
    assert TOKEN not in stored.ciphertext
    assert c.get("/v1/integrations/jira/health", headers=h["ana"]).json()["status"] == "connected"
    tools = {t["name"]: t["available"] for t in c.get("/v1/tools", headers=h["ana"]).json()["tools"]}
    assert tools["jira_search"] and tools["jira_create_issue"]
    # Another employee: nothing connected, the tools stay unavailable.
    assert not c.get("/v1/integrations", headers=h["eva"]).json()[0]["connected"]
    assert not {t["name"]: t["available"] for t in c.get("/v1/tools", headers=h["eva"]).json()["tools"]}["jira_search"]
    assert c.get("/v1/integrations/jira/health", headers=h["eva"]).json()["status"] == "not_connected"
    assert c.post("/v1/integrations/outlook/connect", headers=h["ana"]).status_code == 501
    assert c.delete("/v1/integrations/jira", headers=h["ana"]).status_code == 204
    assert not c.get("/v1/integrations", headers=h["ana"]).json()[0]["connected"]


async def test_the_chat_searches_jira_and_creates_an_issue_only_after_approval(env, tmp_path):
    _, ana = await setup_people(env, docs=False)
    jira = FakeJira()
    manager = IntegrationManager(
        env.store, CredentialVault(KEY), httpx.AsyncClient(transport=httpx.MockTransport(jira.handler))
    )
    env.brain.integrations = manager
    await manager.connect_jira(ana.id, ana.department_id, SITE, "ana@zentyx.com", TOKEN)
    create = {"project": "ATLAS", "summary": "Desbloquear pagos", "description": "Seis tickets bloqueados."}
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("jira_search", {"jql": "project = ATLAS AND status = Blocked"}, "c1")]},
        {"content": "", "tool_calls": [call("jira_create_issue", create, "c2")]},
        {"content": "Busqué los tickets y propuse crear uno."},
    ]
    q = env.brain.bus.subscribe(ana.id)
    gid = await env.brain.submit(
        ana, "Busca los bloqueos de Atlas en Jira y crea un ticket", [], None, "es", mode="chat"
    )
    async with asyncio.timeout(10):
        while True:
            ev = await q.get()
            if ev["type"] == "approval":
                card = ev["approval"]
                assert (card["kind"], card["server"], card["tool"], card["actionClass"]) == (
                    "tool",
                    "mad",
                    "jira_create_issue",
                    "EXTERNAL_SIDE_EFFECT",
                )
                assert card["actionHash"] and "ATLAS" in card["arguments"]
                assert jira.created == []  # nothing created while it waits
                env.brain.answer(ana, ev["approval"]["id"], True)
            if ev["type"] == "done":
                break
    g = env.brain.goal(ana, gid)
    assert g.state == "done", g.error
    results = [m["content"] for m in chat_calls(env)[-1]["messages"] if m["role"] == "tool"]
    assert '"ATLAS-1"' in results[0] and '"created": true' in results[1]
    assert len(jira.created) == 1 and jira.created[0]["summary"] == "Desbloquear pagos"

    # Denied: nothing is created.
    env.pool.calls.clear()
    env.pool.chat_script = [
        {"content": "", "tool_calls": [call("jira_create_issue", {**create, "summary": "Otro"}, "c3")]},
        {"content": "No se creó."},
    ]
    gid = await env.brain.submit(ana, "Crea otro ticket en Jira", [], None, "es", mode="chat")
    async with asyncio.timeout(10):
        while True:
            ev = await q.get()
            if ev["type"] == "approval":
                env.brain.answer(ana, ev["approval"]["id"], False)
            if ev["type"] == "done":
                break
    denied = [m["content"] for m in chat_calls(env)[-1]["messages"] if m["role"] == "tool"]
    assert '"not_approved"' in denied[0] and len(jira.created) == 1
