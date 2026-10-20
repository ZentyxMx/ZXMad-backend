import json
from types import SimpleNamespace

import pytest

from mad_api.brain import GoalError
from mad_api.coding_workflow import workflow_team
from mad_api.learning import digest
from mad_api.models import Goal, Task
from mad_api.project_architect import (
    PROJECT_WORKFLOW,
    ProjectBlueprint,
    assessment_current,
    delivery_current,
    delivery_verified,
    parse_blueprint,
    parse_project_assessment,
    project_report,
    safe_file_path,
)

from .test_brain import setup_people


def blueprint_data():
    return {
        "schemaVersion": 1,
        "requirements": [{"id": "core", "description": "Implement the core feature", "acceptance": ["Works"]}],
        "questions": [],
        "decisions": [
            {
                "id": "runtime",
                "decision": "Use the existing runtime",
                "rationale": "Matches the repository",
                "alternatives": ["Replace it"],
            }
        ],
        "architecture": "A small service",
        "dataModelNotes": "No persistent data",
        "dataModel": [],
        "apiNotes": "No public API",
        "apiContract": [],
        "milestones": [{"title": "Core", "requirementIds": ["core"], "acceptance": "Core works"}],
        "risks": [{"description": "Scope may expand", "mitigation": "Keep the requirement bounded"}],
        "deliverables": [
            {"kind": "code", "paths": ["src/main.py"], "required": True, "exemption": ""},
            {"kind": "readme", "paths": ["README.md"], "required": True, "exemption": ""},
            {"kind": "dockerfile", "paths": ["Dockerfile"], "required": True, "exemption": ""},
            {"kind": "compose", "paths": [], "required": False, "exemption": "No service container is needed"},
            {"kind": "openapi", "paths": [], "required": False, "exemption": "No API is exposed"},
            {"kind": "tests", "paths": ["tests/test_main.py"], "required": True, "exemption": ""},
            {"kind": "install", "paths": ["pyproject.toml"], "required": True, "exemption": ""},
        ],
    }


def verified_goal():
    blueprint = ProjectBlueprint.model_validate(blueprint_data()).dump()
    commit, tree, diff_sha = "a" * 40, "b" * 40, "c" * 64
    implementation = Task(
        id="implementation",
        agent="code",
        title="Implement project",
        state="done",
        attempts=1,
        started_at=10,
        repository_result_commit=commit,
        diff={
            "commit": commit,
            "tree": tree,
            "sha256": diff_sha,
            "review": {"status": "approved", "templateId": "code-reviewer", "diffSha256": diff_sha},
            "requiredChecks": ["pytest"],
        },
        tests=[
            {
                "at": 11,
                "phase": "workflow verification",
                "command": "pytest",
                "passed": True,
                "repositoryTree": tree,
            }
        ],
    )
    goal = Goal(
        id="goal-1",
        title="Build a project",
        text="Build a project",
        workflow="project-v1",
        project_blueprint=blueprint,
        tasks=[
            Task(id="design", agent="architect", title="Design", state="done"),
            implementation,
            Task(id="assessment", agent="qa", title="Assess project", state="done"),
        ],
    )
    goal.project_delivery = {
        "blueprintSha256": digest(blueprint),
        "commitSha": commit,
        "tree": tree,
        "attempt": 1,
        "startedAt": 10,
        "diffSha256": diff_sha,
        "filesComplete": True,
        "entries": [
            {
                "kind": item["kind"],
                "required": item["required"],
                "exemption": item["exemption"],
                "files": [{"path": path, "present": True, "blobId": "d" * 40, "size": 10} for path in item["paths"]],
            }
            for item in blueprint["deliverables"]
        ],
    }
    goal.project_delivery["snapshotSha256"] = digest(goal.project_delivery)
    return goal


def refresh_delivery_snapshot(goal):
    goal.project_delivery.pop("snapshotSha256", None)
    goal.project_delivery["snapshotSha256"] = digest(goal.project_delivery)


def assessment_text(evidence=None, status="supported"):
    return json.dumps(
        {
            "summary": "Acceptance criteria reviewed against the recorded evidence.",
            "claims": [
                {
                    "requirementId": requirement["id"],
                    "criterion": criterion,
                    "status": status,
                    "rationale": "The recorded controller check is relevant to this criterion.",
                    "evidence": evidence if evidence is not None else ["check:pytest"],
                }
                for requirement in blueprint_data()["requirements"]
                for criterion in requirement["acceptance"]
            ],
        }
    )


