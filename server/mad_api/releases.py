"""Releases (P3): promote one commit of a repository through its environments, for real.

A release runs the operator's named commands, never a model's: the repository's checks at the
commit (code runner, no network), then for each environment of the promotion chain up to the
target an approval when the environment asks for one (always for production, critical), its
`deploy` command and its `healthCheck`. A failed deploy or health check runs the environment's
`rollback` command when it has one. Every step is recorded with its exit code and the tail of
its output (credentials masked by the runner, key-like text redacted here), audited in the
release's chain (`rls-…`) and streamed to the owner as `release` events.

Guarantees: off unless MAD_DEPLOY_ENABLED; only commits on the repository's branch
(`origin/<branch>`); one release per repository environment at a time (database lock); an
idempotency key returns the same release; approvals are the Control Plane's (single use, bound to
the action hash, expiry = no). A release interrupted by a restart is never resumed: it is marked
`interrupted`, its locks are released and nothing runs again on its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import uuid
from dataclasses import dataclass
from typing import Any

from . import metrics
from .approvals import Approvals
from .code.repos import GitError, RepoConfig
from .code.runner_client import Runner, RunnerError
from .code.service import CodeService
from .config import Settings
from .deployments import PREDECESSOR, needs_approval, valid_commit
from .events import EventBus
from .llm import redact
from .models import event, now_ms
from .policy import Action, ActionClass, Risk
from .store import ReleaseRow, Store

log = logging.getLogger("mad.releases")

ACTIVE = ("queued", "running", "waitingApproval")
FINAL = ("succeeded", "failed", "rolledBack", "cancelled", "interrupted")
OUTPUT_TAIL = 2_000
HEARTBEAT_S = 30
STALE_MS = 180_000


class ReleaseError(ValueError):
    """A request MAD refuses (the API answers 404 for `not found`, 409 otherwise)."""


@dataclass(frozen=True)
class _Scope:
    """What approvals.open needs from a goal: the release is the approval's scope."""

    id: str
    owner_id: str


def chain_to(environment: str) -> list[str]:
    chain = [environment]
    while chain[0] in PREDECESSOR:
        chain.insert(0, PREDECESSOR[chain[0]])
    return chain


def view(row: ReleaseRow) -> dict[str, Any]:
    return {
        "kind": "release",
        "id": row.id,
        "repo": row.repo,
        "commit": row.commit,
        "environment": row.environment,
        "state": row.state,
        "createdAt": row.created_at,
        "updatedAt": row.updated_at,
        **row.data,
    }


