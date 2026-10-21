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
from collections.abc import Awaitable, Callable
from pathlib import Path

from pydantic import BaseModel, Field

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
SYMBOL_EXTENSIONS = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
SECURITY_EXTENSIONS = SYMBOL_EXTENSIONS
DEPENDENCY_FILES = {
    "Cargo.lock",
    "Cargo.toml",
    "Pipfile.lock",
    "package-lock.json",
    "package.json",
    "poetry.lock",
    "pyproject.toml",
    "uv.lock",
}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".ruff_cache", "target", "dist"}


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

    if name in ("pyproject.toml", "Cargo.toml", "poetry.lock", "uv.lock", "Cargo.lock"):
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
        packages = data.get("package", [])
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

    if name == "package-lock.json":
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
        if requirement.startswith(("-r ", "--requirement ", "-c ", "--constraint ")):
            entries.append(f"line {line_number} requirements include/constraint not expanded")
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


class Worktree:
    def __init__(self, root: Path, max_file_bytes: int):
        self.root = root.resolve()
        self.max_file_bytes = max_file_bytes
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
                if p.stat().st_size > self.max_file_bytes:
                    continue
                try:
                    text = p.read_text(encoding="utf-8")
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
                except RecursionError:
                    errors += 1
                    findings.append(f"ANALYSIS_ERROR {self.rel(path)}: AST walk nesting limit reached")
            else:
                findings.extend(_script_security_findings(source, self.rel(path)))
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
        analyzed = 0
        for path in candidates[:MAX_DEPENDENCY_FILES]:
            relpath = self.rel(path)
            try:
                resolved = path.resolve()
                if not resolved.is_relative_to(self.root):
                    raise ValueError("resolved outside worktree")
                if resolved.stat().st_size > self.max_file_bytes:
                    raise ValueError("file exceeds configured size limit")
                content = resolved.read_text(encoding="utf-8")
                parsed = _dependency_entries(path.name, content)
            except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError, RecursionError) as error:
                errors.append(f"ANALYSIS_ERROR {relpath}: {type(error).__name__}: {error}")
                continue
            analyzed += 1
            entries.extend(f"{relpath}: {entry}" for entry in parsed)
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
        if truncated:
            lines.append("… results are limited; inventory a narrower folder for complete output")
        lines.append(
            "Inventory only: versions and declarations are not checked against vulnerability advisories; "
            "no network access or package installation is performed."
        )
        output: list[str] = []
        size = 0
        for line in lines:
            if size + len(line) + 1 > MAX_DEPENDENCY_OUTPUT - 120:
                output.append("… output is limited; inventory a narrower folder")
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
        "Read-only, bounded Python AST and JavaScript/TypeScript text heuristics for potential risky patterns. "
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
