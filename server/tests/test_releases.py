"""Releases in a lab (P3 acceptance): a real repository whose deploy, health and rollback
commands write to a folder that stands in for the environments. Nothing is simulated by MAD:
every step result comes from running the operator's commands."""

import asyncio
import sys
from pathlib import Path

import pytest

from mad_api.code.exec import Limits
from mad_api.code.repos import Git, ReposConfig
from mad_api.code.runner_client import LocalRunner
from mad_api.code.service import CodeService
from mad_api.releases import ReleaseError, ReleaseService

from .test_brain import setup_people
from .test_code_agent import git

PY = sys.executable
TOKEN = "lab-deploy-token-123"
APP = "VERSION = 'v1'\n"
TEST = "from app import VERSION\n\n\ndef test_version():\n    assert VERSION\n"
DEPLOY = """import os, pathlib, shutil, sys
env = pathlib.Path(os.environ["LAB_TARGET"]) / sys.argv[1]
env.mkdir(parents=True, exist_ok=True)
if (env / "app.py").exists():
    shutil.copy(env / "app.py", env / "previous.py")
shutil.copy("app.py", env / "app.py")
(env / "artifact.txt").write_text(os.environ.get("MAD_RELEASE_ARTIFACT", "") + "|" + os.environ["MAD_RELEASE_ENVIRONMENT"])
print("deployed with", os.environ["DEPLOY_TOKEN"])
"""
HEALTH = """import os, pathlib, sys
app = (pathlib.Path(os.environ["LAB_TARGET"]) / sys.argv[1] / "app.py").read_text()
sys.exit(1 if "BROKEN" in app else 0)
"""
ROLLBACK = """import os, pathlib, shutil, sys
env = pathlib.Path(os.environ["LAB_TARGET"]) / sys.argv[1]
shutil.copy(env / "previous.py", env / "app.py")
"""
BUILD = """import json, os, sys
digest = (os.environ["MAD_RELEASE_COMMIT"] * 2)[:64]
reference = sys.argv[1].replace("DIGEST", digest)
open("artifact.json", "w").write(json.dumps({"reference": reference, "sbom": "registry.example.com/shop/sbom:1"}))
"""
TIERS = {"development": "dev", "staging": "stg", "production": "prod"}


