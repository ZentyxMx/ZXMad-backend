"""Structured project design and commit-bound delivery records; never execution permissions."""

from __future__ import annotations

import json
import re
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, StringConstraints, model_validator

from .learning import checks_match_tree, digest
from .models import Camel, Goal

PROJECT_WORKFLOW = "project-v1"
MAX_BLUEPRINT_CHARS = 32_000
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1_000)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=250)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
DeliverableKind = Literal["code", "readme", "dockerfile", "compose", "openapi", "tests", "install"]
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
        if {d.kind for d in self.deliverables} != KINDS:
            raise ValueError("each deliverable kind must be declared once")
        if self.api_contract and not next(d.required for d in self.deliverables if d.kind == "openapi"):
            raise ValueError("a declared API requires an OpenAPI deliverable")
        return self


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
    }
