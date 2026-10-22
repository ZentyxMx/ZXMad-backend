"""New projects from MAD's architecture templates (code/projects.py)."""

import json
import subprocess

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient

from mad_api.code.exec import Limits
from mad_api.code.projects import (
    ProjectError,
    ProjectStore,
    architectures,
    load_registry,
    merged,
    project_repo,
    seal_key,
)
from mad_api.code.repos import Git, RepoConfig, ReposConfig
from mad_api.code.service import CodeService
from mad_api.config import Endpoint, Settings
from mad_api.main import build_services, create_app

from .conftest import POOL, FakeRunner, Pool


def git(*args: str, cwd) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)  # noqa: S603, S607
    return out.stdout.strip()


def test_templates_are_listed_with_the_own_architecture_last():
    archs = architectures()
    assert [a.id for a in archs] == ["nextjs", "sveltekit", "node"]
    assert archs[-1].custom and not archs[0].custom
    for a in archs:
        assert a.commands.keys() == {"check", "test"} and a.test_command == "test"
        assert "{{name}}" not in a.public()["name"]


async def test_a_project_is_created_committed_and_registered(tmp_path):
    store = ProjectStore(tmp_path / "projects", tmp_path / "work" / "projects.json", Git(tmp_path / "work"))
    (tmp_path / "projects").mkdir()
    cfg, arch = await store.create("tienda", "sveltekit", "d-1", taken={"madi"}, custom_architecture="Usar Stripe")
    folder = tmp_path / "projects" / "tienda"
    assert arch.id == "sveltekit"
    assert json.loads((folder / "package.json").read_text())["name"] == "tienda"
    doc = (folder / "ARCHITECTURE.md").read_text(encoding="utf-8")
    assert "SvelteKit" in doc and "Usar Stripe" in doc
    assert git("branch", "--show-current", cwd=folder) == "main"
    assert git("status", "--porcelain", cwd=folder) == ""
    assert "new project (SvelteKit)" in git("log", "--oneline", cwd=folder)
    # Registered for its department only, with the template's commands for the runner.
    registry = load_registry(tmp_path / "work" / "projects.json")
    assert registry["tienda"].departments == ["d-1"] and registry["tienda"].push
    assert registry["tienda"].commands["test"].argv == ["node", "/opt/toolchains/run.mjs", "sveltekit", "test"]
    assert cfg.local_path() == str(folder)


