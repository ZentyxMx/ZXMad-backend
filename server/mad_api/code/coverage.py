"""Coverage reports of the repository's test commands: Cobertura XML (coverage.py `coverage xml`,
Jest/Vitest `cobertura`, cargo-llvm-cov `--cobertura`) or LCOV (`lcov.info`).

A command declares `"coverage": "coverage.xml"`; the runner reads the file the command wrote and
MAD keeps a bounded summary in the task's evidence: what the tool measured, never an estimate.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from xml.etree import ElementTree

MAX_FILES_SHOWN = 10


@dataclass
class CoverageReport:
    format: str
    lines_covered: int
    lines_valid: int
    branches_covered: int | None = None
    branches_valid: int | None = None
    files: int = 0
    lowest: list[dict[str, Any]] = field(default_factory=list)

    @property
    def line_rate(self) -> float | None:
        return round(self.lines_covered / self.lines_valid, 4) if self.lines_valid else None

    def dump(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "format": self.format,
            "lineRate": self.line_rate,
            "linesCovered": self.lines_covered,
            "linesValid": self.lines_valid,
            "files": self.files,
            "lowest": self.lowest,
        }
        if self.branches_valid:
            out["branchRate"] = round((self.branches_covered or 0) / self.branches_valid, 4)
        return out

    def for_agent(self) -> str:
        rate = self.line_rate
        head = f"Coverage ({self.format}): " + (
            f"{rate * 100:.1f}% of lines ({self.lines_covered}/{self.lines_valid})" if rate is not None else "no lines"
        )
        low = ", ".join(f"{f['file']} {f['lineRate'] * 100:.0f}%" for f in self.lowest[:5])
        return head + (f"; least covered: {low}" if low else "")


def _lowest(per_file: dict[str, tuple[int, int]]) -> list[dict[str, Any]]:
    rated = [(name, hit / total) for name, (hit, total) in per_file.items() if total]
    rated.sort(key=lambda item: (item[1], item[0]))
    return [{"file": _safe(name), "lineRate": round(rate, 4)} for name, rate in rated[:MAX_FILES_SHOWN]]


def _safe(path: str) -> str:
    path = path.replace("\\", "/")[:300]
    return path.rsplit("/", 1)[-1] if path.startswith("/") or ".." in path.split("/") or ":" in path[:3] else path


def _cobertura(text: str) -> CoverageReport | None:
    try:
        # Same trust as JUnit reports: written by the repository's command, at most 5 MB (runner).
        root = ElementTree.fromstring(text)  # noqa: S314
    except ElementTree.ParseError:
        return None
    if root.tag != "coverage":
        return None
    per_file: dict[str, tuple[int, int]] = {}
    for cls in root.iter("class"):
        name = cls.get("filename") or ""
        lines = cls.findall("./lines/line")
        hit = sum(1 for line in lines if (line.get("hits") or "0").isdigit() and int(line.get("hits") or 0) > 0)
        old_hit, old_total = per_file.get(name, (0, 0))
        per_file[name] = (old_hit + hit, old_total + len(lines))
    covered = sum(h for h, _ in per_file.values())
    valid = sum(t for _, t in per_file.values())
    if not per_file:
        # Some tools only publish the totals on the root.
        try:
            covered, valid = int(root.get("lines-covered") or 0), int(root.get("lines-valid") or 0)
        except ValueError:
            return None
    try:
        branches = (int(root.get("branches-covered") or 0), int(root.get("branches-valid") or 0))
    except ValueError:
        branches = (0, 0)
    return CoverageReport("cobertura", covered, valid, *branches, files=len(per_file), lowest=_lowest(per_file))


def _lcov(text: str) -> CoverageReport | None:
    per_file: dict[str, tuple[int, int]] = {}
    current: str | None = None
    hit = found = 0
    branch_hit = branch_found = 0
    for raw in text.splitlines():
        line = raw.strip()
        key, _, value = line.partition(":")
        if key == "SF":
            current, hit, found = value, 0, 0
        elif key in ("LH", "LF", "BRH", "BRF") and value.isdigit():
            if key == "LH":
                hit = int(value)
            elif key == "LF":
                found = int(value)
            elif key == "BRH":
                branch_hit += int(value)
            else:
                branch_found += int(value)
        elif line == "end_of_record" and current is not None:
            old_hit, old_total = per_file.get(current, (0, 0))
            per_file[current] = (old_hit + hit, old_total + found)
            current = None
    if not per_file:
        return None
    covered = sum(h for h, _ in per_file.values())
    valid = sum(t for _, t in per_file.values())
    return CoverageReport("lcov", covered, valid, branch_hit, branch_found, len(per_file), _lowest(per_file))


def parse_coverage(text: str) -> CoverageReport | None:
    stripped = text.lstrip()
    if stripped.startswith("<"):
        return _cobertura(stripped)
    return _lcov(text)
