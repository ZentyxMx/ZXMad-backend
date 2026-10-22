"""CI pipelines generated from the repository configuration: the same commands, valid YAML, no
deploys, and configuration text that can never change the document's structure."""

import pytest

from mad_api.ci import generate
from mad_api.code.repos import RepoConfig

yaml = pytest.importorskip("yaml")


def config(**extra) -> RepoConfig:
    return RepoConfig.model_validate(
        {
            "url": "/r",
            "branch": "main",
            "departments": ["*"],
            "commands": {
                "test": {
                    "argv": ["python", "-m", "pytest", "-q", "--junitxml=junit.xml", "--cov-report=xml"],
                    "timeoutS": 600,
                    "junit": "junit.xml",
                    "coverage": "coverage.xml",
                },
                "lint": {"argv": ["ruff", "check", "."]},
                "scan": {
                    "argv": ["semgrep", "scan", "--sarif", "-o", "scan.sarif"],
                    "sarif": "scan.sarif",
                    "env": {"SEMGREP_APP_TOKEN": "env:SEMGREP_TOKEN"},
                },
                "ship": {"argv": ["python", "deploy.py"]},
                "probe": {"argv": ["python", "health.py"]},
            },
            "testCommand": "test",
            "verify": ["lint", "test"],
            "environments": {"development": {"enabled": True, "deploy": "ship", "healthCheck": "probe"}},
            **extra,
        }
    )


def test_github_workflow_runs_the_checks_uploads_reports_and_never_deploys():
    result = generate("shop", config(), "github")
    assert result["path"] == ".github/workflows/mad-checks.yml"
    assert result["commands"] == ["test", "lint", "scan"]
    doc = yaml.safe_load(result["content"])
    assert doc["on"]["push"]["branches"] == ["main"]
    assert doc["permissions"] == {"contents": "read", "security-events": "write"}
    steps = doc["jobs"]["checks"]["steps"]
    runs = [s["run"] for s in steps if "run" in s]
    assert runs[1] == "ruff check ." and "deploy.py" not in result["content"]
    scan = next(s for s in steps if s.get("name") == "scan")
    assert scan["env"] == {"SEMGREP_APP_TOKEN": "${{ secrets.SEMGREP_TOKEN }}"}
    sarif = next(s for s in steps if s.get("uses", "").startswith("github/codeql-action/upload-sarif"))
    assert sarif["with"]["sarif_file"] == "scan.sarif" and sarif["if"] == "always()"
    reports = next(s for s in steps if s.get("name") == "Reports (test)")
    assert reports["with"]["path"] == "junit.xml\ncoverage.xml"
    assert any("SEMGREP_TOKEN" in w for w in result["warnings"])


def test_gitlab_pipeline_publishes_junit_and_cobertura():
    result = generate("shop", config(), "gitlab")
    doc = yaml.safe_load(result["content"])
    assert doc["stages"] == ["check"] and set(doc) == {"stages", "test", "lint", "scan"}
    assert doc["test"]["artifacts"]["reports"] == {
        "junit": "junit.xml",
        "coverage_report": {"coverage_format": "cobertura", "path": "coverage.xml"},
    }
    assert doc["scan"]["variables"] == {"SEMGREP_APP_TOKEN": "$SEMGREP_TOKEN"}
    assert doc["lint"]["script"] == ["ruff check ."]


def test_configuration_text_cannot_inject_yaml():
    hostile = {
        "test": {"argv": ["python", "-c", 'print(1)"\n  injected: true\n#'], "junit": "a.xml\n  evil: 1"},
    }
    for provider in ("github", "gitlab"):
        result = generate("shop", config(commands=hostile, verify=[], environments={}), provider)
        doc = yaml.safe_load(result["content"])
        text = str(doc)
        assert "injected" not in (doc.get("jobs", {}).get("checks", {}) if provider == "github" else doc["test"])
        assert "evil" not in [k for k in (doc.get("test") or {}).get("artifacts", {})] and "print(1)" in text
