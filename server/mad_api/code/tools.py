"""The code agent's tools inside its task worktree (docs/plan-maestro.md §12): list, read,
search, exact edits, new files and the repository's named commands. Every path is resolved
inside the worktree; `.git` and anything outside are refused. Edits change only the
worktree: nothing reaches the repository until the employee approves the diff.
"""

from __future__ import annotations

import ast
import json
import keyword
import os
import re
import tomllib
import zipfile
import zlib
from collections.abc import Awaitable, Callable
from pathlib import Path

from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, Field
from semantic_version import Version as SemVersion

from ..agents import Tool

MAX_LIST = 400
MAX_READ_LINES = 400
MAX_MATCHES = 60
MAX_SYMBOL_FILES = 100
MAX_SYMBOLS = 300
MAX_SYMBOL_OUTPUT = 24_000
MAX_SECURITY_FILES = 100
MAX_SECURITY_FINDINGS = 200
MAX_SECURITY_OUTPUT = 24_000
MAX_DEPENDENCY_FILES = 100
MAX_DEPENDENCY_DIRECTORIES = 5_000
MAX_DEPENDENCIES = 500
MAX_DEPENDENCY_OUTPUT = 24_000
MAX_REQUIREMENT_INCLUDE_DEPTH = 10
MAX_ADVISORY_FILES = 200_000
MAX_ADVISORY_FILE_BYTES = 2_000_000
MAX_ADVISORY_ARCHIVE_BYTES = 512_000_000
MAX_ADVISORY_TOTAL_BYTES = 512_000_000
MAX_ADVISORY_ARCHIVE_ENTRIES = 250_000
MAX_ADVISORY_UNCOMPRESSED_BYTES = 2_000_000_000
MAX_ADVISORY_FINDINGS = 100
MAX_ADVISORY_ERRORS = 20
SYMBOL_EXTENSIONS = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
SECURITY_EXTENSIONS = SYMBOL_EXTENSIONS
DEPENDENCY_FILES = {
    "Cargo.lock",
    "Cargo.toml",
    "Pipfile",
    "Pipfile.lock",
    "npm-shrinkwrap.json",
    "package-lock.json",
    "package.json",
    "pylock.toml",
    "poetry.lock",
    "pyproject.toml",
    "uv.lock",
    "yarn.lock",
}
SKIP_DIRS = {
    ".git",
    ".test-runs",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".pytest_cache",
    ".ruff_cache",
    "target",
    "dist",
}
LOCKFILE_ECOSYSTEMS = {
    "Cargo.lock": "crates.io",
    "Pipfile.lock": "PyPI",
    "npm-shrinkwrap.json": "npm",
    "package-lock.json": "npm",
    "poetry.lock": "PyPI",
    "pylock.toml": "PyPI",
    "uv.lock": "PyPI",
    "yarn.lock": "npm",
}


class WorktreeError(Exception):
    pass


def _dependency_entries(name: str, content: str) -> list[str]:
    def safe_specification(value: object) -> str:
        if isinstance(value, dict):
            version = value.get("version")
            if isinstance(version, str):
                return version
            if any(key in value for key in ("git", "hg", "svn", "path", "file", "url")):
                return "<non-registry source>"
            return "<version unavailable>"
        rendered = str(value)
        direct_reference = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9,._-]+\])?)\s*@\s*", rendered)
        if direct_reference and re.search(r"(?:https?|git|ssh|file)://|^git\+", rendered, re.IGNORECASE):
            return f"{direct_reference.group(1)} @ <non-registry source>"
        if re.search(r"(?:https?|git|ssh|file)://|^git\+", rendered, re.IGNORECASE):
            return "<non-registry source>"
        return rendered

    if name in ("pyproject.toml", "Cargo.toml", "Pipfile", "poetry.lock", "uv.lock", "Cargo.lock", "pylock.toml"):
        data = tomllib.loads(content)
        if name == "pyproject.toml":
            project = data.get("project", {})
            dependencies = [("runtime", item) for item in project.get("dependencies", [])]
            for group, items in project.get("optional-dependencies", {}).items():
                dependencies.extend((f"optional:{group}", item) for item in items)
            poetry = data.get("tool", {}).get("poetry", {})
            dependencies.extend(
                (f"poetry {key}", value)
                for key, value in poetry.get("dependencies", {}).items()
                if key.lower() != "python"
            )
            for group, config in poetry.get("group", {}).items():
                dependencies.extend(
                    (f"poetry-group:{group} {key}", value) for key, value in config.get("dependencies", {}).items()
                )
            return [f"{scope} {safe_specification(dependency)}" for scope, dependency in dependencies]
        if name == "Cargo.toml":
            dependencies = [
                (scope, dependency, specification)
                for scope in ("dependencies", "dev-dependencies", "build-dependencies")
                for dependency, specification in data.get(scope, {}).items()
            ]
            for target, scopes in data.get("target", {}).items():
                dependencies.extend(
                    (f"target:{target}:{scope}", dependency, specification)
                    for scope in ("dependencies", "dev-dependencies", "build-dependencies")
                    for dependency, specification in scopes.get(scope, {}).items()
                )
            return [
                f"{scope} {dependency} {safe_specification(specification)}"
                for scope, dependency, specification in dependencies
            ]
        if name == "Cargo.lock":
            return [
                f"{package.get('name', '<unknown>')}=={package.get('version', '<unknown>')}"
                for package in data.get("package", [])
            ]
        if name == "Pipfile":
            return [
                f"{scope} {dependency} {safe_specification(specification)}"
                for scope in ("packages", "dev-packages")
                for dependency, specification in data.get(scope, {}).items()
            ]
        packages = data.get("packages", []) if name == "pylock.toml" else data.get("package", [])
        return [
            f"{package.get('name', '<unknown>')}=={package.get('version', '<unknown>')}"
            for package in packages
            if isinstance(package, dict)
        ]

    if name == "package.json":
        data = json.loads(content)
        sections = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
        return [
            f"{scope} {dependency}@{safe_specification(specification)}"
            for scope in sections
            for dependency, specification in data.get(scope, {}).items()
        ]

    if name == "Pipfile.lock":
        data = json.loads(content)
        entries = []
        for scope in ("default", "develop"):
            packages = data.get(scope, {})
            if not isinstance(packages, dict):
                continue
            entries.extend(
                f"{scope} {dependency} {safe_specification(specification)}"
                for dependency, specification in packages.items()
            )
        return entries

    if name == "yarn.lock":
        packages: set[tuple[str, str]] = set()
        current_names: set[str] = set()
        current_version = "<version unavailable>"
        for line in content.splitlines():
            if line and not line[0].isspace() and not line.startswith(("#", "__metadata")) and line.endswith(":"):
                if current_names:
                    packages.update((package, current_version) for package in current_names)
                current_names = set()
                for descriptor in line[:-1].split(", "):
                    descriptor = descriptor.strip("\"'")
                    separator = descriptor.find("@", 1 if descriptor.startswith("@") else 0)
                    if separator > 0:
                        current_names.add(descriptor[:separator])
                current_version = "<version unavailable>"
                continue
            match = re.match(r'^\s+version\s*:?\s*["\']?([^"\'\s]+)', line)
            if match:
                current_version = match.group(1)
        if current_names:
            packages.update((package, current_version) for package in current_names)
        return [f"{package}=={version}" for package, version in sorted(packages)]

    if name in ("package-lock.json", "npm-shrinkwrap.json"):
        data = json.loads(content)
        packages = data.get("packages")
        if isinstance(packages, dict):
            entries = []
            for location, package in packages.items():
                if not location or not isinstance(package, dict):
                    continue
                match = re.search(r"(?:^|/)node_modules/(.+)$", location)
                if match:
                    entries.append(f"{match.group(1)}=={package.get('version', '<unknown>')}")
            return entries

        entries = []

        def visit(dependencies: dict, prefix: str = "") -> None:
            for dependency, package in dependencies.items():
                if not isinstance(package, dict):
                    continue
                entries.append(f"{prefix}{dependency}=={package.get('version', '<unknown>')}")
                visit(package.get("dependencies", {}), f"{prefix}{dependency} > ")

        visit(data.get("dependencies", {}))
        return entries

    entries = []
    for line_number, line in enumerate(content.splitlines(), 1):
        requirement = line.split("#", 1)[0].strip()
        if not requirement:
            continue
        if requirement.startswith(("-r", "--requirement", "-c", "--constraint")):
            continue
        if requirement.startswith(("-", "git+", "http:", "https:")):
            entries.append(f"line {line_number} non-registry requirement omitted")
            continue
        match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9,._-]+\])?)\s*(.*)", requirement)
        if match:
            entries.append(f"line {line_number} {match.group(1)} {safe_specification(match.group(2))}".rstrip())
        else:
            entries.append(f"line {line_number} unparsed: {requirement[:160]}")
    return entries


