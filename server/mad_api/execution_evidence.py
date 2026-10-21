"""Owner-scoped snapshots of recorded execution, distinct from document citations.

The digest identifies the snapshot's content; it is not a signature or an audit-chain proof.
Missing receipts never imply a successful check or an applied change.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from .learning import LearningReport, controller_checks
from .models import Camel, Goal, SkillRef, Task, TaskState, Usage, WorkflowStep
from .store import PendingRow


class ApprovalReceipt(Camel):
    approval_id: str
    action_hash: str
    kind: str
    status: str
    created_at: int
    expires_at: int
    decided_at: int | None


class TestSummary(Camel):
    recorded_runs: int
    latest_commands: int
    passed_commands: int
    failed_commands: int
    records: list[dict[str, Any]]


class ExecutionEvidence(Camel):
    id: str
    goal_id: str
    task_id: str
    agent_id: str
    template_id: str | None
    template_version: int | None
    skills: list[SkillRef]
    workflow_steps: list[WorkflowStep]
    repository_parent_task_id: str | None
    repository_parent_task_ids: list[str]
    repository_base_commit: str | None
    repository_merge_parents: list[str]
    repository_result_commit: str | None
    expires_at: int | None
    token_budget: int | None
    budget_usd: float | None
    environment: str
    timestamp: int
    status: TaskState
    attempts: int
    artifact_refs: list[str]
    log_refs: list[str]
    commit_sha: str | None
    diff_sha256: str | None
    change_status: Literal["none", "proposed", "committed", "pushed"]
    test_summary: TestSummary
    approvals: list[ApprovalReceipt]
    review: dict[str, Any] | None
    cost_usd: float
    usage: Usage
    verification: Literal["unverified", "checksPassed", "checksFailed"]
    error: str | None
    snapshot_sha256: str = ""


class EvidencePage(Camel):
    project: dict[str, Any] | None = None
    schema_version: int = 1
    goal_id: str
    total: int
    offset: int
    next_offset: int | None
    approvals_truncated: bool
    learning: LearningReport | None = None
    workflow: str | None = None
    items: list[ExecutionEvidence]


def task_evidence(goal: Goal, task: Task, approvals: list[PendingRow]) -> ExecutionEvidence:
    # Agent-invoked commands remain visible, but only controller checks count as verification.
    # Use the latest controller record per command in the current execution attempt.
    latest = controller_checks(task)
    passed = sum(r.get("passed") is True for r in latest.values())
    failed = sum(r.get("passed") is False for r in latest.values())
    verification = "unverified"
    if failed:
        verification = "checksFailed"
    elif latest and passed == len(latest) and task.state == "done":
        verification = "checksPassed"
    diff = task.diff or {}
    artifacts = {a.id for a in goal.artifacts if a.task_id == task.id}
    evidence = ExecutionEvidence(
        id=f"{goal.id}:{task.id}",
        goal_id=goal.id,
        task_id=task.id,
        agent_id=task.agent,
        template_id=task.template_id,
        template_version=task.template_version,
        skills=task.skills,
        workflow_steps=task.workflow_steps,
        repository_parent_task_id=task.repository_parent_task_id,
        repository_parent_task_ids=task.repository_parent_task_ids,
        repository_base_commit=task.repository_base_commit,
        repository_merge_parents=task.repository_merge_parents,
        repository_result_commit=task.repository_result_commit,
        expires_at=task.expires_at,
        token_budget=task.token_budget,
        budget_usd=task.budget_usd,
        environment=task.execution_environment,
        timestamp=task.ended_at or goal.updated_at,
        status=task.state,
        attempts=task.attempts,
        artifact_refs=[f"/v1/goals/{goal.id}/artifacts/{a}" for a in task.artifacts if a in artifacts],
        log_refs=[f"/v1/goals/{goal.id}/tasks/{task.id}/logs"],
        commit_sha=diff.get("commit"),
        diff_sha256=diff.get("sha256"),
        change_status=(
            "pushed"
            if diff.get("pushed") and diff.get("commit")
            else "committed"
            if diff.get("commit")
            else "proposed"
            if diff.get("files")
            else "none"
        ),
        test_summary=TestSummary(
            recorded_runs=len(task.tests),
            latest_commands=len(latest),
            passed_commands=passed,
            failed_commands=failed,
            records=task.tests,
        ),
        approvals=[
            ApprovalReceipt(
                approval_id=a.id,
                action_hash=a.action_hash,
                kind=str(a.view.get("kind", "approval")),
                status=a.status,
                created_at=a.created_at,
                expires_at=a.expires_at,
                decided_at=a.decided_at,
            )
            for a in approvals
            if a.task_id == task.id
        ],
        review=diff.get("review"),
        cost_usd=task.cost_usd,
        usage=task.usage,
        verification=verification,
        error=task.error,
    )
    body = evidence.dump()
    body.pop("snapshotSha256")
    evidence.snapshot_sha256 = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    return evidence