def test_blueprint_requires_exact_requirement_coverage_and_safe_deliverables():
    parsed = parse_blueprint(json.dumps(blueprint_data()))
    assert parsed.requirements[0].id == "core"
    assert len(parsed.deliverables) == 7

    invalid = blueprint_data()
    invalid["milestones"][0]["requirementIds"] = ["unknown"]
    with pytest.raises(ValueError, match="cover exactly"):
        parse_blueprint(json.dumps(invalid))

    invalid = blueprint_data()
    invalid["deliverables"][0]["paths"] = ["src/../secret"]
    with pytest.raises(ValueError, match="exact relative file paths"):
        parse_blueprint(json.dumps(invalid))

    invalid = blueprint_data()
    invalid["deliverables"][1]["paths"] = ["src/main.py"]
    invalid["deliverables"][0]["paths"] = ["src/main.py"]
    with pytest.raises(ValueError, match="only one category"):
        parse_blueprint(json.dumps(invalid))


def test_blueprint_rejects_duplicate_ids_extra_fields_and_oversized_payloads():
    invalid = blueprint_data()
    invalid["requirements"].append(invalid["requirements"][0])
    with pytest.raises(ValueError, match="IDs must be unique"):
        parse_blueprint(json.dumps(invalid))

    invalid = blueprint_data()
    invalid["unexpected"] = True
    with pytest.raises(ValueError):
        parse_blueprint(json.dumps(invalid))

    with pytest.raises(ValueError, match="32000"):
        parse_blueprint(" " * 32_001)


@pytest.mark.parametrize("path", ["../escape", "src/../secret", ".git/config", "src/*.py", r"C:\\temp\\file"])
def test_deliverable_paths_reject_traversal_and_pathspecs(path):
    assert not safe_file_path(path)


def test_delivery_is_verified_only_for_the_current_reviewed_commit_and_tree_checks():
    goal = verified_goal()
    assert delivery_current(goal)
    assert delivery_verified(goal)
    report = project_report(goal)
    assert report is not None
    assert report["blueprintReady"] is True
    assert report["deliveryCurrent"] is True
    assert report["deliveryVerified"] is True

    implementation = goal.task("implementation")
    assert implementation is not None
    implementation.tests[0]["repositoryTree"] = "d" * 40
    assert delivery_current(goal)
    assert not delivery_verified(goal)


@pytest.mark.parametrize(
    "field,value",
    [
        ("blueprintSha256", "d" * 64),
        ("commitSha", "d" * 40),
        ("tree", "d" * 40),
        ("attempt", 2),
        ("startedAt", 20),
        ("diffSha256", "d" * 64),
        ("snapshotSha256", "d" * 64),
    ],
)
def test_delivery_current_rejects_stale_receipts(field, value):
    goal = verified_goal()
    goal.project_delivery[field] = value

    assert not delivery_current(goal)
    assert not delivery_verified(goal)


@pytest.mark.parametrize(
    "case",
    [
        "incomplete_files",
        "missing_manifest_file",
        "invalid_manifest_blob",
        "invalid_manifest_size",
        "manifest_kind_mismatch",
        "open_questions",
        "rejected_review",
        "wrong_review_hash",
        "no_required_checks",
        "failed_check",
    ],
)
def test_delivery_verification_fails_closed_without_complete_evidence(case):
    goal = verified_goal()
    implementation = goal.task("implementation")
    assert implementation is not None

    if case == "incomplete_files":
        goal.project_delivery["filesComplete"] = False
    elif case == "missing_manifest_file":
        goal.project_delivery["entries"][0]["files"][0]["present"] = False
    elif case == "invalid_manifest_blob":
        goal.project_delivery["entries"][0]["files"][0]["blobId"] = "not-a-git-blob"
    elif case == "invalid_manifest_size":
        goal.project_delivery["entries"][0]["files"][0]["size"] = 0
    elif case == "manifest_kind_mismatch":
        goal.project_delivery["entries"][0]["kind"] = "readme"
    elif case == "open_questions":
        goal.project_blueprint["questions"] = ["Which runtime should be used?"]
        goal.project_delivery["blueprintSha256"] = digest(goal.project_blueprint)
    elif case == "rejected_review":
        implementation.diff["review"]["status"] = "rejected"
    elif case == "wrong_review_hash":
        implementation.diff["review"]["diffSha256"] = "d" * 64
    elif case == "no_required_checks":
        implementation.diff["requiredChecks"] = []
    else:
        implementation.tests[0]["passed"] = False

    refresh_delivery_snapshot(goal)
    assert delivery_current(goal)
    assert not delivery_verified(goal)


