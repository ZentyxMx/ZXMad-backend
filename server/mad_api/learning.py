"""Eligibility from recorded evidence only; memory never grants tools or permissions."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from .models import Camel, Goal, Task


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def answer_digest(answer: str) -> str:
    return hashlib.sha256(answer.encode()).hexdigest()


def controller_checks(task: Task) -> dict[str, dict[str, Any]]:
    """Only the latest controller records within this execution attempt count."""
    return {
        r["command"]: r
        for r in task.tests
        if task.started_at is not None
        and isinstance(r.get("at"), int)
        and r["at"] >= task.started_at
        and (
            r.get("phase") in ("regression", "workflow verification") or str(r.get("phase", "")).startswith("attempt ")
        )
        and isinstance(r.get("command"), str)
        and r["command"]
    }


def checks_match_tree(task: Task, tree: str, commands: list[str]) -> bool:
    latest = controller_checks(task)
    return bool(tree and commands) and all(
        command in latest and latest[command].get("passed") is True and latest[command].get("repositoryTree") == tree
        for command in commands
    )


LearningReason = Literal["goalIncomplete", "answerUnverified", "tasksIncomplete", "sourcesUnverified", "codeUnverified"]


class LearningReport(Camel):
    schema_version: int = 1
    eligible: bool
    reasons: list[LearningReason]
    answer_sha256: str | None
    goal_sha256: str
    evidence_refs: list[str]
    code_task_ids: list[str]
    # Identifies this decision's content, not a signature or proof of correctness.
    snapshot_sha256: str = ""


def learning_report(goal: Goal) -> LearningReport:
    from .project_architect import PROJECT_WORKFLOW, delivery_verified

    reasons: list[LearningReason] = []
    answer_sha = answer_digest(goal.answer) if goal.answer else None
    if goal.state != "done" or not goal.answer:
        reasons.append("goalIncomplete")
    v = goal.verification
    if not (
        answer_sha
        and goal.verification_answer_sha256 == answer_sha
        and v
        and v.supported > 0
        and not v.unsupported
        and not v.contradicted
        and v.claims
        and all(c.status == "supported" for c in v.claims)
    ):
        reasons.append("answerUnverified")
    planned = [t for t in goal.tasks if t.kind == "planned"]
    if not planned or any(t.state != "done" or t.error for t in planned):
        reasons.append("tasksIncomplete")
    evidence = {e.id: e for e in goal.evidence}
    refs = sorted({s for c in v.claims for s in c.sources}) if v else []
    # A remembered answer cannot certify another remembered answer.
    if (
        not v
        or not v.claims
        or any(
            not c.sources or any(s not in evidence or evidence[s].trust == "memory" for s in c.sources)
            for c in v.claims
        )
    ):
        reasons.append("sourcesUnverified")
    code = [t for t in planned if t.agent == "code" and t.template_id != "code-reviewer"]
    if goal.workflow == PROJECT_WORKFLOW and not delivery_verified(goal):
        reasons.append("codeUnverified")
    for task in code:
        diff = task.diff or {}
        review = diff.get("review") or {}
        commands = diff.get("requiredChecks")
        if not (
            task.state == "done"
            and task.template_id
            and task.repository_result_commit
            and diff.get("commit") == task.repository_result_commit
            and diff.get("sha256")
            and review.get("status") == "approved"
            and review.get("templateId") == "code-reviewer"
            and review.get("diffSha256") == diff["sha256"]
            and isinstance(commands, list)
            and all(isinstance(c, str) for c in commands)
            and checks_match_tree(task, diff.get("tree", ""), commands)
        ):
            if "codeUnverified" not in reasons:
                reasons.append("codeUnverified")
            break
    report = LearningReport(
        eligible=not reasons,
        reasons=reasons,
        answer_sha256=answer_sha,
        goal_sha256=digest(
            {
                "goalId": goal.id,
                "ownerId": goal.owner_id,
                "departmentId": goal.department_id,
                "state": goal.state,
                "question": goal.text,
                "repo": goal.repo,
                "answer": goal.answer,
                "planHash": goal.plan_hash,
                "workflow": goal.workflow,
                **(
                    {"projectBlueprint": goal.project_blueprint, "projectDelivery": goal.project_delivery}
                    if goal.workflow == PROJECT_WORKFLOW
                    else {}
                ),
                "verification": v.dump() if v else None,
                "verificationAnswerSha256": goal.verification_answer_sha256,
                "evidence": [e.dump() for e in goal.evidence],
                "tasks": [
                    {
                        "id": t.id,
                        "agent": t.agent,
                        "templateId": t.template_id,
                        "templateVersion": t.template_version,
                        "instructions": t.instructions,
                        "result": t.result,
                        "state": t.state,
                        "error": t.error,
                        "attempts": t.attempts,
                        "startedAt": t.started_at,
                        "skills": [s.dump() for s in t.skills],
                        "checks": controller_checks(t),
                        "diff": t.diff,
                        "resultCommit": t.repository_result_commit,
                    }
                    for t in planned
                ],
            }
        ),
        evidence_refs=refs,
        code_task_ids=[t.id for t in code],
    )
    body = report.dump()
    body.pop("snapshotSha256")
    report.snapshot_sha256 = digest(body)
    return report