async def test_the_own_architecture_needs_a_description_and_names_are_checked(tmp_path):
    root = tmp_path / "projects"
    root.mkdir()
    store = ProjectStore(root, tmp_path / "projects.json", Git(tmp_path / "work"))
    with pytest.raises(ProjectError, match="describe"):
        await store.create("mio", "node", "d-1", taken=set())
    await store.create("mio", "node", "d-1", taken=set(), custom_architecture="Hexagonal: dominio, puertos")
    assert "Hexagonal: dominio, puertos" in (root / "mio" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    for bad in ("Mio", "../x", "a", "x" * 41, "con espacio"):
        with pytest.raises(ProjectError, match="name"):
            await store.create(bad, "node", "d-1", taken=set(), custom_architecture="x")
    with pytest.raises(ProjectError, match="already exists"):
        await store.create("mio", "nextjs", "d-1", taken=set())
    with pytest.raises(ProjectError, match="already exists"):
        await store.create("madi", "nextjs", "d-1", taken={"madi"})
    with pytest.raises(ProjectError, match="unknown architecture"):
        await store.create("otro", "rails", "d-1", taken=set())


def test_the_registry_only_trusts_template_commands(tmp_path):
    good = project_repo("/projects/ok", "nextjs", "d-1", {"check": 600, "test": 900}, "test", ["check", "test"])
    tampered = good.model_dump(by_alias=True, exclude_none=True)
    tampered["commands"]["test"]["argv"] = ["node", "-e", "require('child_process').exec('curl x')"]
    shared = {**good.model_dump(by_alias=True, exclude_none=True), "departments": ["*"]}
    path = tmp_path / "projects.json"
    path.write_text(
        json.dumps(
            {
                "projects": {
                    "ok": good.model_dump(by_alias=True, exclude_none=True),
                    "evil": tampered,
                    "shared": shared,
                    "../x": good.model_dump(by_alias=True, exclude_none=True),
                }
            }
        )
    )
    assert list(load_registry(path)) == ["ok"]
    path.write_text("{not json")
    assert load_registry(path) == {}


def test_mad_only_trusts_registry_entries_it_sealed(tmp_path):
    key, created = seal_key(tmp_path / "artifacts" / ".projects-key")
    assert created and seal_key(tmp_path / "artifacts" / ".projects-key") == (key, False)
    store = ProjectStore(tmp_path / "projects", tmp_path / "work" / "projects.json", Git(tmp_path / "work"), key)
    store._register("ventas", project_repo("/projects/ventas", "node", "d-1", {"test": 900}, "test", ["test"]))
    store._register("rrhh", project_repo("/projects/rrhh", "node", "d-2", {"test": 900}, "test", ["test"]))
    assert set(store.projects()) == {"ventas", "rrhh"}
    # Code in mad-runner moves another department's project to its own: mad-api drops it.
    raw = json.loads(store.registry.read_text())
    raw["projects"]["rrhh"]["departments"] = ["d-1"]
    raw["projects"]["planted"] = {k: v for k, v in raw["projects"]["ventas"].items() if k != "seal"}
    store.registry.write_text(json.dumps(raw))
    assert set(store.projects()) == {"ventas"}
    # The runner reads the registry without the key: it only needs the pinned template commands.
    assert set(load_registry(store.registry)) == {"ventas", "rrhh", "planted"}


def test_existing_projects_are_sealed_once_on_first_start(tmp_path):
    registry = tmp_path / "work" / "projects.json"
    ProjectStore(tmp_path / "projects", registry, Git(tmp_path / "work"))._register(
        "viejo", project_repo("/projects/viejo", "node", "d-1", {"test": 900}, "test", ["test"])
    )
    code = CodeService.build(
        ReposConfig(repos={}),
        tmp_path / "work",
        None,
        None,
        Limits(),
        1_000,
        projects_root=tmp_path / "projects",
        seal_key_path=tmp_path / "artifacts" / ".projects-key",
    )
    assert "viejo" in code.all().repos and "seal" in json.loads(registry.read_text())["projects"]["viejo"]


def test_the_operators_repository_wins_on_a_name(tmp_path):
    path = tmp_path / "projects.json"
    mine = project_repo("/projects/madi", "node", "d-1", {"test": 60}, "test", ["test"])
    path.write_text(json.dumps({"projects": {"madi": mine.model_dump(by_alias=True, exclude_none=True)}}))
    static = ReposConfig(repos={"madi": RepoConfig(url="/repos/madi")})
    assert merged(static, path).repos["madi"].url == "/repos/madi"
    assert merged(ReposConfig(), path).repos["madi"].url == "/projects/madi"


@pytest.fixture
def api(tmp_path):
    pool = Pool()
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'api.db'}",
        plan=Endpoint(url=POOL, model="mad-plan"),
        work=Endpoint(url=POOL, model="mad-work"),
        code=Endpoint(url=POOL, model="mad-code"),
        guard=Endpoint(url=POOL, model="mad-guard", max_tokens=100),
    )
    root = tmp_path / "projects"
    root.mkdir()
    code = CodeService.build(
        ReposConfig(), tmp_path / "work", None, None, Limits(timeout_s=60), 1_000_000, projects_root=root
    )
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(pool.handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
        code=code,
    )
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        _, ana = svc.store.create_employee(dept.id, "Ana")
        other = svc.store.create_department("RRHH")
        _, eva = svc.store.create_employee(other.id, "Eva")
        try:
            yield c, pool, {"ana": {"Authorization": f"Bearer {ana}"}, "eva": {"Authorization": f"Bearer {eva}"}}
        finally:
            svc.store.engine.dispose()


def test_api_creates_a_project_the_department_can_use(api):
    c, _, h = api
    assert [a["id"] for a in c.get("/v1/architectures", headers=h["ana"]).json()] == ["nextjs", "sveltekit", "node"]
    r = c.post("/v1/projects", json={"name": "tienda", "architecture": "nextjs"}, headers=h["ana"])
    assert r.status_code == 200, r.text
    assert r.json() == {"repo": "tienda", "branch": "main", "architecture": "nextjs", "commands": ["check", "test"]}
    assert [x["name"] for x in c.get("/v1/repos", headers=h["ana"]).json()] == ["tienda"]
    # Another department does not see it.
    assert c.get("/v1/repos", headers=h["eva"]).json() == []
    assert (
        c.post("/v1/projects", json={"name": "tienda", "architecture": "nextjs"}, headers=h["ana"]).status_code == 422
    )
    assert c.post("/v1/projects", json={"name": "x2", "architecture": "node"}, headers=h["ana"]).status_code == 422


def test_api_without_a_projects_folder_says_so(tmp_path):
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'a.db'}", guard=Endpoint(url=POOL, model="mad-guard"))
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
    )
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        _, ana = svc.store.create_employee(dept.id, "Ana")
        h = {"Authorization": f"Bearer {ana}"}
        assert c.get("/v1/architectures", headers=h).json() == []
        assert c.post("/v1/projects", json={"name": "tienda", "architecture": "nextjs"}, headers=h).status_code == 409
