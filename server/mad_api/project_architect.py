"""Structured project design and commit-bound delivery records; never execution permissions."""

from __future__ import annotations

import json
import re
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .learning import checks_match_tree, controller_checks, digest
from .models import Camel, Goal

PROJECT_WORKFLOW = "project-v1"
MAX_BLUEPRINT_CHARS = 32_000
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1_000)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
DeliverableKind = Literal["code", "readme", "dockerfile", "compose", "openapi", "tests", "install"]
AssessmentStatus = Literal["supported", "partial", "notMet", "unverified"]
KINDS = {"code", "readme", "dockerfile", "compose", "openapi", "tests", "install"}


class Strict(Camel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Requirement(Strict):
    id: Identifier
    description: Text
    acceptance: list[Short] = Field(min_length=1, max_length=8)


class Decision(Strict):
    id: Identifier
    decision: Text
    rationale: Text
    alternatives: list[Short] = Field(min_length=1, max_length=5)


class Entity(Strict):
    name: Short
    fields: list[Short] = Field(min_length=1, max_length=30)
    relationships: list[Short] = Field(max_length=15)


class ApiOperation(Strict):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
    path: Annotated[str, StringConstraints(pattern=r"^/[^\s]{0,249}$")]
    summary: Short
    request: Text
    response: Text


class Milestone(Strict):
    title: Short
    requirement_ids: list[Identifier] = Field(min_length=1, max_length=30)
    acceptance: Text


class ProjectRisk(Strict):
    description: Text
    mitigation: Text


def safe_file_path(value: str) -> bool:
    # Exact Git paths only: no pathspec magic/globs, traversal, shell syntax or directories.
    return bool(
        re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", value)
        and len(value) <= 200
        and all(part not in (".", "..", ".git") for part in value.split("/"))
    )


class Deliverable(Strict):
    kind: DeliverableKind
    paths: list[str] = Field(max_length=12)
    required: bool
    exemption: Annotated[str, StringConstraints(max_length=1_000)]

    @model_validator(mode="after")
    def validate_delivery(self) -> Deliverable:
        if len(set(self.paths)) != len(self.paths) or any(not safe_file_path(p) for p in self.paths):
            raise ValueError("deliverables require unique, exact relative file paths")
        if self.required:
            if not self.paths or self.exemption.strip():
                raise ValueError("required deliverables need paths and no exemption")
        elif self.kind not in ("compose", "openapi") or not self.exemption.strip() or self.paths:
            raise ValueError("only compose/OpenAPI may be omitted, with an explicit reason and no paths")
        return self


class ProjectBlueprint(Strict):
    schema_version: Literal[1]
    requirements: list[Requirement] = Field(min_length=1, max_length=30)
    questions: list[Short] = Field(max_length=3)
    decisions: list[Decision] = Field(min_length=1, max_length=12)
    architecture: Text
    data_model_notes: Text
    data_model: list[Entity] = Field(max_length=20)
    api_notes: Text
    api_contract: list[ApiOperation] = Field(max_length=40)
    milestones: list[Milestone] = Field(min_length=1, max_length=15)
    risks: list[ProjectRisk] = Field(min_length=1, max_length=15)
    deliverables: list[Deliverable] = Field(min_length=7, max_length=7)

    @model_validator(mode="after")
    def validate_references(self) -> ProjectBlueprint:
        ids = {r.id for r in self.requirements}
        if len(ids) != len(self.requirements) or len({d.id for d in self.decisions}) != len(self.decisions):
            raise ValueError("requirement and decision IDs must be unique")
        covered = {r for m in self.milestones for r in m.requirement_ids}
        if covered != ids:
            raise ValueError("milestones must cover exactly the declared requirements")
        criteria = [
            (requirement.id, criterion) for requirement in self.requirements for criterion in requirement.acceptance
        ]
        if len(criteria) != len(set(criteria)):
            raise ValueError("acceptance criteria must be unique within each requirement")
        if {d.kind for d in self.deliverables} != KINDS:
            raise ValueError("each deliverable kind must be declared once")
        paths = [path for deliverable in self.deliverables for path in deliverable.paths]
        if len(paths) != len(set(paths)):
            raise ValueError("a deliverable path may belong to only one category")
        if self.api_contract and not next(d.required for d in self.deliverables if d.kind == "openapi"):
            raise ValueError("a declared API requires an OpenAPI deliverable")
        return self


class AssessmentClaim(Strict):
    requirement_id: Identifier
    criterion: Short
    status: AssessmentStatus
    rationale: Text
    evidence: list[Annotated[str, StringConstraints(min_length=1, max_length=250)]] = Field(max_length=8)


class AssessmentOutput(Strict):
    summary: Text
    claims: list[AssessmentClaim] = Field(min_length=1, max_length=240)


def parse_blueprint(text: str) -> ProjectBlueprint:
    if len(text) > MAX_BLUEPRINT_CHARS:
        raise ValueError("project blueprint exceeds 32000 characters")
    return ProjectBlueprint.model_validate_json(text)


def blueprint_prompt() -> str:
    return (
        "\nProject design output contract: return ONLY a JSON object matching this schema (maximum 32000 characters). "
        "Describe requirements, ADRs, data model, API, milestones, risks and exact deliverable file paths. "
        "Use questions only for unresolved requirements that prevent implementation (maximum three). "
        "Do not invent answers or request credentials. Explain absent data models/APIs in their notes. "
        "Compose is optional; OpenAPI is required when there is an API. MAD creates the evidence manifest itself. "
        "This design does not authorize tools, commands, deployment or external services.\n"
        + json.dumps(ProjectBlueprint.model_json_schema(by_alias=True), ensure_ascii=False)
    )


def assessment_prompt() -> str:
    return (
        "\nAcceptance assessment output contract: return ONLY JSON with summary and one claim for EVERY "
        "acceptance criterion, using its exact requirementId and criterion text. Claim status is one of "
        "supported, partial, notMet, unverified. Cite only evidence references supplied below, formatted "
        "as check:<exact command> or file:<exact path>. Use supported only when citing a passing controller "
        "check for this exact tree. File presence alone does not prove behavior. Use partial/notMet only with "
        "relevant recorded evidence; otherwise use unverified with no evidence. This is an assessor judgment, "
        "not a human approval or proof of requirement satisfaction."
    )


def parse_project_assessment(text: str, goal: Goal, assessed_at: int) -> dict:
    if len(text) > 32_000:
        raise ValueError("project assessment exceeds 32000 characters")
    try:
        output = AssessmentOutput.model_validate_json(text)
    except ValidationError as e:
        raise ValueError("project assessment does not match the structured output contract") from e

    if not delivery_current(goal):
        raise ValueError("project delivery is not current")
    try:
        blueprint = ProjectBlueprint.model_validate(goal.project_blueprint)
    except ValidationError as e:
        raise ValueError("project blueprint is invalid") from e
    delivery = goal.project_delivery
    writer = goal.task("implementation")
    evaluator = goal.task("assessment")
    if writer is None or evaluator is None or evaluator.id != "assessment":
        raise ValueError("project implementation or assessment task is missing")

    expected = [
        (requirement.id, criterion) for requirement in blueprint.requirements for criterion in requirement.acceptance
    ]
    observed = [(claim.requirement_id, claim.criterion) for claim in output.claims]
    if len(set(observed)) != len(observed) or set(observed) != set(expected) or len(observed) != len(expected):
        raise ValueError("project assessment must cover each acceptance criterion exactly once")

    present_files = {
        item["path"]
        for entry in delivery.get("entries", [])
        for item in entry.get("files", [])
        if item.get("present") is True
    }
    checks = controller_checks(writer)
    tree = delivery["tree"]
    for claim in output.claims:
        check_refs: list[str] = []
        for reference in claim.evidence:
            kind, separator, value = reference.partition(":")
            if not separator or not value:
                raise ValueError("project assessment contains a malformed evidence reference")
            if kind == "file" and value in present_files:
                continue
            if kind == "check" and value in checks and checks[value].get("repositoryTree") == tree:
                check_refs.append(value)
                continue
            raise ValueError("project assessment cites evidence outside the approved commit and checks")
        if claim.status == "supported" and not any(checks[name].get("passed") is True for name in check_refs):
            raise ValueError("supported acceptance claims require a passing controller check for this tree")
        if claim.status in ("partial", "notMet") and not claim.evidence:
            raise ValueError("partial or notMet acceptance claims require recorded evidence")
        if claim.status == "unverified" and claim.evidence:
            raise ValueError("unverified acceptance claims must not cite evidence")

    check_receipts = [
        {
            "command": command,
            "passed": checks[command].get("passed") is True,
            "repositoryTree": checks[command].get("repositoryTree"),
        }
        for command in sorted(
            {reference[6:] for claim in output.claims for reference in claim.evidence if reference.startswith("check:")}
        )
    ]
    report = {
        "schemaVersion": 1,
        "blueprintSha256": delivery["blueprintSha256"],
        "commitSha": delivery["commitSha"],
        "tree": tree,
        "assessorTaskId": evaluator.id,
        "assessedAt": assessed_at,
        "summary": output.summary,
        "claims": [claim.dump() for claim in output.claims],
        "checks": check_receipts,
    }
    report["snapshotSha256"] = digest(report)
    return report


def delivery_current(goal: Goal) -> bool:
    report = goal.project_delivery
    task = goal.task("implementation")
    design = goal.task("design")
    if not report or not task or not design or design.state != "done" or task.state != "done":
        return False
    snapshot_sha = report.get("snapshotSha256")
    snapshot = {key: value for key, value in report.items() if key != "snapshotSha256"}
    diff = task.diff or {}
    return bool(
        isinstance(snapshot_sha, str)
        and re.fullmatch(r"[a-f0-9]{64}", snapshot_sha)
        and digest(snapshot) == snapshot_sha
        and report.get("blueprintSha256") == digest(goal.project_blueprint)
        and report.get("commitSha") == task.repository_result_commit == diff.get("commit")
        and report.get("tree") == diff.get("tree")
        and report.get("attempt") == task.attempts
        and report.get("startedAt") == task.started_at
        and report.get("diffSha256") == diff.get("sha256")
    )


def delivery_verified(goal: Goal) -> bool:
    if not delivery_current(goal):
        return False
    task = goal.task("implementation")
    assert task is not None
    diff = task.diff or {}
    review = diff.get("review") or {}
    commands = diff.get("requiredChecks")
    return bool(
        _delivery_manifest_complete(goal)
        and not goal.project_blueprint.get("questions")
        and review.get("status") == "approved"
        and review.get("templateId") == "code-reviewer"
        and review.get("diffSha256") == diff.get("sha256")
        and isinstance(commands, list)
        and all(isinstance(c, str) for c in commands)
        and checks_match_tree(task, diff.get("tree", ""), commands)
    )


def assessment_current(goal: Goal) -> bool:
    report = goal.project_assessment
    task = goal.task("assessment")
    if (
        not report
        or not task
        or task.state != "done"
        or not delivery_current(goal)
        or not _delivery_manifest_complete(goal)
    ):
        return False
    snapshot_sha = report.get("snapshotSha256")
    snapshot = {key: value for key, value in report.items() if key != "snapshotSha256"}
    delivery = goal.project_delivery
    if not (
        isinstance(snapshot_sha, str)
        and re.fullmatch(r"[a-f0-9]{64}", snapshot_sha)
        and digest(snapshot) == snapshot_sha
        and report.get("schemaVersion") == 1
        and report.get("assessorTaskId") == task.id
        and report.get("blueprintSha256") == delivery.get("blueprintSha256")
        and report.get("commitSha") == delivery.get("commitSha")
        and report.get("tree") == delivery.get("tree")
    ):
        return False
    try:
        blueprint = ProjectBlueprint.model_validate(goal.project_blueprint)
        claims = [AssessmentClaim.model_validate(item) for item in report.get("claims", [])]
    except (TypeError, ValidationError):
        return False
    expected = {
        (requirement.id, criterion) for requirement in blueprint.requirements for criterion in requirement.acceptance
    }
    observed = [(claim.requirement_id, claim.criterion) for claim in claims]
    if len(observed) != len(expected) or len(set(observed)) != len(observed) or set(observed) != expected:
        return False
    writer = goal.task("implementation")
    assert writer is not None
    checks = controller_checks(writer)
    expected_check_receipts = {
        command: {
            "command": command,
            "passed": checks[command].get("passed") is True,
            "repositoryTree": checks[command].get("repositoryTree"),
        }
        for command in {
            reference[6:]
            for claim in claims
            for reference in claim.evidence
            if isinstance(reference, str) and reference.startswith("check:")
        }
        if command in checks
    }
    if report.get("checks") != [expected_check_receipts[key] for key in sorted(expected_check_receipts)]:
        return False
    files = {
        item["path"]
        for entry in delivery.get("entries", [])
        for item in entry.get("files", [])
        if item.get("present") is True
    }
    for claim in claims:
        check_refs: list[str] = []
        for reference in claim.evidence:
            kind, separator, value = reference.partition(":")
            if not separator or not value:
                return False
            if kind == "file" and value in files:
                continue
            if kind == "check" and value in checks and checks[value].get("repositoryTree") == delivery.get("tree"):
                check_refs.append(value)
                continue
            return False
        if claim.status == "supported" and not any(checks[name].get("passed") is True for name in check_refs):
            return False
        if claim.status in ("partial", "notMet") and not claim.evidence:
            return False
        if claim.status == "unverified" and claim.evidence:
            return False
    return True


def _delivery_manifest_complete(goal: Goal) -> bool:
    report = goal.project_delivery
    blueprint = goal.project_blueprint
    deliverables = blueprint.get("deliverables")
    entries = report.get("entries")
    if report.get("filesComplete") is not True or not isinstance(deliverables, list) or not isinstance(entries, list):
        return False
    if len(entries) != len(deliverables):
        return False

    for deliverable, entry in zip(deliverables, entries, strict=True):
        if not isinstance(deliverable, dict) or not isinstance(entry, dict):
            return False
        if any(entry.get(key) != deliverable.get(key) for key in ("kind", "required", "exemption")):
            return False
        paths = deliverable.get("paths")
        files = entry.get("files")
        if not isinstance(paths, list) or not isinstance(files, list):
            return False
        if len(paths) != len(files):
            return False
        for path, receipt in zip(paths, files, strict=True):
            if not isinstance(receipt, dict) or receipt.get("path") != path or receipt.get("present") is not True:
                return False
            blob = receipt.get("blobId")
            size = receipt.get("size")
            if not isinstance(blob, str) or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", blob):
                return False
            if type(size) is not int or size <= 0:
                return False
    return True


def project_report(goal: Goal) -> dict | None:
    if goal.workflow != PROJECT_WORKFLOW:
        return None
    design = goal.task("design")
    return {
        "schemaVersion": 1,
        "blueprint": goal.project_blueprint or None,
        "blueprintReady": bool(design and design.state == "done" and goal.project_blueprint),
        "delivery": goal.project_delivery or None,
        "deliveryCurrent": delivery_current(goal),
        "deliveryVerified": delivery_verified(goal),
        "assessment": goal.project_assessment or None,
        "assessmentCurrent": assessment_current(goal),
    }