def _requirement_includes(content: str) -> tuple[list[tuple[int, str]], list[str]]:
    includes: list[tuple[int, str]] = []
    notes: list[str] = []
    for line_number, line in enumerate(content.splitlines(), 1):
        requirement = line.split("#", 1)[0].strip()
        if not requirement.startswith(("-r", "--requirement", "-c", "--constraint")):
            continue
        match = re.match(r"^(?:-r|--requirement|-c|--constraint)(?:\s+|=)(.*?)\s*$", requirement)
        if not match:
            notes.append(f"line {line_number} requirements include/constraint not expanded")
            continue
        relative = match.group(1).strip("\"'")
        if not relative or relative.startswith(("-", "http:", "https:", "git+", "file:")):
            notes.append(f"line {line_number} non-local requirements include/constraint omitted")
            continue
        includes.append((line_number, relative))
    return includes, notes


def _safe_inventory_text(value: str) -> str:
    value = re.sub(r"(?i)(?:https?|git|ssh|file)://[^\s\"'<>]+", "<non-registry source>", value)
    return re.sub(r"[\x00-\x1f\x7f]", " ", value)


def _resolved_dependency_packages(name: str, content: str) -> list[tuple[str, str, str]]:
    ecosystem = LOCKFILE_ECOSYSTEMS.get(name)
    if ecosystem is None:
        return []
    packages = []
    for entry in _dependency_entries(name, content):
        entry = re.sub(r"^(?:default|develop)\s+", "", entry)
        entry = entry.rsplit(" > ", 1)[-1]
        match = re.fullmatch(r"(.+?)\s*==\s*([^=\s]+)", entry)
        if not match or match.group(2).lower() in {"<unknown>", "<version"}:
            continue
        package, version = match.groups()
        packages.append((ecosystem, package, version))
    return packages


def _normalized_package_name(ecosystem: str, name: str) -> str:
    normalized = name.strip().lower()
    return re.sub(r"[-_.]+", "-", normalized) if ecosystem in {"PyPI", "crates.io"} else normalized


def _advisory_version(value: str, ecosystem: str, range_type: str | None = None) -> Version | SemVersion:
    if range_type == "SEMVER" or ecosystem in {"npm", "crates.io"}:
        return SemVersion(value)
    return Version(value)


def _osv_version_affected(version: str, affected: dict, ecosystem: str) -> tuple[bool, bool]:
    """Return (affected, unsupported_range) using OSV exact versions and bounded ranges."""
    try:
        installed = _advisory_version(version, ecosystem)
    except (InvalidVersion, ValueError):
        installed = None

    exact_versions = affected.get("versions", [])
    unsupported = installed is None or not isinstance(exact_versions, list)
    if isinstance(exact_versions, list):
        for exact in exact_versions:
            if not isinstance(exact, str):
                unsupported = True
                continue
            try:
                if installed is not None and installed == _advisory_version(exact, ecosystem):
                    return True, False
            except (InvalidVersion, ValueError):
                unsupported = True

    ranges = affected.get("ranges", [])
    if not isinstance(ranges, list):
        return False, True
    if not exact_versions and not ranges:
        return False, True
    for version_range in ranges:
        if not isinstance(version_range, dict) or version_range.get("type") not in {"SEMVER", "ECOSYSTEM"}:
            unsupported = True
            continue
        events = version_range.get("events")
        if not isinstance(events, list) or not events:
            unsupported = True
            continue
        try:
            range_installed = _advisory_version(version, ecosystem, version_range["type"])
        except (InvalidVersion, ValueError):
            unsupported = True
            continue

        start: Version | SemVersion | None = None
        range_open = False
        for event in events:
            if not isinstance(event, dict) or len(event) != 1:
                unsupported = True
                break
            kind, boundary = next(iter(event.items()))
            if kind == "introduced":
                if range_open or not isinstance(boundary, str):
                    unsupported = True
                    break
                try:
                    start = None if boundary == "0" else _advisory_version(boundary, ecosystem, version_range["type"])
                except (InvalidVersion, ValueError):
                    unsupported = True
                    break
                range_open = True
            elif kind in {"fixed", "last_affected", "limit"}:
                if not range_open:
                    unsupported = True
                    break
                if not isinstance(boundary, str):
                    unsupported = True
                    break
                try:
                    end = _advisory_version(boundary, ecosystem, version_range["type"])
                except (InvalidVersion, ValueError):
                    unsupported = True
                    break
                if (start is None or range_installed >= start) and (
                    range_installed <= end if kind == "last_affected" else range_installed < end
                ):
                    return True, unsupported
                start = None
                range_open = False
            else:
                unsupported = True
                break
        else:
            if range_open and (start is None or range_installed >= start):
                return True, unsupported
    return False, unsupported