def test_project_assessment_requires_exact_criteria_and_commit_bound_evidence():
    goal = verified_goal()
    report = parse_project_assessment(assessment_text(), goal, 20)
    goal.project_assessment = report

    assert assessment_current(goal)
    assert report["commitSha"] == goal.project_delivery["commitSha"]
    assert report["tree"] == goal.project_delivery["tree"]
    assert len(report["snapshotSha256"]) == 64
    goal.project_assessment = report
    api_report = project_report(goal)
    assert api_report is not None
    assert api_report["assessmentCurrent"] is True
    assert api_report["assessment"]["checks"] == [
        {"command": "pytest", "passed": True, "repositoryTree": goal.project_delivery["tree"]}
    ]

    invalid = json.loads(assessment_text())
    invalid["claims"][0]["criterion"] = "A different criterion"
    with pytest.raises(ValueError, match="cover each acceptance criterion"):
        parse_project_assessment(json.dumps(invalid), verified_goal(), 20)

    missing_goal = verified_goal()
    missing_goal.project_blueprint["requirements"][0]["acceptance"].append("Handles edge cases")
    missing_goal.project_delivery["blueprintSha256"] = digest(missing_goal.project_blueprint)
    refresh_delivery_snapshot(missing_goal)
    with pytest.raises(ValueError, match="cover each acceptance criterion"):
        parse_project_assessment(assessment_text(), missing_goal, 20)

    duplicate = json.loads(assessment_text())
    duplicate["claims"].append(duplicate["claims"][0])
    with pytest.raises(ValueError, match="cover each acceptance criterion"):
        parse_project_assessment(json.dumps(duplicate), verified_goal(), 20)

    with pytest.raises(ValueError, match="outside the approved commit"):
        parse_project_assessment(assessment_text(["file:missing.py"]), verified_goal(), 20)

    with pytest.raises(ValueError, match="passing controller check"):
        parse_project_assessment(assessment_text(["file:src/main.py"]), verified_goal(), 20)


def test_project_assessment_does_not_accept_checks_from_another_tree_or_unverified_claims_with_evidence():
    goal = verified_goal()
    implementation = goal.task("implementation")
    assert implementation is not None
    implementation.tests[0]["repositoryTree"] = "d" * 40
    with pytest.raises(ValueError, match="outside the approved commit"):
        parse_project_assessment(assessment_text(), goal, 20)

    with pytest.raises(ValueError, match="must not cite evidence"):
        parse_project_assessment(assessment_text(status="unverified"), verified_goal(), 20)


def test_project_assessment_becomes_stale_when_its_commit_binding_changes():
    goal = verified_goal()
    goal.project_assessment = parse_project_assessment(assessment_text(), goal, 20)
    assert assessment_current(goal)

    goal.project_assessment["tree"] = "f" * 40
    goal.project_assessment.pop("snapshotSha256")
    goal.project_assessment["snapshotSha256"] = digest(goal.project_assessment)
    assert not assessment_current(goal)


def test_project_preset_keeps_design_implementation_and_assessment_sequential():
    team = workflow_team(PROJECT_WORKFLOW)
    assert [task.id for task in team] == ["design", "implementation", "assessment"]
    assert team[1].depends_on == ["design"]
    assert team[2].depends_on == ["design", "implementation"]
    assert team[0].template_id == "architect"
    assert team[1].template_id == "backend"
    assert team[2].template_id == "qa"


async def test_manual_team_catalog_is_opt_in_and_project_workflow_needs_authorized_code_repo(env):
    _, employee = await setup_people(env)
    options = env.brain.team_options(employee)
    assert options["schemaVersion"] == 1 and options["repo"] is None
    assert options["enabled"] is False
    assert options["maxMembers"] == min(env.settings.max_tasks, env.settings.max_depth)
    assert options["skills"]["schemaVersion"] == 1

    with pytest.raises(GoalError, match="scoped repository"):
        await env.brain.submit(
            employee,
            "Build an app",
            [],
            None,
            "en",
            workflow=PROJECT_WORKFLOW,
        )
    assert env.brain.goals(employee) == []


def test_workflow_availability_cannot_exceed_the_agent_factory_flag(env, monkeypatch):
    env.settings.coding_workflow_enabled = True
    env.settings.project_architect_enabled = True
    env.settings.agent_factory_enabled = False
    env.brain.code = SimpleNamespace(
        repo=lambda _repo, _department: SimpleNamespace(test_command="pytest"),
        can_use_cloud=lambda _department, _repo: False,
    )
    monkeypatch.setattr(env.brain.router, "chain", lambda role: [object()] if role == "code" else [])
    monkeypatch.setattr(env.brain, "_template_available", lambda *_args: True)

    assert not env.brain.coding_workflow_available("department", "repo")
    assert not env.brain.project_workflow_available("department", "repo")

    env.settings.agent_factory_enabled = True
    assert env.brain.coding_workflow_available("department", "repo")
    assert env.brain.project_workflow_available("department", "repo")
