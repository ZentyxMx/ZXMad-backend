"""Owner-scoped snapshots of recorded execution, distinct from document citations.

The digest identifies the snapshot's content; it is not a signature or an audit-chain proof.
Missing receipts never imply a successful check or an applied change.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from pydantic import Field

from .chat_mode import client_outcome
from .learning import LearningReport, controller_checks
from .models import Camel, Goal, ProviderReceipt, SkillRef, Task, TaskState, Usage, WorkflowStep, now_ms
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


class ClientReceipt(Camel):
    id: str
    task_id: str | None
    tool: str
    source: Literal["pc", "integration", "mcp", "client"]
    outcome: Literal["ok", "failed", "denied", "pending", "cancelled", "expired", "error"]
    target: str
    destination: str
    action_hash: str
    created_at: int
    expires_at: int
    decided_at: int | None
    result_sha256: str | None


def client_receipt(row: PendingRow, at: int) -> ClientReceipt:
    """Only a decided client reply can report execution; approval alone cannot."""
    tool = str(row.view.get("tool") or "")[:256]
    args = row.view.get("args")
    args = args if isinstance(args, dict) else {}
    outcome = "error"
    if row.status == "answered" and row.decided_at is not None:
        outcome, _ = client_outcome(row.answer)
    elif row.status in {"pending", "cancelled", "expired", "denied"}:
        outcome = "expired" if row.status == "pending" and row.expires_at <= at else row.status
    return ClientReceipt(
        id=row.id,
        task_id=row.task_id,
        tool=tool,
        source="pc"
        if tool.startswith("pc_")
        else "integration"
        if tool.startswith("int_")
        else "mcp"
        if tool.startswith("mcp_")
        else "client",
        outcome=outcome,
        # Never copy credentials, command bodies or arbitrary integration/MCP arguments.
        target=str(args.get("path") or args.get("source") or args.get("cwd") or "")[:2000]
        if tool.startswith("pc_")
        else "",
        destination=str(args.get("destination") or "")[:2000] if tool == "pc_move" else "",
        action_hash=row.action_hash,
        created_at=row.created_at,
        expires_at=row.expires_at,
        decided_at=row.decided_at,
        result_sha256=hashlib.sha256(row.answer.encode()).hexdigest() if row.answer is not None else None,
    )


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
    provider: str | None = None
    model: str | None = None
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
    snapshot_sha256: str | None = None
    client_receipts: list[ClientReceipt] = Field(default_factory=list)
    client_receipts_truncated: bool = False
    provider_receipts: list[ProviderReceipt] = Field(default_factory=list)
    provider_receipts_truncated: bool = False
    goal_approvals: list[ApprovalReceipt] = Field(default_factory=list)


def approval_receipt(row: PendingRow) -> ApprovalReceipt:
    return ApprovalReceipt(
        approval_id=row.id,
        action_hash=row.action_hash,
        kind=str(row.view.get("kind", "approval")),
        status=row.status,
        created_at=row.created_at,
        expires_at=row.expires_at,
        decided_at=row.decided_at,
    )


def evidence_context(goal: Goal, approvals: list[PendingRow], clients: list[PendingRow]) -> dict[str, Any]:
    """Bounded goal-level receipts and a cursor guard, never a signed execution proof."""
    at = now_ms()
    # client_calls_of returns oldest to newest among the retained recent rows.
    receipts = [client_receipt(row, at) for row in clients[-128:]]
    approval_data = [approval_receipt(row) for row in approvals[:500]]
    context = {
        "client_receipts": receipts,
        "client_receipts_truncated": len(clients) > 128,
        "provider_receipts": goal.provider_receipts,
        "provider_receipts_truncated": goal.provider_receipts_total > len(goal.provider_receipts),
        "goal_approvals": [approval_receipt(row) for row in approvals[:500] if row.task_id is None],
    }
    digest = hashlib.sha256(
        json.dumps(
            {
                "goal": goal.dump(),
                "approvals": [row.dump() for row in approval_data],
                "clients": [row.dump() for row in receipts],
                "clientsTruncated": len(clients) > 128,
                "approvalsTruncated": len(approvals) > 500,
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return {**context, "snapshot_sha256": digest}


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
        approvals=[approval_receipt(a) for a in approvals if a.task_id == task.id],
        review=diff.get("review"),
        cost_usd=task.cost_usd,
        usage=task.usage,
        verification=verification,
        error=task.error,
        provider=task.provider,
        model=task.model,
    )
    body = evidence.dump()
    body.pop("snapshotSha256")
    evidence.snapshot_sha256 = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    return evidence