class Worktree:
    def __init__(self, root: Path, max_file_bytes: int, advisory_dir: Path | None = None):
        self.root = root.resolve()
        self.max_file_bytes = max_file_bytes
        self.advisory_dir = advisory_dir
        self.changed: set[str] = set()

    def resolve(self, relative: str) -> Path:
        rel = (relative or ".").replace("\\", "/").strip()
        if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
            raise WorktreeError("use paths relative to the repository root")
        path = (self.root / rel).resolve()
        if not path.is_relative_to(self.root):
            raise WorktreeError("path outside the repository")
        if ".git" in path.relative_to(self.root).parts:
            raise WorktreeError(".git is not accessible")
        return path

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix() or "."

    def list(self, relative: str = ".", depth: int = 2) -> str:
        base = self.resolve(relative)
        if not base.is_dir():
            raise WorktreeError(f"not a folder: {relative}")
        out: list[str] = []
        base_depth = len(base.parts)
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            level = len(Path(dirpath).parts) - base_depth
            if level >= depth:
                dirnames[:] = []
            for d in dirnames:
                out.append(self.rel(Path(dirpath) / d) + "/")
            for f in sorted(filenames):
                out.append(self.rel(Path(dirpath) / f))
            if len(out) >= MAX_LIST:
                out.append(f"… (more than {MAX_LIST} entries; list a subfolder)")
                break
        return "\n".join(out[: MAX_LIST + 1]) or "(empty)"

    def read(self, relative: str, start: int = 1, end: int | None = None) -> str:
        path = self.resolve(relative)
        if not path.is_file():
            raise WorktreeError(f"no such file: {relative}")
        if path.stat().st_size > self.max_file_bytes:
            raise WorktreeError("file too large to read")
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, start)
        end = min(len(lines), end or start + MAX_READ_LINES - 1, start + MAX_READ_LINES - 1)
        body = "\n".join(f"{n:>5}  {lines[n - 1]}" for n in range(start, end + 1))
        more = f"\n… ({len(lines)} lines in total)" if end < len(lines) else ""
        return f"{self.rel(path)} lines {start}-{end}:\n{body}{more}"

    def search(self, pattern: str, relative: str = ".") -> str:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise WorktreeError(f"invalid regular expression: {e}") from e
        base = self.resolve(relative)
        hits: list[str] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for f in sorted(filenames):
                p = Path(dirpath) / f
                try:
                    # A link may point outside the worktree (e.g. /proc/self/environ): never follow it.
                    resolved = p.resolve()
                    if not resolved.is_relative_to(self.root) or resolved.stat().st_size > self.max_file_bytes:
                        continue
                    text = resolved.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError):
                    continue
                for n, line in enumerate(text.splitlines(), start=1):
                    if rx.search(line):
                        hits.append(f"{self.rel(p)}:{n}: {line.strip()[:200]}")
                        if len(hits) >= MAX_MATCHES:
                            return "\n".join(hits) + f"\n… (first {MAX_MATCHES} matches)"
        return "\n".join(hits) or "no matches"

    def symbols(self, relative: str = ".", symbol: str | None = None) -> str:
        base = self.resolve(relative)
        if not base.exists():
            raise WorktreeError(f"no such path: {relative}")
        if base.is_file() and base.suffix.lower() not in SYMBOL_EXTENSIONS:
            raise WorktreeError("symbol context supports Python, JavaScript, and TypeScript files only")
        if not base.is_file() and not base.is_dir():
            raise WorktreeError(f"not a file or folder: {relative}")
        if symbol is not None and (
            len(symbol) > 128
            or not re.fullmatch(r"[A-Za-z_$][\w$]*", symbol)
            or (symbol.isidentifier() and keyword.iskeyword(symbol))
        ):
            raise WorktreeError("symbol must be a language identifier of at most 128 characters")

        more_files = False
        if base.is_file():
            candidates = [base]
        else:
            candidates = []
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
                for name in sorted(filenames):
                    if Path(name).suffix.lower() in SYMBOL_EXTENSIONS:
                        candidates.append(Path(dirpath) / name)
                        if len(candidates) > MAX_SYMBOL_FILES:
                            more_files = True
                            break
                if more_files:
                    break

        lines: list[str] = []
        output_size = 0
        symbol_count = 0
        analyzed = 0
        output_truncated = False
        if symbol is not None:
            lines.append(f"Syntactic matches for {symbol!r} (not semantic resolution):")
            output_size = len(lines[0]) + 1

        def append(line: str) -> bool:
            nonlocal output_size, output_truncated
            if output_size + len(line) + 1 > MAX_SYMBOL_OUTPUT:
                lines.append(f"… output capped at {MAX_SYMBOL_OUTPUT} characters")
                output_truncated = True
                return False
            lines.append(line)
            output_size += len(line) + 1
            return True

        for path in candidates:
            if analyzed >= MAX_SYMBOL_FILES:
                append(f"… stopped after {MAX_SYMBOL_FILES} supported source files")
                break
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(self.root):
                    continue
                if resolved.stat().st_size > self.max_file_bytes:
                    if not append(f"{self.rel(path)}: skipped (file too large)"):
                        break
                    continue
                source = resolved.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as e:
                if not append(f"{self.rel(path)}: unavailable ({type(e).__name__})"):
                    break
                continue

            analyzed += 1
            if path.suffix.lower() == ".py":
                try:
                    tree = ast.parse(source, filename=self.rel(path))
                except SyntaxError as e:
                    if not append(f"{self.rel(path)}:{e.lineno or 1}: syntax error: {e.msg}"):
                        break
                    continue
                except RecursionError:
                    if not append(f"{self.rel(path)}: AST nesting limit reached"):
                        break
                    continue
                try:
                    symbols = _python_symbol_references(tree, symbol) if symbol is not None else _python_symbols(tree)
                except RecursionError:
                    if not append(f"{self.rel(path)}: AST signature nesting limit reached"):
                        break
                    continue
            else:
                symbols = _script_symbol_references(source, symbol) if symbol is not None else _script_symbols(source)
            if not symbols and symbol is None:
                if not append(f"{self.rel(path)}: no module/class symbols"):
                    break
            for line, kind, name, signature in symbols:
                if symbol_count >= MAX_SYMBOLS:
                    append(f"… result limit reached at {MAX_SYMBOLS}")
                    break
                item = (
                    f"{self.rel(path)}:{line}: {kind} {name}"
                    if symbol is not None
                    else f"{self.rel(path)}:{line}: {kind} {name}{signature}"
                )
                if not append(item):
                    break
                symbol_count += 1
            if output_truncated or symbol_count >= MAX_SYMBOLS:
                break

        if more_files and output_size < MAX_SYMBOL_OUTPUT:
            append(f"… additional supported source files omitted after {MAX_SYMBOL_FILES}")
        if symbol is not None and symbol_count == 0 and output_size < MAX_SYMBOL_OUTPUT:
            append(f"no syntactic occurrences found for {symbol!r} in the analyzed files")
        return "\n".join(lines) or "no supported source files"

    def security_scan(self, relative: str = ".") -> str:
        base = self.resolve(relative)
        if not base.exists():
            raise WorktreeError(f"no such path: {relative}")
        if base.is_file() and base.suffix.lower() not in SECURITY_EXTENSIONS:
            raise WorktreeError("security scan supports Python, JavaScript, and TypeScript files only")
        if not base.is_file() and not base.is_dir():
            raise WorktreeError(f"not a file or folder: {relative}")

        more_files = False
        if base.is_file():
            candidates = [base]
        else:
            candidates = []
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
                for name in sorted(filenames):
                    if Path(name).suffix.lower() in SECURITY_EXTENSIONS:
                        candidates.append(Path(dirpath) / name)
                        if len(candidates) > MAX_SECURITY_FILES:
                            more_files = True
                            break
                if more_files:
                    break

        findings: list[str] = []
        analyzed = 0
        errors = 0
        output_truncated = False

        for path in candidates[:MAX_SECURITY_FILES]:
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(self.root):
                    errors += 1
                    findings.append(f"ANALYSIS_ERROR {self.rel(path)}: resolved outside worktree")
                    continue
                if resolved.stat().st_size > self.max_file_bytes:
                    errors += 1
                    findings.append(f"ANALYSIS_ERROR {self.rel(path)}: file exceeds configured size limit")
                    continue
                source = resolved.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as e:
                errors += 1
                findings.append(f"ANALYSIS_ERROR {self.rel(path)}: unavailable ({type(e).__name__})")
                continue

            analyzed += 1
            if path.suffix.lower() == ".py":
                try:
                    tree = ast.parse(source, filename=self.rel(path))
                except SyntaxError as e:
                    errors += 1
                    findings.append(f"ANALYSIS_ERROR {self.rel(path)}:{e.lineno or 1}: syntax error: {e.msg}")
                    continue
                except RecursionError:
                    errors += 1
                    findings.append(f"ANALYSIS_ERROR {self.rel(path)}: AST nesting limit reached")
                    continue

                try:
                    findings.extend(_python_security_findings(tree, self.rel(path)))
                    findings.extend(_python_flow_findings(tree, self.rel(path)))
                except RecursionError:
                    errors += 1
                    findings.append(f"ANALYSIS_ERROR {self.rel(path)}: AST walk nesting limit reached")
            else:
                findings.extend(_script_security_findings(source, self.rel(path)))
                findings.extend(_script_flow_findings(source, self.rel(path)))
            if len(findings) >= MAX_SECURITY_FINDINGS:
                findings = findings[:MAX_SECURITY_FINDINGS]
                output_truncated = True
                break

        findings.sort()
        if more_files:
            output_truncated = True

        status = (
            f"Python/JavaScript/TypeScript security heuristic scan: {analyzed} files analyzed, "
            f"{len([finding for finding in findings if finding.startswith('MEDIUM ')])} potential findings, "
            f"{errors} analysis errors."
        )
        lines = [status]
        output_size = len(status) + 1
        for finding in findings:
            if output_size + len(finding) + 1 > MAX_SECURITY_OUTPUT - 180:
                output_truncated = True
                break
            lines.append(finding)
            output_size += len(finding) + 1
        if output_truncated:
            lines.append("… results are limited; scan a narrower folder for complete output")
        lines.append(
            "Heuristics only: no match does not certify safety; review context and run approved project checks."
        )
        return "\n".join(lines)

    def dependency_inventory(self, relative: str = ".") -> str:
        base = self.resolve(relative)
        if not base.exists():
            raise WorktreeError(f"no such path: {relative}")
        if not base.is_file() and not base.is_dir():
            raise WorktreeError(f"not a file or folder: {relative}")
        if base.is_file() and not (
            base.name in DEPENDENCY_FILES or re.fullmatch(r"requirements[^/\\]*\.txt", base.name)
        ):
            raise WorktreeError("dependency inventory supports Python, npm, and Cargo manifests and lockfiles")

        candidates = []
        truncated = False
        if base.is_file():
            candidates = [base]
        else:
            for directory_count, (dirpath, dirnames, filenames) in enumerate(os.walk(base), 1):
                if directory_count > MAX_DEPENDENCY_DIRECTORIES:
                    truncated = True
                    break
                dirnames[:] = sorted(directory for directory in dirnames if directory not in SKIP_DIRS)
                candidates.extend(
                    Path(dirpath) / filename
                    for filename in sorted(filenames)
                    if filename in DEPENDENCY_FILES or re.fullmatch(r"requirements[^/\\]*\.txt", filename)
                )
                if len(candidates) > MAX_DEPENDENCY_FILES:
                    truncated = True
                    break

        entries: list[str] = []
        errors: list[str] = []
        notices: list[str] = []
        pending = [
            (path, 0, bool(re.fullmatch(r"requirements[^/\\]*\.txt", path.name)))
            for path in candidates[:MAX_DEPENDENCY_FILES]
        ]
        visited: set[Path] = set()
        analyzed = 0
        while pending:
            path, depth, is_requirements = pending.pop(0)
            relpath = self.rel(path)
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(self.root):
                    raise ValueError("resolved outside worktree")
                if resolved in visited:
                    notices.append(f"ANALYSIS_NOTICE {relpath}: include cycle or duplicate include skipped")
                    continue
                visited.add(resolved)
                if depth > MAX_REQUIREMENT_INCLUDE_DEPTH:
                    errors.append(f"ANALYSIS_ERROR {relpath}: requirements include depth limit reached")
                    truncated = True
                    continue
                if resolved.stat().st_size > self.max_file_bytes:
                    raise ValueError("file exceeds configured size limit")
                content = resolved.read_text(encoding="utf-8")
                parsed = _dependency_entries(path.name, content)
                includes, include_notes = _requirement_includes(content) if is_requirements else ([], [])
            except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError, RecursionError) as error:
                errors.append(f"ANALYSIS_ERROR {relpath}: {type(error).__name__}: {error}")
                continue
            analyzed += 1
            entries.extend(f"{relpath}: {entry}" for entry in parsed)
            notices.extend(f"ANALYSIS_NOTICE {relpath}:{note}" for note in include_notes)
            for line_number, include in includes:
                include_path = Path(include)
                if include_path.is_absolute() or re.match(r"^[A-Za-z]:", include) or include.startswith("\\\\"):
                    notices.append(f"ANALYSIS_NOTICE {relpath}:{line_number} external include omitted")
                    continue
                included_path = path.parent / include_path
                try:
                    resolved_include = included_path.resolve()
                    if not resolved_include.is_relative_to(self.root):
                        notices.append(f"ANALYSIS_NOTICE {relpath}:{line_number} include outside worktree omitted")
                        continue
                    if not resolved_include.is_file():
                        notices.append(f"ANALYSIS_NOTICE {relpath}:{line_number} local include not found")
                        continue
                except OSError:
                    notices.append(f"ANALYSIS_NOTICE {relpath}:{line_number} local include unavailable")
                    continue
                if depth >= MAX_REQUIREMENT_INCLUDE_DEPTH:
                    errors.append(f"ANALYSIS_ERROR {relpath}:{line_number} requirements include depth limit reached")
                    truncated = True
                    continue
                if len(visited) + len(pending) >= MAX_DEPENDENCY_FILES:
                    notices.append("ANALYSIS_NOTICE requirements include file limit reached")
                    truncated = True
                    continue
                pending.append((included_path, depth + 1, True))
            if len(entries) >= MAX_DEPENDENCIES:
                entries = entries[:MAX_DEPENDENCIES]
                truncated = True
                break

        entries.sort()
        lines = [
            f"Local dependency inventory: {analyzed} manifests/lockfiles analyzed, "
            f"{len(entries)} entries, {len(errors)} analysis errors."
        ]
        lines.extend(entries)
        lines.extend(errors)
        lines.extend(notices)
        if truncated:
            lines.append("… results are limited; inventory a narrower folder for complete output")
        lines.append(
            "Inventory only: versions and declarations are not checked against vulnerability advisories; "
            "no network access or package installation is performed."
        )
        output: list[str] = []
        size = 0
        for line in lines:
            line = _safe_inventory_text(line)
            if size + len(line) + 1 > MAX_DEPENDENCY_OUTPUT - 120:
                output.append("… output is limited; inventory a narrower folder")
                break
            output.append(line)
            size += len(line) + 1
        return "\n".join(output)

    def dependency_audit(self, relative: str = ".") -> str:
        if self.advisory_dir is None:
            return (
                "Local dependency audit unavailable: MAD_ADVISORY_DIR is not configured; no advisory lookup performed."
            )

        base = self.resolve(relative)
        if not base.exists():
            raise WorktreeError(f"no such path: {relative}")
        if not base.is_file() and not base.is_dir():
            raise WorktreeError(f"not a file or folder: {relative}")

        candidates: list[Path] = []
        errors: list[str] = []
        error_count = 0
        truncated = False

        def add_error(message: str) -> None:
            nonlocal error_count, truncated
            error_count += 1
            if len(errors) < MAX_ADVISORY_ERRORS:
                errors.append(message)
            else:
                truncated = True

        def report_walk_error(error: OSError) -> None:
            directory = Path(error.filename).name if error.filename else "."
            add_error(f"ANALYSIS_ERROR directory traversal {directory}: {type(error).__name__}")

        if base.is_file():
            candidates = [base] if base.name in LOCKFILE_ECOSYSTEMS else []
        else:
            for directory_count, (dirpath, dirnames, filenames) in enumerate(
                os.walk(base, onerror=report_walk_error), 1
            ):
                if directory_count > MAX_DEPENDENCY_DIRECTORIES:
                    truncated = True
                    break
                dirnames[:] = sorted(directory for directory in dirnames if directory not in SKIP_DIRS)
                candidates.extend(
                    Path(dirpath) / filename for filename in sorted(filenames) if filename in LOCKFILE_ECOSYSTEMS
                )
                if len(candidates) > MAX_DEPENDENCY_FILES:
                    truncated = True
                    break

        dependencies: set[tuple[str, str, str]] = set()
        for path in candidates[:MAX_DEPENDENCY_FILES]:
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(self.root):
                    raise ValueError("resolved outside worktree")
                if resolved.stat().st_size > self.max_file_bytes:
                    raise ValueError("file exceeds configured size limit")
                dependencies.update(_resolved_dependency_packages(path.name, resolved.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError, RecursionError) as error:
                add_error(f"ANALYSIS_ERROR {self.rel(path)}: {type(error).__name__}: {error}")
        if len(dependencies) > MAX_DEPENDENCIES:
            dependencies = set(sorted(dependencies)[:MAX_DEPENDENCIES])
            truncated = True
        wanted_packages = {
            (ecosystem, _normalized_package_name(ecosystem, package)) for ecosystem, package, _ in dependencies
        }

        try:
            advisory_root = self.advisory_dir.resolve()
        except (OSError, RuntimeError) as error:
            return (
                "Local dependency audit unavailable: ANALYSIS_ERROR MAD_ADVISORY_DIR "
                f"could not be resolved ({type(error).__name__}); no advisory lookup performed."
            )
        if not advisory_root.exists() or not advisory_root.is_dir():
            return (
                "Local dependency audit unavailable: MAD_ADVISORY_DIR does not resolve to a directory; "
                "no advisory lookup performed."
            )
        advisory_files: list[Path] = []
        advisory_archives: list[Path] = []
        for directory_count, (dirpath, dirnames, filenames) in enumerate(
            os.walk(advisory_root, onerror=report_walk_error), 1
        ):
            if directory_count > MAX_DEPENDENCY_DIRECTORIES:
                truncated = True
                break
            dirnames[:] = sorted(directory for directory in dirnames if directory not in SKIP_DIRS)
            for filename in sorted(filenames):
                path = Path(dirpath) / filename
                if filename.lower().endswith(".json"):
                    advisory_files.append(path)
                elif filename.lower().endswith(".zip"):
                    advisory_archives.append(path)
            if len(advisory_files) + len(advisory_archives) > MAX_ADVISORY_FILES:
                truncated = True
                break

        advisory_map: dict[tuple[str, str], list[dict]] = {}
        advisory_count = 0
        total_bytes = 0
        total_uncompressed_bytes = 0

        def index_osv_data(data: object, display_path: str) -> None:
            nonlocal advisory_count
            if isinstance(data, dict) and isinstance(data.get("vulnerabilities"), list):
                records = data["vulnerabilities"]
            elif isinstance(data, dict) and isinstance(data.get("id"), str):
                records = [data]
            else:
                add_error(f"ANALYSIS_ERROR {display_path}: ValueError: invalid OSV document")
                return
            for advisory in records:
                if not isinstance(advisory, dict) or not isinstance(advisory.get("id"), str):
                    add_error(f"ANALYSIS_ERROR {display_path}: ValueError: OSV advisory is missing a string id")
                    continue
                advisory_count += 1
                affected_list = advisory.get("affected", [])
                if not isinstance(affected_list, list):
                    add_error(f"ANALYSIS_ERROR {display_path}: ValueError: OSV affected field must be a list")
                    continue
                for affected in affected_list:
                    if not isinstance(affected, dict):
                        add_error(f"ANALYSIS_ERROR {display_path}: ValueError: OSV affected entry must be an object")
                        continue
                    package = affected.get("package")
                    if not isinstance(package, dict):
                        add_error(
                            f"ANALYSIS_ERROR {display_path}: ValueError: OSV affected entry is missing package metadata"
                        )
                        continue
                    ecosystem = package.get("ecosystem")
                    package_name = package.get("name")
                    if ecosystem not in {"PyPI", "npm", "crates.io"} or not isinstance(package_name, str):
                        continue
                    key = (ecosystem, _normalized_package_name(ecosystem, package_name))
                    if key in wanted_packages:
                        advisory_map.setdefault(key, []).append({"id": advisory["id"], "affected": affected})

        def process_advisory_bytes(content: bytes, display_path: str) -> None:
            try:
                data = json.loads(content.decode("utf-8"))
                index_osv_data(data, display_path)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError, RecursionError) as error:
                add_error(f"ANALYSIS_ERROR {display_path}: {type(error).__name__}: {error}")

        inputs = [(path, False) for path in advisory_files] + [(path, True) for path in advisory_archives]
        for path, is_archive in inputs[:MAX_ADVISORY_FILES]:
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(advisory_root):
                    raise ValueError("advisory file resolves outside configured feed")
                file_size = resolved.stat().st_size
                file_limit = MAX_ADVISORY_ARCHIVE_BYTES if is_archive else MAX_ADVISORY_FILE_BYTES
                if file_size > file_limit:
                    raise ValueError("advisory file exceeds size limit")
                total_bytes += file_size
                if total_bytes > MAX_ADVISORY_TOTAL_BYTES:
                    truncated = True
                    break
                if not is_archive:
                    with resolved.open("rb") as stream:
                        content = stream.read(MAX_ADVISORY_FILE_BYTES + 1)
                    if len(content) > MAX_ADVISORY_FILE_BYTES:
                        add_error(f"ANALYSIS_ERROR {path.name}: advisory file exceeds size limit")
                        continue
                    process_advisory_bytes(content, path.name)
                    continue
                with zipfile.ZipFile(resolved) as archive:
                    entries = [
                        entry
                        for entry in archive.infolist()
                        if not entry.is_dir() and entry.filename.lower().endswith(".json")
                    ]
                    if len(entries) > MAX_ADVISORY_ARCHIVE_ENTRIES:
                        truncated = True
                    for entry in entries[:MAX_ADVISORY_ARCHIVE_ENTRIES]:
                        if entry.file_size > MAX_ADVISORY_FILE_BYTES:
                            add_error(f"ANALYSIS_ERROR {path.name}:{entry.filename}: advisory entry exceeds size limit")
                            continue
                        if total_uncompressed_bytes + entry.file_size > MAX_ADVISORY_UNCOMPRESSED_BYTES:
                            truncated = True
                            break
                        total_uncompressed_bytes += entry.file_size
                        with archive.open(entry) as stream:
                            content = stream.read(MAX_ADVISORY_FILE_BYTES + 1)
                        if len(content) > MAX_ADVISORY_FILE_BYTES:
                            add_error(f"ANALYSIS_ERROR {path.name}:{entry.filename}: advisory entry exceeds size limit")
                            continue
                        process_advisory_bytes(content, f"{path.name}:{Path(entry.filename).name}")
            except (
                OSError,
                UnicodeDecodeError,
                ValueError,
                TypeError,
                RuntimeError,
                RecursionError,
                zipfile.BadZipFile,
                zipfile.LargeZipFile,
                zlib.error,
            ) as error:
                add_error(f"ANALYSIS_ERROR {path.name}: {type(error).__name__}: {error}")

        findings: set[str] = set()
        unsupported_matches = 0
        checked_packages: set[tuple[str, str, str]] = set()
        for ecosystem, package, version in sorted(dependencies):
            key = (ecosystem, _normalized_package_name(ecosystem, package))
            advisories = advisory_map.get(key, [])
            checked_packages.add((ecosystem, key[1], version))
            for advisory in advisories:
                affected, unsupported = _osv_version_affected(version, advisory["affected"], ecosystem)
                if unsupported:
                    unsupported_matches += 1
                if affected:
                    findings.add(f"VULNERABILITY {advisory['id']} {ecosystem}:{package}=={version}")
                    if len(findings) >= MAX_ADVISORY_FINDINGS:
                        truncated = True
                        break
            if len(findings) >= MAX_ADVISORY_FINDINGS:
                break

        status = (
            f"Local OSV dependency audit: {len(checked_packages)} resolved lockfile packages checked against "
            f"{advisory_count} local advisories, {len(findings)} potential findings, "
            f"{error_count} analysis errors."
        )
        lines = [status]
        if unsupported_matches:
            lines.append(
                f"ANALYSIS_NOTICE {unsupported_matches} matching package/advisory records used "
                "unsupported or invalid versions/ranges; results may omit those records."
            )
        if advisory_count == 0:
            lines.append("ANALYSIS_NOTICE no OSV advisory records found; no vulnerable status can be concluded.")
        lines.append("Supported OSV ecosystems: PyPI, npm, and crates.io; other ecosystems are not matched.")
        if truncated:
            lines.append("ANALYSIS_NOTICE bounded result limit reached; additional findings may be omitted.")
        lines.extend(errors)
        if error_count > len(errors):
            lines.append(f"ANALYSIS_NOTICE {error_count - len(errors)} additional analysis errors omitted.")
        lines.extend(sorted(findings))
        lines.append(
            "Local feed only: advisory freshness and completeness are operator-managed; "
            "no network access or package installation."
        )
        output: list[str] = []
        size = 0
        for line in lines:
            line = _safe_inventory_text(line)
            if size + len(line) + 1 > MAX_DEPENDENCY_OUTPUT - 120:
                output.append("… output is limited; audit a narrower folder")
                break
            output.append(line)
            size += len(line) + 1
        return "\n".join(output)

    def edit(self, relative: str, old: str, new: str) -> str:
        """Replaces exactly one occurrence of `old`; fails if it is missing or ambiguous."""
        path = self.resolve(relative)
        if not path.is_file():
            raise WorktreeError(f"no such file: {relative} (use repo_write to create it)")
        text = path.read_text(encoding="utf-8")
        count = text.count(old) if old else 0
        if count == 0:
            raise WorktreeError("old_text was not found exactly (read the file again and copy it exactly)")
        if count > 1:
            raise WorktreeError(f"old_text appears {count} times; include more context so it is unique")
        updated = text.replace(old, new, 1)
        if len(updated.encode()) > self.max_file_bytes:
            raise WorktreeError("the file would be too large")
        path.write_text(updated, encoding="utf-8", newline="")
        self.changed.add(self.rel(path))
        return f"edited {self.rel(path)}"

    def write(self, relative: str, content: str) -> str:
        path = self.resolve(relative)
        if len(content.encode()) > self.max_file_bytes:
            raise WorktreeError("content too large")
        if path.is_dir():
            raise WorktreeError("that path is a folder")
        path.parent.mkdir(parents=True, exist_ok=True)
        existed = path.exists()
        path.write_text(content, encoding="utf-8", newline="")
        self.changed.add(self.rel(path))
        return f"{'overwrote' if existed else 'created'} {self.rel(path)}"


