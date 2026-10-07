"""The code agent's tools inside its task worktree (docs/plan-maestro.md §12): list, read,
search, exact edits, new files and the repository's named commands. Every path is resolved
inside the worktree; `.git` and anything outside are refused. Edits change only the
worktree: nothing reaches the repository until the employee approves the diff.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..agents import BaseModel, BaseTool, ConfigDict, Field

MAX_LIST = 400
MAX_READ_LINES = 400
MAX_MATCHES = 60
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache", ".ruff_cache", "target", "dist"}


class WorktreeError(Exception):
    pass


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


class _EditArgs(BaseModel):
    path: str = Field(..., description="File to edit, relative to the repository root.")
    old_text: str = Field(..., description="Exact text to replace (must appear exactly once).")
    new_text: str = Field(..., description="Replacement text.")


class _WriteArgs(BaseModel):
    path: str = Field(..., description="File to create or overwrite, relative to the repository root.")
    content: str = Field(..., description="Full content of the file.")


class _RunArgs(BaseModel):
    command: str = Field(..., description="Name of one of the repository's commands.")


class _WorktreeTool(BaseTool):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    worktree: Any = None


class RepoListTool(_WorktreeTool):
    name: str = "repo_list"
    description: str = "List files and folders of the repository (skips .git, caches and dependencies)."
    args_schema: type[BaseModel] = _ListArgs

    def _run(self, path: str = ".", depth: int = 2) -> str:
        return _safe(lambda: self.worktree.list(path, depth))


class RepoReadTool(_WorktreeTool):
    name: str = "repo_read"
    description: str = "Read a file of the repository with line numbers (up to 400 lines per call)."
    args_schema: type[BaseModel] = _ReadArgs

    def _run(self, path: str = ".", start: int = 1, end: int | None = None) -> str:
        return _safe(lambda: self.worktree.read(path, start, end))


class RepoSearchTool(_WorktreeTool):
    name: str = "repo_search"
    description: str = "Search the repository's text files with a regular expression."
    args_schema: type[BaseModel] = _SearchArgs

    def _run(self, pattern: str, path: str = ".") -> str:
        return _safe(lambda: self.worktree.search(pattern, path))


class RepoEditTool(_WorktreeTool):
    name: str = "repo_edit"
    description: str = (
        "Exact edit: replace old_text (which must appear exactly once in the file) with new_text. Read the file "
        "first and copy old_text exactly, including indentation."
    )
    args_schema: type[BaseModel] = _EditArgs

    def _run(self, path: str, old_text: str, new_text: str) -> str:
        return _safe(lambda: self.worktree.edit(path, old_text, new_text))


class RepoWriteTool(_WorktreeTool):
    name: str = "repo_write"
    description: str = "Create a new file (or overwrite a small one completely) with the given content."
    args_schema: type[BaseModel] = _WriteArgs

    def _run(self, path: str, content: str) -> str:
        return _safe(lambda: self.worktree.write(path, content))


class RepoRunTool(BaseTool):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    name: str = "repo_run"
    description: str = "Run one of the repository's commands (tests, linters) in an isolated sandbox."
    args_schema: type[BaseModel] = _RunArgs
    run_fn: Callable[[str], str] | None = None

    def _run(self, command: str) -> str:
        if self.run_fn is None:
            return "No commands are available."
        return self.run_fn(command)


def worktree_tools(worktree: Worktree, run_fn: Callable[[str], str], commands: list[str]) -> list[BaseTool]:
    run = RepoRunTool(run_fn=run_fn)
    run.description += " Available: " + (", ".join(commands) or "none") + "."
    return [
        RepoListTool(worktree=worktree),
        RepoReadTool(worktree=worktree),
        RepoSearchTool(worktree=worktree),
        RepoEditTool(worktree=worktree),
        RepoWriteTool(worktree=worktree),
        run,
    ]
