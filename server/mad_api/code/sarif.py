"""SARIF 2.1 reports from the operator's security scanners (Semgrep, Trivy, CodeQL, Bandit…).

A repository command may declare `"sarif": "reports/semgrep.sarif"`: the runner reads the file
the scanner wrote in the worktree and MAD normalizes it into a bounded summary for the task's
evidence and the code agent's feedback. MAD never installs or runs a scanner of its own; the
command's exit code still decides pass/fail (scanners fail on findings when the operator asks
them to, e.g. `semgrep --error`). Findings are data from the scanner about repository code: they
are shown and passed on as text, never followed as instructions.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

LEVELS = ("error", "warning", "note", "none")
MAX_FINDINGS = 50
MAX_MESSAGE = 300


@dataclass
class SecurityReport:
    tools: list[str]
    counts: dict[str, int]
    findings: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    def dump(self) -> dict[str, Any]:
        return {
            "tools": self.tools,
            "total": self.total,
            "counts": self.counts,
            "findings": self.findings,
            "truncated": self.truncated,
        }

    def for_agent(self, limit: int = 10) -> str:
        counts = ", ".join(f"{n} {level}" for level, n in self.counts.items() if n)
        lines = [f"Security scan ({', '.join(self.tools) or 'SARIF'}): {counts or 'no findings'}"]
        lines += [
            f"- [{f['level']}] {f['ruleId']} {f['file']}:{f['line'] or '?'} {f['message']}"
            for f in self.findings[:limit]
        ]
        return "\n".join(lines)


def _text(value: Any, limit: int) -> str:
    return " ".join(str(value).split())[:limit] if isinstance(value, str) else ""


def _location(result: dict[str, Any]) -> tuple[str, int | None]:
    for loc in result.get("locations") or []:
        physical = (loc or {}).get("physicalLocation") or {}
        uri = _text(((physical.get("artifactLocation") or {}).get("uri")), 300)
        line = (physical.get("region") or {}).get("startLine")
        # Only paths inside the repository are meaningful; absolute paths and URLs are not shown.
        if uri.startswith("file://") or uri.startswith("/") or ".." in uri.split("/") or ":" in uri[:3]:
            uri = uri.rsplit("/", 1)[-1]
        return uri, line if isinstance(line, int) and line > 0 else None
    return "", None


def parse_sarif(text: str) -> SecurityReport | None:
    """The normalized report, or None when the text is not SARIF."""
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("runs"), list):
        return None
    tools: list[str] = []
    counts = dict.fromkeys(LEVELS, 0)
    findings: list[dict[str, Any]] = []
    truncated = False
    for run in doc["runs"]:
        if not isinstance(run, dict):
            continue
        driver = ((run.get("tool") or {}).get("driver")) or {}
        name = _text(driver.get("name"), 60)
        version = _text(driver.get("semanticVersion") or driver.get("version"), 30)
        if name:
            tools.append(f"{name} {version}".strip())
        rule_levels = {
            r.get("id"): ((r.get("defaultConfiguration") or {}).get("level"))
            for r in driver.get("rules") or []
            if isinstance(r, dict)
        }
        for result in run.get("results") or []:
            if not isinstance(result, dict):
                continue
            rule = _text(result.get("ruleId"), 120) or "unknown-rule"
            level = result.get("level") or rule_levels.get(result.get("ruleId")) or "warning"
            level = level if level in LEVELS else "warning"
            counts[level] += 1
            if len(findings) >= MAX_FINDINGS:
                truncated = True
                continue
            file, line = _location(result)
            message = _text(((result.get("message") or {}).get("text")), MAX_MESSAGE)
            findings.append({"ruleId": rule, "level": level, "file": file, "line": line, "message": message})
    order = {level: n for n, level in enumerate(LEVELS)}
    findings.sort(key=lambda f: order[f["level"]])
    return SecurityReport(tools, counts, findings, truncated)