def _safe(fn: Callable[[], str]) -> str:
    try:
        return fn()
    except WorktreeError as e:
        return f"Error: {e}"


class _PathArgs(BaseModel):
    path: str = Field(".", description="Path relative to the repository root.")


class _ListArgs(_PathArgs):
    depth: int = Field(2, ge=1, le=6, description="How many folder levels.")


class _ReadArgs(_PathArgs):
    start: int = Field(1, ge=1, description="First line.")
    end: int | None = Field(None, description="Last line (at most 400 lines per read).")


class _SearchArgs(_PathArgs):
    pattern: str = Field(..., description="Regular expression to look for.")


class _SymbolsArgs(_PathArgs):
    symbol: str | None = Field(None, min_length=1, max_length=128)


class _SecurityScanArgs(_PathArgs):
    pass


class _DependencyInventoryArgs(_PathArgs):
    pass


class _DependencyAuditArgs(_PathArgs):
    pass


class _EditArgs(BaseModel):
    path: str = Field(..., description="File to edit, relative to the repository root.")
    old_text: str = Field(..., description="Exact text to replace (must appear exactly once).")
    new_text: str = Field(..., description="Replacement text.")


class _WriteArgs(BaseModel):
    path: str = Field(..., description="File to create or overwrite, relative to the repository root.")
    content: str = Field(..., description="Full content of the file.")