class ReleaseService:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        code: CodeService,
        approvals: Approvals,
        bus: EventBus,
        deploy_runner: Runner | None = None,
    ):
        self.s = settings
        self.store = store
        self.code = code
        self.approvals = approvals
        self.bus = bus
        self.deploy_runner = deploy_runner or code.runner
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cancel: dict[str, asyncio.Event] = {}

    # ---- requests ------------------------------------------------------------------------------

    def _config(self, repo: str, department_id: str) -> RepoConfig:
        cfg = self.code.repo(repo, department_id)
        if cfg is None:
            raise ReleaseError("repository not found")
        return cfg

    def validate(self, repo: str, department_id: str, environment: str, commit: str) -> tuple[RepoConfig, list[str]]:
        if not self.s.deploy_enabled:
            raise ReleaseError("releases are disabled (MAD_DEPLOY_ENABLED)")
        cfg = self._config(repo, department_id)
        if not valid_commit(commit):
            raise ReleaseError("commit must be a full 40 or 64 character hexadecimal id")
        target = cfg.environments.get(environment)  # type: ignore[call-overload]
        if target is None or not target.enabled:
            raise ReleaseError(f"environment {environment!r} is not enabled for {repo}")
        chain = chain_to(environment)
        missing = [tier for tier in chain if not cfg.environments[tier].deployable]  # type: ignore[index]
        if missing:
            raise ReleaseError(f"no deploy command configured for: {', '.join(missing)}")
        if not cfg.test_command and not cfg.verify:
            raise ReleaseError("the repository has no test or verify command to check the commit")
        return cfg, chain

    def request(
        self, employee: Any, repo: str, environment: str, commit: str, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        cfg, chain = self.validate(repo, employee.department_id, environment, commit)
        rid = f"rls-{uuid.uuid4().hex[:16]}"
        checks = list(dict.fromkeys([*([cfg.test_command] if cfg.test_command else []), *cfg.verify]))
        steps: list[dict[str, Any]] = [
            {"id": "resolveCommit", "kind": "resolveCommit", "status": "pending"},
            {"id": "checkout", "kind": "checkout", "status": "pending"},
            *({"id": f"check:{c}", "kind": "check", "command": c, "status": "pending"} for c in checks),
            *(
                [{"id": "build", "kind": "build", "command": cfg.build_command, "status": "pending"}]
                if cfg.build_command
                else []
            ),
        ]
        for tier in chain:
            env = cfg.environments[tier]  # type: ignore[index]
            if needs_approval(tier, env):
                steps.append({"id": f"approval:{tier}", "kind": "approval", "environment": tier, "status": "pending"})
            steps.append(
                {
                    "id": f"deploy:{tier}",
                    "kind": "deploy",
                    "environment": tier,
                    "command": env.deploy,
                    "status": "pending",
                }
            )
            steps.append(
                {
                    "id": f"health:{tier}",
                    "kind": "healthCheck",
                    "environment": tier,
                    "command": env.health_check,
                    "status": "pending",
                }
            )
        data = {
            "kind": "release",
            "artifact": None,
            "chain": chain,
            "steps": steps,
            "deployed": [],
            "rolledBack": [],
            "error": None,
            "instance": "",
        }
        row, created = self.store.create_release(
            {
                "id": rid,
                "owner_id": employee.id,
                "department_id": employee.department_id,
                "repo": repo,
                "commit": commit,
                "environment": environment,
                "state": "queued",
                "idempotency_key": idempotency_key,
                "data": data,
            }
        )
        if created:
            self._audit(row, f"requested {repo}@{commit} to {environment} (chain {' > '.join(chain)})")
            self._start(row.id)
        return view(row)

    def rollback(self, employee: Any, release_id: str, idempotency_key: str | None = None) -> dict[str, Any]:
        """Undoes a succeeded release in its target environment with that environment's
        `rollback` command, as a new release of kind `rollback`: approval (production always),
        rollback, health check. Only while that release is still the last change there."""
        if not self.s.deploy_enabled:
            raise ReleaseError("releases are disabled (MAD_DEPLOY_ENABLED)")
        original = self.store.release(release_id)
        if original is None or original.owner_id != employee.id:
            raise ReleaseError("release not found")
        if original.state != "succeeded" or original.data.get("kind", "release") != "release":
            raise ReleaseError("only a succeeded release can be rolled back")
        tier = original.environment
        cfg = self._config(original.repo, employee.department_id)
        env = cfg.environments.get(tier)  # type: ignore[call-overload]
        if env is None or not env.enabled or env.rollback is None or env.health_check is None:
            raise ReleaseError(f"the {tier} environment has no rollback command")
        latest = self._last_change(original.repo, tier)
        if latest is None or latest.id != original.id:
            raise ReleaseError(f"a later release changed {tier}; roll that one back instead")
        steps: list[dict[str, Any]] = [{"id": "checkout", "kind": "checkout", "status": "pending"}]
        if needs_approval(tier, env):
            steps.append({"id": f"approval:{tier}", "kind": "approval", "environment": tier, "status": "pending"})
        steps.append(
            {
                "id": f"rollback:{tier}",
                "kind": "rollback",
                "environment": tier,
                "command": env.rollback,
                "status": "pending",
            }
        )
        steps.append(
            {
                "id": f"health:{tier}",
                "kind": "healthCheck",
                "environment": tier,
                "command": env.health_check,
                "status": "pending",
            }
        )
        data = {
            "kind": "rollback",
            "rollbackOf": original.id,
            "chain": [tier],
            "steps": steps,
            "deployed": [],
            "rolledBack": [],
            "error": None,
            "instance": "",
        }
        row, created = self.store.create_release(
            {
                "id": f"rls-{uuid.uuid4().hex[:16]}",
                "owner_id": employee.id,
                "department_id": employee.department_id,
                "repo": original.repo,
                "commit": original.commit,
                "environment": tier,
                "state": "queued",
                "idempotency_key": idempotency_key,
                "data": data,
            }
        )
        if created:
            self._audit(row, f"requested rollback of {original.id} ({original.repo}@{original.commit}) in {tier}")
            self._start(row.id)
        return view(row)

    def _last_change(self, repo: str, tier: str) -> ReleaseRow | None:
        """The most recent release that deployed to, or rolled back, `tier`."""
        for row in self.store.releases_of_repo(repo):
            data = row.data
            if tier in data.get("deployed", []) or tier in data.get("rolledBack", []):
                return row
        return None

    def get(self, employee: Any, release_id: str) -> dict[str, Any]:
        row = self.store.release(release_id)
        if row is None or row.owner_id != employee.id:
            raise ReleaseError("release not found")
        return view(row)

    def list_of(self, employee: Any) -> list[dict[str, Any]]:
        return [view(r) for r in self.store.releases_of(employee.id)]

    def cancel(self, employee: Any, release_id: str) -> dict[str, Any]:
        """Stops before the next step and closes a waiting approval. A command already running
        (a deploy in progress) is not interrupted."""
        row = self.store.release(release_id)
        if row is None or row.owner_id != employee.id:
            raise ReleaseError("release not found")
        if row.state not in ACTIVE:
            raise ReleaseError(f"the release is already {row.state}")
        if release_id in self._cancel:
            self._cancel[release_id].set()
        else:
            # Running in another process (or lost): it sees the state on its next step.
            data = dict(row.data, cancelRequested=True)
            self.store.save_release(release_id, row.state, data)
        self._audit(row, "cancellation requested by the owner", actor=employee.id)
        return view(self.store.release(release_id) or row)

    # ---- lifecycle -----------------------------------------------------------------------------

    def recover(self) -> int:
        """Marks releases nobody is driving any more as `interrupted` and frees their locks. A
        release is never resumed: its deploy commands could repeat external effects."""
        count = 0
        for row in self.store.releases_in(ACTIVE):
            if row.id in self._tasks or now_ms() - row.updated_at < STALE_MS:
                continue
            data = dict(row.data, error="MAD stopped during the release; nothing is resumed automatically")
            for step in data["steps"]:
                if step["status"] in ("running", "waiting"):
                    step["status"] = "interrupted"
                    if step.get("approvalId"):
                        self.store.close_pending(step["approvalId"], "cancelled")
            self.store.save_release(row.id, "interrupted", data)
            self.store.unlock_environments(row.id)
            self._audit(row, "interrupted: no process was driving it")
            count += 1
        return count

    async def stop(self) -> None:
        for event_ in self._cancel.values():
            event_.set()
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def _start(self, release_id: str) -> None:
        self._cancel[release_id] = asyncio.Event()
        task = asyncio.get_running_loop().create_task(self._drive(release_id))
        self._tasks[release_id] = task

    async def wait(self, release_id: str) -> None:
        """Tests: until the release driven here finishes."""
        task = self._tasks.get(release_id)
        if task is not None:
            await task

    # ---- running -------------------------------------------------------------------------------

    async def _drive(self, release_id: str) -> None:
        row = self.store.release(release_id)
        assert row is not None
        data = dict(row.data, instance=self.s.instance_id)
        state = "running"
        heartbeat = asyncio.get_running_loop().create_task(self._heartbeat(release_id))
        locked = False
        try:
            self._save(row, state, data)
            if not self.store.lock_environments(row.repo, data["chain"], release_id):
                self.recover()
                if not self.store.lock_environments(row.repo, data["chain"], release_id):
                    raise _Stop("failed", "another release is deploying to one of these environments")
            locked = True
            state = await (self._run_rollback if data.get("kind") == "rollback" else self._run)(row, data)
        except _Stop as stop:
            state, data["error"] = stop.state, stop.reason
        except asyncio.CancelledError:
            state, data["error"] = "interrupted", "MAD stopped during the release; nothing is resumed automatically"
            for step in data["steps"]:
                if step["status"] in ("running", "waiting"):
                    step["status"] = "interrupted"
        except Exception as e:
            log.exception("release %s failed", release_id)
            state, data["error"] = "failed", redact(f"{type(e).__name__}: {e}")[:500]
        finally:
            heartbeat.cancel()
            if locked:
                self.store.unlock_environments(release_id)
            with contextlib.suppress(Exception):
                await self.code.git.remove_goal(release_id)
            self._save(row, state, data)
            metrics.RELEASES.labels(data.get("kind", "release"), state).inc()
            self._audit(row, f"finished: {state}" + (f" ({data['error']})" if data.get("error") else ""))
            self._tasks.pop(release_id, None)
            self._cancel.pop(release_id, None)

    async def _run(self, row: ReleaseRow, data: dict[str, Any]) -> str:
        cfg = self.code.repo(row.repo, row.department_id)
        if cfg is None:
            raise _Stop("failed", "the repository is no longer available to this department")
        steps = {s["id"]: s for s in data["steps"]}

        # The commit: fetched into the mirror and on the repository's branch.
        self._check_cancel(row, data)
        step = self._begin(row, data, steps["resolveCommit"])
        try:
            await self.code.git.sync(row.repo, cfg)
        except GitError as e:
            self._end(row, data, step, "failed", summary=redact(str(e))[:300])
            raise _Stop("failed", "could not fetch the repository") from e
        known, refs = await self.code.git.resolve_commit(row.repo, row.commit)
        if not known or f"origin/{cfg.branch}" not in refs:
            self._end(row, data, step, "failed", summary=f"not on origin/{cfg.branch}")
            raise _Stop("failed", f"the commit is not on the repository's branch {cfg.branch}")
        self._end(row, data, step, "passed", summary=f"on origin/{cfg.branch}")

        self._check_cancel(row, data)
        step = self._begin(row, data, steps["checkout"])
        try:
            await self.code.git.worktree(row.repo, cfg, row.id, "release", start_commit=row.commit)
        except GitError as e:
            self._end(row, data, step, "failed", summary=redact(str(e))[:300])
            raise _Stop("failed", "could not check out the commit") from e
        relative = f"tasks/{row.id}/release"
        self._end(row, data, step, "passed")

        for step in [s for s in data["steps"] if s["kind"] == "check"]:
            self._check_cancel(row, data)
            if not await self._command(row, data, step, self.code.runner, relative):
                raise _Stop("failed", f"check `{step['command']}` failed at this commit")

        if (build := steps.get("build")) is not None:
            # Built and published once: every environment deploys exactly this artifact.
            self._check_cancel(row, data)
            out = await self._command(row, data, build, self.deploy_runner, relative, report=True)
            if out is None:
                raise _Stop("failed", f"the build `{build['command']}` failed")
            artifact = parse_artifact(out)
            if artifact is None:
                build["status"] = "failed"
                self._save(row, "running", data)
                raise _Stop(
                    "failed", "the build did not report an immutable artifact (a reference with @sha256 digest)"
                )
            data["artifact"] = artifact
            self._save(row, "running", data)
            self._audit(row, f"artifact {artifact['reference']}")

        for tier in data["chain"]:
            env = cfg.environments[tier]  # type: ignore[index]
            if not env.deployable:
                raise _Stop("failed", f"the {tier} environment has no deploy command any more")
            approval = steps.get(f"approval:{tier}")
            if approval is not None or needs_approval(tier, env):
                if approval is None:
                    raise _Stop("failed", f"{tier} now requires an approval; request the release again")
                self._check_cancel(row, data)
                await self._approve(row, data, approval, tier, env.deploy or "")
            self._check_cancel(row, data)
            deployed = await self._command(row, data, steps[f"deploy:{tier}"], self.deploy_runner, relative)
            if deployed and data.get("artifact"):
                steps[f"deploy:{tier}"]["artifact"] = data["artifact"]["reference"]
            healthy = deployed and await self._command(row, data, steps[f"health:{tier}"], self.deploy_runner, relative)
            if not healthy:
                if not deployed:
                    self._skip(row, data, steps[f"health:{tier}"])
                return await self._rollback(row, data, tier, env.rollback, relative)
            data["deployed"].append(tier)
            self._save(row, "running", data)
            self._audit(row, f"{tier}: deployed and healthy")
        return "succeeded"

    async def _run_rollback(self, row: ReleaseRow, data: dict[str, Any]) -> str:
        cfg = self.code.repo(row.repo, row.department_id)
        if cfg is None:
            raise _Stop("failed", "the repository is no longer available to this department")
        tier = data["chain"][0]
        env = cfg.environments.get(tier)  # type: ignore[call-overload]
        if env is None or env.rollback is None or env.health_check is None:
            raise _Stop("failed", f"the {tier} environment has no rollback command any more")
        if (latest := self._last_change(row.repo, tier)) is None or latest.id != data["rollbackOf"]:
            raise _Stop("failed", f"a later release changed {tier}; nothing was rolled back")
        steps = {s["id"]: s for s in data["steps"]}
        self._check_cancel(row, data)
        step = self._begin(row, data, steps["checkout"])
        try:
            await self.code.git.sync(row.repo, cfg)
            await self.code.git.worktree(row.repo, cfg, row.id, "release", start_commit=row.commit)
        except GitError as e:
            self._end(row, data, step, "failed", summary=redact(str(e))[:300])
            raise _Stop("failed", "could not check out the released commit") from e
        relative = f"tasks/{row.id}/release"
        self._end(row, data, step, "passed")
        if (approval := steps.get(f"approval:{tier}")) is not None:
            self._check_cancel(row, data)
            await self._approve(row, data, approval, tier, env.rollback, operation="rollback")
        self._check_cancel(row, data)
        if not await self._command(row, data, steps[f"rollback:{tier}"], self.deploy_runner, relative):
            self._skip(row, data, steps[f"health:{tier}"])
            data["error"] = f"the {tier} rollback failed: {tier} needs a person"
            return "failed"
        data["rolledBack"].append(tier)
        if not await self._command(row, data, steps[f"health:{tier}"], self.deploy_runner, relative):
            data["error"] = f"{tier} was rolled back but does not pass its health check: it needs a person"
            return "failed"
        self._audit(row, f"{tier}: rolled back and healthy")
        return "succeeded"

    async def _approve(
        self,
        row: ReleaseRow,
        data: dict[str, Any],
        step: dict[str, Any],
        tier: str,
        command: str,
        operation: str = "deploy",
    ) -> None:
        verb = "roll back" if operation == "rollback" else "deploy"
        action = Action(
            kind=operation,
            cls=ActionClass.EXTERNAL_SIDE_EFFECT,
            actor="mad",
            target=f"{row.repo}:{tier}",
            summary=f"{verb} {row.repo}@{row.commit[:12]} " + ("in" if operation == "rollback" else "to") + f" {tier}",
            risk=Risk.HIGH,
            tags=frozenset({"production"}) if tier == "production" else frozenset(),
            detail={"releaseId": row.id, "commit": row.commit, "environment": tier, "command": command},
        )
        card = {
            "kind": "deploy",
            "operation": operation,
            "repo": row.repo,
            "environment": tier,
            "commit": row.commit,
            "releaseId": row.id,
        }
        scope = _Scope(row.id, row.owner_id)
        approval = self.approvals.open(scope, None, "approval", card, action)  # type: ignore[arg-type]
        step.update(status="waiting", approvalId=approval["id"], actionHash=approval["actionHash"], startedAt=now_ms())
        self._save(row, "waitingApproval", data)
        self.bus.publish(row.owner_id, event("approval", approval=approval))
        result, outcome = await self.approvals.wait(approval, "approval", self._cancel[row.id])
        step["finishedAt"] = now_ms()
        if outcome == "decided" and result is True:
            step["status"] = "approved"
            self._save(row, "running", data)
            self._audit(row, f"{tier}: {operation} approved (hash {approval['actionHash'][:16]})", actor=row.owner_id)
            return
        step["status"] = {"decided": "denied", "cancelled": "cancelled"}.get(outcome, "expired")
        self._save(row, "running", data)
        self._audit(row, f"{tier}: {operation} {step['status']}")
        noun = "rollback" if operation == "rollback" else "deployment"
        raise _Stop("cancelled", f"the {tier} {noun} was {step['status']}; nothing ran there")

    async def _rollback(
        self, row: ReleaseRow, data: dict[str, Any], tier: str, command: str | None, relative: str
    ) -> str:
        failed = f"the {tier} deployment did not pass its health check"
        if command is None:
            data["error"] = f"{failed}; no rollback command is configured: {tier} may run the failed version"
            return "failed"
        step = {"id": f"rollback:{tier}", "kind": "rollback", "environment": tier, "command": command}
        data["steps"].append(step)
        if await self._command(row, data, step, self.deploy_runner, relative):
            data["rolledBack"].append(tier)
            data["error"] = f"{failed}; rolled back"
            return "rolledBack"
        data["error"] = f"{failed} and its rollback failed: {tier} needs a person"
        return "failed"

    async def _command(
        self,
        row: ReleaseRow,
        data: dict[str, Any],
        step: dict[str, Any],
        runner: Runner,
        relative: str,
        *,
        report: bool = False,
    ) -> Any:
        """Runs one step's command with the release variables. True/False, or with `report` the
        artifact report the command wrote (None when it failed)."""
        self._begin(row, data, step)
        artifact = (data.get("artifact") or {}).get("reference", "")
        env = {
            "MAD_RELEASE_ID": row.id,
            "MAD_RELEASE_COMMIT": row.commit,
            "MAD_RELEASE_ENVIRONMENT": step.get("environment", ""),
            "MAD_RELEASE_ARTIFACT": artifact,
        }
        try:
            out = await runner.run(row.repo, step["command"], relative, env)
        except RunnerError as e:
            self._end(row, data, step, "failed", summary=redact(str(e))[:300])
            return None if report else False
        result = out.result
        tail = redact((result.stdout + ("\n" + result.stderr if result.stderr else "")).strip())[-OUTPUT_TAIL:]
        self._end(
            row,
            data,
            step,
            "passed" if result.ok else "failed",
            exitCode=result.exit_code,
            durationS=round(result.duration_s, 3),
            timedOut=result.timed_out,
            output=tail,
        )
        if report:
            return (out.artifact or "") if result.ok else None
        return result.ok

    # ---- records -------------------------------------------------------------------------------

    def _check_cancel(self, row: ReleaseRow, data: dict[str, Any]) -> None:
        stored = self.store.release(row.id)
        if self._cancel[row.id].is_set() or (stored is not None and stored.data.get("cancelRequested")):
            for step in data["steps"]:
                if step["status"] == "pending":
                    step["status"] = "skipped"
            raise _Stop("cancelled", "cancelled by the owner")

    def _begin(self, row: ReleaseRow, data: dict[str, Any], step: dict[str, Any]) -> dict[str, Any]:
        step.update(status="running", startedAt=now_ms())
        self._save(row, "running", data)
        return step

    def _end(self, row: ReleaseRow, data: dict[str, Any], step: dict[str, Any], status: str, **extra: Any) -> None:
        step.update(status=status, finishedAt=now_ms(), **{k: v for k, v in extra.items() if v is not None})
        self._save(row, "running", data)
        metrics.RELEASE_STEPS.labels(step["kind"], status).inc()
        if "durationS" in extra and step.get("environment"):
            metrics.RELEASE_COMMAND_SECONDS.labels(step["kind"], step["environment"]).observe(extra["durationS"])
        detail = f"{step['id']}: {status}"
        if "exitCode" in extra:
            detail += f" (exit {extra['exitCode']}, {extra.get('durationS', 0)} s)"
        self._audit(row, detail)

    def _skip(self, row: ReleaseRow, data: dict[str, Any], step: dict[str, Any]) -> None:
        step["status"] = "skipped"
        self._save(row, "running", data)

    def _save(self, row: ReleaseRow, state: str, data: dict[str, Any]) -> None:
        stored = self.store.release(row.id)
        if stored is not None and stored.data.get("cancelRequested"):
            data["cancelRequested"] = True
        self.store.save_release(row.id, state, data)
        saved = self.store.release(row.id)
        if saved is not None:
            self.bus.publish(row.owner_id, event("release", release=view(saved)))

    def _audit(self, row: ReleaseRow, detail: str, *, actor: str = "mad") -> None:
        self.store.audit(row.id, row.owner_id, "release", None, detail, actor=actor, department_id=row.department_id)

    async def _heartbeat(self, release_id: str) -> None:
        """Keeps `updated_at` fresh while a long command runs, so no other process takes the
        release for lost."""
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            row = self.store.release(release_id)
            if row is None or row.state in FINAL:
                return
            self.store.save_release(release_id, row.state, row.data)


_DIGEST = re.compile(r"[a-z0-9][a-z0-9._/:-]{0,250}@sha256:([0-9a-f]{64})")


def parse_artifact(text: str) -> dict[str, Any] | None:
    """The build's report: a reference pinned by digest (tags alone are mutable), plus an optional SBOM."""
    try:
        report = json.loads(text) if text else None
    except ValueError:
        return None
    if not isinstance(report, dict) or not isinstance(report.get("reference"), str):
        return None
    match = _DIGEST.fullmatch(report["reference"].strip())
    if match is None:
        return None
    sbom = report.get("sbom")
    return {
        "reference": match.group(0),
        "digest": f"sha256:{match.group(1)}",
        "sbom": sbom[:300] if isinstance(sbom, str) and sbom.strip() else None,
    }


class _Stop(Exception):
    def __init__(self, state: str, reason: str):
        super().__init__(reason)
        self.state = state
        self.reason = reason
