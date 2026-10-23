"""Deployment plans (P3): what promoting a commit to an environment would take, without doing it.

A plan has no side effects and runs nothing. It resolves the commit only in the local mirror (no
fetch), names the promotion chain from `RepoConfig.environments`, the checks that must pass at
that commit, the approval each environment needs and the commands that would deploy, check and
roll back each one. `executable` says whether `POST /v1/deployments` (releases.py) could run it
now; `blockers` say why not. Production always needs an approval, whatever the configuration.
"""

from __future__ import annotations

import re
from typing import Any

from .code.repos import DeploymentEnvironmentConfig, EnvironmentTier, RepoConfig

TIERS: tuple[EnvironmentTier, ...] = ("development", "staging", "production")
PREDECESSOR: dict[str, EnvironmentTier] = {"staging": "development", "production": "staging"}
_COMMIT = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
NO_DEPLOY = "no deploy command is configured for this environment"
DISABLED = "releases are disabled (MAD_DEPLOY_ENABLED)"


class DeploymentPlanError(ValueError):
    pass


def needs_approval(tier: str, env: DeploymentEnvironmentConfig) -> bool:
    return env.approval_required or tier == "production"


def environments_of(name: str, cfg: RepoConfig, *, deploy_enabled: bool = False) -> list[dict[str, Any]]:
    """The enabled environments of one repository, in promotion order."""
    out = []
    for tier in TIERS:
        env = cfg.environments.get(tier)
        if env is None or not env.enabled:
            continue
        reason = None if env.deployable and deploy_enabled else (DISABLED if env.deployable else NO_DEPLOY)
        out.append(
            {
                "repo": name,
                "environment": tier,
                "approvalRequired": needs_approval(tier, env),
                "promotesFrom": PREDECESSOR.get(tier),
                "deployable": reason is None,
                "rollback": env.rollback is not None,
                "reason": reason,
            }
        )
    return out


def valid_commit(commit: str) -> bool:
    return bool(_COMMIT.fullmatch(commit))


def plan(
    name: str,
    cfg: RepoConfig,
    environment: str,
    commit: str,
    *,
    commit_known: bool | None,
    containing_refs: list[str],
    deploy_enabled: bool = False,
) -> dict[str, Any]:
    """`commit_known`: the mirror has the commit (None: the repository was never synced here)."""
    if not valid_commit(commit):
        raise DeploymentPlanError("commit must be a full 40 or 64 character hexadecimal id")
    target = cfg.environments.get(environment)  # type: ignore[call-overload]
    if target is None or not target.enabled:
        raise DeploymentPlanError(f"environment {environment!r} is not enabled for {name}")
    chain: list[str] = [environment]
    while chain[0] in PREDECESSOR:
        chain.insert(0, PREDECESSOR[chain[0]])
    checks = list(dict.fromkeys([*([cfg.test_command] if cfg.test_command else []), *cfg.verify]))
    blockers: list[str] = []
    if not deploy_enabled:
        blockers.append(DISABLED)
    on_branch = f"origin/{cfg.branch}" in containing_refs
    if commit_known is None:
        # A release fetches first; the plan never does.
        commit_step = {"step": "resolveCommit", "status": "unknown", "reason": "the repository is not synced on MAD"}
    elif not commit_known:
        commit_step = {"step": "resolveCommit", "status": "failed", "reason": "the commit is not in the repository"}
        blockers.append("the commit is not in the repository")
    elif not on_branch:
        commit_step = {"step": "resolveCommit", "status": "failed", "reason": f"not on origin/{cfg.branch}"}
        blockers.append(f"only commits on the repository's branch {cfg.branch} are released")
    else:
        commit_step = {"step": "resolveCommit", "status": "verified", "refs": containing_refs}
    if not checks:
        blockers.append("the repository has no test or verify command to check the commit")
    steps: list[dict[str, Any]] = [commit_step, {"step": "checks", "commands": checks, "status": "notRun"}]
    if cfg.build_command:
        steps.append({"step": "build", "command": cfg.build_command, "status": "notRun", "artifact": "digest"})
    for tier in chain:
        env = cfg.environments[tier]  # type: ignore[index]
        if not env.deployable:
            blockers.append(f"{tier}: {NO_DEPLOY}")
        steps.append({"step": "approval", "environment": tier, "required": needs_approval(tier, env)})
        steps.append(
            {
                "step": "deploy",
                "environment": tier,
                "command": env.deploy,
                "status": "notRun" if env.deploy else "unavailable",
            }
        )
        steps.append({"step": "healthCheck", "environment": tier, "command": env.health_check, "status": "notRun"})
        steps.append({"step": "rollback", "environment": tier, "command": env.rollback, "onFailure": True})
    return {
        "repo": name,
        "environment": environment,
        "commit": commit,
        "promotionChain": chain,
        "executable": not blockers,
        "sideEffects": "none",
        "blockers": blockers,
        "steps": steps,
    }