class _RunArgs(BaseModel):
    command: str = Field(..., description="Name of one of the repository's commands.")


class _WorktreeTool(Tool):
    """Works on files of the task's worktree; plain `_call`, so it runs in a worker thread."""

    def __init__(self, worktree: Worktree, description: str | None = None) -> None:
        super().__init__(None, description)
        self.worktree = worktree


class RepoListTool(_WorktreeTool):
    name = "repo_list"
    args_schema = _ListArgs
    default_description = "List files and folders of the repository (skips .git, caches and dependencies)."

    def _call(self, path: str = ".", depth: int = 2) -> str:
        return _safe(lambda: self.worktree.list(path, depth))


class RepoReadTool(_WorktreeTool):
    name = "repo_read"
    args_schema = _ReadArgs
    default_description = "Read a file of the repository with line numbers (up to 400 lines per call)."

    def _call(self, path: str = ".", start: int = 1, end: int | None = None) -> str:
        return _safe(lambda: self.worktree.read(path, start, end))


class RepoSearchTool(_WorktreeTool):
    name = "repo_search"
    args_schema = _SearchArgs
    default_description = "Search the repository's text files with a regular expression."

    def _call(self, pattern: str, path: str = ".") -> str:
        return _safe(lambda: self.worktree.search(pattern, path))


