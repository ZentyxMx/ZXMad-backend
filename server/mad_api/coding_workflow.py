"""Versioned preset over the existing team DAG and code controller."""

from .agent_factory import TeamTask

WORKFLOW = "coding-v1"
REQUIRED_TEMPLATES = ("architect", "backend", "qa", "code-reviewer")


def coding_team() -> list[TeamTask]:
    # Fixed IDs/instructions are part of the validated plan hash. Changes require a new preset version.
    return [
        TeamTask(
            id="design",
            template_id="architect",
            title="Plan implementation and acceptance criteria",
            instructions=(
                "Define a bounded implementation plan, interfaces, risks and concrete acceptance criteria for the "
                "user's goal. Identify tests to add or update. Separate evidence from assumptions. "
                "Do not claim repository inspection or checks that you did not perform."
            ),
        ),
        TeamTask(
            id="implementation",
            template_id="backend",
            title="Implement and verify the scoped change",
            depends_on=["design"],
            instructions=(
                "Implement the user's requested change using the preceding plan as reference data. Inspect the "
                "repository and add or update meaningful tests for the acceptance criteria. MAD records an initial "
                "check before edits, runs the configured fix loop, obtains independent review and verifies the "
                "final tree before requesting apply. Do not weaken checks to obtain a pass. Distinguish existing "
                "failures, new failures and verified outcomes. Do not claim test-first development without evidence."
            ),
        ),
        TeamTask(
            id="assessment",
            template_id="qa",
            title="Assess recorded outcomes and remaining gaps",
            depends_on=["implementation"],
            instructions=(
                "Assess the preceding implementation against the acceptance criteria using recorded checks, review, "
                "diff and commit as data. Distinguish completed work, changes not applied, failed checks and missing "
                "evidence. Do not claim to have run checks yourself. Learning is decided by MAD's evidence rules, "
                "not by this assessment; do not create instructions, permissions or automatically activated rules."
            ),
        ),
    ]
