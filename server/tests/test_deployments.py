"""Deployment plans (P3): honest about what is missing; they never deploy anything."""

import pytest

from mad_api.code.repos import Git
from mad_api.deployments import DISABLED, NO_DEPLOY, DeploymentPlanError, environments_of, plan

from .test_code_agent import PY, git, origin, repo_config  # noqa: F401  (origin is a fixture)

CHAIN = {
    "development": {"enabled": True, "approvalRequired": False},
    "staging": {"enabled": True},
    "production": {"enabled": True, "approvalRequired": True},
}
RUN = {"argv": [PY, "-c", "print('ok')"]}


def deployable_chain() -> dict:
    return {
        tier: {**cfg, "deploy": "ship", "healthCheck": "probe", **({"rollback": "undo"} if tier != "staging" else {})}
        for tier, cfg in CHAIN.items()
    }


def test_environments_list_only_enabled_tiers_in_promotion_order(tmp_path):
    cfg = repo_config(tmp_path, environments={"development": {"enabled": True}, "staging": {"enabled": False}})
    assert environments_of("calc", cfg) == [
        {
            "repo": "calc",
            "environment": "development",
            "approvalRequired": True,
            "promotesFrom": None,
            "deployable": False,
            "rollback": False,
            "reason": NO_DEPLOY,
        }
    ]
    assert environments_of("calc", repo_config(tmp_path)) == []
    commands = {"ship": RUN, "probe": RUN, "undo": RUN}
    ready = repo_config(
        tmp_path, commands={**repo_config(tmp_path).commands, **commands}, environments=deployable_chain()
    )
    assert [e["reason"] for e in environments_of("calc", ready)] == [DISABLED] * 3
    listed = environments_of("calc", ready, deploy_enabled=True)
    assert [(e["deployable"], e["rollback"]) for e in listed] == [(True, True), (True, False), (True, True)]


def test_a_plan_names_the_chain_checks_approvals_and_what_blocks_it(tmp_path):
    cfg = repo_config(tmp_path, environments=CHAIN)
    commit = "a" * 40
    result = plan("calc", cfg, "production", commit, commit_known=True, containing_refs=["origin/main"])
    assert result["promotionChain"] == ["development", "staging", "production"]
    assert result["executable"] is False and result["sideEffects"] == "none"
    assert result["blockers"] == [DISABLED, *(f"{t}: {NO_DEPLOY}" for t in ("development", "staging", "production"))]
    assert result["steps"][0] == {"step": "resolveCommit", "status": "verified", "refs": ["origin/main"]}
    assert result["steps"][1] == {"step": "checks", "commands": ["test", "lint"], "status": "notRun"}
    approvals = {s["environment"]: s["required"] for s in result["steps"] if s["step"] == "approval"}
    assert approvals == {"development": False, "staging": True, "production": True}
    assert all(s["status"] == "unavailable" for s in result["steps"] if s["step"] == "deploy")
    commands = {"ship": RUN, "probe": RUN, "undo": RUN}
    ready = repo_config(tmp_path, commands={**cfg.commands, **commands}, environments=deployable_chain())
    runnable = plan(
        "calc", ready, "production", commit, commit_known=True, containing_refs=["origin/main"], deploy_enabled=True
    )
    assert runnable["executable"] is True and runnable["blockers"] == []
    off_branch = plan(
        "calc", ready, "development", commit, commit_known=True, containing_refs=["mad/g/t"], deploy_enabled=True
    )
    assert off_branch["executable"] is False and "branch main" in off_branch["blockers"][0]


def test_deploy_commands_need_a_health_check_and_secret_references(tmp_path):
    base = repo_config(tmp_path)
    with pytest.raises(ValueError, match="needs a healthCheck"):
        repo_config(
            tmp_path,
            commands={**base.commands, "ship": RUN},
            environments={"development": {"enabled": True, "deploy": "ship"}},
        )
    with pytest.raises(ValueError, match="unknown command"):
        repo_config(tmp_path, environments={"development": {"enabled": True, "deploy": "nope", "healthCheck": "test"}})
    with pytest.raises(ValueError, match="no inline secrets"):
        repo_config(tmp_path, commands={**base.commands, "ship": {**RUN, "env": {"TOKEN": "s3cr3t"}}})
    with pytest.raises(ValueError, match="invalid variable name"):
        repo_config(tmp_path, commands={**base.commands, "ship": {**RUN, "env": {"PATH": "env:X"}}})