class RepoSymbolsTool(_WorktreeTool):
    name = "repo_symbols"
    args_schema = _SymbolsArgs
    default_description = (
        "Read-only Python AST outline plus JavaScript/TypeScript symbol outline using bounded syntax patterns. "
        "Optionally find syntactic identifier occurrences, not semantic references; accepts a supported "
        "source file or repository folder."
    )

    def _call(self, path: str = ".", symbol: str | None = None) -> str:
        return _safe(lambda: self.worktree.symbols(path, symbol))


class RepoSecurityScanTool(_WorktreeTool):
    name = "repo_security_scan"
    args_schema = _SecurityScanArgs
    default_description = (
        "Read-only, bounded Python AST and JavaScript/TypeScript heuristics plus limited source-to-sink flow tracking. "
        "Does not execute code, install scanners or make network calls; results are not a security certification."
    )

    def _call(self, path: str = ".") -> str:
        return _safe(lambda: self.worktree.security_scan(path))


class RepoDependencyInventoryTool(_WorktreeTool):
    name = "repo_dependency_inventory"
    args_schema = _DependencyInventoryArgs
    default_description = (
        "Read-only inventory of Python, npm, and Cargo dependency manifests/lockfiles. "
        "Does not check vulnerability advisories, access the network, or install packages."
    )

    def _call(self, path: str = ".") -> str:
        return _safe(lambda: self.worktree.dependency_inventory(path))


class RepoDependencyAuditTool(_WorktreeTool):
    name = "repo_dependency_audit"
    args_schema = _DependencyAuditArgs
    default_description = (
        "Read-only audit of resolved Python, npm, and Cargo lockfile packages against a configured local OSV JSON/ZIP "
        "feed. "
        "Never accesses the network or installs packages; feed completeness and freshness are operator-managed."
    )

    def _call(self, path: str = ".") -> str:
        return _safe(lambda: self.worktree.dependency_audit(path))


class RepoEditTool(_WorktreeTool):
    name = "repo_edit"
    args_schema = _EditArgs
    default_description = (
        "Exact edit: replace old_text (which must appear exactly once in the file) with new_text. Read the file "
        "first and copy old_text exactly, including indentation."
    )

    def _call(self, path: str, old_text: str, new_text: str) -> str:
        return _safe(lambda: self.worktree.edit(path, old_text, new_text))


class RepoWriteTool(_WorktreeTool):
    name = "repo_write"
    args_schema = _WriteArgs
    default_description = "Create a new file (or overwrite a small one completely) with the given content."

    def _call(self, path: str, content: str) -> str:
        return _safe(lambda: self.worktree.write(path, content))


class RepoRunTool(Tool):
    name = "repo_run"
    args_schema = _RunArgs
    default_description = "Run one of the repository's commands (tests, linters) in an isolated sandbox."

    async def _call(self, command: str) -> str:
        return await self._forward("No commands are available.", command)


