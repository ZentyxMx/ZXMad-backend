"""Test result parsers: pytest, cargo test, jest/vitest, go test and JUnit XML, with the exit
code as the fallback. The summary and the first failures go back to the code agent in the
fix loop; the exit code always decides pass/fail."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from xml.etree import ElementTree

from .coverage import CoverageReport, parse_coverage
from .exec import CommandResult
from .sarif import SecurityReport, parse_sarif

MAX_FAILURES = 10
# Colors and cursor moves some runners print even without a terminal (vitest).
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@dataclass
class TestReport:
    passed: bool
    framework: str
    total: int | None = None
    failed: int | None = None
    errors: int | None = None
    skipped: int | None = None
    failures: list[str] = field(default_factory=list)
    summary: str = ""
    # A security scanner's SARIF report, normalized (code/sarif.py); None without one.
    security: SecurityReport | None = None
    # The command's coverage report, normalized (code/coverage.py); None without one.
    coverage: CoverageReport | None = None

    def dump(self) -> dict:
        out = {
            "passed": self.passed,
            "framework": self.framework,
            "total": self.total,
            "failed": self.failed,
            "errors": self.errors,
            "skipped": self.skipped,
            "failures": self.failures,
            "summary": self.summary,
        }
        if self.security is not None:
            out["security"] = self.security.dump()
        if self.coverage is not None:
            out["coverage"] = self.coverage.dump()
        return out

    def for_agent(self, output_tail: str) -> str:
        lines = [f"Tests {'PASSED' if self.passed else 'FAILED'} ({self.framework}): {self.summary}"]
        if self.failures:
            lines.append("Failing:")
            lines += [f"- {f}" for f in self.failures]
        if self.security is not None:
            lines.append(self.security.for_agent())
        if self.coverage is not None:
            lines.append(self.coverage.for_agent())
        if not self.passed:
            lines.append("Output (end):\n" + output_tail[-4_000:])
        return "\n".join(lines)


def _count(pattern: str, text: str) -> int | None:
    m = re.search(pattern, text)
    return int(m.group(1)) if m else None


def parse_pytest(text: str) -> TestReport | None:
    summary = None
    for line in reversed(text.splitlines()):
        if re.search(
            r"=+ .*\b(passed|failed|xfailed|xpassed|error|errors|skipped|no tests ran)\b.* in [\d.]+s",
            line,
        ) or re.match(r"^\d+ (passed|failed|xfailed|xpassed|skipped)", line.strip()):
            summary = line.strip("= ").strip()
            break
    if summary is None:
        return None
    failed = _count(r"(\d+) failed", summary) or 0
    errors = _count(r"(\d+) errors?", summary) or 0
    passed_n = _count(r"(\d+) passed", summary) or 0
    skipped = _count(r"(\d+) skipped", summary)
    xfailed = _count(r"(\d+) xfailed", summary) or 0
    xpassed = _count(r"(\d+) xpassed", summary) or 0
    failures = re.findall(r"^(?:FAILED|ERROR) (\S+)", text, re.MULTILINE)[:MAX_FAILURES]
    return TestReport(
        passed=failed == 0 and errors == 0,
        framework="pytest",
        total=passed_n + failed + errors + (skipped or 0) + xfailed + xpassed,
        failed=failed,
        errors=errors,
        skipped=skipped,
        failures=failures,
        summary=summary,
    )


def parse_cargo(text: str) -> TestReport | None:
    results = re.findall(r"test result: (ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored", text)
    if not results:
        return None
    passed_n = sum(int(r[1]) for r in results)
    failed = sum(int(r[2]) for r in results)
    skipped = sum(int(r[3]) for r in results)
    failures = re.findall(r"^test (\S+) \.\.\. FAILED", text, re.MULTILINE)[:MAX_FAILURES]
    return TestReport(
        passed=failed == 0 and all(r[0] == "ok" for r in results),
        framework="cargo",
        total=passed_n + failed + skipped,
        failed=failed,
        skipped=skipped,
        failures=failures,
        summary=f"{passed_n} passed; {failed} failed; {skipped} ignored",
    )


def parse_jest(text: str) -> TestReport | None:
    # jest: "Tests:       1 failed, 9 passed, 10 total"; vitest: "      Tests  2 failed | 392 passed (394)"
    # (not "Test Files  57 passed", which counts files).
    m = re.search(r"^\s*Tests?(?::|\s{2,})\s*(\d.*)$", text, re.MULTILINE)
    if not m:
        return None
    line = m.group(1)
    failed = _count(r"(\d+) failed", line) or 0
    passed_n = _count(r"(\d+) passed", line) or 0
    skipped = _count(r"(\d+) skipped", line)
    total = _count(r"(\d+) total", line)
    if total is None:
        total = _count(r"\((\d+)\)\s*$", line)
    if total is None:
        total = passed_n + failed + (skipped or 0)
    failures = re.findall(r"^\s*(?:✕|×|FAIL)\s+(.+)$", text, re.MULTILINE)[:MAX_FAILURES]
    return TestReport(
        passed=failed == 0,
        framework="jest",
        total=total,
        failed=failed,
        skipped=skipped,
        failures=[f.strip() for f in failures],
        summary=line.strip(),
    )


def parse_go(text: str) -> TestReport | None:
    oks = re.findall(r"^ok\s+\S+", text, re.MULTILINE)
    fails = re.findall(r"^FAIL\s+\S+", text, re.MULTILINE)
    if not oks and not fails:
        return None
    failures = re.findall(r"^--- FAIL: (\S+)", text, re.MULTILINE)[:MAX_FAILURES]
    return TestReport(
        passed=not fails,
        framework="go",
        failed=len(failures) or len(fails),
        failures=failures,
        summary=f"{len(oks)} packages ok, {len(fails)} failed",
    )


def parse_junit(xml: str) -> TestReport | None:
    if len(xml) > 5_000_000:
        return None
    try:
        root = ElementTree.fromstring(xml)  # noqa: S314
    except ElementTree.ParseError:
        return None
    suites = [root] if root.tag == "testsuite" else root.findall(".//testsuite")
    if not suites:
        return None
    try:
        total = sum(int(s.get("tests", 0)) for s in suites)
        failed = sum(int(s.get("failures", 0)) for s in suites)
        errors = sum(int(s.get("errors", 0)) for s in suites)
        skipped = sum(int(s.get("skipped", 0)) for s in suites)
    except ValueError:
        return None
    if not any("skipped" in suite.attrib for suite in suites):
        skipped = sum(1 for case in root.iter("testcase") if case.find("skipped") is not None)
    failures = [
        f"{case.get('classname', '')}::{case.get('name', '')}".strip(":")
        for case in root.iter("testcase")
        if case.find("failure") is not None or case.find("error") is not None
    ][:MAX_FAILURES]
    return TestReport(
        passed=failed == 0 and errors == 0,
        framework="junit",
        total=total,
        failed=failed,
        errors=errors,
        skipped=skipped,
        failures=failures,
        summary=f"{total} tests, {failed} failures, {errors} errors, {skipped} skipped",
    )


def parse(
    result: CommandResult, junit_xml: str | None = None, sarif: str | None = None, coverage: str | None = None
) -> TestReport:
    """The report of one test run. The exit code wins over any parsed summary."""
    text = _ANSI.sub("", result.stdout + "\n" + result.stderr)
    report = (parse_junit(junit_xml) if junit_xml else None) or next(
        (r for r in (p(text) for p in (parse_pytest, parse_cargo, parse_jest, parse_go)) if r is not None), None
    )
    if report is None:
        report = TestReport(passed=result.ok, framework="exit-code", summary=f"exit code {result.exit_code}")
    if result.timed_out:
        report.passed, report.summary = False, f"timed out after {result.duration_s:.0f}s; {report.summary}"
    elif not result.ok:
        report.passed = False
    if sarif is not None:
        report.security = parse_sarif(sarif)
    if coverage is not None:
        report.coverage = parse_coverage(coverage)
    return report