@pytest.mark.parametrize(
    "environment,commit,match",
    [
        ("staging", "a" * 40, "not enabled"),
        ("development", "abc123", "full 40 or 64"),
        ("development", "A" * 40, "full 40 or 64"),
    ],
)
def test_a_plan_rejects_disabled_environments_and_partial_commits(tmp_path, environment, commit, match):
    cfg = repo_config(tmp_path, environments={"development": {"enabled": True}})
    with pytest.raises(DeploymentPlanError, match=match):
        plan("calc", cfg, environment, commit, commit_known=True, containing_refs=[])


async def test_commits_resolve_only_in_the_local_mirror(origin, tmp_path):  # noqa: F811
    g = Git(tmp_path / "work")
    cfg = repo_config(origin, environments={"development": {"enabled": True}})
    head = git(origin, "rev-parse", "HEAD")
    assert await g.resolve_commit("calc", head) == (None, [])  # never synced: nothing is fetched
    await g.sync("calc", cfg)
    assert await g.resolve_commit("calc", head) == (True, ["origin/main"])
    assert await g.resolve_commit("calc", "0" * 40) == (False, [])
    unsynced = plan("calc", cfg, "development", head, commit_known=None, containing_refs=[])
    assert unsynced["steps"][0]["status"] == "unknown" and len(unsynced["blockers"]) == 2


def test_environments_and_plans_over_http_stay_in_the_department(origin, tmp_path):  # noqa: F811
    import httpx
    from fastapi.testclient import TestClient
    from qdrant_client import AsyncQdrantClient

    from mad_api.code.exec import Limits
    from mad_api.code.repos import ReposConfig
    from mad_api.code.service import CodeService
    from mad_api.config import Endpoint, Settings
    from mad_api.main import build_services, create_app

    from .conftest import POOL, FakeRunner, Pool

    code = CodeService.build(ReposConfig(repos={}), tmp_path / "work", None, None, Limits(), 1_000_000)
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
        ventas = svc.store.create_department("Ventas")
        _, ana = svc.store.create_employee(ventas.id, "Ana")
        rrhh = svc.store.create_department("RRHH")
        _, eva = svc.store.create_employee(rrhh.id, "Eva")
        code.repos.repos["calc"] = repo_config(origin, environments=CHAIN, departments=[ventas.id])
        ana_h, eva_h = {"Authorization": f"Bearer {ana}"}, {"Authorization": f"Bearer {eva}"}
        assert c.get("/v1/environments").status_code == 401
        listed = c.get("/v1/environments", headers=ana_h).json()
        assert [e["environment"] for e in listed] == ["development", "staging", "production"]
        assert c.get("/v1/environments", headers=eva_h).json() == []
        head = git(origin, "rev-parse", "HEAD")
        body = {"repo": "calc", "environment": "production", "commit": head}
        assert c.post("/v1/deployments/plan", json=body, headers=eva_h).status_code == 404
        r = c.post("/v1/deployments/plan", json=body, headers=ana_h)
        assert r.status_code == 200, r.text
        assert r.json()["executable"] is False and r.json()["steps"][0]["status"] == "unknown"
        assert c.post("/v1/deployments/plan", json={**body, "commit": "abc"}, headers=ana_h).status_code == 422
        ci = c.get("/v1/repos/calc/ci?provider=gitlab", headers=ana_h)
        assert ci.status_code == 200 and ci.json()["path"] == ".gitlab-ci.yml"
        assert c.get("/v1/repos/calc/ci", headers=eva_h).status_code == 404
        assert c.get("/v1/repos/calc/ci?provider=jenkins", headers=ana_h).status_code == 422
        svc.store.engine.dispose()
