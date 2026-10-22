"""Deployment plans (P3, plan only): what promoting a commit to an environment would take.

A plan has no side effects and runs nothing. MAD has no deployment adapters yet, so every plan
says `executable: false` and why, instead of simulating a release. It resolves the commit only
in the local mirror (no fetch), names the promotion chain from `RepoConfig.environments`, the
checks that must pass at that commit and the approval each environment needs, so a client can
show the real gap. Running a plan (build, publish, deploy, verify, rollback) is future work that
must go through the Action Gate like every other side effect.
"""

from __future__ import annotations

import re
from typing import Any

from .code.repos import EnvironmentTier, RepoConfig

TIERS: tuple[EnvironmentTier, ...] = ("development", "staging", "production")
PREDECESSOR: dict[str, EnvironmentTier] = {"staging": "development", "production": "staging"}
_COMMIT = re.compile(r"[a-f0-9]{40}|[a-f0-9]{64}")
NO_ADAPTER = "no deployment adapter is configured for this repository"


class DeploymentPlanError(ValueError):
    pass


def environments_of(name: str, cfg: RepoConfig) -> list[dict[str, Any]]:
    """The enabled environments of one repository, in promotion order."""
    return [
        {
            "repo": name,
            "environment": tier,
            "approvalRequired": env.approval_required,
            "promotesFrom": PREDECESSOR.get(tier),
            "deployable": False,
            "reason": NO_ADAPTER,
        }
        for tier in TIERS
        if (env := cfg.environments.get(tier)) is not None and env.enabled
    ]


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
    if commit_known is None:
        commit_step = {"step": "resolveCommit", "status": "unknown", "reason": "the repository is not synced on MAD"}
        blockers.append("the commit could not be resolved: the repository is not synced on MAD")
    elif not commit_known:
        commit_step = {"step": "resolveCommit", "status": "failed", "reason": "the commit is not in the repository"}
        blockers.append("the commit is not in the repository")
    else:
        commit_step = {"step": "resolveCommit", "status": "verified", "refs": containing_refs}
    if not checks:
        blockers.append("the repository has no test or verify command to check the commit")
    blockers.append(NO_ADAPTER)
    steps: list[dict[str, Any]] = [
        commit_step,
        {"step": "checks", "commands": checks, "status": "notRun"},
    ]
    for tier in chain:
        env = cfg.environments[tier]  # type: ignore[index]
        steps.append({"step": "approval", "environment": tier, "required": env.approval_required})
        steps.append({"step": "deploy", "environment": tier, "status": "unavailable", "reason": NO_ADAPTER})
        steps.append({"step": "verify", "environment": tier, "status": "notRun"})
    return {
        "repo": name,
        "environment": environment,
        "commit": commit,
        "promotionChain": chain,
        "executable": False,
        "sideEffects": "none",
        "blockers": blockers,
        "steps": steps,
    }
