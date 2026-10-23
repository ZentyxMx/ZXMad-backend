"""P2-05: a required check that fails and then passes on the same tree is flaky, and says so."""

import pytest

from mad_api.code.exec import Limits
from mad_api.code.repos import Git, ReposConfig
from mad_api.code.runner_client import LocalRunner
from mad_api.code.service import CodeService

from .test_brain import setup_people
from .test_code_agent import PY, CodeRunner, drive, origin, repo_config  # noqa: F401  (origin is a fixture)

# Fails the first time it runs in a worktree, passes afterwards (its HOME is per worktree).
FLAKY = (
    "import os, pathlib, sys\n"
    "marker = pathlib.Path(os.environ['HOME']) / 'ran-once'\n"
    "if marker.exists():\n    sys.exit(0)\n"
    "marker.write_text('x')\nprint('1 failed in 0.1s')\nsys.exit(1)\n"
)


@pytest.fixture
def flaky_env(env, origin, tmp_path):  # noqa: F811
    base = repo_config(origin)
    cfg = repo_config(
        origin,
        commands={**base.commands, "flaky": {"argv": [PY, "-c", FLAKY]}},
        verify=["flaky", "test"],
    )
    work = tmp_path / "work"
    repos = ReposConfig(repos={"calc": cfg})
    env.brain.code = CodeService(repos, Git(work), LocalRunner(repos, work, Limits(timeout_s=120)))
    env.pool.plan = {"tasks": [{"id": "c1", "agent": "code", "title": "Arreglar add", "instructions": "Arregla add"}]}
    return env


@pytest.mark.parametrize("policy", ["fail", "pass"])
async def test_a_check_that_passes_on_rerun_is_flaky(flaky_env, policy):
    env = flaky_env
    env.settings.code_flaky_policy = policy
    _, ana = await setup_people(env)
    env.brain.runner = CodeRunner(env.brain.runner, fix_on=1)
    gid, approvals = await drive(env, ana, "Arregla la función add", {"apply": True, "push": False})
    task = env.brain.goal(ana, gid).task("c1")
    runs = [t for t in task.tests if t["command"] == "flaky"]
    assert [t["phase"] for t in runs] == ["regression", "regression rerun 1"]
    assert runs[0]["passed"] is False and runs[1]["passed"] is True and runs[1]["flaky"] is True
    trail = [e["detail"] for e in env.store.audit_of(gid)]
    assert any("flaky (regression) flaky: failed, then passed on rerun 1" in d for d in trail)
    if policy == "fail":
        assert task.state == "failed" and "flaky: passed on rerun 1" in task.error
        assert approvals == []
    else:
        assert task.state == "done", task.error
        assert [a["kind"] for a in approvals] == ["apply"]


async def test_without_reruns_a_failed_check_is_not_retried(flaky_env):
    env = flaky_env
    env.settings.code_flaky_reruns = 0
    _, ana = await setup_people(env)
    env.brain.runner = CodeRunner(env.brain.runner, fix_on=1)
    gid, _ = await drive(env, ana, "Arregla la función add", {"apply": True})
    task = env.brain.goal(ana, gid).task("c1")
    assert [t["phase"] for t in task.tests if t["command"] == "flaky"] == ["regression"]
    assert task.state == "failed" and "flaky" not in task.error.split("`")[2]