def worktree_tools(worktree: Worktree, run_fn: Callable[[str], Awaitable[str]], commands: list[str]) -> list[Tool]:
    run = RepoRunTool(run_fn)
    run.description += " Available: " + (", ".join(commands) or "none") + "."
    return [
        RepoListTool(worktree),
        RepoReadTool(worktree),
        RepoSearchTool(worktree),
        RepoSymbolsTool(worktree),
        RepoSecurityScanTool(worktree),
        RepoDependencyInventoryTool(worktree),
        RepoDependencyAuditTool(worktree),
        RepoEditTool(worktree),
        RepoWriteTool(worktree),
        run,
    ]


def _python_symbols(tree: ast.Module) -> list[tuple[int, str, str, str]]:
    found: list[tuple[int, str, str, str]] = []

    def signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        result = f"({ast.unparse(node.args)})"
        if node.returns is not None:
            result += f" -> {ast.unparse(node.returns)}"
        return result[:500]

    def scan(body: list[ast.stmt], prefix: str = "") -> None:
        for node in body:
            if len(found) >= MAX_SYMBOLS:
                return
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{node.name}"
                found.append((node.lineno, "function", name, signature(node)))
            elif isinstance(node, ast.ClassDef):
                name = f"{prefix}{node.name}"
                found.append((node.lineno, "class", name, ""))
                scan(node.body, f"{name}.")
                if len(found) >= MAX_SYMBOLS:
                    return

    scan(tree.body)
    return found