def lab_repo(origin: Path, build: str | None = None) -> dict:
    secrets = {"LAB_TARGET": "env:MAD_TEST_LAB_TARGET", "DEPLOY_TOKEN": "env:MAD_TEST_DEPLOY_TOKEN"}
    commands: dict = {"test": {"argv": [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"], "timeoutS": 120}}
    environments: dict = {}
    for tier, short in TIERS.items():
        for kind, script in (("deploy", "deploy.py"), ("health", "health.py"), ("rollback", "rollback.py")):
            commands[f"{kind}-{short}"] = {"argv": [PY, script, tier], "env": secrets, "timeoutS": 60}
        environments[tier] = {
            "enabled": True,
            "approvalRequired": tier != "development",
            "deploy": f"deploy-{short}",
            "healthCheck": f"health-{short}",
            "rollback": f"rollback-{short}",
        }
    extra = {}
    if build is not None:
        commands["build"] = {"argv": [PY, "build.py", build], "artifact": "artifact.json", "timeoutS": 60}
        extra = {"buildCommand": "build"}
    return {
        "url": str(origin),
        "branch": "main",
        "departments": ["*"],
        "commands": commands,
        "testCommand": "test",
        "environments": environments,
        **extra,
    }


@pytest.fixture
def lab(tmp_path, monkeypatch):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-b", "main")
    for name, text in {
        "app.py": APP,
        "test_app.py": TEST,
        "deploy.py": DEPLOY,
        "health.py": HEALTH,
        "rollback.py": ROLLBACK,
        "build.py": BUILD,
    }.items():
        (origin / name).write_text(text)
    git(origin, "add", "-A")
    git(origin, "commit", "-m", "v1")
    target = tmp_path / "environments"
    monkeypatch.setenv("MAD_TEST_LAB_TARGET", str(target))
    monkeypatch.setenv("MAD_TEST_DEPLOY_TOKEN", TOKEN)
    return origin, target


@pytest.fixture
async def releases(env, lab, tmp_path):
    origin, target = lab
    repos = ReposConfig.model_validate({"repos": {"shop": lab_repo(origin)}})
    work = tmp_path / "work"
    code = CodeService(repos, Git(work), LocalRunner(repos, work, Limits(timeout_s=120)))
    env.settings.deploy_enabled = True
    service = ReleaseService(env.settings, env.store, code, env.brain.approvals, env.brain.bus)
    _, ana = await setup_people(env, docs=False)
    yield service, ana, origin, target
    await service.stop()


async def decide_approvals(env, ana, decisions: dict[str, bool], stop: asyncio.Event) -> list[dict]:
    """Answers release approvals by environment, the way a client does: with the card's hash."""
    q = env.brain.bus.subscribe(ana.id)
    seen: list[dict] = []
    while not stop.is_set():
        try:
            ev = await asyncio.wait_for(q.get(), 0.2)
        except TimeoutError:
            continue
        if ev["type"] == "approval" and ev["approval"].get("kind") == "deploy":
            card = ev["approval"]
            seen.append(card)
            env.brain.answer(
                ana, card["id"], decisions.get(card["environment"], False), card["actionHash"], require_hash=True
            )
    return seen


async def run_release(env, service, ana, environment: str, commit: str, decisions: dict[str, bool]):
    stop = asyncio.Event()
    watcher = asyncio.create_task(decide_approvals(env, ana, decisions, stop))
    await asyncio.sleep(0)
    view = service.request(ana, "shop", environment, commit)
    await asyncio.wait_for(service.wait(view["id"]), 60)
    stop.set()
    cards = await watcher
    return service.get(ana, view["id"]), cards


def steps_of(release: dict) -> dict[str, str]:
    return {s["id"]: s["status"] for s in release["steps"]}


async def test_a_commit_is_promoted_through_every_environment_with_approvals(env, releases):
    service, ana, origin, target = releases
    commit = git(origin, "rev-parse", "HEAD")
    release, cards = await run_release(env, service, ana, "production", commit, {"staging": True, "production": True})
    assert release["state"] == "succeeded", release["error"]
    assert release["deployed"] == ["development", "staging", "production"]
    assert [c["environment"] for c in cards] == ["staging", "production"]
    assert cards[1]["risk"] == "critical"  # production is never bypassed
    assert all(status in ("passed", "approved") for status in steps_of(release).values())
    for tier in TIERS:
        assert (target / tier / "app.py").read_text() == APP
    # The deploy command received its credential; MAD only ever saw it masked.
    deploy = next(s for s in release["steps"] if s["id"] == "deploy:development")
    assert "deployed with [secret]" in deploy["output"] and TOKEN not in str(release)
    trail = [e["detail"] for e in env.store.audit_of(release["id"])]
    assert trail[0].startswith("requested shop@") and trail[-1] == "finished: succeeded"
    assert env.store.lock_environments("shop", ["production"], "rls-other")  # the lock was released
    from mad_api.metrics import REGISTRY

    assert REGISTRY.get_sample_value("mad_releases_total", {"kind": "release", "state": "succeeded"}) >= 1
    assert REGISTRY.get_sample_value("mad_release_steps_total", {"kind": "deploy", "status": "passed"}) >= 3


async def test_a_failed_health_check_rolls_back_and_stops_the_promotion(env, releases):
    service, ana, origin, target = releases
    good = git(origin, "rev-parse", "HEAD")
    first, _ = await run_release(env, service, ana, "development", good, {})
    assert first["state"] == "succeeded"
    (origin / "app.py").write_text("VERSION = 'v2'  # BROKEN\n")
    git(origin, "commit", "-am", "v2")
    broken = git(origin, "rev-parse", "HEAD")
    release, cards = await run_release(env, service, ana, "staging", broken, {"staging": True})
    assert release["state"] == "rolledBack", release
    assert release["rolledBack"] == ["development"] and release["deployed"] == []
    steps = steps_of(release)
    assert steps["deploy:development"] == "passed" and steps["health:development"] == "failed"
    assert steps["rollback:development"] == "passed"
    assert steps["deploy:staging"] == "pending" and cards == []  # never asked for staging
    assert (target / "development" / "app.py").read_text() == APP  # the previous version is back
    assert not (target / "staging").exists()


async def test_a_denied_production_approval_deploys_nothing_there(env, releases):
    service, ana, origin, target = releases
    commit = git(origin, "rev-parse", "HEAD")
    release, cards = await run_release(env, service, ana, "production", commit, {"staging": True})
    assert release["state"] == "cancelled" and "production deployment was denied" in release["error"]
    assert release["deployed"] == ["development", "staging"]
    assert steps_of(release)["approval:production"] == "denied"
    assert not (target / "production").exists()
    assert len(cards) == 2


async def test_requests_are_validated_idempotent_and_off_by_default(env, releases):
    service, ana, origin, _ = releases
    commit = git(origin, "rev-parse", "HEAD")
    with pytest.raises(ReleaseError, match="full 40"):
        service.request(ana, "shop", "development", "abc")
    with pytest.raises(ReleaseError, match="not found"):
        service.request(ana, "other", "development", commit)
    first = service.request(ana, "shop", "development", commit, "key-1")
    again = service.request(ana, "shop", "development", commit, "key-1")
    assert again["id"] == first["id"]
    await asyncio.wait_for(service.wait(first["id"]), 60)
    assert [r["id"] for r in service.list_of(ana)] == [first["id"]]
    env.settings.deploy_enabled = False
    with pytest.raises(ReleaseError, match="MAD_DEPLOY_ENABLED"):
        service.request(ana, "shop", "development", commit)


async def test_only_commits_on_the_branch_are_released(env, releases):
    service, ana, origin, target = releases
    git(origin, "switch", "-c", "feature")
    (origin / "app.py").write_text("VERSION = 'side'\n")
    git(origin, "commit", "-am", "side")
    side = git(origin, "rev-parse", "HEAD")
    git(origin, "switch", "main")
    release, _ = await run_release(env, service, ana, "development", side, {})
    assert release["state"] == "failed" and "not on the repository's branch main" in release["error"]
    assert steps_of(release)["deploy:development"] == "pending" and not target.exists()


async def test_one_release_per_environment_and_lost_releases_are_interrupted(env, releases):
    service, ana, origin, _ = releases
    commit = git(origin, "rev-parse", "HEAD")
    assert env.store.lock_environments("shop", ["development"], "rls-held")
    env.store.create_release(
        {
            "id": "rls-held",
            "owner_id": ana.id,
            "department_id": ana.department_id,
            "repo": "shop",
            "commit": commit,
            "environment": "development",
            "state": "running",
            "idempotency_key": None,
            "data": {"chain": ["development"], "steps": [], "deployed": [], "rolledBack": [], "error": None},
        }
    )
    busy, _ = await run_release(env, service, ana, "development", commit, {})
    assert busy["state"] == "failed" and "another release" in busy["error"]
    # Nobody drives rls-held any more (its process died): once stale it is interrupted, never resumed.
    row = env.store.release("rls-held")
    env.store.save_release("rls-held", "running", row.data)
    import mad_api.releases as module

    module_stale, module.STALE_MS = module.STALE_MS, 0
    try:
        assert service.recover() == 1
    finally:
        module.STALE_MS = module_stale
    assert env.store.release("rls-held").state == "interrupted"
    again, _ = await run_release(env, service, ana, "development", commit, {})
    assert again["state"] == "succeeded"


def test_releases_over_http(lab, tmp_path):
    import time

    import httpx
    from fastapi.testclient import TestClient
    from qdrant_client import AsyncQdrantClient

    from mad_api.config import Endpoint, Settings
    from mad_api.main import build_services, create_app

    from .conftest import POOL, FakeRunner, Pool

    origin, target = lab
    repos = ReposConfig.model_validate({"repos": {"shop": lab_repo(origin)}})
    work = tmp_path / "work"
    code = CodeService(repos, Git(work), LocalRunner(repos, work, Limits(timeout_s=120)))
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'api.db'}", guard=Endpoint(url=POOL, model="mad-guard"))
    svc = build_services(
        settings,
        tmp_path / "artifacts",
        http=httpx.AsyncClient(transport=httpx.MockTransport(Pool().handler)),
        qdrant=AsyncQdrantClient(location=":memory:"),
        runner=FakeRunner(),
        code=code,
    )
    with TestClient(create_app(svc)) as c:
        dept = svc.store.create_department("Ventas")
        _, ana = svc.store.create_employee(dept.id, "Ana")
        _, luis = svc.store.create_employee(dept.id, "Luis")
        h, other = {"Authorization": f"Bearer {ana}"}, {"Authorization": f"Bearer {luis}"}
        body = {"repo": "shop", "environment": "development", "commit": git(origin, "rev-parse", "HEAD")}
        assert c.post("/v1/deployments", json=body).status_code == 401
        off = c.post("/v1/deployments", json=body, headers=h)
        assert off.status_code == 409 and "MAD_DEPLOY_ENABLED" in off.json()["detail"]
        svc.settings.deploy_enabled = True
        r = c.post("/v1/deployments", json=body, headers={**h, "Idempotency-Key": "k1"})
        assert r.status_code == 202, r.text
        rid = r.json()["id"]
        assert c.post("/v1/deployments", json=body, headers={**h, "Idempotency-Key": "k1"}).json()["id"] == rid
        deadline = time.monotonic() + 60
        while (release := c.get(f"/v1/deployments/{rid}", headers=h).json())["state"] not in ("succeeded", "failed"):
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert release["state"] == "succeeded", release
        assert (target / "development" / "app.py").exists()
        assert c.get(f"/v1/deployments/{rid}", headers=other).status_code == 404
        assert c.post(f"/v1/deployments/{rid}/cancel", headers=other).status_code == 404
        assert c.post(f"/v1/deployments/{rid}/cancel", headers=h).status_code == 409
        assert [x["id"] for x in c.get("/v1/deployments", headers=h).json()] == [rid]
        assert c.get("/v1/deployments", headers=other).json() == []
        svc.store.engine.dispose()


async def test_a_succeeded_release_is_rolled_back_only_while_it_is_the_last_change(env, releases):
    service, ana, origin, target = releases
    v1 = git(origin, "rev-parse", "HEAD")
    first, _ = await run_release(env, service, ana, "development", v1, {})
    (origin / "app.py").write_text("VERSION = 'v2'\n")
    git(origin, "commit", "-am", "v2")
    second, _ = await run_release(env, service, ana, "development", git(origin, "rev-parse", "HEAD"), {})
    assert second["state"] == "succeeded" and (target / "development" / "app.py").read_text() == "VERSION = 'v2'\n"
    with pytest.raises(ReleaseError, match="later release changed development"):
        service.rollback(ana, first["id"])
    undo = service.rollback(ana, second["id"], "undo-1")
    assert undo["kind"] == "rollback" and undo["rollbackOf"] == second["id"]
    assert service.rollback(ana, second["id"], "undo-1")["id"] == undo["id"]
    await asyncio.wait_for(service.wait(undo["id"]), 60)
    done = service.get(ana, undo["id"])
    assert done["state"] == "succeeded", done["error"]
    assert steps_of(done) == {"checkout": "passed", "rollback:development": "passed", "health:development": "passed"}
    assert done["rolledBack"] == ["development"] and (target / "development" / "app.py").read_text() == APP
    with pytest.raises(ReleaseError, match="later release changed"):
        service.rollback(ana, second["id"])
    with pytest.raises(ReleaseError, match="only a succeeded release"):
        service.rollback(ana, undo["id"])


def build_service(env, origin, tmp_path, build: str) -> ReleaseService:
    repos = ReposConfig.model_validate({"repos": {"shop": lab_repo(origin, build)}})
    work = tmp_path / "work-build"
    code = CodeService(repos, Git(work), LocalRunner(repos, work, Limits(timeout_s=120)))
    return ReleaseService(env.settings, env.store, code, env.brain.approvals, env.brain.bus)


async def test_every_environment_deploys_the_one_artifact_the_build_published(env, releases, tmp_path):
    _, ana, origin, target = releases
    service = build_service(env, origin, tmp_path, "registry.example.com/shop@sha256:DIGEST")
    commit = git(origin, "rev-parse", "HEAD")
    release, _ = await run_release(env, service, ana, "production", commit, {"staging": True, "production": True})
    await service.stop()
    assert release["state"] == "succeeded", release["error"]
    reference = f"registry.example.com/shop@sha256:{(commit * 2)[:64]}"
    assert release["artifact"] == {
        "reference": reference,
        "digest": f"sha256:{(commit * 2)[:64]}",
        "sbom": "registry.example.com/shop/sbom:1",
    }
    assert steps_of(release)["build"] == "passed"
    for tier in TIERS:
        assert (target / tier / "artifact.txt").read_text() == f"{reference}|{tier}"
    assert all(s["artifact"] == reference for s in release["steps"] if s["kind"] == "deploy")
    assert any(e["detail"] == f"artifact {reference}" for e in env.store.audit_of(release["id"]))


async def test_a_build_without_a_digest_never_reaches_an_environment(env, releases, tmp_path):
    _, ana, origin, target = releases
    service = build_service(env, origin, tmp_path, "registry.example.com/shop:latest")
    release, cards = await run_release(env, service, ana, "development", git(origin, "rev-parse", "HEAD"), {})
    await service.stop()
    assert release["state"] == "failed" and "immutable artifact" in release["error"]
    assert steps_of(release)["build"] == "failed" and steps_of(release)["deploy:development"] == "pending"
    assert release["artifact"] is None and not target.exists() and cards == []


def test_release_variables_and_build_configuration_are_checked():
    from mad_api.code.repos import RepoConfig
    from mad_api.code.runner_client import RunnerError, release_env
    from mad_api.releases import parse_artifact

    assert release_env({"MAD_RELEASE_ID": "rls-1"}) == {"MAD_RELEASE_ID": "rls-1"}
    for bad in ({"PATH": "x"}, {"MAD_RELEASE_ID": "a" * 301}, {"MAD_RELEASE_ID": "a\0b"}):
        with pytest.raises(RunnerError):
            release_env(bad)
    base = {"url": "/r", "commands": {"b": {"argv": ["x"]}}}
    with pytest.raises(ValueError, match="must declare the `artifact`"):
        RepoConfig.model_validate({**base, "buildCommand": "b"})
    with pytest.raises(ValueError, match="unknown command"):
        RepoConfig.model_validate({**base, "buildCommand": "nope"})
    with pytest.raises(ValueError, match="invalid variable name"):
        RepoConfig.model_validate({"url": "/r", "commands": {"b": {"argv": ["x"], "env": {"MAD_RELEASE_ID": "env:X"}}}})
    digest = "a" * 64
    assert parse_artifact(f'{{"reference": "ghcr.io/org/app@sha256:{digest}"}}')["digest"] == f"sha256:{digest}"
    for bad in ("", "not json", '{"reference": "ghcr.io/org/app:1.0"}', '{"reference": "x@sha256:abc"}', "[]"):
        assert parse_artifact(bad) is None