def _python_symbol_references(tree: ast.Module, symbol: str) -> list[tuple[int, str, str, str]]:
    found: list[tuple[int, str, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol:
            found.append((node.lineno, "definition", symbol, ""))
        elif isinstance(node, ast.Name) and node.id == symbol:
            context = type(node.ctx).__name__.lower()
            found.append((node.lineno, context, symbol, ""))
        elif isinstance(node, ast.Attribute) and node.attr == symbol:
            found.append((node.lineno, "attribute", symbol, ""))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bound_name = alias.asname or alias.name.split(".")[0]
                if bound_name == symbol or alias.name == symbol:
                    found.append((node.lineno, "import", alias.name, ""))

    return sorted(found, key=lambda item: (item[0], item[1], item[2]))[:MAX_SYMBOLS]


_SCRIPT_DECLARATION = re.compile(
    r"^\s*(?:(?:export|declare|default|abstract|async)\s+)*"
    r"(class|interface|enum|type|function)\s*\*?\s+([A-Za-z_$][\w$]*)(.*)$"
)
_SCRIPT_VARIABLE_FUNCTION = re.compile(
    r"^\s*(?:(?:export|declare|default)\s+)*(?:const|let|var)\s+"
    r"([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)"
    r"|^\s*(?:(?:export|declare|default)\s+)*(?:const|let|var)\s+"
    r"([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s+)?<[^>\n]+>\s*\([^)]*\)"
    r"\s*(?::[^=\n]+)?\s*=>"
)


def _script_symbols(source: str) -> list[tuple[int, str, str, str]]:
    found: list[tuple[int, str, str, str]] = []
    for line_number, line in enumerate(source.splitlines(), 1):
        declaration = _SCRIPT_DECLARATION.match(line)
        if declaration:
            kind, name, tail = declaration.groups()
            signature = tail.strip().rstrip("{").strip()[:500]
        else:
            variable = _SCRIPT_VARIABLE_FUNCTION.match(line)
            if not variable:
                continue
            kind, name, signature = "function", variable.group(1) or variable.group(2), ""
        found.append((line_number, kind, name, signature))
        if len(found) >= MAX_SYMBOLS:
            break
    return found


def _script_symbol_references(source: str, symbol: str) -> list[tuple[int, str, str, str]]:
    pattern = re.compile(rf"(?<![\w$]){re.escape(symbol)}(?![\w$])")
    found: list[tuple[int, str, str, str]] = []
    for line_number, line in enumerate(source.splitlines(), 1):
        for _ in pattern.finditer(line):
            found.append((line_number, "token", symbol, ""))
            if len(found) >= MAX_SYMBOLS:
                return found
    return found


def _python_security_findings(tree: ast.Module, path: str) -> list[str]:
    modules: dict[str, str] = {}
    imported_calls: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules[alias.asname or alias.name.split(".")[0]] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                imported_calls[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def dotted_name(node: ast.expr) -> str | None:
        if isinstance(node, ast.Name):
            return imported_calls.get(node.id, modules.get(node.id, node.id))
        if isinstance(node, ast.Attribute):
            parent = dotted_name(node.value)
            return f"{parent}.{node.attr}" if parent else None
        return None

    findings: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = dotted_name(node.func)
        if name in ("eval", "exec", "builtins.eval", "builtins.exec"):
            findings.append(
                f"MEDIUM PYSEC002 {path}:{node.lineno}: dynamic code evaluation; verify input is fully trusted"
            )
        elif name in (
            "subprocess.run",
            "subprocess.call",
            "subprocess.Popen",
            "subprocess.check_call",
            "subprocess.check_output",
        ):
            if any(
                keyword.arg == "shell" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True
                for keyword in node.keywords
            ):
                findings.append(
                    f"MEDIUM PYSEC001 {path}:{node.lineno}: subprocess shell=True; review command construction"
                )
        elif name == "os.system":
            findings.append(
                f"MEDIUM PYSEC006 {path}:{node.lineno}: os.system executes a shell command; review command construction"
            )
        elif name == "os.popen":
            findings.append(
                f"MEDIUM PYSEC007 {path}:{node.lineno}: os.popen executes a shell command; review command construction"
            )
        elif name in ("pickle.load", "pickle.loads", "pickle.Unpickler"):
            findings.append(f"MEDIUM PYSEC003 {path}:{node.lineno}: pickle deserialization; accept only trusted data")
        elif name == "yaml.load":
            loader = next((keyword.value for keyword in node.keywords if keyword.arg == "Loader"), None)
            safe_loaders = {"yaml.SafeLoader", "yaml.CSafeLoader", "yaml.BaseLoader", "yaml.CBaseLoader"}
            if loader is None or dotted_name(loader) not in safe_loaders:
                findings.append(f"MEDIUM PYSEC004 {path}:{node.lineno}: yaml.load without a recognized safe Loader")
        elif name == "tempfile.mktemp":
            findings.append(
                f"MEDIUM PYSEC005 {path}:{node.lineno}: tempfile.mktemp is race-prone; use a safe temporary-file API"
            )
    return findings


def _python_flow_findings(tree: ast.Module, path: str) -> list[str]:
    modules: dict[str, str] = {}
    imported_calls: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules[alias.asname or alias.name.split(".")[0]] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                imported_calls[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def dotted_name(node: ast.expr) -> str | None:
        if isinstance(node, ast.Name):
            return imported_calls.get(node.id, modules.get(node.id, node.id))
        if isinstance(node, ast.Attribute):
            parent = dotted_name(node.value)
            return f"{parent}.{node.attr}" if parent else None
        return None

    def is_source(node: ast.expr) -> bool:
        name = dotted_name(node)
        if name in {"input", "builtins.input", "os.getenv", "os.environ.get"}:
            return True
        if isinstance(node, ast.Subscript) and dotted_name(node.value) in {"sys.argv", "os.environ", "os.environb"}:
            return True
        if name is None:
            return False
        parts = name.lower().split(".")
        request_roots = {"request", "req", "flask.request", "django.http.request"}
        source_members = {"args", "form", "values", "json", "data", "get", "post", "params", "query", "cookies"}
        return any(".".join(parts[:index]) in request_roots for index in range(1, len(parts))) and any(
            part in source_members for part in parts
        )

    def expression_is_tainted(node: ast.expr, tainted: set[str]) -> bool:
        return any(
            is_source(child) or (isinstance(child, ast.Name) and child.id in tainted) for child in ast.walk(node)
        )

    findings: list[str] = []

    class FlowVisitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.tainted: set[str] = set()

        @staticmethod
        def target_names(target: ast.expr) -> list[str]:
            if isinstance(target, ast.Name):
                return [target.id]
            if isinstance(target, (ast.Tuple, ast.List)):
                return [name for item in target.elts for name in FlowVisitor.target_names(item)]
            return []

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            previous = self.tainted
            self.tainted = set()
            for statement in node.body:
                self.visit(statement)
            self.tainted = previous

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Lambda(self, node: ast.Lambda) -> None:
            previous = self.tainted
            self.tainted = set()
            self.visit(node.body)
            self.tainted = previous

        def visit_Assign(self, node: ast.Assign) -> None:
            self.visit(node.value)
            tainted = expression_is_tainted(node.value, self.tainted)
            for target in node.targets:
                for name in self.target_names(target):
                    if tainted:
                        self.tainted.add(name)
                    else:
                        self.tainted.discard(name)
                if not isinstance(target, ast.Name):
                    self.visit(target)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if node.value is not None:
                self.visit(node.value)
            for name in self.target_names(node.target):
                if node.value is not None and expression_is_tainted(node.value, self.tainted):
                    self.tainted.add(name)
                else:
                    self.tainted.discard(name)

        def visit_AugAssign(self, node: ast.AugAssign) -> None:
            self.visit(node.value)
            tainted = isinstance(node.target, ast.Name) and node.target.id in self.tainted
            tainted = tainted or expression_is_tainted(node.value, self.tainted)
            for name in self.target_names(node.target):
                if tainted:
                    self.tainted.add(name)
            self.generic_visit(node.target)

        def visit_Call(self, node: ast.Call) -> None:
            name = dotted_name(node.func) or ""
            args_tainted = any(expression_is_tainted(argument, self.tainted) for argument in node.args)
            kwargs_tainted = any(expression_is_tainted(keyword.value, self.tainted) for keyword in node.keywords)
            tainted_input = args_tainted or kwargs_tainted
            if tainted_input:
                if name in {"eval", "exec", "builtins.eval", "builtins.exec"}:
                    findings.append(
                        f"MEDIUM PYFLOW001 {path}:{node.lineno}: untrusted input reaches dynamic code evaluation"
                    )
                elif name in {"os.system", "os.popen"} or (
                    name.startswith("subprocess.")
                    and any(
                        keyword.arg == "shell"
                        and isinstance(keyword.value, ast.Constant)
                        and keyword.value.value is True
                        for keyword in node.keywords
                    )
                ):
                    findings.append(
                        f"MEDIUM PYFLOW002 {path}:{node.lineno}: untrusted input reaches shell command execution"
                    )
                elif (
                    name.endswith((".execute", ".executemany"))
                    and node.args
                    and expression_is_tainted(node.args[0], self.tainted)
                ):
                    findings.append(
                        f"MEDIUM PYFLOW003 {path}:{node.lineno}: untrusted input reaches a database query argument"
                    )
                elif (
                    name in {"open", "io.open", "pathlib.Path"}
                    and node.args
                    and expression_is_tainted(node.args[0], self.tainted)
                ):
                    findings.append(f"MEDIUM PYFLOW004 {path}:{node.lineno}: untrusted input reaches a filesystem path")
            self.generic_visit(node)

    FlowVisitor().visit(tree)
    return list(dict.fromkeys(findings))


def _script_security_findings(source: str, path: str) -> list[str]:
    patterns = (
        (
            re.compile(r"(?<![\w$.])eval\s*\("),
            "JSSEC001",
            "dynamic eval; review whether executable input can be influenced by untrusted data",
        ),
        (
            re.compile(r"\bnew\s+Function\s*\("),
            "JSSEC002",
            "Function constructor compiles dynamic code; review the origin of its input",
        ),
        (
            re.compile(r"\.(?:innerHTML|outerHTML)\s*(?:\+=|=(?!=|>))|\.insertAdjacentHTML\s*\("),
            "JSSEC003",
            "dynamic HTML insertion sink; review whether inserted markup is safely encoded or sanitized",
        ),
    )
    findings: list[str] = []
    for line_number, line in enumerate(source.splitlines(), 1):
        for pattern, rule, description in patterns:
            if pattern.search(line):
                findings.append(f"MEDIUM {rule} {path}:{line_number}: {description}")
                if len(findings) >= MAX_SECURITY_FINDINGS:
                    return findings
    return findings


def _script_flow_findings(source: str, path: str) -> list[str]:
    source_patterns = (
        re.compile(r"\b(?:req|request)\s*\.\s*(?:query|params|body|cookies)\b"),
        re.compile(r"\b(?:window\s*\.\s*)?location\s*\.\s*(?:search|hash|href)\b"),
        re.compile(r"\bdocument\s*\.\s*cookie\b"),
        re.compile(r"\bnew\s+URLSearchParams\s*\([^)]*\)\s*\.\s*get\s*\("),
        re.compile(r"\bprocess\s*\.\s*(?:argv|env)\b"),
    )
    assignments = re.compile(r"^\s*(?:(?:const|let|var)\s+)?([A-Za-z_$][\w$]*)\s*=\s*(?!=)(.+)$")
    sinks = (
        (
            re.compile(r"(?<![\w$.])(?:eval|Function)\s*\(|\bnew\s+Function\s*\("),
            "JSFLOW001",
            "untrusted input reaches dynamic code evaluation",
        ),
        (
            re.compile(r"(?<![\w$])(?:child_process\s*\.\s*)?(?:exec|execSync)\s*\("),
            "JSFLOW002",
            "untrusted input reaches process execution",
        ),
        (
            re.compile(r"\.(?:innerHTML|outerHTML)\s*(?:\+=|=(?!=|>))|\.insertAdjacentHTML\s*\("),
            "JSFLOW003",
            "untrusted input reaches a dynamic HTML sink",
        ),
        (
            re.compile(r"\.(?:query|execute)\s*\("),
            "JSFLOW004",
            "untrusted input reaches a database query call",
        ),
    )
    tainted: set[str] = set()
    findings: list[str] = []
    block_comment = False
    for line_number, original in enumerate(source.splitlines(), 1):
        visible: list[str] = []
        index = 0
        quote: str | None = None
        escaped = False
        while index < len(original):
            char = original[index]
            following = original[index + 1] if index + 1 < len(original) else ""
            if block_comment:
                if char == "*" and following == "/":
                    block_comment = False
                    visible.extend("  ")
                    index += 2
                else:
                    visible.append(" ")
                    index += 1
                continue
            if quote is not None:
                visible.append(" ")
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    quote = None
                index += 1
                continue
            if char in {"'", '"', "`"}:
                quote = char
                visible.append(" ")
                index += 1
                continue
            if char == "/" and following == "/":
                visible.extend(" " * (len(original) - index))
                break
            if char == "/" and following == "*":
                block_comment = True
                visible.extend("  ")
                index += 2
                continue
            visible.append(char)
            index += 1

        for statement in "".join(visible).split(";"):
            contains_source = any(pattern.search(statement) for pattern in source_patterns)
            contains_tainted_name = any(
                re.search(rf"(?<![\w$.]){re.escape(name)}(?![\w$])", statement) for name in tainted
            )
            if contains_source or contains_tainted_name:
                for pattern, rule, description in sinks:
                    if pattern.search(statement):
                        findings.append(f"MEDIUM {rule} {path}:{line_number}: {description}")

            assignment = assignments.match(statement)
            if assignment:
                name, expression = assignment.groups()
                expression_tainted = any(pattern.search(expression) for pattern in source_patterns) or any(
                    re.search(rf"(?<![\w$.]){re.escape(existing)}(?![\w$])", expression) for existing in tainted
                )
                if expression_tainted:
                    tainted.add(name)
                else:
                    tainted.discard(name)

    return list(dict.fromkeys(findings))
